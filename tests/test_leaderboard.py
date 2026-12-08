"""Tests for src/serving/leaderboard.py against a moto DynamoDB table loaded by f1_ingest.load_dynamodb."""
from __future__ import annotations

import pytest

import f1_ingest as fi
from serving.leaderboard import Leaderboard

moto = pytest.importorskip("moto")


def items(race_id: str = "2024_08_monaco", laps: int = 5) -> list[dict]:
    return [{"race_id": race_id, "lap_number": n, "updated_at": "2026-11-09T00:00:00+00:00",
             "positions": [{"pos": 1, "driver": "LEC", "team": "Ferrari", "gap_ms": 0, "interval_ms": None,
                            "compound": "MEDIUM", "tyre_age": n, "pitted": False},
                           {"pos": 2, "driver": "PIA", "team": "McLaren", "gap_ms": 1500 * n, "interval_ms": 1500 * n,
                            "compound": "HARD", "tyre_age": n + 3, "pitted": n == 3}]}
            for n in range(1, laps + 1)]


@pytest.fixture
def board(monkeypatch):
    import boto3
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with moto.mock_aws():
        fi.load_dynamodb(items() + items("2024_09_villeneuve", 3), "race_leaderboard", create=True)
        yield Leaderboard("race_leaderboard", boto3.resource("dynamodb"))


def test_lap_lookup_returns_plain_numbers(board):
    lap = board.lap("2024_08_monaco", 3)
    assert lap["lap_number"] == 3 and isinstance(lap["lap_number"], int)
    assert [p["driver"] for p in lap["positions"]] == ["LEC", "PIA"]
    assert lap["positions"][1]["gap_ms"] == 4500 and lap["positions"][1]["pitted"] is True
    assert board.lap("2024_08_monaco", 99) is None


def test_latest_lap_is_per_race(board):
    assert board.latest("2024_08_monaco")["lap_number"] == 5
    assert board.latest("2024_09_villeneuve")["lap_number"] == 3
    assert board.latest("2023_01_bahrain") is None


def test_lap_range_in_order(board):
    assert [i["lap_number"] for i in board.laps("2024_08_monaco", 2, 4)] == [2, 3, 4]
    assert board.laps("2024_09_villeneuve", 1, 99)[-1]["lap_number"] == 3
