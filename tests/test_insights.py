"""Tests for the insight analytics (pace, era, teammates, archetypes, safety-car luck, race craft, sprints) and the
extra ingestion (fetch plan, extension parsing, freshness). Synthetic gold checks the logic; real data checks the
pipeline runs end to end when it is present."""
from __future__ import annotations

import json

import numpy as np
import pandas as pd
import pytest

from analytics import archetypes, era, pace, racecraft, sc_luck, sprint, teammates
from gold.build_gold import GOLD

needs_gold = pytest.mark.skipif(not (GOLD / "fact_lap.csv").exists(), reason="run src/gold/build_gold.py first")


def toy_gold(n_races: int = 2, laps: int = 20, step_team_from: int | None = None) -> dict[str, pd.DataFrame]:
    """Three teams x two drivers. Teams 1 and 3 are 1% faster than team 2; driver 1 is 0.2 s/lap faster than driver 2.
    Every car runs the same fuel-burn curve, so lap-normalised pace isolates the car/driver offsets."""
    laps_rows, res_rows = [], []
    cars = {1: (1, 0.0), 2: (1, 200.0), 3: (2, 0.0), 4: (2, 0.0), 5: (3, 0.0), 6: (3, 0.0)}   # driver: (team, ms)
    for r in range(1, n_races + 1):
        team2 = 1.01 if (step_team_from is None or r < step_team_from) else 0.99
        for d, (t, extra) in cars.items():
            for ln in range(1, laps + 1):
                base = 90_000 - 50 * ln                                         # fuel burn
                ms = base * (team2 if t == 2 else 1.0) + extra
                laps_rows.append(dict(race_key=r, driver_key=d, lap_number=ln, circuit_key=1, constructor_key=t,
                                      compound_key=2, track_status_key=0, lap_time_ms=ms, position=d, tyre_age=ln,
                                      is_pit_in=False, is_pit_out=False))
            res_rows.append(dict(race_key=r, driver_key=d, circuit_key=1, constructor_key=t, status_key=1,
                                 strategy_key=1, grid=d, quali_position=d, finish_position=d, points=0.0,
                                 laps_completed=laps, pit_stop_count=1))
    return {"fact_lap": pd.DataFrame(laps_rows), "fact_race_result": pd.DataFrame(res_rows),
            "dim_race": pd.DataFrame({"race_key": range(1, n_races + 1), "race_id": [f"r{i}" for i in range(1, n_races + 1)],
                                      "season_year": 2026, "round": range(1, n_races + 1), "is_wet_race": False,
                                      "sc_periods": 0, "vsc_periods": 0}),
            "dim_status": pd.DataFrame({"status_key": [1, 2], "status_text": ["Finished", "Retired"],
                                        "status_category": ["FINISHED", "DNF"]}),
            "dim_driver": pd.DataFrame({"driver_key": range(1, 7), "driver_id": list("abcdef")}),
            "dim_circuit": pd.DataFrame({"circuit_key": [1], "circuit_id": ["x"], "circuit_name": ["X"]}),
            "dim_constructor": pd.DataFrame({"constructor_key": [1, 2, 3], "constructor_id": ["t1", "t2", "t3"]})}


# ---------------------------------------------------------------- pace + era
def test_lap_normalised_pace_removes_fuel_and_ranks_teams():
    g = toy_gold()
    cl = pace.clean_laps(g)
    assert (cl.lap_number > 1).all()
    tp = pace.team_race_pace(cl)
    gap = tp.set_index(["race_key", "constructor_key"]).gap_best_pct
    assert gap.loc[(1, 3)] == 0 and gap.loc[(1, 2)] == pytest.approx(1.0, abs=0.05)
    assert 0 < gap.loc[(1, 1)] < 0.25                   # team 1 pools its slower second driver
    per_race, per_season = era.field_spread(tp)
    assert per_season.best_to_worst_pct.iat[0] == pytest.approx(1.0, abs=0.05)


def test_pit_neutral_and_wet_laps_are_not_clean():
    g = toy_gold()
    g["fact_lap"].loc[g["fact_lap"].lap_number == 5, "track_status_key"] = 3
    g["fact_lap"].loc[g["fact_lap"].lap_number == 6, "is_pit_in"] = True
    g["dim_race"].loc[g["dim_race"].race_key == 2, "is_wet_race"] = True
    cl = pace.clean_laps(g)
    assert not cl.lap_number.isin([5, 6]).any() and set(cl.race_key) == {1}


