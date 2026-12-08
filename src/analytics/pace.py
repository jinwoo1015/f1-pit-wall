"""Lap-normalised race pace: the shared measure behind the era, team-trajectory, teammate and race-craft analyses.

Raw lap times mix car speed with fuel load, track evolution, tyre age and the circuit itself. Dividing each clean lap
by the median clean lap of the whole field *on the same lap of the same race* removes fuel, track evolution and the
circuit, leaving how fast that car was relative to the field at that moment:

    pace_ratio = lap_time / median(clean lap times of all cars on that lap)      (1.000 = field median)

Clean lap: green flag, not an in- or out-lap, not lap 1, slick tyres, dry race, within 107% of the race's fast laps
(drops traffic jams, damage and spins). Lap groups with fewer than MIN_CARS clean laps are dropped.
Tyre age and compound differences remain; they average out over a race but are why single-lap ratios are noisy.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

GREEN_KEY = 0
SLICK_KEYS = (1, 2, 3)                 # dim_tire_compound: SOFT, MEDIUM, HARD
MIN_CARS = 5
OUTLIER = 1.07


def clean_laps(g: dict[str, pd.DataFrame], include_wet: bool = False) -> pd.DataFrame:
    """Clean laps with pace_ratio (and the race's season / round attached)."""
    lap = g["fact_lap"]
    race = g["dim_race"][["race_key", "season_year", "round", "is_wet_race"]]
    df = lap.merge(race, on="race_key")
    keep = ((df.track_status_key == GREEN_KEY) & ~df.is_pit_in.astype(bool) & ~df.is_pit_out.astype(bool)
            & (df.lap_number > 1) & df.lap_time_ms.notna() & df.compound_key.isin(SLICK_KEYS))
    if not include_wet:
        keep &= ~df.is_wet_race.astype(bool)
    df = df[keep].copy()
    fast = df.groupby("race_key").lap_time_ms.transform(lambda s: s.quantile(0.05))
    df = df[df.lap_time_ms <= OUTLIER * fast]
    grp = df.groupby(["race_key", "lap_number"]).lap_time_ms
    df = df[grp.transform("size") >= MIN_CARS].copy()
    df["pace_ratio"] = df.lap_time_ms / df.groupby(["race_key", "lap_number"]).lap_time_ms.transform("median")
    return df


def driver_race_pace(clean: pd.DataFrame, min_laps: int = 10) -> pd.DataFrame:
    """Median pace ratio per driver per race (drivers with at least `min_laps` clean laps)."""
    out = clean.groupby(["race_key", "season_year", "round", "driver_key", "constructor_key"]).pace_ratio.agg(
        pace="median", clean_laps="size").reset_index()
    out = out[out.clean_laps >= min_laps].copy()
    out["pace_pct"] = (out.pace - 1.0) * 100.0
    return out


def team_race_pace(clean: pd.DataFrame, min_laps: int = 10) -> pd.DataFrame:
    """Median pace ratio per constructor per race, pooled over both cars, with the gap to the fastest team.

    pace_pct     % slower than the field median lap (negative = faster than the median car)
    gap_best_pct % slower than the fastest team in that race
    """
    out = clean.groupby(["race_key", "season_year", "round", "constructor_key"]).pace_ratio.agg(
        pace="median", clean_laps="size").reset_index()
    out = out[out.clean_laps >= min_laps].copy()
    out["pace_pct"] = (out.pace - 1.0) * 100.0
    out["gap_best_pct"] = out.pace_pct - out.groupby("race_key").pace_pct.transform("min")
    return out


def rank_within_race(df: pd.DataFrame, col: str) -> pd.Series:
    return df.groupby("race_key")[col].rank(method="min")


def spearman(a: pd.Series, b: pd.Series) -> float:
    """Spearman correlation without scipy's NaN quirks; NaN when fewer than 3 pairs."""
    m = a.notna() & b.notna()
    if m.sum() < 3:
        return float("nan")
    return float(np.corrcoef(a[m].rank(), b[m].rank())[0, 1])
