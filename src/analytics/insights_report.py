"""Build reports/10_insights.md and the app-ready tables in data/processed/insights/ from gold + silver_ext.

Runs every analysis in src/analytics/{era, archetypes, teammates, sc_luck, racecraft, sprint}. Needs gold
(src/gold/build_gold.py), data/processed/strategy_inputs.json (src/strategy/sc_sim.py) and data/silver_ext
(src/ingest/parse_extras.py); sections whose inputs are missing are skipped and say so.

Usage: python src/analytics/insights_report.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from analytics import archetypes, era, racecraft, sc_luck, sprint, teammates  # noqa: E402
from features.common import PROCESSED, REPORTS, SILVER_EXT, md_table  # noqa: E402
from gold.build_gold import GOLD_TABLES  # noqa: E402
from serving.warehouse import tables  # noqa: E402

OUT_DIR = PROCESSED / "insights"
REPORT = REPORTS / "10_insights.md"
INPUTS = PROCESSED / "strategy_inputs.json"
ALPHA = 0.05


def _names(g: dict[str, pd.DataFrame]) -> tuple[pd.Series, pd.Series]:
    return (g["dim_constructor"].set_index("constructor_key").constructor_id,
            g["dim_driver"].set_index("driver_key").driver_code.fillna(g["dim_driver"].set_index("driver_key").driver_id))


def _save(name: str, df: pd.DataFrame) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    df.to_csv(OUT_DIR / f"{name}.csv", index=False)


def build() -> str:
    g = tables(*GOLD_TABLES)
    team, drv = _names(g)
    race = g["dim_race"]
    latest = int(race.season_year.max())
    last = race[race.season_year == latest].sort_values("round").iloc[-1]
    L = ["# 10 — Insights worth showing (2023–{0})".format(latest), "",
         f"Data through **{last.race_id}** ({last.race_date}); {len(race)} races, {int((~race.is_wet_race).sum())} dry. "
         f"{latest} is the season in progress. Freshness and sources: `reports/DATA_FRESHNESS.md`. "
         "Rebuild: `python src/analytics/insights_report.py` (tables for the app in `data/processed/insights/`). "
         "Methods are in each module's docstring; every table shows its n.", ""]

    # 1. Era shift -----------------------------------------------------------------------------------------------
    e = era.run(g)
    for k in ("team_pace", "spread_season", "trajectory", "steps"):
        _save(f"era_{k}", e[k])
    ss = e["spread_season"]
    prev = ss[ss.season_year < latest]
    cur = ss[ss.season_year == latest].iloc[0]
    L += ["## 1. The 2026 rules spread the field out, but not at the front", "",
          f"Lap-normalised race pace (fuel, track evolution and circuit removed). In {latest} the median gap from the "
          f"fastest to the slowest team is **{cur.best_to_worst_pct:.2f}%** of a lap vs "
          f"{prev.best_to_worst_pct.min():.2f}–{prev.best_to_worst_pct.max():.2f}% in {int(prev.season_year.min())}–"
          f"{int(prev.season_year.max())}; the spread (std) of team pace is {cur.std_pct:.2f}% vs "
          f"{prev.std_pct.mean():.2f}%. Excluding the slowest team it is still {cur.best_to_second_worst_pct:.2f}%. "
          f"Yet the top three teams are covered by **{cur.top3_gap_pct:.2f}%**, the tightest of the four seasons "
          f"({prev.top3_gap_pct.min():.2f}–{prev.top3_gap_pct.max():.2f}% before).", "",
          md_table(ss, "{:.3f}"), ""]
    ld_path = SILVER_EXT / "lap_detail.csv"
    if ld_path.exists():
        sp_team, sp_season = era.straight_line_speed(pd.read_csv(ld_path), g)
        _save("era_speed_trap_team", sp_team)
        _save("era_speed_trap_season", sp_season)
        L += ["**Straight-line speed** (OpenF1 speed trap, 90th percentile of clean laps, faster car per team): "
              "median spread from the fastest to the slowest team per race, and the median correlation between a "
              "team's top-speed deficit and its lap-time deficit.", "", md_table(sp_season, "{:.2f}"), ""]

    st = e["steps"].assign(team=lambda d: d.constructor_key.map(team))
    sig = st[st.p_value < ALPHA].sort_values("step_pct")
    L += ["## 2. In-season development: who found (or lost) pace, and from when", "",
          "Biggest sustained step in each team's race pace per season (permutation test over race order). Negative = "
          f"faster relative to the field. {len(sig)} of {len(st)} team-seasons have a step with p < {ALPHA}; at that "
          f"threshold about {ALPHA * len(st):.0f} would appear by chance, so read single entries with care.", "",
          md_table(sig[["season_year", "team", "races", "from_round", "before_pct", "after_pct", "step_pct",
                        "p_value"]].reset_index(drop=True), "{:.3f}"), ""]

    # 3. Archetypes ----------------------------------------------------------------------------------------------
    if INPUTS.exists():
        si = json.loads(INPUTS.read_text(encoding="utf-8"))
        arc = archetypes.cluster(archetypes.traits(g, si["params"]))
        _save("circuit_archetypes", arc)
        summary = arc.groupby("archetype_label").agg(
            circuits=("circuit_id", lambda s: ", ".join(s)),
            **{t: (t, "mean") for t in archetypes.TRAITS}).reset_index()
        free = arc.sort_values("strategy_freedom", ascending=False)
        L += ["## 3. Circuit archetypes: how races are won, by track", "",
              "Five groups from six measured traits (Ward clustering on z-scores; the label is the group's two most "
              "distinctive traits). `overtakes_per_10` counts clean on-track passes only (no pit-cycle swaps).", "",
              md_table(summary, "{:.2f}"), "",
              f"Where strategy is worth most (overtaking + tyre wear): {', '.join(free.circuit_id.head(4))}. "
              f"Where the grid locks the result (track position + costly stops): "
              f"{', '.join(arc.sort_values('position_lock', ascending=False).circuit_id.head(4))}.", ""]
    else:
        L += ["## 3. Circuit archetypes", "", "Skipped: run `src/strategy/sc_sim.py` first.", ""]

    # 4. Teammates and reliability --------------------------------------------------------------------------------
    h = teammates.head_to_head(g)
    h = h.assign(team=h.constructor_key.map(team), a=h.driver_key_a.map(drv), b=h.driver_key_b.map(drv))
    _save("teammate_h2h", h)
    hc = h[(h.season_year == latest) & (h.races >= 5)].copy()
    hc["quali"] = hc.quali_a.astype(int).astype(str) + "–" + (hc.quali_n - hc.quali_a).astype(int).astype(str)
    hc["race (both classified)"] = hc.race_a.astype(int).astype(str) + "–" + (hc.race_n - hc.race_a).astype(
        int).astype(str)
    hc["pace gap a−b (s/lap)"] = hc.pace_gap_ms / 1000
    hc["± se"] = hc.pace_gap_se / 1000
    dl = teammates.dnf_ledger(g)
    _save("dnf_ledger", dl)
    dteam = dl[dl.season_year == latest].groupby("constructor_key").agg(
        retirements=("driver_key", "size"), points_in_hand=("points_in_hand", "sum")).reset_index()
    dteam["team"] = dteam.constructor_key.map(team)
    by_season = dl.groupby("season_year").agg(retirements=("driver_key", "size"),
                                              points_in_hand=("points_in_hand", "sum")).reset_index()
    L += [f"## 4. Teammate head-to-head without the reliability noise ({latest})", "",
          "Race record only where both cars were classified; pace = median gap on laps both ran clean (negative = "
          "driver a faster). Retirements after lap 1 are priced at the points of the position held.", "",
          md_table(hc[["team", "a", "b", "races", "quali", "race (both classified)", "dnf_a", "dnf_b",
                       "pace gap a−b (s/lap)", "± se"]].reset_index(drop=True), "{:.3f}"), "",
          "Retirements after lap 1 per season (cause is mostly reported as plain 'Retired' since 2024):", "",
          md_table(by_season, "{:.0f}"), "",
          md_table(dteam.sort_values("points_in_hand", ascending=False)[
              ["team", "retirements", "points_in_hand"]].reset_index(drop=True), "{:.0f}"), ""]

    # 5. Safety-car luck ------------------------------------------------------------------------------------------
    if INPUTS.exists():
        ev = sc_luck.events(g, si)
        lt = sc_luck.ledger(ev, race, "constructor_key").assign(team=lambda d: d.constructor_key.map(team))
        ld = sc_luck.ledger(ev, race, "driver_key").assign(driver=lambda d: d.driver_key.map(drv))
        _save("sc_luck_events", ev)
        _save("sc_luck_team", lt)
        _save("sc_luck_driver", ld)
        cur = lt[lt.season_year == latest]
        L += [f"## 5. Safety-car luck ledger ({latest})", "",
              "Seconds gained from stops made under SC/VSC minus seconds given up by stopping just before one, "
              "relative to the season's average team. Pit loss per circuit and the SC/VSC discount come from "
              "`strategy_inputs.json`.", "",
              md_table(cur[["team", "free_stops", "caught_out", "net_seconds", "vs_field_seconds"]].reset_index(
                  drop=True), "{:.1f}"), "",
              f"Spread between the luckiest and unluckiest team: {cur.vs_field_seconds.max() - cur.vs_field_seconds.min():.0f} s "
              f"over the season; caught-out stops: {int(cur.caught_out.sum())}, free stops: {int(cur.free_stops.sum())}.", ""]

    # 6. Saturday vs Sunday ---------------------------------------------------------------------------------------
    _, ts = racecraft.teams(g)
    ts["team"] = ts.constructor_key.map(team)
    _, dsum = racecraft.drivers(g)
    dsum["driver"] = dsum.driver_key.map(drv)
    _save("sunday_delta_team", ts)
    _save("sunday_delta_driver", dsum)
    dc = dsum[(dsum.season_year == latest) & (dsum.races >= 8)]
    L += [f"## 6. Saturday vs Sunday: race pace rank minus qualifying rank ({latest})", "",
          "Positive = the car (or driver) races better than it qualifies. Team ranks among ~11 teams, driver ranks "
          "among ~22 cars.", "",
          md_table(ts[ts.season_year == latest][["team", "races", "mean_delta", "se"]].reset_index(drop=True), "{:.2f}"),
          "", "Drivers with the largest gains and losses (≥ 8 races):", "",
          md_table(pd.concat([dc.head(4), dc.tail(4)])[["driver", "races", "mean_delta", "se"]].reset_index(drop=True),
                   "{:.2f}"), ""]

    # 7. Sprint weekends ------------------------------------------------------------------------------------------
    rw, sr = SILVER_EXT / "race_weekend.csv", SILVER_EXT / "sprint_result.csv"
    if rw.exists() and sr.exists():
        eff = sprint.weekend_effects(g, pd.read_csv(rw))
        cmp_ = sprint.compare(eff)
        sig_ = sprint.sprint_signal(g, pd.read_csv(sr))
        _save("sprint_weekend_effects", eff)
        _save("sprint_signal", sig_)
        dry = sig_[~sig_.is_wet_race]
        L += ["## 7. Sprint weekends", "",
              "Grand Prix on sprint vs normal weekends (dry races). `within_circuit_diff` compares the same circuits "
              "with and without a sprint, which removes the choice of sprint venues.", "",
              md_table(cmp_, "{:.3f}"), "",
              f"Does the sprint predict the Grand Prix better than the grid? In {len(dry)} dry sprint weekends the "
              f"sprint order correlates with the GP result at rho = {dry.rho_sprint.mean():.2f} (mean) vs "
              f"{dry.rho_grid.mean():.2f} for the GP grid; the sprint is the better predictor in "
              f"{int(dry.sprint_better.sum())} of {len(dry)}.", ""]
    else:
        L += ["## 7. Sprint weekends", "", "Skipped: run `src/ingest/fetch_extras.py` and `parse_extras.py`.", ""]

    L += ["## Caveats", "",
          f"- {len(race)} races, 3–4 per circuit; per-team and per-circuit figures carry n and standard errors for that reason.",
          "- Lap-normalised pace keeps tyre-strategy and traffic effects; it is a race-pace measure, not car speed.",
          "- Development steps can be circuit-fit runs rather than upgrades; the circuit is not modelled.",
          "- Points in hand at retirement assume the car would have kept its place.",
          "- Safety-car luck uses the median SC/VSC pit discount for every stop; real savings vary by timing.", ""]
    return "\n".join(L)


def main() -> None:
    REPORT.write_text(build(), encoding="utf-8")
    print(f"wrote {REPORT} and {OUT_DIR}")


if __name__ == "__main__":
    np.seterr(all="ignore")
    main()