def test_development_step_found_at_the_right_round():
    g = toy_gold(n_races=10, step_team_from=6)
    steps = era.development_steps(pace.team_race_pace(pace.clean_laps(g)))
    s = steps.set_index("constructor_key")
    # team 2 goes from 1% slower to 1% faster: relative to the field that is a big negative step from round 6
    assert s.loc[2, "from_round"] == 6 and s.loc[2, "step_pct"] < -0.9 and s.loc[2, "p_value"] < 0.05


# ---------------------------------------------------------------- teammates
def test_teammate_pace_gap_and_reliability_split():
    g = toy_gold(n_races=3)
    res = g["fact_race_result"]
    res.loc[(res.race_key == 3) & (res.driver_key == 1), ["status_key", "finish_position"]] = [2, 4]
    h = teammates.head_to_head(g).set_index("constructor_key")
    t1 = h.loc[1]
    assert t1.races == 3 and t1.quali_a == 3                  # driver 1 always out-qualifies driver 2
    assert t1.race_n == 2 and t1.race_a == 2                  # race 3 has a retirement: not counted either way
    assert t1.dnf_a == 1 and t1.pace_gap_ms == pytest.approx(-200, abs=1)


def test_dnf_ledger_prices_position_held():
    g = toy_gold(n_races=1)
    lap, res = g["fact_lap"], g["fact_race_result"]
    g["fact_lap"] = lap[~((lap.driver_key == 3) & (lap.lap_number > 12))]          # car 3 stops after lap 12 in P3
    res.loc[res.driver_key == 3, "status_key"] = 2
    d = teammates.dnf_ledger(g)
    assert len(d) == 1 and d.last_lap.iat[0] == 12 and d.position_held.iat[0] == 3 and d.points_in_hand.iat[0] == 15
    assert d.cause.iat[0] == "unspecified"


# ---------------------------------------------------------------- archetypes
def test_overtakes_count_on_track_passes_only():
    rows = []
    for ln, (p1, p2, pit) in enumerate([(1, 2, False), (1, 2, False), (2, 1, False), (1, 2, True), (2, 1, False)], 1):
        rows += [dict(race_key=1, driver_key=1, lap_number=ln, position=p1, track_status_key=0, is_pit_in=pit,
                      is_pit_out=False),
                 dict(race_key=1, driver_key=2, lap_number=ln, position=p2, track_status_key=0, is_pit_in=False,
                      is_pit_out=False)]
    ov = archetypes.overtakes(pd.DataFrame(rows))
    assert ov.passes.iat[0] == 1                       # lap 3 is a clean pass; the swaps around the pit lap are not


def test_archetype_labels_name_the_distinctive_traits():
    t = pd.DataFrame({"circuit_id": list("abcdef"), "track_position": [0.9, 0.9, 0.9, 0.5, 0.5, 0.5],
                      "overtakes_per_10": [1, 1, 1, 9, 9, 9], "pit_loss_s": [22] * 6, "degradation": [0.03] * 6,
                      "neutralisations": [1.0] * 6, "stops": [1.5] * 6})
    t[["pit_loss_s", "degradation", "neutralisations", "stops"]] += np.random.default_rng(0).normal(0, 1e-3, (6, 4))
    c = archetypes.cluster(t, k=2).set_index("circuit_id")
    assert c.loc["a", "archetype"] != c.loc["d", "archetype"]
    assert "processional" in c.loc["a", "archetype_label"] and "overtaking-friendly" in c.loc["d", "archetype_label"]


# ---------------------------------------------------------------- safety-car luck
def test_sc_luck_free_stop_and_caught_out():
    g = toy_gold(n_races=1)
    g["fact_lap"].loc[g["fact_lap"].lap_number.between(10, 12), "track_status_key"] = 3
    g["fact_pit_stop"] = pd.DataFrame({"race_key": [1, 1], "driver_key": [1, 2], "circuit_key": [1, 1],
                                       "constructor_key": [1, 1], "lap_number": [11, 8]})
    inputs = {"params": {"x": {"pit_loss": 20.0}}, "pit_loss_ratio": {"SC": 0.7, "VSC": 0.8}}
    dep = sc_luck.deployments(g["fact_lap"])
    assert dep[["start_lap", "end_lap", "kind"]].values.tolist() == [[10, 12, "SC"]]
    ev = sc_luck.events(g, inputs).set_index("driver_key")
    assert ev.loc[1, "event"] == "free_stop" and ev.loc[1, "seconds"] == pytest.approx(6.0)
    assert ev.loc[2, "event"] == "caught_out" and ev.loc[2, "seconds"] == pytest.approx(-6.0)
    led = sc_luck.ledger(ev.reset_index(), g["dim_race"])
    assert led.vs_field_seconds.sum() == pytest.approx(0.0)


