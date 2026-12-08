"""Build the Fan Hub payload: one JSON document with everything the fan pages show, rebuilt after every race.

Sources (all produced by the local build or src/ingest/derived.py):
  data/gold/*.csv                      results, stints, races, drivers, teams
  data/silver_ext/                     sprint results and the official standings (sprints included)
  data/processed/insights/             circuit archetypes, teammate head-to-heads, Sunday gains, safety-car luck
  data/processed/strategy_inputs.json  safety-car-aware tyre plans per circuit (src/strategy/sc_sim.py)
  reports/05_driver_odds.csv           pre-race podium odds from the walk-forward model
  data/bronze/.../races_offset00000.json  the season calendar, for the next race and the points still available

Nothing in the payload is written by hand: page headlines and sentences are fixed templates filled from these
fields. The next race is the first calendar round without a result. Until the model prices that race (it needs the
starting grid), `next.estimate` carries a form-based estimate: podium shares from the last eight races (newer
races weigh more) plus earlier podiums at the same circuit, scaled so podium chances sum to 3. Win chances follow
the podium share times each driver's rate of turning podiums into wins (pulled toward one in three), scaled to sum
to 1 and never above the podium chance. `next.estimate_source` says which one the page is showing.

Usage: python src/serving/fan_hub.py [--out data/processed/fan_hub.json] [--season 2026]
"""
from __future__ import annotations

import argparse
import json
import math
import sys
from datetime import date
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.common import PROCESSED, REPORTS, ROOT, SILVER_EXT  # noqa: E402

GOLD = ROOT / "data" / "gold"
BRONZE = ROOT / "data" / "bronze"
INSIGHTS = PROCESSED / "insights"
OUT = PROCESSED / "fan_hub.json"
RACE_WIN, SPRINT_WIN = 25, 8          # most points one driver can still score per Grand Prix / sprint
FORM_RACES, FORM_DECAY, TRACK_BONUS = 8, 0.85, 0.4
WIN_PRIOR = 6                         # pseudo-podiums at a one-in-three win rate behind each driver's win rate
SIM_RUNS = 1000


def calendar(season: int, bronze: Path = BRONZE) -> list[dict]:
    """Every scheduled round of the season from the Jolpica calendar in bronze."""
    path = bronze / "source=jolpica" / f"season={season}" / "races_offset00000.json"
    races = json.loads(path.read_text(encoding="utf-8"))["data"]["MRData"]["RaceTable"]["Races"]
    return [dict(round=int(r["round"]), name=r["raceName"], circuit_id=r["Circuit"]["circuitId"],
                 circuit_name=r["Circuit"]["circuitName"], date=r["date"], has_sprint="Sprint" in r,
                 race_id=f"{season}_{int(r['round']):02d}_{r['Circuit']['circuitId']}") for r in races]


def next_race(cal: list[dict], done: set[str]) -> dict | None:
    """First round with no result yet, or None once the season is complete."""
    return next((r for r in sorted(cal, key=lambda r: r["round"]) if r["race_id"] not in done), None)


def points_left(cal: list[dict], done: set[str]) -> int:
    """Most points one driver can still score: a win in every remaining Grand Prix and sprint."""
    rest = [r for r in cal if r["race_id"] not in done]
    return RACE_WIN * len(rest) + SPRINT_WIN * sum(r["has_sprint"] for r in rest)


def form_estimate(results: pd.DataFrame, races: pd.DataFrame, field: list[str], circuit_id: str) -> list[dict]:
    """Podium and win chances for the next race from recent form and this circuit's history (see module doc).

    `results` has race_id, driver_code, constructor_id, finish_position, is_dnf; `races` has race_id, race_date,
    circuit_id. Only races already run are used, so nothing about the next race leaks in.
    """
    r = results.merge(races[["race_id", "race_date", "circuit_id"]], on="race_id")
    ok = ~r.is_dnf.astype(bool)
    r = r.assign(pod=(ok & (r.finish_position <= 3)).astype(float), win=(ok & (r.finish_position == 1)).astype(float))
    recent = races.sort_values("race_date").race_id.tolist()[-FORM_RACES:][::-1]
    weight = {rid: FORM_DECAY ** k for k, rid in enumerate(recent)}
    rows = []
    for code in field:
        mine = r[r.driver_code == code]
        rec = mine[mine.race_id.isin(weight)]
        here = mine[mine.circuit_id == circuit_id]
        w = rec.race_id.map(weight)
        pods = float((rec.pod * w).sum()) + TRACK_BONUS * float(here.pod.sum())
        wins = float((rec.win * w).sum()) + TRACK_BONUS * float(here.win.sum())
        # Win strength follows podium strength, scaled by how often this driver's podiums were wins. The rate is
        # pulled toward one in three, so a regular podium finisher without a recent win still gets a fair share.
        conv = (wins + WIN_PRIOR / 3) / (pods + WIN_PRIOR)
        team = mine.sort_values("race_date").constructor_id.iloc[-1] if len(mine) else ""
        rows.append(dict(d=code, t=team, pod=0.30 + pods, win=(0.30 + pods) * conv))
    sp, sw = sum(x["pod"] for x in rows) or 1, sum(x["win"] for x in rows) or 1
    out = []
    for x in rows:
        p_pod = min(0.85, 3 * x["pod"] / sp)
        out.append(dict(d=x["d"], t=x["t"], p_podium=round(p_pod, 4), p_win=round(min(p_pod, x["win"] / sw), 4)))
    return sorted(out, key=lambda x: -x["p_podium"])


