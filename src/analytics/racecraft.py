"""Saturday vs Sunday: which cars and drivers are faster in the race than their qualifying position says?

For every dry race: qualifying rank (1 = pole, from the gold quali_position) against race-pace rank (1 = lowest
median lap-normalised pace, analytics.pace, among cars with at least MIN_LAPS clean laps). Ranks are re-numbered
among the cars that have both, so the two scales match.

    sunday_delta = quali_rank - race_pace_rank      positive = better in the race than in qualifying

Per team the same is done with the team's best qualifier and its pooled race pace. Averaged per season with a
standard error; a team that is consistently +2 has a car that is kinder to its tyres or better on heavy fuel than
over one lap, which is what a strategist can exploit (start on the harder tyre, run longer). Caveat: race pace
includes the effect of strategy (fresher tyres late) and of running in clean air at the front.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from analytics.pace import clean_laps, driver_race_pace, team_race_pace

MIN_LAPS = 10


def _summary(df: pd.DataFrame, key: str) -> pd.DataFrame:
    out = df.groupby(["season_year", key]).sunday_delta.agg(races="size", mean_delta="mean", sd="std").reset_index()
    out["se"] = out.sd / np.sqrt(out.races)
    return out.drop(columns="sd").sort_values(["season_year", "mean_delta"], ascending=[True, False])


def drivers(g: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(per race, per season) sunday_delta per driver."""
    dp = driver_race_pace(clean_laps(g), MIN_LAPS)
    q = g["fact_race_result"][["race_key", "driver_key", "quali_position"]].dropna()
    df = dp.merge(q, on=["race_key", "driver_key"])
    df["quali_rank"] = df.groupby("race_key").quali_position.rank(method="min")
    df["race_pace_rank"] = df.groupby("race_key").pace.rank(method="min")
    df["sunday_delta"] = df.quali_rank - df.race_pace_rank
    return df, _summary(df, "driver_key")


def teams(g: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame]:
    tp = team_race_pace(clean_laps(g), MIN_LAPS)
    q = (g["fact_race_result"].dropna(subset=["quali_position"])
         .groupby(["race_key", "constructor_key"]).quali_position.min().reset_index())
    df = tp.merge(q, on=["race_key", "constructor_key"])
    df["quali_rank"] = df.groupby("race_key").quali_position.rank(method="min")
    df["race_pace_rank"] = df.groupby("race_key").pace.rank(method="min")
    df["sunday_delta"] = df.quali_rank - df.race_pace_rank
    return df, _summary(df, "constructor_key")
