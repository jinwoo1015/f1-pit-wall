"""Tests for src/serving/fan_hub.py: next race, points still available and the form estimate, on hand-made data."""
from __future__ import annotations

import json

import pandas as pd
import pytest

from serving import fan_hub as fh

CAL = [dict(round=r, name=f"R{r} GP", circuit_id=c, circuit_name=c, date=d, has_sprint=s,
            race_id=f"2026_{r:02d}_{c}")
       for r, c, d, s in [(1, "bahrain", "2026-03-01", False), (2, "shanghai", "2026-03-15", True),
                          (3, "yas_marina", "2026-12-06", False)]]


def test_calendar_reads_the_jolpica_file(tmp_path):
    races = [{"round": "1", "raceName": "Bahrain Grand Prix", "date": "2026-03-01",
              "Circuit": {"circuitId": "bahrain", "circuitName": "Bahrain International Circuit"}},
             {"round": "2", "raceName": "Chinese Grand Prix", "date": "2026-03-15", "Sprint": {"date": "2026-03-14"},
              "Circuit": {"circuitId": "shanghai", "circuitName": "Shanghai International Circuit"}}]
    path = tmp_path / "source=jolpica" / "season=2026" / "races_offset00000.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"_meta": {}, "data": {"MRData": {"RaceTable": {"Races": races}}}}))
    cal = fh.calendar(2026, tmp_path)
    assert [c["race_id"] for c in cal] == ["2026_01_bahrain", "2026_02_shanghai"]
    assert [c["has_sprint"] for c in cal] == [False, True]


def test_next_race_is_the_first_round_without_a_result():
    assert fh.next_race(CAL, {"2026_01_bahrain"})["round"] == 2
    assert fh.next_race(CAL, {"2026_01_bahrain", "2026_02_shanghai"})["circuit_id"] == "yas_marina"
    assert fh.next_race(CAL, {c["race_id"] for c in CAL}) is None             # season complete


def test_points_left_counts_remaining_races_and_sprints():
    assert fh.points_left(CAL, {"2026_01_bahrain"}) == 25 + 8 + 25
    assert fh.points_left(CAL, {"2026_01_bahrain", "2026_02_shanghai"}) == 25
    assert fh.points_left(CAL, {c["race_id"] for c in CAL}) == 0


def test_title_is_decided_only_when_the_gap_exceeds_the_points_left():
    # the page's rule, stated here so the template and the payload agree: decided when gap > points_left
    left = fh.points_left(CAL, {"2026_01_bahrain", "2026_02_shanghai"})
    assert 30 > left and not 20 > left


@pytest.fixture
def form():
    races = pd.DataFrame({"race_id": ["a", "b", "c"], "race_date": ["2026-01-01", "2026-02-01", "2026-03-01"],
                          "circuit_id": ["x", "y", "z"]})
    rows = []
    for rid in "abc":
        for pos, (d, t) in enumerate([("AAA", "t1"), ("BBB", "t2"), ("CCC", "t3"), ("DDD", "t4")], start=1):
            rows.append(dict(race_id=rid, driver_code=d, constructor_id=t, finish_position=pos, is_dnf=False))
    return pd.DataFrame(rows), races


def test_form_estimate_ranks_form_and_respects_the_cap(form):
    res, races = form
    est = fh.form_estimate(res, races, ["AAA", "BBB", "CCC", "DDD"], "z")
    assert sum(e["p_win"] for e in est) == pytest.approx(1, abs=1e-3)
    assert sum(e["p_podium"] for e in est) <= 3 + 1e-9                        # capped drivers give up the excess
    assert max(e["p_podium"] for e in est) <= 0.85
    by = {e["d"]: e for e in est}
    assert [e["p_podium"] for e in est] == sorted((e["p_podium"] for e in est), reverse=True)
    assert by["AAA"]["p_win"] > by["BBB"]["p_win"]                              # the consistent winner leads
    assert by["DDD"]["p_podium"] < by["CCC"]["p_podium"]                        # never on the podium


def test_a_podium_regular_without_a_win_keeps_a_real_win_chance(form):
    res, races = form
    est = {e["d"]: e for e in fh.form_estimate(res, races, ["AAA", "BBB", "CCC", "DDD"], "z")}
    assert est["BBB"]["p_win"] >= 0.10                                          # on the podium every race, no win
    assert est["BBB"]["p_win"] > 2 * est["DDD"]["p_win"]
    assert all(e["p_win"] <= e["p_podium"] for e in est.values())


def test_podium_chances_sum_to_three_on_a_full_field():
    races = pd.DataFrame({"race_id": list("abcdefgh"), "race_date": [f"2026-0{i}-01" for i in range(1, 9)],
                          "circuit_id": list("abcdefgh")})
    codes = [f"D{i:02d}" for i in range(20)]
    rows = [dict(race_id=rid, driver_code=codes[(k + j) % 20], constructor_id="t", finish_position=j + 1,
                 is_dnf=False) for k, rid in enumerate("abcdefgh") for j in range(20)]
    est = fh.form_estimate(pd.DataFrame(rows), races, codes, "z")
    assert sum(e["p_podium"] for e in est) == pytest.approx(3, abs=1e-3)


def test_form_estimate_rewards_earlier_podiums_at_the_circuit(form):
    res, races = form
    res = res.copy()
    res.loc[(res.race_id == "a") & (res.driver_code == "DDD"), "finish_position"] = 1
    res.loc[(res.race_id == "a") & (res.driver_code == "AAA"), "finish_position"] = 4
    plain = {e["d"]: e["p_podium"] for e in fh.form_estimate(res, races, ["AAA", "BBB", "CCC", "DDD"], "y")}
    here = {e["d"]: e["p_podium"] for e in fh.form_estimate(res, races, ["AAA", "BBB", "CCC", "DDD"], "x")}
    assert here["DDD"] > plain["DDD"]


def test_a_retirement_is_not_a_podium(form):
    res, races = form
    res = res.copy()
    res.loc[res.driver_code == "AAA", "is_dnf"] = True
    est = {e["d"]: e for e in fh.form_estimate(res, races, ["AAA", "BBB", "CCC", "DDD"], "z")}
    assert est["AAA"]["p_podium"] < est["BBB"]["p_podium"]
    assert est["AAA"]["p_podium"] == est["DDD"]["p_podium"]                     # counts like finishing off the podium