def _clean(o):
    if isinstance(o, float) and math.isnan(o):
        return None
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items()}
    if isinstance(o, list):
        return [_clean(v) for v in o]
    return o


def _csv(path: Path) -> pd.DataFrame | None:
    return pd.read_csv(path) if path.exists() else None


def sims_for(circuits: list[str]) -> dict:
    """Best tyre plans per circuit from the safety-car-aware simulator; circuits without inputs are left out."""
    from strategy import sc_sim
    inp = sc_sim.load_inputs()
    out = {}
    for c in circuits:
        if c not in inp["params"]:
            continue
        p = sc_sim.params_from(inp, c)
        plans, _ = sc_sim.simulate(p, inp["hazard"], inp["pit_loss_ratio"], inp["params"][c]["circuit_key"], n=SIM_RUNS)
        one, two = plans[plans.stops == 1], plans[plans.stops == 2]
        out[c] = dict(laps=int(p.laps), runs=SIM_RUNS,
                      plans=[dict(plan=x.plan, stops=int(x.stops), p=round(float(x.p_fastest), 3))
                             for x in plans.sort_values("p_fastest", ascending=False).head(2).itertuples()],
                      one=None if one.empty else round(float(one.vs_best_mean_s.min()), 1),
                      two=None if two.empty else round(float(two.vs_best_mean_s.min()), 1))
    return out


