"""Teammate head-to-head, separated from reliability, and the points each driver lost to retirements.

The usual "beat his teammate 14-8 in races" counts a teammate's breakdown as a win. Three cleaner measures:

qualifying   who out-qualified whom (both set a qualifying position).
race         who finished ahead, only in races where BOTH were classified (FINISHED or LAPPED), so a retirement,
             whatever its cause, is neither a win nor a loss.
pace         the median lap-time gap on laps BOTH ran clean (same race, same lap number, analytics.pace rules).
             It is independent of finishing at all and of strategy luck; the per-race medians are averaged.

dnf_ledger   for every retirement after lap 1: the position the car held on its last completed lap and the points
             that position would score. "Points in hand at retirement", an upper-bound style estimate: it assumes
             the car would have held the place. Jolpica reports most 2024+ retirements as plain "Retired", so the
             cause (mechanical vs driver error) is shown only when the source gives it.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from analytics.pace import clean_laps
from analytics.value import points_for

CLASSIFIED = ("FINISHED", "LAPPED")
DRIVER_INVOLVED = ("Accident", "Collision", "Collision damage", "Spun off", "Damage")


def _results(g: dict[str, pd.DataFrame]) -> pd.DataFrame:
    res = g["fact_race_result"].merge(g["dim_status"][["status_key", "status_text", "status_category"]],
                                      on="status_key", how="left")
    return res.merge(g["dim_race"][["race_key", "season_year", "round", "is_wet_race"]], on="race_key")


def pairs(g: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """One row per race per team with exactly two cars: driver a (lower driver_key) vs driver b."""
    res = _results(g)
    res = res[res.groupby(["race_key", "constructor_key"]).driver_key.transform("size") == 2]
    res = res.sort_values(["race_key", "constructor_key", "driver_key"])
    a = res.groupby(["race_key", "constructor_key"]).nth(0).reset_index(drop=True)
    b = res.groupby(["race_key", "constructor_key"]).nth(1).reset_index(drop=True)
    keep = ["race_key", "season_year", "round", "constructor_key", "driver_key", "quali_position",
            "finish_position", "status_category", "status_text"]
    return a[keep].merge(b[keep], on=["race_key", "season_year", "round", "constructor_key"], suffixes=("_a", "_b"))


def _pace_gaps(g: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Per race and teammate pair: median (a - b) lap time in ms on laps both ran clean."""
    cl = clean_laps(g)[["race_key", "constructor_key", "lap_number", "driver_key", "lap_time_ms"]]
    m = cl.merge(cl, on=["race_key", "constructor_key", "lap_number"], suffixes=("_a", "_b"))
    m = m[m.driver_key_a < m.driver_key_b]
    m["gap_ms"] = m.lap_time_ms_a - m.lap_time_ms_b
    return m.groupby(["race_key", "constructor_key", "driver_key_a", "driver_key_b"]).agg(
        common_laps=("gap_ms", "size"), pace_gap_ms=("gap_ms", "median")).reset_index()


def head_to_head(g: dict[str, pd.DataFrame], min_common_laps: int = 10) -> pd.DataFrame:
    """Season record per teammate pairing (driver a vs b) on qualifying, classified races and clean-lap pace."""
    p = pairs(g)
    gaps = _pace_gaps(g)
    p = p.merge(gaps, on=["race_key", "constructor_key", "driver_key_a", "driver_key_b"], how="left")
    p.loc[p.common_laps < min_common_laps, "pace_gap_ms"] = np.nan
    q = p.quali_position_a.notna() & p.quali_position_b.notna()
    both = p.status_category_a.isin(CLASSIFIED) & p.status_category_b.isin(CLASSIFIED)
    p = p.assign(q_a=q & (p.quali_position_a < p.quali_position_b), q_n=q,
                 r_a=both & (p.finish_position_a < p.finish_position_b), r_n=both,
                 dnf_a=~p.status_category_a.isin(CLASSIFIED), dnf_b=~p.status_category_b.isin(CLASSIFIED))
    out = p.groupby(["season_year", "constructor_key", "driver_key_a", "driver_key_b"]).agg(
        races=("race_key", "size"), quali_a=("q_a", "sum"), quali_n=("q_n", "sum"), race_a=("r_a", "sum"),
        race_n=("r_n", "sum"), dnf_a=("dnf_a", "sum"), dnf_b=("dnf_b", "sum"),
        pace_races=("pace_gap_ms", "count"), pace_gap_ms=("pace_gap_ms", "mean"),
        pace_gap_sd=("pace_gap_ms", "std")).reset_index()
    out["pace_gap_se"] = out.pace_gap_sd / np.sqrt(out.pace_races)
    return out.drop(columns="pace_gap_sd")


def dnf_ledger(g: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Every retirement after lap 1 with the position held and the points that position was worth."""
    res = _results(g)
    dnf = res[res.status_category == "DNF"]
    lap = g["fact_lap"].dropna(subset=["position"])
    last = lap.sort_values("lap_number").groupby(["race_key", "driver_key"]).tail(1)[
        ["race_key", "driver_key", "lap_number", "position"]]
    out = dnf.merge(last, on=["race_key", "driver_key"], how="inner")
    out = out[out.lap_number > 1].rename(columns={"lap_number": "last_lap", "position": "position_held"})
    out["points_in_hand"] = out.position_held.map(points_for)
    out["cause"] = np.where(out.status_text.isin(DRIVER_INVOLVED), "incident",
                            np.where(out.status_text == "Retired", "unspecified", "technical"))
    return out[["race_key", "season_year", "round", "driver_key", "constructor_key", "status_text", "cause",
                "last_lap", "position_held", "points_in_hand"]]