# ---------------------------------------------------------------- race craft
def test_sunday_delta_positive_for_car_faster_in_race_than_quali():
    g = toy_gold()
    res = g["fact_race_result"]
    res.loc[res.driver_key == 1, "quali_position"] = 4            # fastest car in the race, qualified last
    res.loc[res.driver_key == 4, "quali_position"] = 1
    per_race, summary = racecraft.drivers(g)
    s = summary.set_index("driver_key").mean_delta
    assert s.loc[1] == pytest.approx(3.0) and s.loc[4] < 0


# ---------------------------------------------------------------- sprint
def test_sprint_signal_and_compare():
    g = toy_gold(n_races=4)
    weekends = pd.DataFrame({"race_id": ["r1", "r2", "r3", "r4"], "has_sprint": [True, False, True, False]})
    eff = sprint.weekend_effects(g, weekends)
    cmp_ = sprint.compare(eff).set_index("metric")
    assert cmp_.loc["grid_finish_rho", "n_sprint"] == 2 and cmp_.loc["grid_finish_rho", "within_circuit_circuits"] == 1
    sr = pd.DataFrame({"race_id": ["r1"] * 4, "driver_id": list("abcd"), "finish_position": [4, 3, 2, 1]})
    sig = sprint.sprint_signal(g, sr)
    assert sig.rho_grid.iat[0] == pytest.approx(1.0) and sig.rho_sprint.iat[0] == pytest.approx(-1.0)
    assert not sig.sprint_better.iat[0]


# ---------------------------------------------------------------- extra ingestion
def _bronze_file(path, data, accessed="2026-11-30T00:00:00+00:00"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"_meta": {"accessed_at": accessed}, "data": data}), encoding="utf-8")


def toy_bronze(root):
    b = root / "bronze"
    j = b / "source=jolpica" / "season=2026"
    races = [{"round": "1", "date": "2026-03-08", "raceName": "A GP", "Circuit": {"circuitId": "x"},
              "Sprint": {"date": "2026-03-07"}},
             {"round": "2", "date": "2026-03-15", "raceName": "B GP", "Circuit": {"circuitId": "y"}},
             {"round": "3", "date": "2099-01-01", "raceName": "C GP", "Circuit": {"circuitId": "z"}}]
    _bronze_file(j / "races_offset00000.json", {"MRData": {"total": "3", "RaceTable": {"Races": races}}})
    for rnd in (1, 2):
        _bronze_file(j / f"round={rnd:02d}" / "results_offset00000.json", {"MRData": {"RaceTable": {"Races": []}}})
        _bronze_file(b / "source=openf1" / "season=2026" / f"round={rnd:02d}" / "sessions.json",
                     [{"session_key": 100 + rnd, "date_start": races[rnd - 1]["date"] + "T05:00:00+00:00"}])
    sprint_res = [{"position": "1", "positionText": "1", "points": "8", "grid": "2", "laps": "19", "status": "Finished",
                   "Driver": {"driverId": "a"}, "Constructor": {"constructorId": "t1"}, "Time": {"millis": "1800000"}},
                  {"position": "2", "positionText": "R", "points": "0", "grid": "1", "laps": "3", "status": "Retired",
                   "Driver": {"driverId": "b"}, "Constructor": {"constructorId": "t1"}}]
    _bronze_file(j / "round=01" / "sprint_offset00000.json",
                 {"MRData": {"total": "2", "RaceTable": {"Races": [{"SprintResults": sprint_res}]}}})
    stand = {"MRData": {"total": "2", "StandingsTable": {"StandingsLists": [{"round": "2", "DriverStandings": [
        {"position": "1", "points": "33", "wins": "1", "Driver": {"driverId": "a"}},
        {"position": "2", "points": "18", "wins": "0", "Driver": {"driverId": "b"}}]}]}}}
    _bronze_file(j / "driverstandings_offset00000.json", stand, "2026-11-01T00:00:00+00:00")
    _bronze_file(b / "source=openf1" / "season=2026" / "round=02" / "laps.json",
                 [{"driver_number": 7, "lap_number": 2, "duration_sector_1": 30.123, "duration_sector_2": None,
                   "duration_sector_3": 25.0, "i1_speed": 280, "i2_speed": None, "st_speed": 320.5}])
    silver = root / "silver"
    silver.mkdir()
    pd.DataFrame({"race_id": ["2026_01_x", "2026_01_x", "2026_02_y", "2026_02_y"], "driver_id": ["a", "b", "a", "b"],
                  "constructor_id": ["t1"] * 4, "car_number": [7, 8, 7, 8], "points": [0.0, 0.0, 25.0, 18.0]}
                 ).to_csv(silver / "result.csv", index=False)
    pd.DataFrame({"race_id": ["2026_01_x", "2026_02_y"], "season_year": [2026, 2026], "round": [1, 2]}
                 ).to_csv(silver / "race.csv", index=False)
    return b, silver


