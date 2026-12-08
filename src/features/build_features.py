"""Build the race-driver modelling table (one row per driver per race, 2023 onward).

Leakage rule: every rolling / aggregate feature uses only races strictly before the target race.
  - Races are ordered by date across seasons (`race_seq`). Per-entity series are shifted by one race before any
    rolling window, so the target race's own outcome never enters its features.
  - Circuit history aggregates races at the same circuit in the 3 years before the target race date
    (race_date in [target_date - 3 years, target_date)).
  - Same-race inputs are limited to information published before lights out: starting grid, qualifying and
    weather sampled before the scheduled start.
  - One declared exception, the race-condition flag `is_wet_race` (and its interaction `wet_x_drv_wet_delta`):
    whether OpenF1 recorded rain in more than WET_RAIN_SHARE of the race-window weather samples. It describes the
    conditions, not the result, and stands in for a weather forecast; odds built with it are conditional on the
    race being wet or dry. Wet races stay in the modelling table (they are not filtered out).
  - Driver wet skill (`drv_wet_*`) uses only races strictly before the target race.
`tests/test_no_leakage.py` enforces all of this.

Usage: python src/features/build_features.py
"""
from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.common import PROCESSED, SILVER_EXT, load  # noqa: E402

WINDOWS = (3, 5)
HISTORY_YEARS = 3
OUTPUT = PROCESSED / "race_driver_features.parquet"
INPUT_TABLES = ("result", "race", "circuit", "status", "constructor", "qualifying", "weather",
                "track_status_period")

ID_COLS = ["race_id", "season_year", "round", "race_seq", "race_date", "circuit_id", "driver_id", "constructor_id",
           "team_lineage"]
TARGET_COLS = ["finish_position", "points", "podium", "points_finish"]
FEATURE_PREFIXES = ("drv_", "con_", "grid_", "teammate_", "quali_", "wx_", "circ_", "is_wet_race", "wet_x_")
WET_RAIN_SHARE = 0.05            # same threshold as src/strategy/degradation.py WET_RACE_SHARE
WET_SHRINK = 2.0                 # prior wet races needed before the wet-skill delta gets half weight
# Same-race condition features (see module docstring); everything else from the target race is pre-race only.
RACE_CONDITION_COLS = ["is_wet_race", "wet_x_drv_wet_delta"]
WET_FEATURE_COLS = RACE_CONDITION_COLS + ["drv_wet_prior_races", "drv_wet_delta"]


def _bool(s: pd.Series) -> pd.Series:
    return s.astype(str).str.lower().eq("true")


# --------------------------------------------------------------------------------------
# Base table
# --------------------------------------------------------------------------------------
def base_table(f: dict[str, pd.DataFrame]) -> pd.DataFrame:
    race = f["race"].assign(race_date=lambda d: pd.to_datetime(d.race_date))
    race["race_seq"] = race.race_date.rank(method="dense").astype(int)
    df = (f["result"].merge(race[["race_id", "season_year", "round", "race_seq", "race_date", "circuit_id"]],
                            on="race_id", how="left")
                     .merge(f["circuit"][["circuit_id", "circuit_type"]], on="circuit_id", how="left")
                     .merge(f["status"][["status_id", "status_category"]], on="status_id", how="left")
                     .merge(f["constructor"][["constructor_id", "team_lineage"]], on="constructor_id", how="left"))
    df["team_lineage"] = df.team_lineage.fillna(df.constructor_id)
    df["podium"] = (df.finish_position <= 3).astype(int)
    df["points_finish"] = (df.finish_position <= 10).astype(int)
    df["dnf"] = df.status_category.isin(["DNF", "DNS", "DSQ"]).astype(int)
    df["pos_gained"] = df.grid.where(df.grid > 0, df.groupby("race_id").grid.transform("max") + 1) - df.finish_position
    df["field_size"] = df.groupby("race_id").driver_id.transform("size")
    df["finish_pct"] = (df.finish_position - 1) / (df.field_size - 1)         # 0 = win, 1 = last (20 vs 22 cars)
    q = f["qualifying"][["race_id", "driver_id", "quali_position", "best_ms", "q2_ms", "q3_ms"]].rename(
        columns={"quali_position": "q_pos", "best_ms": "q_best_ms", "q2_ms": "q_q2_ms", "q3_ms": "q_q3_ms"})
    df = df.merge(q, on=["race_id", "driver_id"], how="left")
    # Championship points also come from sprints. A sprint scores in the standings but is not this table's race, so
    # the cumulative-points features add it to season_points; the rolling form features keep Grand Prix points only.
    sp = f.get("sprint_result")
    if sp is not None and not sp.empty:
        sp = sp.groupby(["race_id", "driver_id"]).points.sum().rename("sprint_points").reset_index()
        df = df.merge(sp, on=["race_id", "driver_id"], how="left")
    else:
        df["sprint_points"] = np.nan
    df["sprint_points"] = df.sprint_points.fillna(0.0)          # no sprint that weekend, or no sprint points
    df["season_points"] = df.points + df.sprint_points
    return df.sort_values(["race_seq", "driver_id"]).reset_index(drop=True)


