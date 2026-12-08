"""Tests for the modelling helpers and the walk-forward odds."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from features.build_features import OUTPUT as FEATURES_PATH, WET_FEATURE_COLS
from features.common import TEST_SEASON, TRAIN_SEASONS, VAL_SEASON
from models.predict_odds import ODDS_PATH, walk_forward
from models.train import ece, model_feature_cols, race_normalize, reliability_table, seasons


def test_main_model_excludes_wet_features():
    """Wet-weather columns gave no log-loss lift, so only the ablation uses them."""
    df = pd.DataFrame({c: [0.0, 1.0] for c in WET_FEATURE_COLS + ["grid_filled", "drv_points_last3", "wx_pre_rain"]})
    cols = model_feature_cols(df)
    assert not set(cols) & set(WET_FEATURE_COLS)
    assert {"grid_filled", "drv_points_last3", "wx_pre_rain"} <= set(cols)


def test_race_normalize_sums_to_slots_and_keeps_order():
    rng = np.random.default_rng(0)
    p = rng.uniform(0.01, 0.9, 40)
    races = pd.Series(["a"] * 20 + ["b"] * 20)
    out = race_normalize(p, races, 3)
    for r in ("a", "b"):
        m = (races == r).to_numpy()
        assert out[m].sum() == pytest.approx(3, abs=1e-6)
        assert (np.argsort(out[m]) == np.argsort(p[m])).all()


def test_ece_perfect_and_bad():
    y = np.array([0, 0, 1, 1])
    assert ece(y, np.array([0.0, 0.0, 1.0, 1.0])) == pytest.approx(0)
    assert ece(y, np.array([1.0, 1.0, 0.0, 0.0])) == pytest.approx(1)
    assert reliability_table(y, np.array([.1, .2, .7, .9])).n.sum() == 4


@pytest.mark.skipif(not FEATURES_PATH.exists(), reason="run build_features first")
def test_season_splits_are_disjoint_and_ordered():
    df = pd.read_parquet(FEATURES_PATH)
    tr, va, te = seasons(df, TRAIN_SEASONS), seasons(df, VAL_SEASON), seasons(df, TEST_SEASON)
    assert set(tr.race_id).isdisjoint(va.race_id) and set(va.race_id).isdisjoint(te.race_id)
    assert tr.race_date.max() < va.race_date.min() and va.race_date.max() < te.race_date.min()


@pytest.mark.skipif(not FEATURES_PATH.exists(), reason="run build_features first")
def test_walk_forward_ignores_target_and_future_outcomes():
    """Odds for race R must not change when the outcomes of race R and later are scrambled."""
    df = pd.read_parquet(FEATURES_PATH)
    first_val = int(df.loc[df.season_year == VAL_SEASON, "race_seq"].min())
    df = df[df.race_seq <= first_val + 3].reset_index(drop=True)
    target = first_val + 2
    base = walk_forward(df, "podium", "logreg", "race_norm", seasons=(VAL_SEASON,))
    pert = df.copy()
    late = pert.race_seq >= target
    pert.loc[late, "podium"] = np.random.default_rng(1).permutation(pert.loc[late, "podium"].to_numpy())
    again = walk_forward(pert, "podium", "logreg", "race_norm", seasons=(VAL_SEASON,))
    m = df.race_seq == target
    np.testing.assert_allclose(base[m], again[m])
    assert base[df.season_year != VAL_SEASON].isna().all(), "only the priced season gets odds"


@pytest.mark.skipif(not ODDS_PATH.exists(), reason="run predict_odds first")
def test_odds_file_consistent():
    d = pd.read_csv(ODDS_PATH)
    assert set(d.season) == {VAL_SEASON, TEST_SEASON}
    assert (d.p_points_finish >= d.p_podium).all()
    assert np.allclose(d.odds_podium, 1 / d.p_podium, rtol=0.01)
    assert d.groupby(["season", "round"]).p_podium.sum().between(2.99, 3.01).all()
    assert not d.duplicated(["race_id", "driver_id"]).any()
