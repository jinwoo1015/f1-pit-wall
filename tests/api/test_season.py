import pytest

from api import fanhub, season
from toy_fanhub import toy_fan_hub
from api.data import NotFound


def test_title_status():
    assert season.title_status(gap=60, rounds_left=2) == {"status": "decided", "gap": 60, "points_available": 50,
                                                          "rounds_left": 2}
    assert season.title_status(gap=50, rounds_left=2)["status"] == "open"     # level on points is still open
    assert season.title_status(gap=1, rounds_left=0)["status"] == "decided"
    assert season.title_status(gap=30, rounds_left=2, points_available=33)["points_available"] == 33
    assert season.title_status(gap=34, rounds_left=2, points_available=33)["status"] == "decided"


def test_seasons(g):
    assert season.seasons(g) == [2026, 2025]


def test_standings_and_tiles(g):
    s = season.season(g, 2026, toy_fan_hub())
    assert [d["driver_code"] for d in s["drivers"]] == ["ANT", "VER", "NOR", "RUS"]
    ant = s["drivers"][0]
    assert (ant["points"], ant["wins"], ant["podiums"], ant["poles"], ant["dnfs"], ant["team"]) == (50, 1, 2, 0, 0, "Mercedes")
    assert ant["avg_places_gained"] == 1.5
    assert s["drivers"][3]["dnfs"] == 1
    assert [(c["constructor_name"], c["points"]) for c in s["constructors"]] == [("Mercedes", 68), ("Red Bull", 48), ("McLaren", 27)]
    t = s["tiles"]
    assert t["driver_leader"] == {"name": "Andrea Kimi Antonelli", "team": "Mercedes", "points": 50, "gap": 2,
                                  "second": "Max Verstappen"}
    assert t["constructor_leader"]["gap"] == 20
    assert t["title"] == {"status": "open", "gap": 2, "points_available": 25, "rounds_left": 1}   # hub calendar: 3 rounds, 2 run
    assert t["so_far"] == {"races": 2, "safety_cars": 2, "wet_races": 1}


def test_points_race(g):
    pr = season.season(g, 2026, toy_fan_hub())["points_race"]
    assert pr["rounds"] == [1, 2]
    assert pr["drivers"][0] == {"name": "ANT", "team": "Mercedes", "cumulative": [25, 50]}
    assert pr["constructors"][0] == {"name": "Mercedes", "team": "Mercedes", "cumulative": [25, 68]}


def test_winners(g):
    assert season.season(g, 2026, toy_fan_hub())["winners"] == [
        {"round": 1, "race_name": "Italian Grand Prix", "driver_code": "VER", "team": "Red Bull", "grid": 1},
        {"round": 2, "race_name": "British Grand Prix", "driver_code": "ANT", "team": "Mercedes", "grid": 2}]


def test_hero_facts_and_h2h(g):
    s = season.season(g, 2026, toy_fan_hub())
    assert s["rounds_total"] == 3
    assert s["hero"] == {"headline": "Andrea Kimi Antonelli leads Max Verstappen by 2 points",
                         "pill": "Andrea Kimi Antonelli leads Max Verstappen by 2 points with 25 still to win"}
    assert len(s["facts"]) == 9 and s["h2h"][0]["team"] == "mercedes" and "insights" not in s
    assert s["points_race"]["lead"] == {"drivers": "Andrea Kimi Antonelli leads Max Verstappen by 2 points",
                                        "constructors": "Mercedes leads Red Bull by 20 points"}


def test_finished_season_points_sentence_says_beat(g):
    hub = toy_fan_hub()
    hub["season"]["year"] = 2027             # 2026 is no longer live, so its 3-round calendar comes from SEASON_ROUNDS
    s = season.season(g, 2026, hub)
    assert s["rounds_total"] == 24 and "leads" in s["points_race"]["lead"]["drivers"]
    hub["season"]["year"], hub["season"]["rounds"] = 2026, 2       # live season with every round run
    s = season.season(g, 2026, hub)
    assert s["points_race"]["lead"]["drivers"] == "Andrea Kimi Antonelli beat Max Verstappen by 2 points"
    assert s["hero"]["headline"] == "Andrea Kimi Antonelli won the 2026 title"


def test_totals_match_fan_hub_standings(g):
    s = season.season(g, 2026, toy_fan_hub())
    want = toy_fan_hub()["standings"]["2026"]
    assert {d["driver_code"]: d["points"] for d in s["drivers"]} == {c: p for c, p, _ in want["driver"]}
    ids = g["dim_constructor"].set_index("constructor_name").constructor_id
    assert {ids[c["constructor_name"]]: c["points"] for c in s["constructors"]} == {c: p for c, p, _ in want["constructor"]}


def test_unknown_season(g):
    with pytest.raises(NotFound):
        season.season(g, 1999, toy_fan_hub())