# --------------------------------------------------------------------------------------
# Prior-race rolling form
# --------------------------------------------------------------------------------------
def _prior_rolling(df: pd.DataFrame, by: str, cols: list[str], prefix: str) -> pd.DataFrame:
    """Rolling means over the entity's prior races only (shift(1) then roll), ordered by race_seq.

    `lastN` windows run across seasons; `_season` is the season-to-date mean (resets every season).
    """
    d = df.sort_values([by, "race_seq"])
    out = pd.DataFrame(index=d.index)
    g = d.groupby(by, sort=False)
    gs = d.groupby([by, "season_year"], sort=False)
    for col in cols:
        prev = g[col].shift(1)
        pg = prev.groupby(d[by], sort=False)
        for w in WINDOWS:
            out[f"{prefix}_{col}_last{w}"] = pg.rolling(w, min_periods=1).mean().reset_index(level=0, drop=True)
        prev_s = gs[col].shift(1)
        out[f"{prefix}_{col}_season"] = prev_s.groupby([d[by], d.season_year], sort=False).expanding().mean() \
                                              .reset_index(level=[0, 1], drop=True)
    return out.reindex(df.index)


def driver_form(df: pd.DataFrame) -> pd.DataFrame:
    feats = _prior_rolling(df, "driver_id", ["finish_position", "finish_pct", "points", "podium", "points_finish",
                                             "dnf", "grid", "pos_gained", "q_pos"], "drv")
    d = df.sort_values(["driver_id", "race_seq"])
    feats["drv_prior_races"] = d.groupby("driver_id").cumcount().reindex(df.index)
    feats["drv_season_races"] = d.groupby(["driver_id", "season_year"]).cumcount().reindex(df.index)
    feats["drv_cum_points"] = (d.groupby(["driver_id", "season_year"]).season_points.cumsum()
                               - d.season_points).reindex(df.index)
    return feats


def constructor_form(df: pd.DataFrame) -> pd.DataFrame:
    """Team-level per-race aggregates (both cars), prior-race rolling by team lineage, merged back per race."""
    team = (df.groupby(["team_lineage", "race_id", "race_seq", "season_year"], as_index=False)
              .agg(best_finish=("finish_position", "min"), mean_finish_pct=("finish_pct", "mean"),
                   team_points=("points", "sum"), mean_grid=("grid", "mean"), team_dnf=("dnf", "mean"),
                   mean_quali=("q_pos", "mean"), team_season_points=("season_points", "sum")))
    feats = _prior_rolling(team, "team_lineage", ["best_finish", "mean_finish_pct", "team_points", "mean_grid",
                                                  "team_dnf", "mean_quali"], "con")
    t = team.sort_values(["team_lineage", "race_seq"])
    feats["con_cum_points"] = (t.groupby(["team_lineage", "season_year"]).team_season_points.cumsum()
                               - t.team_season_points).reindex(team.index)
    team = team.join(feats)
    return team.drop(columns=["best_finish", "mean_finish_pct", "team_points", "mean_grid", "team_dnf", "mean_quali",
                              "team_season_points", "race_seq", "season_year"])


