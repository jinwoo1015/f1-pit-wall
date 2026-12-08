"""Prove the feature build only uses races strictly before the target race (plus pre-race info of the race itself).

Allowed from the target race: starting grid, qualifying, weather sampled before the scheduled start, and the
declared race-condition columns (RACE_CONDITION_COLS: `is_wet_race` and its interaction), which may read the
target race's own race-window weather but nothing else. Everything else (finish, points, status, laps, safety cars,
race-window weather) must come from earlier races, and circuit history only from the 3 years before the target
race date.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from features.build_features import (HISTORY_YEARS, RACE_CONDITION_COLS, TARGET_COLS, WET_RAIN_SHARE,
                                     build_features, feature_columns, load_inputs, wet_races, window_history)
from features.common import PROCESSED, SILVER

pytestmark = pytest.mark.skipif(not (SILVER / "qualifying.csv").exists(), reason="multi-season silver not built")

KEY = ["race_id", "driver_id"]
OUTCOME_COLS = ["finish_position", "points", "status_id", "laps_completed"]


@pytest.fixture(scope="module")
def silver() -> dict[str, pd.DataFrame]:
    return load_inputs()            # the pipeline's own loader: silver plus sprint results when present


@pytest.fixture(scope="module")
def full(silver):
    return build_features(silver)


@pytest.fixture(scope="module")
def seq(silver) -> pd.Series:
    """race_id -> chronological index across seasons."""
    r = silver["race"].assign(d=pd.to_datetime(silver["race"].race_date))
    return r.set_index("race_id").d.rank(method="dense").astype(int)


def _features(df: pd.DataFrame) -> pd.DataFrame:
    return df.set_index(KEY)[feature_columns(df)].sort_index()


def _first_race(silver, season: int, rnd: int = 1) -> str:
    r = silver["race"]
    return r[(r.season_year == season) & (r["round"] == rnd)].race_id.iat[0]


def _restrict(silver, keep_races: set[str]) -> dict[str, pd.DataFrame]:
    return {t: (df[df.race_id.isin(keep_races)] if "race_id" in df and t != "race" else df)
            for t, df in silver.items()}


def _scramble(silver, outcome_races: set[str], prerace_races: set[str], seed: int) -> dict[str, pd.DataFrame]:
    """Randomise race outcomes on `outcome_races` and also pre-race info (grid, quali, pre-start weather)
    on `prerace_races`. Values stay structurally valid."""
    rng = np.random.default_rng(seed)
    out = {t: df.copy() for t, df in silver.items()}
    res = out["result"]
    m = res.race_id.isin(outcome_races)
    res.loc[m, "finish_position"] = res[m].groupby("race_id").finish_position.transform(
        lambda s: rng.permutation(s.to_numpy()))
    res.loc[m, "points"] = rng.choice([0.0, 1.0, 10.0, 25.0], int(m.sum()))
    res.loc[m, "status_id"] = rng.choice(res.status_id.unique(), int(m.sum()))
    if "sprint_result" in out:                       # a sprint is an outcome of its weekend too
        sp = out["sprint_result"]
        ms = sp.race_id.isin(outcome_races)
        sp.loc[ms, "points"] = rng.choice([0.0, 1.0, 8.0], int(ms.sum()))
    res.loc[m, "laps_completed"] = rng.integers(0, 80, int(m.sum()))
    tsp = out["track_status_period"]
    tsp.loc[tsp.race_id.isin(outcome_races), "status"] = rng.choice(["SC", "VSC", "RED", "YELLOW"],
                                                                    int(tsp.race_id.isin(outcome_races).sum()))
    extra = tsp[tsp.race_id.isin(outcome_races)].assign(period_seq=999, status="SC")   # add safety cars too
    out["track_status_period"] = pd.concat([tsp, extra], ignore_index=True)
    w = out["weather"]
    in_race = w.race_id.isin(outcome_races) & ~w.is_pre_start.astype(str).str.lower().eq("true")
    w.loc[in_race, ["air_temp_c", "track_temp_c"]] = rng.uniform(0, 60, (int(in_race.sum()), 2))
    w.loc[in_race, "rainfall"] = True
    m2 = res.race_id.isin(prerace_races)
    res.loc[m2, "grid"] = rng.integers(1, 21, int(m2.sum()))
    q = out["qualifying"]
    qm = q.race_id.isin(prerace_races)
    q.loc[qm, "quali_position"] = rng.integers(1, 21, int(qm.sum()))
    q.loc[qm, "best_ms"] = rng.integers(60_000, 120_000, int(qm.sum()))
    q.loc[qm, "q3_ms"] = np.nan
    pre = w.race_id.isin(prerace_races)
    w.loc[pre, "air_temp_c"] = rng.uniform(0, 60, int(pre.sum()))
    return out


# ---------------------------------------------------------------------------------------------
def test_features_exist_and_targets_separate(full):
    cols = feature_columns(full)
    assert len(cols) > 40
    assert not set(cols) & set(TARGET_COLS + OUTCOME_COLS + ["finish_pct", "pos_gained", "dnf"]), \
        "targets/outcomes must not be features"
    assert full.duplicated(KEY).sum() == 0, "exactly one row per driver per race"
    assert full.season_year.nunique() >= 4


CUTOFFS = [("2023", 1), ("2023", 12), ("2024", 1), ("2024", 16), ("2025", 1), ("2025", 16), ("2026", 1),
           ("2026", 13)]


@pytest.mark.parametrize("season,rnd", CUTOFFS)
def test_truncation_invariance(silver, full, seq, season, rnd):
    """Features of race R built from races <= R only must equal features from the full 2023-2026 data."""
    target = _first_race(silver, int(season), rnd)
    keep = set(seq[seq <= seq[target]].index)
    trunc = build_features(_restrict(silver, keep))
    pd.testing.assert_frame_equal(_features(full[full.race_id == target]), _features(trunc[trunc.race_id == target]),
                                  check_exact=False, rtol=1e-12)


@pytest.mark.parametrize("season,rnd", CUTOFFS)
def test_target_and_future_outcomes_do_not_change_features(silver, full, seq, season, rnd):
    """Scrambling the outcome of the target race and of every later race (and the pre-race info of later
    races) must leave the features of the target race and all earlier races unchanged."""
    target = _first_race(silver, int(season), rnd)
    t = seq[target]
    pert = build_features(_scramble(silver, set(seq[seq >= t].index), set(seq[seq > t].index), seed=t))
    before = full.race_id.map(seq) < t
    pd.testing.assert_frame_equal(_features(full[before]), _features(pert[pert.race_id.map(seq) < t]),
                                  check_exact=False, rtol=1e-12)
    # target race: every feature except the declared race-condition columns (the scramble makes it rain)
    a, b = _features(full[full.race_id == target]), _features(pert[pert.race_id == target])
    pd.testing.assert_frame_equal(a.drop(columns=RACE_CONDITION_COLS), b.drop(columns=RACE_CONDITION_COLS),
                                  check_exact=False, rtol=1e-12)
    assert (b["is_wet_race"] == 1).all()                    # sanity: the scramble really did reach the flag


def test_past_outcomes_do_change_features(silver, full, seq):
    """Sanity check the test itself: changing an earlier race must move later form and circuit features."""
    src = _first_race(silver, 2024, 16)                       # 2024 Monza
    pert = build_features(_scramble(silver, {src}, set(), seed=0))
    nxt = full.race_id.map(seq) == seq[src] + 1
    a, b = _features(full[nxt]), _features(pert[pert.race_id.map(seq) == seq[src] + 1])
    assert not a["drv_finish_position_last3"].equals(b["drv_finish_position_last3"])
    m25 = _first_race(silver, 2025, 16)                       # 2025 Monza sees 2024 Monza in its 3-year window
    a, b = _features(full[full.race_id == m25]), _features(pert[pert.race_id == m25])
    assert not a["drv_circ_mean_finish_3y"].equals(b["drv_circ_mean_finish_3y"])


def test_circuit_history_window_is_three_years(silver, full):
    """2023 Monza (2023-09-03) is more than 3 years before 2026 Monza (2026-09-06): it must not affect it,
    but it must affect 2025 Monza."""
    m23, m25, m26 = (_first_race(silver, y, r) for y, r in ((2023, 14), (2025, 16), (2026, 13)))
    assert silver["race"].set_index("race_id").circuit_id[[m23, m25, m26]].nunique() == 1
    pert = build_features(_scramble(silver, {m23}, set(), seed=1))
    circ_cols = [c for c in feature_columns(full) if "_3y" in c]
    pd.testing.assert_frame_equal(_features(full[full.race_id == m26])[circ_cols],
                                  _features(pert[pert.race_id == m26])[circ_cols], check_exact=False, rtol=1e-12)
    assert not _features(full[full.race_id == m25])["drv_circ_mean_finish_3y"].equals(
        _features(pert[pert.race_id == m25])["drv_circ_mean_finish_3y"])


def test_window_history_excludes_same_day_and_old_rows():
    d = pd.to_datetime
    target = pd.DataFrame({"k": ["a"], "race_id": ["r"], "race_date": [d("2026-06-01")]})
    hist = pd.DataFrame({"k": ["a"] * 4, "x": [1.0, 2.0, 4.0, 8.0],
                         "race_date": d(["2026-06-01", "2026-05-31", f"{2026 - HISTORY_YEARS}-06-01",
                                         f"{2026 - HISTORY_YEARS}-05-31"])})
    out = window_history(target, hist, ["k"], {"s": ("x", "sum"), "n": ("x", "size")})
    assert out.s.iat[0] == 2.0 + 4.0 and out.n.iat[0] == 2     # same day and > 3 years excluded


def test_first_race_has_no_history(full):
    first = full[full.race_seq == 1]
    hist = [c for c in feature_columns(full)
            if c.startswith(("drv_", "con_", "circ_")) and "standing" not in c and c != "circ_is_street"]
    assert (first[hist].fillna(0) == 0).all().all(), "the first race must carry no history (NaN or 0)"


def test_race_condition_columns_are_the_only_exception(full):
    """Guard the whitelist: only the wet flag and its interaction may read same-race race-window weather."""
    assert set(RACE_CONDITION_COLS) == {"is_wet_race", "wet_x_drv_wet_delta"}
    assert set(RACE_CONDITION_COLS) <= set(feature_columns(full))


def test_is_wet_race_reads_only_its_own_race(silver, full):
    """Making it rain in one race flips that race's flag and no other race's flag."""
    target = _first_race(silver, 2024, 1)                    # 2024 Bahrain, dry
    assert (full[full.race_id == target].is_wet_race == 0).all()
    w = silver["weather"].copy()
    w.loc[(w.race_id == target) & ~w.is_pre_start.astype(str).str.lower().eq("true"), "rainfall"] = True
    pert = build_features({**silver, "weather": w})
    flag = lambda df: df.groupby("race_id").is_wet_race.first()  # noqa: E731
    changed = flag(full).ne(flag(pert))
    assert list(changed[changed].index) == [target]


def test_wet_flag_matches_race_window_rain_share(silver, full):
    w = silver["weather"]
    in_race = w[~w.is_pre_start.astype(str).str.lower().eq("true")]
    share = in_race.rainfall.astype(str).str.lower().eq("true").groupby(in_race.race_id).mean()
    expected = (share > WET_RAIN_SHARE).astype(float)                      # feature columns are float
    got = full.groupby("race_id").is_wet_race.first()
    pd.testing.assert_series_equal(got.reindex(expected.index), expected, check_names=False)
    assert wet_races(w).sum() >= 8                           # 2023-2026 has a dozen wet races


def test_wet_races_are_included(silver, full):
    """Wet races must stay in the modelling table with every finisher row (not filtered out)."""
    wet = full[full.is_wet_race == 1]
    assert wet.race_id.nunique() >= 8
    res = silver["result"]
    for race_id, g in wet.groupby("race_id"):
        assert len(g) == (res.race_id == race_id).sum(), race_id
    assert wet.podium.sum() == 3 * wet.race_id.nunique()


def test_wet_skill_uses_prior_races_only(silver, full, seq):
    """Changing the weather of a race (and later races) must not move drv_wet_* features of that race or earlier;
    it must move them for the driver's next race."""
    target = _first_race(silver, 2025, 1)                    # 2025 Albert Park, wet
    t = seq[target]
    w = silver["weather"].copy()
    later = w.race_id.map(seq) >= t
    w.loc[later & ~w.is_pre_start.astype(str).str.lower().eq("true"), "rainfall"] = False   # dry everything >= t
    pert = build_features({**silver, "weather": w})
    cols = ["drv_wet_prior_races", "drv_wet_delta"]
    upto = lambda df: _features(df[df.race_id.map(seq) <= t])[cols]  # noqa: E731
    pd.testing.assert_frame_equal(upto(full), upto(pert), check_exact=False, rtol=1e-12)
    nxt = lambda df: _features(df[df.race_id.map(seq) == t + 1])[cols]  # noqa: E731
    assert not nxt(full)["drv_wet_prior_races"].equals(nxt(pert)["drv_wet_prior_races"])


def test_saved_parquet_matches_fresh_build(full):
    path = PROCESSED / "race_driver_features.parquet"
    if not path.exists():
        pytest.skip("run src/features/build_features.py first")
    pd.testing.assert_frame_equal(_features(pd.read_parquet(path)), _features(full), check_exact=False, rtol=1e-12)