def build(season: int | None = None) -> dict:
    g = {n: pd.read_csv(GOLD / f"{n}.csv") for n in ("dim_race", "dim_circuit", "dim_driver", "dim_constructor",
                                                     "dim_strategy", "dim_tire_compound", "fact_race_result",
                                                     "fact_stint")}
    race, drv, con = g["dim_race"], g["dim_driver"], g["dim_constructor"]
    season = season or int(race.season_year.max())
    res = (g["fact_race_result"].merge(race[["race_key", "race_id"]], on="race_key")
           .merge(drv[["driver_key", "driver_code", "driver_id"]], on="driver_key")
           .merge(con[["constructor_key", "constructor_id"]], on="constructor_key")
           .merge(g["dim_strategy"][["strategy_key", "strategy_signature"]], on="strategy_key"))
    circ_of = res.groupby("race_key").circuit_key.first()
    race = race.assign(circuit_key=race.race_key.map(circ_of)).merge(
        g["dim_circuit"][["circuit_key", "circuit_id"]], on="circuit_key", how="left")
    code = dict(zip(drv.driver_id, drv.driver_code))

    races = [dict(id=x.race_id, y=int(x.season_year), rd=int(x["round"]), name=x.race_name.replace(" Grand Prix", " GP"),
                  date=x.race_date, c=x.circuit_id, laps=int(x.scheduled_laps), wet=bool(x.is_wet_race),
                  sc=int(x.sc_periods), vsc=int(x.vsc_periods), red=int(x.red_flags),
                  air=None if pd.isna(x.pre_track_temp_c) else float(x.pre_track_temp_c))
             for _, x in race.sort_values("race_date").iterrows()]
    results = {rid: [[x.driver_code, x.constructor_id, 0 if pd.isna(x.grid) else int(x.grid),
                      0 if pd.isna(x.finish_position) else int(x.finish_position),
                      0.0 if pd.isna(x.points) else float(x.points), x.strategy_signature, int(x.pit_stop_count),
                      bool(x.is_dnf)] for x in d.sort_values("finish_position").itertuples()]
               for rid, d in res.groupby("race_id")}

    cmp = g["dim_tire_compound"].set_index("compound_key").compound_code
    top10 = res[res.finish_position <= 10][["race_key", "driver_key", "race_id", "driver_code"]]
    st = g["fact_stint"].merge(top10, on=["race_key", "driver_key"]).sort_values(["race_id", "driver_code", "stint_number"])
    stints = {}
    for (rid, dc), s in st.groupby(["race_id", "driver_code"]):
        stints.setdefault(rid, {})[dc] = [[cmp[c], int(a), int(b)] for c, a, b in zip(s.compound_key, s.lap_start, s.lap_end)]

    odds = _csv(REPORTS / "05_driver_odds.csv")
    oddmap = {} if odds is None else {rid: {x.driver_code: round(float(x.p_podium), 4) for x in d.itertuples()}
                                      for rid, d in odds.groupby("race_id")}

    sprints, standings, standings_round = {}, {}, {}
    sp = _csv(SILVER_EXT / "sprint_result.csv")
    if sp is not None:
        sprints = {rid: {code.get(x.driver_id, x.driver_id): float(x.points) for x in d.itertuples() if x.points > 0}
                   for rid, d in sp.groupby("race_id")}
    so = _csv(SILVER_EXT / "standings_official.csv")
    if so is not None:
        for y, d in so.groupby("season_year"):
            last = d[d.after_round == d.after_round.max()]
            standings[str(int(y))] = {k: [[code.get(x.entity_id, x.entity_id) if k == "driver" else x.entity_id,
                                           float(x.points), int(x.wins)]
                                          for x in last[last.kind == k].sort_values("position").itertuples()]
                                      for k in ("driver", "constructor")}
            standings_round[str(int(y))] = int(d.after_round.max())

    arch = _csv(INSIGHTS / "circuit_archetypes.csv")
    archetypes = {} if arch is None else {
        x.circuit_id: dict(label=x.archetype_label, ov=round(x.overtakes_per_10, 2), stops=round(x.stops, 2),
                           neu=round(x.neutralisations, 2), name=x.circuit_name) for x in arch.itertuples()}
    h2h = _csv(INSIGHTS / "teammate_h2h.csv")
    h2h = [] if h2h is None else [
        dict(y=int(x.season_year), t=x.team, a=x.a, b=x.b, q=[int(x.quali_a), int(x.quali_n - x.quali_a)],
             r=[int(x.race_a), int(x.race_n - x.race_a)], dnf=[int(x.dnf_a), int(x.dnf_b)],
             gap=None if pd.isna(x.pace_gap_ms) else round(x.pace_gap_ms / 1000, 3)) for x in h2h.itertuples()]
    sun = _csv(INSIGHTS / "sunday_delta_driver.csv")
    sun = [] if sun is None else [dict(y=int(x.season_year), d=x.driver, n=int(x.races), m=round(x.mean_delta, 2))
                                  for x in sun.itertuples()]
    luck = _csv(INSIGHTS / "sc_luck_driver.csv")
    luck = [] if luck is None else [dict(y=int(x.season_year), d=x.driver, free=int(x.free_stops),
                                         caught=int(x.caught_out), s=round(x.vs_field_seconds, 1))
                                    for x in luck.itertuples()]

    from analytics import undercut as uc
    u = uc.success_rates(uc.battles({n: pd.read_csv(GOLD / f"{n}.csv") for n in (
        "fact_race_result", "dim_strategy", "dim_status", "dim_race", "dim_circuit", "fact_lap", "fact_pit_stop")}),
        by_circuit=True).merge(g["dim_circuit"][["circuit_key", "circuit_id"]], on="circuit_key", how="left")
    undercut = json.loads(u.round(3).to_json(orient="records"))

    cal = calendar(season)
    done = {r["id"] for r in races if r["y"] == season}
    nxt = next_race(cal, done)
    season_info = dict(year=season, rounds=len(cal), run=len(done), points_left=points_left(cal, done),
                       last=max((r for r in races if r["y"] == season), key=lambda r: r["rd"], default=None))
    if nxt:
        field = results[season_info["last"]["id"]] if season_info["last"] else []
        est = form_estimate(res[["race_id", "driver_code", "constructor_id", "finish_position", "is_dnf"]],
                            race[["race_id", "race_date", "circuit_id"]], [x[0] for x in field], nxt["circuit_id"])
        priced = oddmap.get(nxt["race_id"])
        if priced:                       # the model has priced the race (grid known): its odds replace the estimate
            team = {x["d"]: x["t"] for x in est}
            est = [dict(d=c, t=team.get(c, ""), p_podium=p, p_win=None)
                   for c, p in sorted(priced.items(), key=lambda kv: -kv[1])]
        nxt = dict(nxt, laps=None, estimate=est, estimate_source="model" if priced else "form")
    sims = sims_for(sorted({r["c"] for r in races if r["y"] == season} | ({nxt["circuit_id"]} if nxt else set())))
    if nxt and nxt["circuit_id"] in sims:
        nxt["laps"] = sims[nxt["circuit_id"]]["laps"]

    return _clean(dict(
        generated=date.today().isoformat(), season=season_info, next=nxt, races=races, results=results,
        odds=oddmap, stints=stints, sprints=sprints, standings=standings, standings_round=standings_round,
        drivers=dict(zip(drv.driver_code, drv.driver_name)), teams=dict(zip(con.constructor_id, con.constructor_name)),
        archetypes=archetypes, h2h=h2h, sunday=sun, scluck=luck, undercut=undercut, sims=sims,
        sources=dict(races=len(races), first=races[0]["date"] if races else None,
                     last=races[-1]["name"] if races else None)))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--season", type=int)
    a = ap.parse_args(argv)
    payload = build(a.season)
    a.out.parent.mkdir(parents=True, exist_ok=True)
    a.out.write_text(json.dumps(payload, separators=(",", ":"), allow_nan=False), encoding="utf-8")
    nxt = payload["next"]
    print(f"wrote {a.out} ({a.out.stat().st_size:,} bytes): {payload['season']['run']} of "
          f"{payload['season']['rounds']} rounds run, next: {nxt['name'] if nxt else 'season complete'}")


if __name__ == "__main__":
    main()
