"""Podium / points odds "what if": move one driver to a different grid slot and re-price the whole field.

The model and its settings are the ones selected in train.py (data/processed/model_selection.json), fitted on races
strictly before the chosen race (as in predict_odds.py, so nothing from the race itself leaks in). Moving a driver
to slot k shifts the cars in between by one place, then every grid-derived feature is recomputed with the same
formulas as build_features.same_race_context; form, standings, circuit history and qualifying pace stay as they
were. Probabilities go through the selected calibration variant exactly as in predict_odds.walk_forward (Platt
fitted on the raw out-of-sample predictions of earlier priced races, read from data/processed/odds_raw_oof.parquet;
then race-normalised to 3 podium / 10 points places) and are clipped like the published odds, so the "before"
column reproduces reports/05_driver_odds.csv for that race.

Also provides the calibration table for the app: in past races, when the model said p, how often did it happen?
"""
from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.common import REPORTS  # noqa: E402
from models.predict_odds import MIN_PLATT_RACES, P_CLIP, RAW_OOF_PATH, load_selection  # noqa: E402
from models.train import (TARGETS, Platt, fit, load_features, model_feature_cols, predict, race_normalize,  # noqa: E402
                          reliability_table)

ODDS_CSV = REPORTS / "05_driver_odds.csv"
GRID_COLS = ["grid_pitlane", "grid_filled", "grid_pct", "teammate_grid_delta", "grid_front_row", "grid_top10",
             "quali_grid_penalty"]


@lru_cache(maxsize=1)
def _features() -> pd.DataFrame:
    return load_features()


@lru_cache(maxsize=32)
def _models(race_id: str) -> dict:
    """Selected model per target, trained on races before race_id."""
    df = _features()
    seq = df.loc[df.race_id == race_id, "race_seq"].iat[0]
    train = df[df.race_seq < seq]
    cols = model_feature_cols(df)
    sel = load_selection()
    return {t: (fit(s["model"], train, t, cols, s.get("params")), s["variant"]) for t, s in sel.items()}


@lru_cache(maxsize=1)
def _raw_oof() -> pd.DataFrame | None:
    return pd.read_parquet(RAW_OOF_PATH) if RAW_OOF_PATH.exists() else None


@lru_cache(maxsize=64)
def _platt(race_id: str, target: str) -> Platt | None:
    """The Platt step predict_odds applied to race_id: fitted on raw predictions of earlier priced races."""
    raw = _raw_oof()
    if raw is None:
        raise FileNotFoundError(f"{RAW_OOF_PATH} missing: run src/models/predict_odds.py (needed for Platt variants)")
    seq = _features().loc[lambda d: d.race_id == race_id, "race_seq"].iat[0]
    prior = raw[(raw.race_seq < seq) & raw[f"raw_p_{target}"].notna()]
    if prior.race_id.nunique() < MIN_PLATT_RACES:
        return None
    return Platt().fit(prior[f"raw_p_{target}"].to_numpy(), prior[target].to_numpy())


def regrid(field: pd.DataFrame, driver_id: str, new_slot: int) -> pd.DataFrame:
    """Move driver_id to grid slot new_slot (1 = pole), shift the others, recompute grid-derived features."""
    f = field.copy()
    order = f.sort_values("grid_filled").driver_id.tolist()
    order.remove(driver_id)
    order.insert(max(0, min(new_slot, len(order) + 1) - 1), driver_id)
    f["grid_filled"] = f.driver_id.map({d: i + 1 for i, d in enumerate(order)}).astype(float)
    f["grid_pitlane"] = 0.0
    n = f.grid_field_size
    f["grid_pct"] = (f.grid_filled - 1) / (n - 1)
    f["grid_front_row"] = (f.grid_filled <= 2).astype(float)
    f["grid_top10"] = (f.grid_filled <= 10).astype(float)
    team = f.groupby("team_lineage").grid_filled
    f["teammate_grid_delta"] = np.where(team.transform("count") == 2, 2 * f.grid_filled - team.transform("sum"), 0.0)
    f["quali_grid_penalty"] = (f.grid_filled - f.quali_position).clip(lower=0)
    return f


def price(field: pd.DataFrame, race_id: str) -> pd.DataFrame:
    """P(podium) and P(points) for every driver in the field, as published (race-normalised, clipped)."""
    cols = model_feature_cols(_features())
    out = field[["driver_id", "grid_filled"]].copy()
    for t, (model, variant) in _models(race_id).items():
        p = predict(model, field, cols)
        if "platt" in variant:
            cal = _platt(race_id, t)
            if cal is not None:
                p = cal.transform(p)
        if "race_norm" in variant:
            p = race_normalize(p, field.race_id, TARGETS[t])
        out[f"p_{t}"] = np.clip(p, *P_CLIP)
    out["p_points_finish"] = np.maximum(out.p_points_finish, out.p_podium)     # a podium is a points finish
    return out


def what_if(race_id: str, driver_id: str, new_slot: int) -> pd.DataFrame:
    """Before/after odds for the whole field when driver_id starts from new_slot."""
    df = _features()
    field = df[df.race_id == race_id].reset_index(drop=True)
    if field.empty or driver_id not in set(field.driver_id):
        raise ValueError(f"{driver_id} not in {race_id}")
    before = price(field, race_id).rename(columns={"grid_filled": "grid_before", "p_podium": "p_podium_before",
                                                   "p_points_finish": "p_points_before"})
    after = price(regrid(field, driver_id, new_slot), race_id).rename(
        columns={"grid_filled": "grid_after", "p_podium": "p_podium_after", "p_points_finish": "p_points_after"})
    out = before.merge(after, on="driver_id").merge(
        field[["driver_id", "constructor_id", "finish_position"]], on="driver_id")
    out["podium_change"] = out.p_podium_after - out.p_podium_before
    out["odds_podium_after"] = 1 / out.p_podium_after
    out["moved"] = out.driver_id == driver_id
    return out.sort_values("grid_after").reset_index(drop=True)


def races() -> pd.DataFrame:
    """Races the what-if can price: all but the first (it needs earlier races to train on)."""
    df = _features()
    r = df.groupby(["race_id", "season_year", "round", "race_seq"]).size().reset_index(name="drivers")
    return r[r.race_seq > r.race_seq.min()].sort_values("race_seq", ascending=False)


def calibration(target: str = "podium", odds_csv: Path = ODDS_CSV) -> pd.DataFrame:
    """Reliability of the published walk-forward odds: predicted vs observed rate per probability bin."""
    o = pd.read_csv(odds_csv)
    return reliability_table(o[f"actual_{target}"].to_numpy(), o[f"p_{target}"].to_numpy())
