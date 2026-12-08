"""Tests for the tyre-degradation model on synthetic laps with known parameters."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from strategy.degradation import clean_laps, fit_by_circuit, fit_by_race, fit_pooled, lap_table

TRUE = {"fuel": -0.05, "slope_SOFT": 0.08, "slope_HARD": 0.03, "offset_HARD": 0.4}


def synthetic_laps(seed: int = 0, n_races: int = 3, n_drivers: int = 12, laps: int = 50) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    rows = []
    for r in range(n_races):
        for dno in range(n_drivers):
            stop = int(rng.integers(15, 30))
            first, second = ("SOFT", "HARD") if dno % 2 else ("HARD", "SOFT")
            base = 90 + rng.normal(0, 1)
            for lap in range(1, laps + 1):
                stint, comp, age = (1, first, lap - 1) if lap <= stop else (2, second, lap - stop - 1)
                t = (base + TRUE["fuel"] * lap + (TRUE["offset_HARD"] if comp == "HARD" else 0)
                     + TRUE[f"slope_{comp}"] * age + rng.normal(0, 0.15))
                rows.append({"result_id": f"r{r}_d{dno}", "race_id": f"r{r}", "season_year": 2023 + r,
                             "round": r + 1, "circuit_id": "c0" if r < 2 else f"c{r}", "lap_number": lap,
                             "stint_number": stint, "compound_name": comp, "tyre_age": age,
                             "lap_start": 1 if stint == 1 else stop + 1, "lap_s": t, "track_status": "GREEN",
                             "is_pit_in": lap == stop, "is_pit_out": lap == stop + 1})
    return pd.DataFrame(rows)


def test_pooled_fit_recovers_known_parameters():
    est = fit_pooled(synthetic_laps(), n_boot=20).set_index("term").estimate_s
    assert est["fuel_per_lap"] == pytest.approx(TRUE["fuel"], abs=0.005)
    assert est["slope_SOFT"] == pytest.approx(TRUE["slope_SOFT"], abs=0.005)
    assert est["slope_HARD"] == pytest.approx(TRUE["slope_HARD"], abs=0.005)
    assert est["offset_HARD"] == pytest.approx(TRUE["offset_HARD"], abs=0.05)


def test_by_race_and_by_circuit_fits_with_fixed_fuel():
    d = synthetic_laps()
    br = fit_by_race(d, fuel=TRUE["fuel"])
    assert len(br) == 3
    assert br.slope_SOFT.mean() == pytest.approx(TRUE["slope_SOFT"], abs=0.01)
    assert (br.offset_ref == "SOFT").all()
    bc = fit_by_circuit(d, fuel=TRUE["fuel"]).set_index("circuit_id")
    assert bc.loc["c0", "races"] == 2 and bc.loc["c0", "seasons"] == "2023,2024"
    assert bc.loc["c0", "slope_HARD"] == pytest.approx(TRUE["slope_HARD"], abs=0.01)


def test_clean_laps_uses_track_status_flag_not_lap_times():
    """SC laps flagged by race control are removed even if they are not slow; slow green laps are not treated as
    neutralised (only the per-stint outlier rule can drop them)."""
    m = synthetic_laps(n_races=1)
    sc = m.lap_number.between(30, 33)
    m.loc[sc, "track_status"] = "SC"                                # flagged, lap times left untouched
    m.loc[m.lap_number == 40, "lap_s"] *= 1.35                      # slow for the whole field, but green
    d, summary = clean_laps(m)
    assert not d.lap_number.between(30, 34).any(), "SC laps and the restart lap are removed"
    assert int(summary.neutralised.iat[0]) == 4 * 12 and int(summary.restart.iat[0]) == 12
    assert int(summary.legacy_proxy.iat[0]) == 12, "old proxy would have flagged lap 40 instead"
    assert not d.is_pit_in.any() and not d.is_pit_out.any()
    assert not (d.lap_number == 1).any()


def test_lap_table_tyre_age_from_stints():
    silver = {
        "lap": pd.DataFrame({"result_id": ["x"] * 4, "lap_number": [1, 2, 3, 4], "lap_time_ms": [90000] * 4,
                             "is_pit_in": [False, True, False, False], "is_pit_out": [False, False, True, False],
                             "track_status": ["GREEN", "GREEN", "SC", "GREEN"]}),
        "stint": pd.DataFrame({"result_id": ["x", "x"], "stint_number": [1, 2], "compound_id": [1, 3],
                               "lap_start": [1, 3], "lap_end": [2, 4], "tyre_age_start": [0, 5]}),
        "result": pd.DataFrame({"result_id": ["x"], "race_id": ["r"], "driver_id": ["d"]}),
        "race": pd.DataFrame({"race_id": ["r"], "season_year": [2025], "round": [1], "circuit_id": ["c"],
                              "scheduled_laps": [4]}),
        "tire_compound": pd.DataFrame({"compound_id": [1, 3], "compound_name": ["SOFT", "HARD"]}),
    }
    t = lap_table(silver)
    assert t.tyre_age.tolist() == [0, 1, 5, 6]
    assert t.compound_name.tolist() == ["SOFT", "SOFT", "HARD", "HARD"]
    assert t.track_status.tolist() == ["GREEN", "GREEN", "SC", "GREEN"]