def test_fetch_plan_is_append_only(tmp_path):
    from ingest import fetch_extras as fe
    b, _ = toy_bronze(tmp_path)
    jobs = fe.plan(b, [2026], fe.WHAT)
    assert ("sprint", 2026, 1) not in jobs                      # already in bronze
    assert ("laps", 2026, 1) in jobs and ("laps", 2026, 2) not in jobs
    assert ("standings", 2026, None) in jobs                      # latest season: refreshed
    assert all(r != 3 for _, _, r in jobs)                        # no results yet: never fetched ahead of the core pull
    assert fe.race_session_key(b, 2026, 2, pd.Timestamp("2026-03-15").date()) == 102
    fe.archive_snapshot(b, 2026, ("driverstandings",))
    moved = tmp_path / "bronze_history" / "retrieved=2026-11-01" / "source=jolpica" / "season=2026"
    assert (moved / "driverstandings_offset00000.json").exists()


def test_parse_extras_tables_and_points_check(tmp_path):
    from ingest import parse_extras as pe
    b, silver = toy_bronze(tmp_path)
    f = pe.parse(b, silver)
    rw = f["race_weekend"].set_index("race_id")
    assert bool(rw.loc["2026_01_x", "has_sprint"]) and not bool(rw.loc["2026_02_y", "has_sprint"])
    sp = f["sprint_result"].set_index("driver_id")
    assert sp.loc["a", "points"] == 8 and pd.isna(sp.loc["b", "finish_position"]) and pd.isna(sp.loc["b", "sprint_time_ms"])
    ld = f["lap_detail"].iloc[0]
    assert ld.driver_id == "a" and ld.sector_1_ms == 30123 and pd.isna(ld.sector_2_ms) and ld.speed_trap_kph == 320.5
    pc = f["points_check"].set_index("entity_id")
    assert pc.loc["a", "derived_points"] == 33 and pc.loc["a", "difference"] == 0      # 25 race + 8 sprint
    assert pc.loc["b", "difference"] == 0
    assert list(f["sprint_result"].columns) == pe.COLUMNS["sprint_result"]


def test_freshness_report(tmp_path):
    from datetime import date

    from ingest import freshness
    b, _ = toy_bronze(tmp_path)
    rows = freshness.scan(b)
    j = next(r for r in rows if r["source"] == "jolpica")
    assert j["rounds"] == [1, 2] and j["last"].startswith("2026-11-30")
    md = freshness.render(rows, b, date(2026, 11, 30))
    assert "2026 (in progress: 1 round(s) still to run)" in md and "C GP" in md


# ---------------------------------------------------------------- sprint points in the standings features
def test_sprint_points_enter_cumulative_points_only_after_the_weekend():
    from features.build_features import driver_form
    df = pd.DataFrame({"driver_id": ["a"] * 3, "race_seq": [1, 2, 3], "season_year": 2026, "points": [10.0, 0, 0],
                       "sprint_points": [0.0, 8.0, 0.0], "finish_position": 1, "finish_pct": 0.0, "podium": 1,
                       "points_finish": 1, "dnf": 0, "grid": 1, "pos_gained": 0, "q_pos": 1})
    df["season_points"] = df.points + df.sprint_points
    cum = driver_form(df).drv_cum_points.tolist()
    assert cum == [0, 10, 18]       # the round-2 sprint is not in round 2's own feature, only from round 3


# ---------------------------------------------------------------- real data
@needs_gold
def test_insight_modules_run_on_gold():
    from gold.build_gold import GOLD_TABLES
    from serving.warehouse import tables
    g = tables(*GOLD_TABLES)
    e = era.run(g)
    assert set(e["spread_season"].season_year) == set(g["dim_race"].season_year)
    assert (e["team_pace"].gap_best_pct >= 0).all()
    h = teammates.head_to_head(g)
    assert (h.quali_a <= h.quali_n).all() and (h.race_a <= h.race_n).all()
    assert (teammates.dnf_ledger(g).points_in_hand >= 0).all()
