"""Tests for src/strategy/wet_strategy.py: crossover maths, fit, decision rule and simulation, plus a guard that the
dry degradation model stays free of wet races."""
from __future__ import annotations

import itertools

import numpy as np
import pandas as pd
import pytest

from features.build_features import WET_RAIN_SHARE, wet_races
from features.common import SILVER, load
from strategy.degradation import DRY, LAPS_PATH, WET_RACE_SHARE
from strategy.wet_strategy import (Crossover, fit_crossover, fit_gap, lap_times, observations, oracle_plan,
                                   rule_plan, wet_lap_table)

C = Crossover(a=10.0, b=-0.8, pit_loss=25.0)                     # X = 12.5 s


def test_crossover_point_and_gain():
    assert C.x == pytest.approx(12.5)
    assert C.gain_per_lap(C.x) == pytest.approx(0.0)
    assert C.inter_delta(C.x) == pytest.approx(C.x)                # both compounds equally slow at X
    assert C.gain_per_lap(0) == pytest.approx(-10.0)               # inters 10 s slower when dry
    assert C.gain_per_lap(20) > 0
    assert C.slick_equivalent(C.inter_delta(17.0)) == pytest.approx(17.0)


def test_thresholds_include_pit_cost():
    # stop pays off when |b| * (s - X) * N > L
    assert C.to_inters_threshold(10) == pytest.approx(12.5 + 25 / (0.8 * 10))
    assert C.to_slicks_threshold(10) == pytest.approx(12.5 - 25 / (0.8 * 10))
    assert C.to_inters_threshold(40) < C.to_inters_threshold(10)    # longer rain -> switch sooner
    assert C.should_pit("slick", 20.0, 10) and not C.should_pit("slick", 13.0, 10)
    assert not C.should_pit("slick", 20.0, 0)                       # no laps left
    assert C.should_pit("inter", 5.0, 10) and not C.should_pit("inter", 12.0, 10)   # hysteresis band


def test_fit_gap_recovers_line():
    rng = np.random.default_rng(0)
    s = rng.uniform(0, 30, 300)
    obs = pd.DataFrame({"s": s, "gap": 9.0 - 0.7 * s + rng.normal(0, 0.5, 300)})
    obs.loc[:9, "gap"] += 40                                        # incident laps: Theil-Sen should shrug them off
    a, b = fit_gap(obs)
    assert a == pytest.approx(9.0, abs=0.3) and b == pytest.approx(-0.7, abs=0.03)


def test_bootstrap_resamples_races():
    rng = np.random.default_rng(1)
    obs = pd.DataFrame({"race_id": np.repeat([f"r{i}" for i in range(6)], 20), "s": rng.uniform(0, 25, 120)})
    obs["gap"] = 10 - 0.8 * obs.s + rng.normal(0, 1, 120)
    c, boots = fit_crossover(obs, 25.0, n_boot=50)
    assert c.x == pytest.approx(12.5, abs=1.0)
    assert len(boots) > 40 and boots.x.quantile(0.05) < c.x < boots.x.quantile(0.95)


def test_oracle_is_optimal_and_rule_no_better():
    rng = np.random.default_rng(2)
    d = np.clip(np.cumsum(rng.normal(0.8, 2.5, 12)), 0, 30)
    best = min(lap_times(C, d, np.array(p, dtype=bool)).sum() for p in itertools.product([0, 1], repeat=len(d))
               if p[0] == 0)
    assert lap_times(C, d, oracle_plan(C, d)).sum() == pytest.approx(best)
    assert lap_times(C, d, rule_plan(C, d)).sum() >= best - 1e-9


def test_rule_ignores_short_showers_and_late_rain():
    shower = np.r_[np.zeros(30), np.full(4, 9.0), np.zeros(26)]
    assert not rule_plan(C, shower).any()                           # below the crossover
    late = np.r_[np.zeros(57), np.full(3, 25.0)]
    assert not rule_plan(C, late).any()                             # too few laps to pay for the stop
    heavy = np.r_[np.zeros(30), np.full(30, 25.0)]
    plan = rule_plan(C, heavy)
    assert plan[31] and not plan[30] and plan[31:].all()            # sees lap 31's rain, inters from lap 32
    assert lap_times(C, heavy, plan).sum() < heavy.sum()


def test_rule_returns_to_slicks_when_drying():
    d = np.r_[np.zeros(10), np.full(20, 25.0), np.zeros(30)]
    plan = rule_plan(C, d)
    assert plan[15] and not plan[-1]


def synthetic_wet_race(a: float = 10.0, b: float = -0.8, seed: int = 0) -> pd.DataFrame:
    """20 drivers, dry laps 2-20, rain building from lap 21; half switch to inters on lap 26, back on lap 46."""
    rng = np.random.default_rng(seed)
    rows = []
    wet = lambda n: float(np.clip((n - 20) * 3.0, 0, 24)) if n < 40 else float(max(24 - (n - 40) * 4.0, 0))  # noqa
    for dno in range(20):
        base = 90 + dno * 0.2
        switch = dno % 2 == 0
        for n in range(1, 61):
            on_inter = switch and 26 <= n < 46
            delta = wet(n) + (a + b * wet(n) if on_inter else 0.0)
            stint = 1 if n < 26 or not switch else (2 if n < 46 else 3)
            rows.append({"race_id": "wet1", "result_id": f"wet1_d{dno}", "lap_number": n, "stint_number": stint,
                         "compound_name": "INTERMEDIATE" if on_inter else "MEDIUM",
                         "lap_s": base + delta + rng.normal(0, 0.2), "track_status": "GREEN",
                         "is_pit_in": switch and n in (25, 45), "is_pit_out": switch and n in (26, 46),
                         "rain_at_lap": wet(n) > 0})
    return pd.DataFrame(rows)


def test_crossover_recovered_from_synthetic_race():
    w = wet_lap_table(synthetic_wet_race(), ["wet1"])
    assert w.base_s.notna().all()
    obs = observations(w)
    assert {"same_lap", "switch"} <= set(obs.source)
    a, b = fit_gap(obs)
    assert -a / b == pytest.approx(12.5, abs=1.5)


# ------------------------------------------------------------------ dry model stays dry
def test_wet_thresholds_agree():
    assert WET_RAIN_SHARE == WET_RACE_SHARE


@pytest.mark.skipif(not LAPS_PATH.exists() or not (SILVER / "weather.csv").exists(),
                    reason="run src/strategy/degradation.py first")
def test_dry_degradation_laps_exclude_wet_races():
    clean = pd.read_parquet(LAPS_PATH)
    wr = wet_races(load("weather"))
    assert wr.sum() >= 8
    assert not clean.race_id.isin(wr[wr].index).any(), "wet races leaked into the dry degradation fit"
    assert clean.compound_name.isin(DRY).all()
    if "rain_at_lap" in clean:
        assert not clean.rain_at_lap.any()
