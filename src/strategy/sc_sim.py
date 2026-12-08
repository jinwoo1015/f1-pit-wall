"""Safety-car-aware strategy: 1-stop vs 2-stop when a safety car (SC) or virtual safety car (VSC) can happen.

pit_sim.py compares plans as if every race ran green. In 2023-2026 a third of all pit stops were made under an SC or
VSC, because a stop then costs much less time (the field is slowed, the pit lane is not). This module adds that.

1. Hazard (how often, when, how long). From gold fact_lap: a deployment = a run of laps where most cars were under
   SC or VSC. Per circuit, deployments per race are shrunk towards the all-circuit rate:
       rate_c = (deployments_c + K x rate_all) / (races_c + K)        (dry races, K = SHRINK)
   The timing (fraction of race distance) and length of each deployment are drawn from all dry races, since one
   circuit has too few. Red flags are not simulated (rare, and everyone gets a free tyre change).
2. Simulation. N_SIMS races; each draws a Poisson number of deployments with those timings. Every plan faces the
   same draws (common random numbers), so differences between plans are not noise between draws.
3. Policy. A team follows its plan, but if an SC/VSC is out within WINDOW_EARLY laps before or WINDOW_LATE laps
   after a planned stop (and the stint lengths stay legal), it pits on the first neutralised lap and pays the
   cheaper SC or VSC pit loss. Plan cost = tyre cost of the actual stints (degradation model) + pit losses.
4. Live decision. "SC out now on lap L, I am on compound C aged A laps": compare pitting now (cheap stop, then the
   best finish) with staying out (finish on these tyres if legal, or pit later under green).

Pit losses: green = the circuit's median green-flag stop; SC and VSC = green x the pooled ratio of SC / VSC stops to
green stops, measured from all stops 2023-2026. Inputs are precomputed by build_inputs() into
data/processed/strategy_inputs.json so the app does not refit anything.

Usage: python src/strategy/sc_sim.py [circuit_id]       (builds the inputs, prints a comparison)
"""
from __future__ import annotations

import json
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.common import PROCESSED  # noqa: E402
from strategy.pit_sim import MIN_STINT, Params, best_plans, compositions, stint_cost  # noqa: E402

INPUTS_PATH = PROCESSED / "strategy_inputs.json"
SHRINK = 3.0
N_SIMS = 2000
WINDOW_EARLY = 8
WINDOW_LATE = 4
VSC_KEY, SC_KEY = 2, 3                       # dim_track_status keys
DRY = ("SOFT", "MEDIUM", "HARD")


# --------------------------------------------------------------------------------------
# Hazard from gold
# --------------------------------------------------------------------------------------
def deployments(fact_lap: pd.DataFrame, dim_race: pd.DataFrame) -> pd.DataFrame:
    """One row per SC/VSC deployment in dry races: race_key, circuit_key, kind, start_lap, laps, start_frac."""
    lap = fact_lap.merge(dim_race[["race_key", "scheduled_laps", "is_wet_race"]], on="race_key")
    lap = lap[~lap.is_wet_race]
    status = lap.groupby(["race_key", "circuit_key", "scheduled_laps", "lap_number"]).track_status_key \
        .agg(lambda s: s.mode().iat[0]).reset_index()
    rows = []
    for (race, circuit, laps), s in status.groupby(["race_key", "circuit_key", "scheduled_laps"]):
        s = s.sort_values("lap_number")
        kind = s.track_status_key.where(s.track_status_key.isin([VSC_KEY, SC_KEY]))
        run = (kind != kind.shift()).cumsum()
        for _, r in s[kind.notna()].groupby(run[kind.notna()]):
            rows.append({"race_key": race, "circuit_key": circuit,
                         "kind": "SC" if r.track_status_key.iat[0] == SC_KEY else "VSC",
                         "start_lap": int(r.lap_number.min()), "laps": len(r),
                         "start_frac": float(r.lap_number.min() / laps)})
    return pd.DataFrame(rows, columns=["race_key", "circuit_key", "kind", "start_lap", "laps", "start_frac"])


