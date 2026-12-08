"""Strategy Explorer: which tyre strategies gained places at a given circuit, from a given part of the grid.

Raw podium rate by strategy mostly measures where those drivers started (front-runners reach the podium on any
strategy). So each finish is compared with the finish *expected from that grid slot at this circuit*:

    expected_finish(circuit, slot) = (sum of finishes from that slot at the circuit + K x all-circuit mean for the slot)
                                     / (starts from that slot at the circuit + K)

K = SHRINK pulls thin circuits (3-4 races, one start per slot per race) towards the all-circuit pattern, so one
lucky race does not define the circuit. places_gained_vs_expected = expected_finish - actual finish (+ = better).

Rows used: classified finishers only (FINISHED / LAPPED). Retirements are excluded because a crash on lap 5 turns
any plan into a "1-stint strategy", which would blame the strategy for the crash. Wet races and races with a red flag
are excluded by default (switchable), since they reshuffle the order regardless of strategy.
Each group reports n and the standard error, and groups with fewer than MIN_N cars are flagged.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from analytics.value import POINTS

SHRINK = 3.0
MIN_N = 5
GROUPINGS = {"signature": "strategy_signature", "stops": "stop_label", "start": "start_compound"}


def explorer_rows(g: dict[str, pd.DataFrame], include_wet: bool = False, include_red: bool = False) -> pd.DataFrame:
    """One row per classified finisher with grid slot, strategy and expected finish at its circuit."""
    f = (g["fact_race_result"]
         .merge(g["dim_strategy"], on="strategy_key")
         .merge(g["dim_status"][["status_key", "status_category"]], on="status_key")
         .merge(g["dim_race"][["race_key", "race_id", "season_year", "is_wet_race", "red_flags", "sc_periods",
                               "vsc_periods"]], on="race_key"))
    f = f[f.status_category.isin(["FINISHED", "LAPPED"]) & (f.strategy_key > 0) & f.finish_position.notna()]
    if not include_wet:
        f = f[~f.is_wet_race]
    if not include_red:
        f = f[f.red_flags == 0]
    f = f.copy()
    field = f.groupby("race_key").driver_key.transform("size")
    f["slot"] = f.grid.where(f.grid > 0, field).astype(int)                 # pit-lane start = back of the field
    pooled = f.groupby("slot").finish_position.mean()
    by_c = f.groupby(["circuit_key", "slot"]).finish_position.agg(["sum", "size"])
    idx = pd.MultiIndex.from_frame(f[["circuit_key", "slot"]])
    f["expected_finish"] = ((idx.map(by_c["sum"]) + SHRINK * f.slot.map(pooled)) /
                            (idx.map(by_c["size"]) + SHRINK)).astype(float)
    f["places_gained_vs_expected"] = f.expected_finish - f.finish_position
    f["points_scored"] = f.finish_position.map(POINTS).fillna(0)
    f["stop_label"] = f.stop_count.map(lambda s: f"{s}-stop" if s else "no stop")
    f["any_neutralisation"] = (f.sc_periods + f.vsc_periods) > 0
    return f


def explore(rows: pd.DataFrame, circuit_key: int, grid_from: int = 1, grid_to: int = 22,
            group_by: str = "signature", seasons: list[int] | None = None) -> pd.DataFrame:
    """Strategies used at one circuit by cars that started in grid slots grid_from..grid_to."""
    col = GROUPINGS[group_by]
    r = rows[(rows.circuit_key == circuit_key) & rows.slot.between(grid_from, grid_to)]
    if seasons:
        r = r[r.season_year.isin(seasons)]
    if r.empty:
        return pd.DataFrame(columns=["strategy", "n", "races", "avg_grid", "avg_finish", "places_gained_vs_expected",
                                     "se", "podium_rate", "avg_points", "low_n"])
    out = r.groupby(col).agg(
        n=("driver_key", "size"), races=("race_key", "nunique"), avg_grid=("slot", "mean"),
        avg_finish=("finish_position", "mean"), places_gained_vs_expected=("places_gained_vs_expected", "mean"),
        sd=("places_gained_vs_expected", "std"), podium_rate=("is_podium", "mean"),
        avg_points=("points_scored", "mean")).reset_index().rename(columns={col: "strategy"})
    out["se"] = out.sd / np.sqrt(out.n)
    out["low_n"] = out.n < MIN_N
    return (out.drop(columns="sd").sort_values(["low_n", "places_gained_vs_expected"], ascending=[True, False])
               .reset_index(drop=True))


def circuit_summary(rows: pd.DataFrame, circuit_key: int) -> dict:
    """Headline facts for the circuit page: races in the sample, how much the order moves, the usual stop count."""
    r = rows[rows.circuit_key == circuit_key]
    if r.empty:
        return {"races": 0}
    stops = r.groupby("stop_label").size()
    return {"races": int(r.race_key.nunique()), "cars": int(len(r)),
            "mean_abs_position_change": float((r.slot - r.finish_position).abs().mean()),
            "most_common_stops": stops.idxmax(), "most_common_share": float(stops.max() / stops.sum()),
            "share_races_with_sc_or_vsc": float(r.groupby("race_key").any_neutralisation.first().mean())}
