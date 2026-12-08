"""Tests for the dashboard analytics: places/points value, strategy explorer, undercut/overcut, SC-aware strategy
simulation and the podium what-if. Synthetic cases check the logic; real-data cases check it runs on gold."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from analytics import strategy_explorer as se
from analytics import undercut as uc
from analytics import value as va
from gold.build_gold import GOLD
from strategy import sc_sim
from strategy.pit_sim import Params

needs_gold = pytest.mark.skipif(not (GOLD / "fact_lap.csv").exists(), reason="run src/gold/build_gold.py first")


# ---------------------------------------------------------------- value: seconds -> places and points
def toy_times() -> pd.DataFrame:
    """Two races at circuit 1: cars 1 s apart in race 1, 10 s apart in race 2."""
    rows = []
    for race, gap in ((1, 1.0), (2, 10.0)):
        for pos in range(1, 11):
            rows.append({"race_key": race, "circuit_key": 1, "finish_position": pos, "finish_s": 5000 + gap * pos})
    return pd.DataFrame(rows)


def test_places_for_seconds():
    t = toy_times()
    r = va.places_for_seconds(t, 5, 3.5, circuit_key=1)
    assert r["places"] == pytest.approx((3 + 0) / 2)                # 3 cars within 3.5 s in race 1, none in race 2
    assert r["points"] == pytest.approx(((18 - 10) + 0) / 2)        # P5 -> P2 is +8 points in race 1
    assert r["scope"] == "circuit" and r["races"] == 2
    lost = va.places_for_seconds(t, 5, -3.5, circuit_key=1)
    assert lost["places"] == pytest.approx(-1.5) and lost["points"] == pytest.approx(((4 - 10) + 0) / 2)
    assert va.points_for(11) == 0 and va.points_for(1) == 25


def test_places_fall_back_when_circuit_thin():
    t = toy_times()
    t.loc[t.race_key == 2, "circuit_key"] = 2                       # circuit 2 has a single race
    assert va.places_for_seconds(t, 5, 3.5, circuit_key=2)["scope"].startswith("all circuits")


# ---------------------------------------------------------------- strategy explorer
def toy_gold() -> dict[str, pd.DataFrame]:
    """Circuit 1, two races, 4 cars: strategy A always gains from slot 3, B loses from slot 2; one DNF."""
    res = []
    for race in (1, 2):
        res += [dict(race_key=race, driver_key=1, circuit_key=1, strategy_key=1, status_key=1, grid=1, finish_position=1),
                dict(race_key=race, driver_key=2, circuit_key=1, strategy_key=2, status_key=1, grid=2, finish_position=3),
                dict(race_key=race, driver_key=3, circuit_key=1, strategy_key=1, status_key=1, grid=3, finish_position=2),
                dict(race_key=race, driver_key=4, circuit_key=1, strategy_key=3, status_key=2, grid=4, finish_position=4)]
    f = pd.DataFrame(res).assign(is_podium=lambda d: d.finish_position <= 3)
    return {"fact_race_result": f,
            "dim_strategy": pd.DataFrame({"strategy_key": [1, 2, 3], "strategy_signature": ["M-H", "S-M-S", "M"],
                                          "stop_count": [1, 2, 0], "start_compound": ["MEDIUM", "SOFT", "MEDIUM"]}),
            "dim_status": pd.DataFrame({"status_key": [1, 2], "status_category": ["FINISHED", "DNF"]}),
            "dim_race": pd.DataFrame({"race_key": [1, 2], "race_id": ["r1", "r2"], "season_year": [2024, 2025],
                                      "is_wet_race": [False, False], "red_flags": [0, 0], "sc_periods": [0, 1],
                                      "vsc_periods": [0, 0]})}


def test_explorer_compares_with_grid_expectation_and_drops_retirements():
    rows = se.explorer_rows(toy_gold())
    assert 4 not in set(rows.driver_key)                            # the DNF is excluded
    out = se.explore(rows, 1, group_by="signature").set_index("strategy")
    assert set(out.index) == {"M-H", "S-M-S"}
    assert out.loc["S-M-S", "places_gained_vs_expected"] == pytest.approx(0.0)   # only car from slot 2: as expected
    assert out.loc["M-H", "n"] == 4 and bool(out.loc["M-H", "low_n"]) is True
    front = se.explore(rows, 1, grid_from=3, grid_to=3).set_index("strategy")
    assert list(front.index) == ["M-H"] and front.loc["M-H", "avg_grid"] == 3
    stops = se.explore(rows, 1, group_by="stops")
    assert set(stops.strategy) == {"1-stop", "2-stop"}


@needs_gold
def test_explorer_on_gold():
    from serving.warehouse import tables
    g = tables("fact_race_result", "dim_strategy", "dim_status", "dim_race", "dim_circuit")
    rows = se.explorer_rows(g)
    assert rows.status_category.isin(["FINISHED", "LAPPED"]).all() and not rows.is_wet_race.any()
    assert abs(rows.places_gained_vs_expected.mean()) < 0.5           # expectations are centred
    ck = g["dim_circuit"].set_index("circuit_id").circuit_key["bahrain"]
    out = se.explore(rows, ck, group_by="stops")
    assert out.n.sum() == len(rows[rows.circuit_key == ck])
    assert se.circuit_summary(rows, ck)["races"] >= 2


# ---------------------------------------------------------------- undercut / overcut
def battle_gold(undercut_works: bool, neutral_lap: int | None = None) -> dict[str, pd.DataFrame]:
    """Car 2 runs 1 s behind car 1. Car 2 pits on lap 10, car 1 on lap 12."""
    rows = []
    for lap in range(1, 21):
        p1, p2 = 1, 2
        if lap >= 12 and undercut_works:
            p1, p2 = 2, 1
        for d, pos, t in ((1, p1, 90.0), (2, p2, 90.0)):
            first = 1.0 if (d == 2 and lap == 1) else 0.0
            rows.append({"race_key": 1, "driver_key": d, "lap_number": lap, "circuit_key": 7, "position": pos,
                         "lap_time_ms": (t + first) * 1000,
                         "track_status_key": 3 if lap == neutral_lap else 0})
    return {"fact_lap": pd.DataFrame(rows),
            "fact_pit_stop": pd.DataFrame({"race_key": [1, 1], "driver_key": [2, 1], "lap_number": [10, 12]}),
            "dim_race": pd.DataFrame({"race_key": [1], "is_wet_race": [False]})}


def test_undercut_detected_and_scored():
    b = uc.battles(battle_gold(undercut_works=True))
    assert len(b) == 1
    r = b.iloc[0]
    assert r.kind == "undercut" and r.car_behind == 2 and bool(r.behind_won) and r.gap_before_s == pytest.approx(1.0)
    assert not uc.battles(battle_gold(undercut_works=False)).behind_won.iloc[0]
    rates = uc.success_rates(b, by_circuit=False)
    assert rates.success_rate.iloc[0] == 1.0


def test_undercut_ignores_battles_with_a_safety_car():
    assert uc.battles(battle_gold(True, neutral_lap=11)).empty


@needs_gold
def test_undercut_on_gold():
    from serving.warehouse import tables
    b = uc.battles(tables("fact_lap", "fact_pit_stop", "dim_race"))
    assert len(b) > 100 and set(b.kind) == {"undercut", "overcut"}
    assert (b.gap_before_s <= uc.GAP_S).all()
    assert ((b.second_stop_lap - b.first_stop_lap) <= uc.MAX_LAPS_APART).all()


# ---------------------------------------------------------------- SC-aware strategy
P = Params(laps=50, pit_loss=20.0, offset={"SOFT": 0.0, "MEDIUM": 0.4, "HARD": 0.8},
           slope={"SOFT": 0.10, "MEDIUM": 0.06, "HARD": 0.03}, quad={},
           max_stint={"SOFT": 25, "MEDIUM": 35, "HARD": 45})
RATIO = {"SC": 0.5, "VSC": 0.8}
HZ = {"rate_all": 1.0, "sc_share_all": 0.6, "start_frac": [0.1, 0.3, 0.5, 0.7], "laps": {"SC": [4], "VSC": [2]},
      "circuits": {1: {"rate": 1.0, "sc_share": 0.6}}}


def test_deployments_from_lap_status():
    rows = [{"race_key": 1, "driver_key": d, "lap_number": lap, "circuit_key": 1,
             "track_status_key": 3 if 10 <= lap <= 13 else (2 if lap == 30 else 0)}
            for d in (1, 2, 3) for lap in range(1, 51)]
    dep = sc_sim.deployments(pd.DataFrame(rows), pd.DataFrame({"race_key": [1], "scheduled_laps": [50],
                                                               "is_wet_race": [False]}))
    assert dep[["kind", "start_lap", "laps"]].values.tolist() == [["SC", 10, 4], ["VSC", 30, 1]]
    assert dep.start_frac.tolist() == [0.2, 0.6]


def test_plan_takes_the_cheap_stop_inside_the_window():
    plan = sc_sim.Plan(("MEDIUM", "HARD"), (25,))
    loss = {"GREEN": 20.0, "SC": 10.0, "VSC": 16.0}
    green, cheap0 = sc_sim.plan_time(P, plan, [], loss)
    sc_t, cheap1 = sc_sim.plan_time(P, plan, [(20, 23, "SC")], loss)
    assert cheap0 == 0 and cheap1 == 1 and sc_t < green
    far, cheap2 = sc_sim.plan_time(P, plan, [(5, 7, "SC")], loss)                # outside the window: ignored
    assert cheap2 == 0 and far == pytest.approx(green)
    rigid, _ = sc_sim.plan_time(P, plan, [(20, 23, "SC")], loss, adapt=False)
    assert rigid == pytest.approx(green)


def test_simulate_and_forced_safety_car():
    table, facts = sc_sim.simulate(P, HZ, RATIO, 1, n=300)
    assert table.p_fastest.sum() == pytest.approx(1.0) and 0 < facts["p_any_neutralisation"] < 1
    assert (table.mean_s <= table.green_only_s + 1e-9).all()                   # SCs can only help a flexible plan
    _, forced = sc_sim.simulate(P, HZ, RATIO, 1, n=200, forced=("SC", 20))
    assert forced["p_any_neutralisation"] == 1.0
    assert facts["p_1stop_best"] + facts["p_2stop_best"] == pytest.approx(1.0)


def test_pit_now_or_stay():
    worn = sc_sim.pit_now_or_stay(P, RATIO, lap=20, kind="SC", compound="SOFT", tyre_age=19)
    assert worn["decision"] == "pit now" and worn["saving_s"] > 0
    late = sc_sim.pit_now_or_stay(P, RATIO, lap=48, kind="SC", compound="HARD", tyre_age=20,
                                  used={"MEDIUM", "HARD"})
    assert late["decision"] == "stay out"                                      # 2 laps left, rule already met


@pytest.mark.skipif(not sc_sim.INPUTS_PATH.exists(), reason="run src/strategy/sc_sim.py first")
def test_inputs_file():
    d = sc_sim.load_inputs()
    assert 0.4 < d["pit_loss_ratio"]["SC"] < d["pit_loss_ratio"]["VSC"] < 1.0
    assert len(d["params"]) >= 15 and d["hazard"]["rate_all"] > 0
    p = sc_sim.params_from(d, "bahrain")
    assert p.laps > 40 and len(p.compounds()) == 3


# ---------------------------------------------------------------- podium what-if
needs_model = pytest.mark.skipif(not (GOLD.parent / "processed" / "race_driver_features.parquet").exists(),
                                 reason="features not built")


@needs_model
def test_what_if_reproduces_published_odds_and_moves_sensibly():
    from models import what_if as wi
    race = "2026_18_americas"
    w = wi.what_if(race, "hamilton", 15)
    pub = pd.read_csv(wi.ODDS_CSV).set_index(["race_id", "driver_id"]).p_podium.loc[race]
    assert np.allclose(w.set_index("driver_id").p_podium_before.reindex(pub.index), pub, atol=1e-3)
    ham = w[w.moved].iloc[0]
    assert ham.grid_after == 15 and ham.p_podium_after < ham.p_podium_before
    assert w.p_podium_after.sum() == pytest.approx(3.0, abs=0.05)
    assert sorted(w.grid_after) == list(range(1, len(w) + 1))
    cal = wi.calibration("podium")
    assert cal.n.sum() == len(pd.read_csv(wi.ODDS_CSV))
