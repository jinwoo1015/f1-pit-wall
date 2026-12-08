from api import facts
from toy_fanhub import toy_fan_hub

KEYS = {"id", "figure", "sentence", "colour", "chart", "detail"}


def cards():
    return {c["id"]: c for c in facts.season_facts(toy_fan_hub(), 2026)}


def test_every_card_has_the_keys():
    c = cards()
    assert list(c) == ["pole", "winners", "drive", "sunday", "scluck", "reliability", "pit_first", "overtake", "safety_cars"]
    for card in c.values():
        assert set(card) == KEYS and set(card["chart"]) == {"kind", "rows"} and set(card["detail"]) == {"head", "rows"}


def test_pole_and_winners():
    c = cards()
    assert c["pole"]["figure"] == "1 of 2"      # Monza won from P1; Silverstone won from P2
    assert c["pole"]["chart"]["rows"] == [{"label": "Italian: VER from P1", "on": True},
                                          {"label": "British: ANT from P2", "on": False}]
    assert c["winners"]["figure"] == "2" and c["winners"]["sentence"] == "different winners in 2026. Verstappen won the most."
    assert c["winners"]["colour"] == "red_bull"


def test_drive_uses_classified_finishers():
    d = cards()["drive"]
    assert d["figure"] == "+2" and d["sentence"] == "places in one race: Andrea Kimi Antonelli, Italian. Drive of the year."
    assert d["chart"]["rows"][0] == {"from": 4, "to": 2}


def test_sunday_ignores_drivers_with_few_races():
    s = cards()["sunday"]
    assert s["figure"] == "+0.8" and s["colour"] == "mercedes"
    assert s["chart"]["rows"] == [{"label": "Antonelli", "value": 0.8, "team": "mercedes"}]


def test_scluck_and_reliability():
    c = cards()
    assert c["scluck"]["figure"] == "12s"
    assert c["scluck"]["sentence"] == "saved by lucky safety-car timing: Andrea Kimi Antonelli. Unluckiest: George Russell."
    assert [r["value"] for r in c["scluck"]["chart"]["rows"]] == [12, -8]
    assert c["reliability"]["figure"] == "25%" and c["reliability"]["colour"] == "mercedes"
    assert c["reliability"]["sentence"] == "of Mercedes starts ended in a retirement, the worst of 2026."


def test_pit_first_overtake_and_safety_cars():
    c = cards()
    assert c["pit_first"]["figure"] == "60% vs 25%"
    assert c["pit_first"]["detail"]["rows"][1] == ["Silverstone", "Stay out", 8, 2, "25%", "7%–59%"]
    assert c["overtake"]["figure"] == "Autodromo Nazionale di Monza"
    assert c["overtake"]["sentence"] == "is the hardest place to overtake. Silverstone is the easiest."
    assert c["safety_cars"]["figure"] == "3"
    assert c["safety_cars"]["chart"]["rows"][1] == {"label": "British", "sc": 2, "vsc": 0}


def test_missing_data_leaves_the_card_out():
    hub = toy_fan_hub()
    hub["sunday"] = []
    assert "sunday" not in {c["id"] for c in facts.season_facts(hub, 2026)}


def test_teammates_sentence():
    t = facts.teammates(toy_fan_hub(), 2026)
    assert t[0]["sentence"] == "Antonelli is 0.20s a lap faster" and t[0]["team_name"] == "Mercedes"
    hub = toy_fan_hub()
    hub["h2h"][0]["gap"] = 0
    assert facts.teammates(hub, 2026)[0]["sentence"] == "Level on pace"
    hub["h2h"][0]["gap"] = -0.004          # would print as 0.00s
    assert facts.teammates(hub, 2026)[0]["sentence"] == "Level on pace"


def test_versus():
    v = facts.versus(toy_fan_hub(), 2026, "ANT", "VER")
    assert v["score"] == [1, 1]
    assert v["bars"] == [{"label": "Points", "a": 50, "b": 48}, {"label": "Wins", "a": 1, "b": 1},
                         {"label": "Podiums", "a": 2, "b": 2}, {"label": "Average finish", "a": 1.5, "b": 2.0},
                         {"label": "Retirements", "a": 0, "b": 0}]
    assert v["strip"] == [{"round": 1, "name": "Italian", "a": 2, "b": 1}, {"round": 2, "name": "British", "a": 1, "b": 3}]
    assert facts.versus(toy_fan_hub(), 2026, "RUS", "NOR")["strip"][0] == {"round": 1, "name": "Italian", "a": None, "b": 3}


def test_h2h_endpoint(client):
    assert client.get("/api/h2h/2026?a=ANT&b=VER").json()["score"] == [1, 1]
    r = client.get("/api/h2h/2026?a=ANT&b=XXX")
    assert r.status_code == 404 and "ANT, NOR, RUS, VER" in r.json()["detail"]


def test_versus_counts_a_retirement_by_classification():
    hub = toy_fan_hub()
    # Monza: RUS retired and is classified P4 behind NOR P3; Silverstone: RUS P2 ahead of NOR P4
    assert facts.versus(hub, 2026, "RUS", "NOR")["score"] == [1, 1]


def test_scluck_leaves_out_drivers_with_few_stops():
    card = next(c for c in facts.season_facts(toy_fan_hub(), 2026) if c["id"] == "scluck")
    assert "Lando Norris" not in [r[0] for r in card["detail"]["rows"]]


def test_teammates_need_five_races_together():
    hub = toy_fan_hub()
    hub["h2h"].append({"y": 2026, "t": "red_bull", "a": "VER", "b": "NOR", "q": [2, 1], "r": [1, 1], "dnf": [0, 0], "gap": 0.1})
    assert [t["team"] for t in facts.teammates(hub, 2026)] == ["mercedes"]
