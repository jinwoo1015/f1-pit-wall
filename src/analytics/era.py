"""Regulation-era shift and in-season development: how close is the field, and which teams found pace mid-season?

Built on lap-normalised race pace (analytics.pace), so circuit, fuel and track evolution are removed and seasons
with different cars and calendars can be compared.

field_spread  per race: gap from the fastest to the slowest team (and to the second-slowest, so one new or
              struggling entry does not set the number), the gap covering the top three teams and the spread (std)
              of team pace; per season: the medians of those. Answers "did the 2026 rules bunch the field up or spread it out?"
trajectory    per team: race-by-race pace vs the field median, with a 3-race rolling mean (the line to chart).
development_steps
              per team-season: the single biggest sustained step in pace. For every split point with at least
              MIN_SIDE races on each side, the difference between the mean pace after and before; the largest
              improvement (or loss) is kept and tested with a permutation test (shuffling the race order).
              A significant step that starts at a round is consistent with an upgrade package from about then.
              Caveat: a run of circuits that suit one car looks like an upgrade; the circuit fit is not modelled.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from analytics.pace import clean_laps, team_race_pace

MIN_SIDE = 3
N_PERM = 2000


def field_spread(team_pace: pd.DataFrame) -> tuple[pd.DataFrame, pd.DataFrame]:
    """(per race, per season) spread of team race pace, in % of a lap."""
    per_race = team_pace.groupby(["race_key", "season_year", "round"]).agg(
        teams=("constructor_key", "nunique"), best_to_worst_pct=("gap_best_pct", "max"),
        best_to_second_worst_pct=("gap_best_pct", lambda s: s.nlargest(2).min()),
        std_pct=("pace_pct", "std"), top3_gap_pct=("gap_best_pct", lambda s: s.nsmallest(3).max())).reset_index()
    per_season = per_race.groupby("season_year").agg(
        races=("race_key", "size"), teams=("teams", "median"),
        best_to_worst_pct=("best_to_worst_pct", "median"),
        best_to_second_worst_pct=("best_to_second_worst_pct", "median"), std_pct=("std_pct", "median"),
        top3_gap_pct=("top3_gap_pct", "median")).reset_index()
    return per_race, per_season


def trajectory(team_pace: pd.DataFrame, window: int = 3) -> pd.DataFrame:
    out = team_pace.sort_values(["constructor_key", "season_year", "round"]).copy()
    out["rolling_pace_pct"] = out.groupby(["constructor_key", "season_year"]).pace_pct.transform(
        lambda s: s.rolling(window, min_periods=1).mean())
    return out


def _best_split(x: np.ndarray) -> tuple[int, float]:
    """Index k (first race after the step) and mean(after) - mean(before) of the largest |step|."""
    best_k, best_d = -1, 0.0
    for k in range(MIN_SIDE, len(x) - MIN_SIDE + 1):
        d = x[k:].mean() - x[:k].mean()
        if abs(d) > abs(best_d):
            best_k, best_d = k, d
    return best_k, best_d


def development_steps(team_pace: pd.DataFrame, seed: int = 0) -> pd.DataFrame:
    """Biggest sustained pace step per team-season. step_pct < 0 = the car got faster relative to the field."""
    rng = np.random.default_rng(seed)
    rows = []
    for (team, season), s in team_pace.sort_values("round").groupby(["constructor_key", "season_year"]):
        x = s.pace_pct.to_numpy()
        if len(x) < 2 * MIN_SIDE:
            continue
        k, d = _best_split(x)
        null = np.array([abs(_best_split(rng.permutation(x))[1]) for _ in range(N_PERM)])
        rows.append({"constructor_key": team, "season_year": season, "races": len(x),
                     "from_round": int(s["round"].iloc[k]), "before_pct": float(x[:k].mean()),
                     "after_pct": float(x[k:].mean()), "step_pct": float(d),
                     "p_value": float((1 + (null >= abs(d)).sum()) / (N_PERM + 1))})
    return pd.DataFrame(rows, columns=["constructor_key", "season_year", "races", "from_round", "before_pct",
                                       "after_pct", "step_pct", "p_value"])


def run(g: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    tp = team_race_pace(clean_laps(g))
    per_race, per_season = field_spread(tp)
    return {"team_pace": tp, "spread_race": per_race, "spread_season": per_season,
            "trajectory": trajectory(tp), "steps": development_steps(tp)}


def straight_line_speed(lap_detail: pd.DataFrame, g: dict[str, pd.DataFrame]) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Speed-trap spread per team and race, and per season (OpenF1 lap detail, data/silver_ext/lap_detail.csv).

    Per car: the 90th percentile speed-trap reading over its clean laps (top speed it could reach, not one tow).
    Per team: the faster car. deficit_kph = gap to the fastest team in that race. The season table also gives the
    correlation between a team's top-speed deficit and its lap-time deficit (gap_best_pct): high = races were won
    on the straights.
    """
    cl = clean_laps(g)
    race = g["dim_race"][["race_key", "race_id"]]
    drv = g["dim_driver"][["driver_key", "driver_id"]]
    ld = lap_detail.merge(race, on="race_id").merge(drv, on="driver_id")
    ld = ld.merge(cl[["race_key", "driver_key", "lap_number", "constructor_key", "season_year", "round"]],
                  on=["race_key", "driver_key", "lap_number"]).dropna(subset=["speed_trap_kph"])
    car = ld.groupby(["race_key", "season_year", "round", "constructor_key", "driver_key"]).speed_trap_kph.quantile(
        0.9).reset_index()
    team = car.groupby(["race_key", "season_year", "round", "constructor_key"]).speed_trap_kph.max().reset_index()
    team["deficit_kph"] = team.groupby("race_key").speed_trap_kph.transform("max") - team.speed_trap_kph
    team = team.merge(team_race_pace(cl)[["race_key", "constructor_key", "gap_best_pct"]],
                      on=["race_key", "constructor_key"], how="left")
    per_race = team.groupby(["race_key", "season_year"]).agg(
        spread_kph=("deficit_kph", "max"),
        speed_pace_corr=("deficit_kph", lambda s: s.corr(team.loc[s.index, "gap_best_pct"]))).reset_index()
    season = per_race.groupby("season_year").agg(races=("race_key", "size"), spread_kph=("spread_kph", "median"),
                                                 speed_pace_corr=("speed_pace_corr", "median")).reset_index()
    return team, season