def standings_rank(df: pd.DataFrame, entity: str, cum_col: str) -> pd.Series:
    """Championship rank going into the race, from cumulative points of prior races that season (1 = leader)."""
    per = df.drop_duplicates(["race_id", entity])[["race_id", entity, cum_col]]
    rank = per.groupby("race_id")[cum_col].rank(ascending=False, method="average")   # round 1: all tied
    return per.assign(_r=rank).set_index(["race_id", entity])["_r"]


# --------------------------------------------------------------------------------------
# Circuit history: same circuit, previous 3 years
# --------------------------------------------------------------------------------------
def window_history(target: pd.DataFrame, hist: pd.DataFrame, keys: list[str], aggs: dict[str, tuple[str, str]],
                   years: int = HISTORY_YEARS) -> pd.DataFrame:
    """Aggregate `hist` rows sharing `keys` with each target row and dated in [date - years, date).

    Returns keys + race_id + the aggregate columns, for target rows with at least one history row.
    """
    m = target[keys + ["race_id", "race_date"]].merge(
        hist[keys + ["race_date"] + sorted({c for c, _ in aggs.values()})], on=keys, suffixes=("", "_h"))
    lo = m.race_date - pd.DateOffset(years=years)
    m = m[(m.race_date_h < m.race_date) & (m.race_date_h >= lo)]
    return m.groupby(keys + ["race_id"]).agg(**aggs).reset_index()


