"""Tests for the 1-stop vs 2-stop simulator (Deliverable 7)."""
from __future__ import annotations

import pytest

from strategy.pit_sim import Params, best_plans, compare, compositions, stint_cost


def params(pit_loss: float = 20.0, slope_soft: float = 0.08) -> Params:
    return Params(laps=50, pit_loss=pit_loss, offset={"SOFT": 0.0, "MEDIUM": 0.3, "HARD": 0.6},
                  slope={"SOFT": slope_soft, "MEDIUM": 0.05, "HARD": 0.03}, quad={},
                  max_stint={"SOFT": 50, "MEDIUM": 50, "HARD": 50})


def test_stint_cost_closed_form():
    p = params()
    assert stint_cost(p, "SOFT", 10) == pytest.approx(0.08 * 45)            # sum of ages 0..9
    assert stint_cost(p, "HARD", 4, age0=2) == pytest.approx(4 * 0.6 + 0.03 * (2 + 3 + 4 + 5))


def test_compositions_respect_bounds():
    combos = list(compositions(20, 2, 8, [12, 12]))
    assert combos == [(8, 12), (9, 11), (10, 10), (11, 9), (12, 8)]
    assert all(sum(c) == 30 for c in compositions(30, 3, 8, [20, 20, 20]))


def test_plans_use_two_compounds_and_cover_distance():
    p = params()
    for stops in (1, 2):
        plans = best_plans(p, stops)
        assert not plans.empty
        for seq, laps in zip(plans.sequence, plans.stint_laps):
            assert len(set(seq.split("-"))) >= 2
            assert sum(map(int, laps.split("/"))) == p.laps


def test_crossover_pit_loss_flips_verdict():
    c = compare(params())[2]
    x = c["crossover_pit_loss"]
    assert compare(params(pit_loss=x - 1))[2]["winner"] == "2-stop"
    assert compare(params(pit_loss=x + 1))[2]["winner"] == "1-stop"


def test_higher_degradation_favours_more_stops():
    low = compare(params(slope_soft=0.02))[2]["delta_2_minus_1"]
    high = compare(params(slope_soft=0.3))[2]["delta_2_minus_1"]
    assert high < low


def test_pit_losses_green_vs_safety_car():
    """Green stop: measured vs the driver's own clean pace. SC stop: measured vs non-pitting cars on the same laps."""
    import pandas as pd
    from strategy.pit_sim import pit_losses

    rows = []
    for d in range(6):
        for n in range(1, 21):
            sc = n in (10, 11)
            t = 90.0 * (1.4 if sc else 1.0)
            pit_in = (d == 0 and n == 5) or (d == 1 and n == 10)
            if pit_in:
                t += 10.0                                        # pit entry
            if (d == 0 and n == 6) or (d == 1 and n == 11):
                t += 12.0 if not sc else 6.0                    # pit exit (less lost relative to a slow field)
            rows.append({"result_id": f"d{d}", "race_id": "r", "circuit_id": "c", "season_year": 2026,
                         "lap_number": n, "lap_s": t, "track_status": "SC" if sc else "GREEN",
                         "is_pit_in": pit_in, "is_pit_out": (d == 0 and n == 6) or (d == 1 and n == 11)})
    m = pd.DataFrame(rows)
    clean = m[(m.track_status == "GREEN") & ~m.is_pit_in & ~m.is_pit_out]
    loss = pit_losses(m, clean).set_index("result_id")
    assert loss.loc["d0", "loss_s"] == pytest.approx(22.0)
    assert not loss.loc["d0", "neutralised"]
    assert loss.loc["d1", "loss_s"] == pytest.approx(16.0)
    assert loss.loc["d1", "neutralised"] and loss.loc["d1", "full_sc"]