def hazard(dep: pd.DataFrame, dim_race: pd.DataFrame, fact_race_result: pd.DataFrame) -> dict:
    """Per-circuit deployment rate (shrunk) plus pooled timing and duration samples."""
    dry = dim_race[~dim_race.is_wet_race]
    races = fact_race_result[fact_race_result.race_key.isin(dry.race_key)].groupby("circuit_key").race_key.nunique()
    n = dep.groupby("circuit_key").size().reindex(races.index, fill_value=0)
    rate_all = float(n.sum() / races.sum())
    sc_share_all = float((dep.kind == "SC").mean()) if len(dep) else 0.5
    n_sc = dep[dep.kind == "SC"].groupby("circuit_key").size().reindex(races.index, fill_value=0)
    out = {"rate_all": rate_all, "sc_share_all": sc_share_all, "circuits": {},
           "start_frac": dep.start_frac.round(4).tolist(),
           "laps": {k: dep[dep.kind == k].laps.tolist() for k in ("SC", "VSC")}}
    for ck in races.index:
        out["circuits"][int(ck)] = {
            "races": int(races[ck]), "deployments": int(n[ck]),
            "rate": float((n[ck] + SHRINK * rate_all) / (races[ck] + SHRINK)),
            "sc_share": float((n_sc[ck] + SHRINK * sc_share_all) / (n[ck] + SHRINK)),
            "p_any_observed": float(dep[dep.circuit_key == ck].race_key.nunique() / races[ck])}
    return out


# --------------------------------------------------------------------------------------
# Inputs (precomputed once; the app only reads the JSON)
# --------------------------------------------------------------------------------------
def build_inputs(path: Path = INPUTS_PATH) -> dict:
    from features.common import load
    from serving.warehouse import tables
    from strategy.degradation import LAPS_PATH, lap_table
    from strategy.pit_sim import BY_CIRCUIT_PATH, params_for, pit_losses

    clean = pd.read_parquet(LAPS_PATH)
    m = lap_table()
    losses = pit_losses(m, clean)
    # SC / VSC pit loss as a share of a green stop: stops whose in-lap AND out-lap were both under it (a stop only
    # half under a VSC costs almost a full green stop: 0.98, so mixing those in would understate the VSC benefit)
    status = m.set_index(["result_id", "lap_number"]).track_status
    in_s = pd.Series([status.get(k) for k in zip(losses.result_id, losses.lap_number)], index=losses.index)
    out_s = pd.Series([status.get(k) for k in zip(losses.result_id, losses.lap_number + 1)], index=losses.index)
    green = losses[~losses.neutralised].groupby("race_id").loss_s.median()
    ratio = {k: float((losses[(in_s == k) & (out_s == k)].groupby("race_id").loss_s.median() / green)
                      .dropna().median()) for k in ("SC", "VSC")}
    g = tables("fact_lap", "dim_race", "fact_race_result", "dim_circuit")
    dep = deployments(g["fact_lap"], g["dim_race"])
    hz = hazard(dep, g["dim_race"], g["fact_race_result"])
    key = g["dim_circuit"].set_index("circuit_id").circuit_key
    params = {}
    for cid in pd.read_parquet(BY_CIRCUIT_PATH).circuit_id:
        p, _ = params_for(cid, losses=losses, clean=clean)
        if len(p.compounds()) < 2 or not np.isfinite(p.pit_loss):
            continue
        params[cid] = {"circuit_key": int(key[cid]), "laps": p.laps, "pit_loss": p.pit_loss,
                       "offset": {c: float(p.offset[c]) for c in DRY}, "slope": {c: float(p.slope[c]) for c in DRY},
                       "max_stint": p.max_stint}
    out = {"pit_loss_ratio": ratio, "hazard": hz, "params": params,
           "names": dict(zip(load("circuit").circuit_id, load("circuit").circuit_name))}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def load_inputs(path: Path = INPUTS_PATH) -> dict:
    d = json.loads(path.read_text(encoding="utf-8"))
    d["hazard"]["circuits"] = {int(k): v for k, v in d["hazard"]["circuits"].items()}
    return d


def params_from(d: dict, circuit_id: str) -> Params:
    q = d["params"][circuit_id]
    return Params(laps=q["laps"], pit_loss=q["pit_loss"], offset=q["offset"], slope=q["slope"], quad={},
                  max_stint={k: int(v) for k, v in q["max_stint"].items()})


# --------------------------------------------------------------------------------------
# Simulation
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class Plan:
    sequence: tuple[str, ...]
    stops: tuple[int, ...]                    # planned in-laps

    @property
    def label(self) -> str:
        return f"{len(self.stops)}-stop {'-'.join(c[0] for c in self.sequence)} (pit {', '.join(map(str, self.stops))})"


def candidate_plans(p: Params, per_stop_count: int = 3) -> list[Plan]:
    """The best few 1-stop and 2-stop plans from the green-flag optimiser."""
    plans = []
    for stops in (1, 2):
        best = best_plans(p, stops)
        for r in best.head(per_stop_count).itertuples():
            seq = tuple(next(c for c in DRY if c[0] == x) for x in r.sequence.split("-"))
            plans.append(Plan(seq, tuple(int(x) for x in str(r.pit_laps).split(","))))
    return plans