def circuit_history(df: pd.DataFrame, f: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Driver / team / circuit-level history at the target race's circuit over the previous 3 years."""
    out = df[["race_id", "race_date", "circuit_id", "driver_id", "team_lineage", "circuit_type"]].copy()
    drv = window_history(out, df, ["driver_id", "circuit_id"], {
        "drv_circ_races_3y": ("finish_position", "size"), "drv_circ_mean_finish_3y": ("finish_position", "mean"),
        "drv_circ_podium_rate_3y": ("podium", "mean"), "drv_circ_points_rate_3y": ("points_finish", "mean"),
        "drv_circ_mean_gain_3y": ("pos_gained", "mean"), "drv_circ_best_3y": ("finish_position", "min")})
    con = window_history(out, df, ["team_lineage", "circuit_id"], {
        "con_circ_mean_finish_pct_3y": ("finish_pct", "mean"), "con_circ_podium_rate_3y": ("podium", "mean"),
        "con_circ_points_rate_3y": ("points_finish", "mean")})
    typ = window_history(out, df, ["driver_id", "circuit_type"], {
        "drv_ctype_mean_finish_pct_3y": ("finish_pct", "mean"), "drv_ctype_races_3y": ("finish_pct", "size")})

    # circuit character from prior editions: safety-car frequency, overtaking, pole-to-win
    tsp = f["track_status_period"]
    per_race = (df.assign(abs_gain=df.pos_gained.abs())
                  .groupby(["race_id", "race_date", "circuit_id"]).abs_gain.mean().reset_index())
    winners = df[df.finish_position == 1].set_index("race_id").grid
    per_race["pole_won"] = per_race.race_id.map(winners).eq(1).astype(float)
    per_race["sc_periods"] = per_race.race_id.map(tsp[tsp.status.isin(["SC", "RED"])].groupby("race_id").size()) \
                                     .fillna(0)
    per_race["vsc_periods"] = per_race.race_id.map(tsp[tsp.status == "VSC"].groupby("race_id").size()).fillna(0)
    circ = window_history(per_race[["race_id", "race_date", "circuit_id"]], per_race, ["circuit_id"], {
        "circ_prior_races_3y": ("abs_gain", "size"), "circ_mean_abs_pos_change_3y": ("abs_gain", "mean"),
        "circ_pole_win_rate_3y": ("pole_won", "mean"), "circ_sc_per_race_3y": ("sc_periods", "mean"),
        "circ_vsc_per_race_3y": ("vsc_periods", "mean")})

    res = (out.merge(drv, on=["driver_id", "circuit_id", "race_id"], how="left")
              .merge(con.drop_duplicates(), on=["team_lineage", "circuit_id", "race_id"], how="left")
              .merge(typ, on=["driver_id", "circuit_type", "race_id"], how="left")
              .merge(circ, on=["circuit_id", "race_id"], how="left"))
    for c in ("drv_circ_races_3y", "drv_ctype_races_3y", "circ_prior_races_3y"):
        res[c] = res[c].fillna(0)
    res.index = df.index
    return res.filter(regex="^(drv|con|circ)_")


# --------------------------------------------------------------------------------------
# Same-race, pre-race information
# --------------------------------------------------------------------------------------
def same_race_context(df: pd.DataFrame) -> pd.DataFrame:
    """Starting grid and qualifying for the target race (both published before lights out)."""
    out = pd.DataFrame(index=df.index)
    grid = df.grid.where(df.grid > 0)                                      # 0 = pit-lane start
    out["grid_pitlane"] = (df.grid == 0).astype(int)
    out["grid_filled"] = grid.fillna(df.groupby("race_id").grid.transform("max") + 1)
    out["grid_pct"] = (out.grid_filled - 1) / (df.field_size - 1)
    tm = df.assign(g=out.grid_filled).groupby(["race_id", "team_lineage"])["g"]
    out["teammate_grid_delta"] = np.where(tm.transform("count") == 2, 2 * out.grid_filled - tm.transform("sum"), 0.0)
    out["grid_front_row"] = (out.grid_filled <= 2).astype(int)
    out["grid_top10"] = (out.grid_filled <= 10).astype(int)
    out["quali_position"] = df.q_pos
    pole = df.groupby("race_id").q_best_ms.transform("min")
    out["quali_gap_pct"] = (df.q_best_ms / pole - 1) * 100                 # % off pole on best lap
    out["quali_reached_q3"] = df.q_q3_ms.notna().astype(int)
    out["quali_reached_q2"] = df.q_q2_ms.notna().astype(int)
    out["quali_grid_penalty"] = (out.grid_filled - df.q_pos).clip(lower=0)
    tq = df.assign(g=out.quali_gap_pct).groupby(["race_id", "team_lineage"])["g"]
    out["teammate_quali_gap_delta"] = np.where(tq.transform("count") == 2,
                                               2 * out.quali_gap_pct - tq.transform("sum"), 0.0)
    return out


def prestart_weather(df: pd.DataFrame, weather: pd.DataFrame) -> pd.DataFrame:
    """Weather sampled before the scheduled start only (race-window weather is not known pre-race)."""
    w = weather[_bool(weather.is_pre_start)].copy()
    w["track_temp_c"] = w.track_temp_c.where(w.track_temp_c >= 5)          # sensor glitches
    w["rainfall"] = _bool(w.rainfall).astype(float)
    w["sample_utc"] = pd.to_datetime(w.sample_utc)
    last30 = w[w.sample_utc >= w.groupby("race_id").sample_utc.transform("max") - pd.Timedelta(minutes=30)]
    agg = last30.groupby("race_id").agg(wx_pre_air_temp_c=("air_temp_c", "mean"),
                                        wx_pre_track_temp_c=("track_temp_c", "mean"),
                                        wx_pre_humidity_pct=("humidity_pct", "mean"),
                                        wx_pre_wind_ms=("wind_speed_ms", "mean"),
                                        wx_pre_rain=("rainfall", "max"))
    return df[["race_id"]].join(agg, on="race_id").drop(columns="race_id")


# --------------------------------------------------------------------------------------
# Wet weather
# --------------------------------------------------------------------------------------
def wet_races(weather: pd.DataFrame) -> pd.Series:
    """race_id -> True when rain was recorded in more than WET_RAIN_SHARE of the race-window weather samples."""
    w = weather[~_bool(weather.is_pre_start)]
    share = _bool(w.rainfall).groupby(w.race_id).mean()
    return share > WET_RAIN_SHARE


def wet_features(df: pd.DataFrame, weather: pd.DataFrame) -> pd.DataFrame:
    """`is_wet_race` for the race itself, plus driver wet skill from prior races only.

    drv_wet_delta = (mean finish_pct in prior wet races - mean finish_pct in prior dry races), shrunk towards 0 by
    n_wet / (n_wet + WET_SHRINK). Negative = the driver finishes relatively higher in the wet. Races without
    weather data count as dry.
    """
    out = pd.DataFrame(index=df.index)
    wet = df.race_id.map(wet_races(weather)).fillna(False).astype(bool)
    out["is_wet_race"] = wet.astype(int)
    d = df.assign(_wet=wet.astype(float), _fp=df.finish_pct).sort_values(["driver_id", "race_seq"])
    d["_fp_wet"] = d._fp.where(d._wet == 1)
    d["_fp_dry"] = d._fp.where(d._wet == 0)
    g = d.groupby("driver_id", sort=False)
    n_wet = g._fp_wet.transform(lambda s: s.notna().cumsum().shift(1, fill_value=0))
    wet_mean = g._fp_wet.transform(lambda s: s.shift(1).expanding().mean())
    dry_mean = g._fp_dry.transform(lambda s: s.shift(1).expanding().mean())
    delta = (wet_mean - dry_mean) * n_wet / (n_wet + WET_SHRINK)
    out["drv_wet_prior_races"] = n_wet.reindex(df.index)
    out["drv_wet_delta"] = delta.reindex(df.index)
    out["wet_x_drv_wet_delta"] = out.is_wet_race * out.drv_wet_delta.fillna(0)
    return out


# --------------------------------------------------------------------------------------
def build_features(f: dict[str, pd.DataFrame]) -> pd.DataFrame:
    df = base_table(f)
    df = df.join(driver_form(df)).join(circuit_history(df, f)).join(same_race_context(df)) \
           .join(prestart_weather(df, f["weather"])).join(wet_features(df, f["weather"]))
    df = df.merge(constructor_form(df), on=["team_lineage", "race_id"], how="left").copy()
    df["drv_standing"] = pd.MultiIndex.from_frame(df[["race_id", "driver_id"]]).map(
        standings_rank(df, "driver_id", "drv_cum_points")).astype(float)
    df["con_standing"] = pd.MultiIndex.from_frame(df[["race_id", "team_lineage"]]).map(
        standings_rank(df, "team_lineage", "con_cum_points")).astype(float)
    df["circ_is_street"] = (df.circuit_type == "street").astype(int)
    df["grid_field_size"] = df.field_size
    df = df.rename(columns={"grid": "grid_raw"})
    cols = feature_columns(df)
    df[cols] = df[cols].astype(float)                                       # stable dtypes for any data subset
    return (df[ID_COLS + ["grid_raw"] + cols + TARGET_COLS]
              .sort_values(["race_seq", "grid_filled", "driver_id"]).reset_index(drop=True))


def feature_columns(df: pd.DataFrame) -> list[str]:
    return [c for c in df.columns if c.startswith(FEATURE_PREFIXES) and c != "grid_raw"]


def load_inputs() -> dict[str, pd.DataFrame]:
    f = {t: load(t) for t in INPUT_TABLES}
    sprint = SILVER_EXT / "sprint_result.csv"       # src/ingest/parse_extras.py; absent = Grand Prix points only
    if sprint.exists():
        f["sprint_result"] = pd.read_csv(sprint)
    return f


def main() -> None:
    feats = build_features(load_inputs())
    PROCESSED.mkdir(parents=True, exist_ok=True)
    feats.to_parquet(OUTPUT, index=False)
    print(f"wrote {OUTPUT} shape={feats.shape}")
    print(feats.groupby("season_year").size().to_string())
    print(feats[feature_columns(feats)].isna().mean().round(3).sort_values(ascending=False).head(15).to_string())


if __name__ == "__main__":
    main()
