"""Translate race time into finishing places and championship points.

The strategy tools answer in seconds ("2-stop is 6 s faster"). Strategists and fans think in places and points.
This converts seconds using how far apart cars actually finished at that circuit:

  for every dry race at the circuit, take the car that finished in position p, and count the cars that finished
  within `seconds` ahead of it. The average count is the expected number of places gained (and symmetrically,
  cars within `seconds` behind for time lost). Points = expected change in the 25-18-15-12-10-8-6-4-2-1 score.

Finish times come from the sum of each car's lap times (gold fact_lap); only cars on the lead lap with every lap
timed are used, so the gaps are real on-track gaps. Circuits with fewer than MIN_RACES dry races fall back to all
circuits (and say so).
"""
from __future__ import annotations

import numpy as np
import pandas as pd

POINTS = {1: 25, 2: 18, 3: 15, 4: 12, 5: 10, 6: 8, 7: 6, 8: 4, 9: 2, 10: 1}
MIN_RACES = 2


def points_for(position: int) -> int:
    return POINTS.get(int(position), 0)


def finish_times(fact_lap: pd.DataFrame, fact_race_result: pd.DataFrame, dim_race: pd.DataFrame) -> pd.DataFrame:
    """One row per lead-lap finisher of a dry race: race_key, circuit_key, finish_position, finish_s."""
    laps = fact_lap.groupby(["race_key", "driver_key"]).agg(
        laps=("lap_number", "max"), timed=("lap_time_ms", "count"), total_ms=("lap_time_ms", "sum")).reset_index()
    res = fact_race_result[["race_key", "driver_key", "circuit_key", "finish_position", "laps_completed"]]
    df = res.merge(laps, on=["race_key", "driver_key"]).merge(
        dim_race[["race_key", "scheduled_laps", "is_wet_race"]], on="race_key")
    ok = (~df.is_wet_race) & (df.laps_completed == df.scheduled_laps) & (df.timed == df.laps)
    df = df[ok].assign(finish_s=lambda d: d.total_ms / 1000.0)
    return df[["race_key", "circuit_key", "finish_position", "finish_s"]].sort_values(["race_key", "finish_position"])


def places_for_seconds(times: pd.DataFrame, position: int, seconds: float, circuit_key: int | None = None) -> dict:
    """Expected places and points from finishing `seconds` earlier (positive) or later (negative) than you did.

    Returns {places, points, races, scope} where scope says whether circuit data or the all-circuit pool was used.
    """
    scope = "circuit"
    t = times if circuit_key is None else times[times.circuit_key == circuit_key]
    usable = t[t.finish_position == position].race_key.nunique()
    if circuit_key is None or usable < MIN_RACES:
        t, scope = times, ("all circuits" if circuit_key is None else "all circuits (too few races here)")
    gains, pts = [], []
    for _, race in t.groupby("race_key"):
        me = race[race.finish_position == position]
        if me.empty:
            continue
        mine = float(me.finish_s.iloc[0])
        if seconds >= 0:
            moved = int(((race.finish_position < position) & (race.finish_s > mine - seconds)).sum())
            new_pos = position - moved
        else:
            moved = -int(((race.finish_position > position) & (race.finish_s < mine - seconds)).sum())
            new_pos = position - moved
        gains.append(moved)
        pts.append(points_for(new_pos) - points_for(position))
    if not gains:
        return {"places": np.nan, "points": np.nan, "races": 0, "scope": scope}
    return {"places": float(np.mean(gains)), "points": float(np.mean(pts)), "races": len(gains), "scope": scope}


def value_table(times: pd.DataFrame, seconds: float, circuit_key: int | None = None,
                positions: range = range(1, 16)) -> pd.DataFrame:
    """places_for_seconds for every starting position, e.g. for a chart of 'what 5 s is worth from P1..P15'."""
    rows = [{"position": p, **places_for_seconds(times, p, seconds, circuit_key)} for p in positions]
    return pd.DataFrame(rows)


def typical_gaps(times: pd.DataFrame, circuit_key: int | None = None) -> pd.DataFrame:
    """Median gap (s) to the car ahead at each finishing position: a plain-language 'how close is the field'."""
    t = times if circuit_key is None else times[times.circuit_key == circuit_key]
    t = t.sort_values(["race_key", "finish_position"]).copy()
    t["gap_ahead_s"] = t.groupby("race_key").finish_s.diff()
    return t.dropna(subset=["gap_ahead_s"]).groupby("finish_position").gap_ahead_s.agg(
        median_gap_s="median", races="size").reset_index()