def draw_events(hz: dict, circuit_key: int, laps: int, n: int, rng: np.random.Generator,
                forced: tuple[str, int] | None = None) -> list[list[tuple[int, int, str]]]:
    """Per simulated race, a list of (first_lap, last_lap, kind). `forced` = (kind, lap): an SC/VSC already out."""
    c = hz["circuits"].get(circuit_key, {"rate": hz["rate_all"], "sc_share": hz["sc_share_all"]})
    fracs, dur = np.asarray(hz["start_frac"]), hz["laps"]
    sims = []
    for _ in range(n):
        ev = []
        if forced:
            kind, lap = forced
            length = int(rng.choice(dur[kind])) if dur[kind] else 3
            ev.append((lap, min(laps, lap + length - 1), kind))
            later = fracs[fracs * laps > lap + length]
            k = rng.poisson(c["rate"] * len(later) / max(len(fracs), 1))
            starts = rng.choice(later, k) * laps if len(later) and k else []
        else:
            k = rng.poisson(c["rate"])
            starts = rng.choice(fracs, k) * laps if k else []
        for s in starts:
            kind = "SC" if rng.random() < c["sc_share"] else "VSC"
            length = int(rng.choice(dur[kind])) if dur[kind] else 3
            first = int(max(1, round(s)))
            ev.append((first, min(laps, first + length - 1), kind))
        sims.append(sorted(ev))
    return sims


def _neutral(events) -> dict[int, str]:
    out = {}
    for first, last, kind in events:
        for lap in range(first, last + 1):
            out.setdefault(lap, kind)
    return out


def plan_time(p: Params, plan: Plan, events, loss: dict[str, float], adapt: bool = True,
              early: int = WINDOW_EARLY, late: int = WINDOW_LATE) -> tuple[float, int]:
    """Race time cost of a plan for one simulated race: (tyre cost + pit losses, number of cheap stops)."""
    neutral = _neutral(events)
    actual, cheap, prev = [], 0, 0
    n_stops = len(plan.stops)
    for i, s in enumerate(plan.stops):
        s = max(s, prev + MIN_STINT)
        chosen = None
        if adapt:
            for lap in range(s - early, s + late + 1):
                if lap not in neutral or lap < prev + MIN_STINT:
                    continue
                left = p.laps - lap
                if left < MIN_STINT * (n_stops - i) or lap - prev > p.max_stint[plan.sequence[i]]:
                    continue
                if i == n_stops - 1 and left > p.max_stint[plan.sequence[-1]]:
                    continue
                chosen = lap
                break
        lap = chosen if chosen is not None else s
        actual.append(lap)
        prev = lap
    edges = [0] + actual + [p.laps]
    tyre = sum(stint_cost(p, c, edges[k + 1] - edges[k]) for k, c in enumerate(plan.sequence))
    pits = 0.0
    for lap in actual:
        kind = neutral.get(lap)
        pits += loss[kind] if kind else loss["GREEN"]
        cheap += kind is not None
    return tyre + pits, cheap


def simulate(p: Params, hz: dict, ratio: dict, circuit_key: int, plans: list[Plan] | None = None,
             n: int = N_SIMS, seed: int = 0, forced: tuple[str, int] | None = None) -> tuple[pd.DataFrame, dict]:
    """Compare plans over n simulated races. Returns a per-plan table and race-level facts."""
    plans = plans or candidate_plans(p)
    rng = np.random.default_rng(seed)
    sims = draw_events(hz, circuit_key, p.laps, n, rng, forced)
    loss = {"GREEN": p.pit_loss, "SC": p.pit_loss * ratio["SC"], "VSC": p.pit_loss * ratio["VSC"]}
    t = np.array([[plan_time(p, pl, ev, loss)[0] for pl in plans] for ev in sims])
    cheap = np.array([[plan_time(p, pl, ev, loss)[1] for pl in plans] for ev in sims])
    rigid = np.array([[plan_time(p, pl, ev, loss, adapt=False)[0] for pl in plans] for ev in sims])
    best = t.argmin(axis=1)
    green = np.array([plan_time(p, pl, [], loss)[0] for pl in plans])
    table = pd.DataFrame({
        "plan": [pl.label for pl in plans], "stops": [len(pl.stops) for pl in plans],
        "green_only_s": green, "mean_s": t.mean(0), "p10_s": np.percentile(t, 10, 0), "p90_s": np.percentile(t, 90, 0),
        "p_fastest": np.bincount(best, minlength=len(plans)) / n,
        "avg_cheap_stops": cheap.mean(0), "flexibility_gain_s": (rigid - t).mean(0)})
    table["vs_best_mean_s"] = table.mean_s - table.mean_s.min()
    stop_best = {k: float(np.isin(best, np.flatnonzero(table.stops.to_numpy() == k)).mean()) for k in (1, 2)}
    facts = {"p_any_neutralisation": float(np.mean([len(ev) > 0 for ev in sims])),
             "expected_deployments": float(np.mean([len(ev) for ev in sims])),
             "p_1stop_best": stop_best[1], "p_2stop_best": stop_best[2], "pit_loss": loss, "n_sims": n}
    return table.sort_values("mean_s").reset_index(drop=True), facts


