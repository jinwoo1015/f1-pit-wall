import pytest

from api import replay
from api.data import NotFound
from toy import toy_items


def test_races(g):
    assert replay.races(g, 2026) == [
        {"race_id": "2026_01_monza", "round": 1, "race_name": "Italian Grand Prix",
         "circuit_name": "Autodromo Nazionale di Monza", "race_date": "2026-03-08"},
        {"race_id": "2026_02_silverstone", "round": 2, "race_name": "British Grand Prix",
         "circuit_name": "Silverstone Circuit", "race_date": "2026-03-22"}]
    with pytest.raises(NotFound):
        replay.races(g, 1999)


def test_neutralised_periods(g):
    assert replay.neutralised_periods(g, "2026_02_silverstone") == [
        {"kind": "SC", "from_lap": 3, "to_lap": 4}, {"kind": "VSC", "from_lap": 8, "to_lap": 8}]
    assert replay.neutralised_periods(g, "2026_01_monza") == []


def test_build_replay():
    periods = [{"kind": "SC", "from_lap": 3, "to_lap": 3}]
    items = list(reversed(toy_items("r")))                      # DynamoDB order must not matter
    r = replay.build_replay("r", items, periods, {"C": 3})
    assert r["laps"] == [1, 2, 3, 4, 5]
    assert [p["driver"] for p in r["order"][2]] == ["B", "A", "C"]
    assert r["positions"]["C"] == [3, 3, 3, 2, 1]
    assert r["drivers"] == [{"code": "A", "team": "Mercedes"}, {"code": "B", "team": "Red Bull"},
                            {"code": "C", "team": "McLaren"}]
    assert [m["text"] for m in r["moments"]] == [
        "B takes the lead from A",
        "C pits under the SC: P3 before, P1 by lap 5",
        "C takes the lead from B",
        "C gained 2 places: P3 to P1"]

    assert r["headline"] == "C won from P3; the lead changed twice."


def test_replay_is_503_without_dynamodb(client, monkeypatch):
    def no_aws():
        raise AssertionError("must not touch AWS when DYNAMO_TABLE is unset")
    monkeypatch.setattr(replay, "dynamo_resource", no_aws)
    r = client.get("/api/replay/2026_01_monza")
    assert r.status_code == 503 and r.json() == {"detail": "Replay isn't available offline"}


def test_result_of(g):
    grid, winner = replay.result_of(g, "2026_01_monza")
    assert grid["VER"] == 1 and winner == "VER" and replay.result_of(g, "nope") == ({}, None)


def test_headline_prefers_the_classified_winner():
    r = replay.build_replay("r", toy_items("r"), [], {"A": 1}, winner="A")
    assert r["headline"].startswith("A won from P1")
