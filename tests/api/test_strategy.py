import pytest

from api import strategy
from api.data import NotFound


def test_circuits(g):
    assert strategy.circuits(g) == [
        {"circuit_id": "monza", "circuit_name": "Autodromo Nazionale di Monza", "country": "Italy", "races": 1},
        {"circuit_id": "silverstone", "circuit_name": "Silverstone Circuit", "country": "UK", "races": 2}]


def test_weather_and_pit_window(g):
    s = strategy.strategy(g, "silverstone")
    assert s["circuit"] == {"circuit_id": "silverstone", "circuit_name": "Silverstone Circuit", "country": "UK"}
    assert s["weather"] == {"races": 2, "wet_races": 1, "air_c": [15.0, 20.0], "track_c": [22.0, 30.0],
                            "safety_cars": 3, "vscs": 0, "stops": 4, "stops_under_neutralisation_share": 0.5,
                            "sentence": "Track 22 to 30°C; 3 safety cars and 0 VSCs in 2 races.",
                            "rain": {"figure": "50%", "sentence": "of races here were wet"}}
    assert s["pit_window"] == {"median_lap": 4.5, "p25": 4.25, "p75": 4.75}          # dry races only
    wet = strategy.strategy(g, "silverstone", include_wet=True)
    assert wet["pit_window"] == {"median_lap": 5.0, "p25": 4.75, "p75": 5.25}


def test_tyres_dry_and_wet(g):
    dry = strategy.strategy(g, "silverstone")["tyres"]
    assert dry["laps"] == list(range(1, 11))
    assert list(dry["series"]) == ["SOFT", "MEDIUM", "HARD"]
    assert (dry["series"]["SOFT"][0], dry["series"]["MEDIUM"][0], dry["series"]["HARD"][0]) == (0.25, 0.75, 0.0)
    assert (dry["series"]["MEDIUM"][9], dry["series"]["HARD"][9]) == (0.75, 0.25)
    assert dry["sentence"] == "Most cars start on mediums."
    wet = strategy.strategy(g, "silverstone", include_wet=True)["tyres"]
    assert wet["series"]["INTERMEDIATE"][0] == 0.5


def test_plans_flag_small_groups(g):
    plans = strategy.strategy(g, "silverstone")["plans"]
    assert sorted((p["strategy"], p["n"]) for p in plans) == [("1-stop", 2), ("2-stop", 1), ("no stop", 1)]
    assert all(p["low_n"] for p in plans)
    assert strategy.strategy(g, "silverstone")["plans_sentence"] is None      # every group too small to trust


def test_plans_sentence_picks_most_places(g, monkeypatch):
    from analytics import strategy_explorer as se
    monkeypatch.setattr(se, "MIN_N", 1)
    s = strategy.strategy(g, "silverstone")
    best = max(s["plans"], key=lambda p: p["places_gained_vs_expected"])
    assert "gained the most places here" in s["plans_sentence"] or "lost the fewest" in s["plans_sentence"]


def test_unknown_circuit(g):
    with pytest.raises(NotFound):
        strategy.strategy(g, "nowhere")


def test_plain_answer_silverstone(g):
    from api import fanhub
    s = strategy.strategy(g, "silverstone", hub=fanhub.load())
    assert s["hero"]["sentence"] == "Silverstone: start on Mediums, stop once around lap 20, then Hards to the end."
    assert "rain" not in {c["kind"] for c in s["hero"]["chips"]}          # the rain card carries it once
    assert s["weather"]["rain"] == {"figure": "50%", "sentence": "of races here were wet"}
    assert [p["share"] for p in s["sim"]["plans"]] == [0.8, 0.2]
    assert s["sim"]["extra_stop_s"] == 6 and s["sim"]["runs"] == 1000
    assert [b["kind"] for b in s["pit_battles"]] == ["Pit first", "Stay out"]
    assert [b["range"] for b in s["pit_battles"]] == ["30%–80%", "7%–59%"]
    assert s["pit_answer"] == {"figure": "Pit first 60% · Stay out 25%",
                               "sentence": "How often pitting first or staying out won the place from a rival here."}
    assert s["sim"]["plans"][0]["share_sentence"] == "Fastest in 80% of our simulated races, safety cars included."


def test_plain_answer_without_sims(g):
    from api import fanhub
    s = strategy.strategy(g, "monza", hub=fanhub.load())
    assert s["hero"]["sentence"] == "Autodromo Nazionale di Monza: usually a one-stop."
    assert s["sim"] is None and s["pit_battles"] == [] and s["pit_answer"] is None
    assert "hero" not in strategy.strategy(g, "monza")


def test_strategy_works_without_the_fan_hub(client, monkeypatch):
    from api import data, fanhub

    def down():
        raise data.Unavailable("Fan Hub data isn't available right now")
    monkeypatch.setattr(fanhub, "load", down)
    r = client.get("/api/strategy/silverstone")
    assert r.status_code == 200 and "hero" not in r.json() and r.json()["plans"]