# --------------------------------------------------------------------------------------
# Live decision: SC / VSC out now
# --------------------------------------------------------------------------------------
def _best_finish(p: Params, laps_left: int, used: set[str], max_more_stops: int) -> tuple[float, str]:
    """Cheapest way to run the remaining laps on fresh tyres, with up to max_more_stops further green stops.
    Must leave at least two different dry compounds used over the race."""
    best = (np.inf, "")
    for extra in range(max_more_stops + 1):
        for seq in __import__("itertools").product(DRY, repeat=extra + 1):
            if len(used | set(seq)) < 2:
                continue
            for lengths in compositions(laps_left, extra + 1, 1, [p.max_stint[c] for c in seq]):
                if extra and min(lengths) < min(MIN_STINT, laps_left):
                    continue
                t = sum(stint_cost(p, c, L) for c, L in zip(seq, lengths)) + extra * p.pit_loss
                if t < best[0]:
                    best = (t, "-".join(c[0] for c in seq) + f" ({'/'.join(map(str, lengths))} laps)")
    return best


def pit_now_or_stay(p: Params, ratio: dict, lap: int, kind: str, compound: str, tyre_age: int,
                    used: set[str] | None = None) -> dict:
    """Under an SC/VSC on `lap`, on `compound` aged `tyre_age` laps: is pitting now faster than staying out?

    Pit now: cheap stop, then the best finish (at most one more stop). Stay out: keep this set for x more laps then
    one green stop and the best finish, or no stop at all if the tyre lasts and two compounds are already used.
    Positive saving_s = pitting now is faster. Future safety cars are not assumed (a conservative comparison).
    """
    used = set(used or {compound})
    left = p.laps - lap
    if left <= 0:
        return {"decision": "stay out", "saving_s": 0.0, "pit": None, "stay": None, "laps_left": left}
    pit_t, pit_plan = _best_finish(p, left, used, 1)
    pit_t += p.pit_loss * ratio[kind]
    stay = (np.inf, "")
    life = p.max_stint[compound] - tyre_age
    if len(used) >= 2 and life >= left:
        stay = (stint_cost(p, compound, left, tyre_age), f"stay on {compound[0]} to the flag")
    for x in range(1, max(0, min(life, left - 1)) + 1):
        rest, plan = _best_finish(p, left - x, used, 0)
        t = stint_cost(p, compound, x, tyre_age) + p.pit_loss + rest
        if t < stay[0]:
            stay = (t, f"stay {x} more laps, green stop, then {plan}")
    saving = stay[0] - pit_t
    return {"decision": "pit now" if saving > 0 else "stay out", "saving_s": float(saving),
            "pit": {"time_s": float(pit_t), "plan": f"{kind} stop now, then {pit_plan}"},
            "stay": {"time_s": float(stay[0]), "plan": stay[1]}, "laps_left": left}


def main(argv: list[str] | None = None) -> None:
    argv = argv if argv is not None else sys.argv[1:]
    d = build_inputs()
    cid = argv[0] if argv else "americas"
    p = params_from(d, cid)
    ck = d["params"][cid]["circuit_key"]
    table, facts = simulate(p, d["hazard"], d["pit_loss_ratio"], ck)
    print(f"{cid}: {p.laps} laps, green pit loss {p.pit_loss:.1f}s, ratios {d['pit_loss_ratio']}")
    print({k: (round(v, 3) if isinstance(v, float) else v) for k, v in facts.items()})
    print(table.round(2).to_string(index=False))
    mid = p.laps // 2
    print(pit_now_or_stay(p, d["pit_loss_ratio"], mid, "SC", "MEDIUM", mid - 1))


if __name__ == "__main__":
    main()
