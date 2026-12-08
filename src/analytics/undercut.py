"""Undercut vs overcut: when two cars fight for a place through the pit stops, does pitting first or later win?

A battle = two cars running in adjacent positions within GAP_S seconds of each other on the lap before the first of
them pits, where the other pits within MAX_LAPS_APART laps after. From the point of view of the car BEHIND:
  - undercut attempt: the car behind pits first (fresh tyres, attack while the car ahead is still on old ones)
  - overcut attempt:  the car ahead pits first and the car behind stays out longer
Success = the car that was behind is ahead CHECK_LAPS laps after the second car's in-lap.

Excluded so the comparison is about tyres, not luck: battles with any SC / VSC / red-flag lap between the lap
before the first stop and the check lap, wet races, lap-1 stops, cars that retire before the check lap, and pairs
whose lap times are missing (no gap can be measured). Built from gold fact_lap + fact_pit_stop.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

GAP_S = 3.0
MAX_LAPS_APART = 5
CHECK_LAPS = 2
NEUTRAL_KEYS = (2, 3, 4)                       # dim_track_status: VSC, SC, RED


def battles(g: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One row per pit-stop battle: race, circuit, both cars, who pitted first, and whether the car behind won."""
    lap = g["fact_lap"].sort_values(["race_key", "driver_key", "lap_number"]).copy()
    lap["cum_s"] = lap.groupby(["race_key", "driver_key"]).lap_time_ms.cumsum() / 1000.0
    broken = lap.lap_time_ms.isna().groupby([lap.race_key, lap.driver_key]).cumsum() > 0
    lap.loc[broken, "cum_s"] = np.nan                        # unknown after a missing lap time
    wet = set(g["dim_race"].loc[g["dim_race"].is_wet_race, "race_key"])
    neutral_laps = (lap[lap.track_status_key.isin(NEUTRAL_KEYS)].groupby("race_key").lap_number
                    .agg(lambda s: set(s)).to_dict())
    by_lap = lap.set_index(["race_key", "lap_number", "position"])
    pos_at = lap.set_index(["race_key", "driver_key", "lap_number"]).position
    stops = g["fact_pit_stop"].sort_values(["race_key", "driver_key", "lap_number"])
    rows = []
    for (race, a), s in stops.groupby(["race_key", "driver_key"]):
        if race in wet:
            continue
        for la in s.lap_number:
            if la <= 1:
                continue
            try:
                a_row = lap[(lap.race_key == race) & (lap.driver_key == a) & (lap.lap_number == la - 1)].iloc[0]
            except IndexError:
                continue
            if pd.isna(a_row.position) or pd.isna(a_row.cum_s):
                continue
            for nb_pos in (a_row.position - 1, a_row.position + 1):           # the car ahead, then the car behind
                try:
                    b_row = by_lap.loc[(race, la - 1, nb_pos)]
                except KeyError:
                    continue
                b_row = b_row.iloc[0] if isinstance(b_row, pd.DataFrame) else b_row
                if pd.isna(b_row.cum_s) or abs(b_row.cum_s - a_row.cum_s) > GAP_S:
                    continue
                b = int(b_row.driver_key)
                b_stops = stops[(stops.race_key == race) & (stops.driver_key == b) & (stops.lap_number > la)]
                if b_stops.empty or b_stops.lap_number.iloc[0] - la > MAX_LAPS_APART:
                    continue
                lb = int(b_stops.lap_number.iloc[0])
                check = lb + CHECK_LAPS
                if neutral_laps.get(race, set()) & set(range(la - 1, check + 1)):
                    continue
                pa, pb = pos_at.get((race, a, check)), pos_at.get((race, b, check))
                if pd.isna(pa) or pd.isna(pb):
                    continue
                a_behind = a_row.position > nb_pos
                behind, ahead = (a, b) if a_behind else (b, a)
                behind_now = pa if a_behind else pb
                ahead_now = pb if a_behind else pa
                rows.append({"race_key": race, "circuit_key": int(a_row.circuit_key), "first_stop_lap": int(la),
                             "second_stop_lap": lb, "car_behind": behind, "car_ahead": ahead,
                             "gap_before_s": float(abs(b_row.cum_s - a_row.cum_s)),
                             "kind": "undercut" if a_behind else "overcut",
                             "behind_won": bool(behind_now < ahead_now)})
    return pd.DataFrame(rows, columns=["race_key", "circuit_key", "first_stop_lap", "second_stop_lap", "car_behind",
                                       "car_ahead", "gap_before_s", "kind", "behind_won"])


def success_rates(b: pd.DataFrame, by_circuit: bool = True) -> pd.DataFrame:
    """Attempts and success rate of undercut and overcut, overall or per circuit (with a simple 95% interval)."""
    keys = (["circuit_key"] if by_circuit else []) + ["kind"]
    out = b.groupby(keys).behind_won.agg(attempts="size", successes="sum").reset_index()
    out["success_rate"] = out.successes / out.attempts
    se = np.sqrt(out.success_rate * (1 - out.success_rate) / out.attempts)
    out["ci_low"] = (out.success_rate - 1.96 * se).clip(0, 1)
    out["ci_high"] = (out.success_rate + 1.96 * se).clip(0, 1)
    return out
