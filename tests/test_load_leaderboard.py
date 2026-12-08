"""Tests for src/ingest/load_leaderboard.py: the silver backfill of the DynamoDB lap leaderboard."""
from __future__ import annotations

import json

import pytest

import f1_ingest as fi
from features.common import SILVER, load
from ingest import load_leaderboard as ll
from serving.leaderboard import Leaderboard

moto = pytest.importorskip("moto")
pytestmark = pytest.mark.skipif(not (SILVER / "lap.csv").exists(), reason="needs the silver CSVs in data/silver")


def test_one_item_per_race_lap():
    items = ll.build_items(seasons=[2026])
    lap, result, race = load("lap"), load("result"), load("race")
    race_2026 = set(race.loc[race["season_year"] == 2026, "race_id"])
    expected = lap.merge(result[["result_id", "race_id"]], on="result_id")
    expected = expected[expected["race_id"].isin(race_2026)][["race_id", "lap_number"]].drop_duplicates()
    keys = [(it["race_id"], it["lap_number"]) for it in items]
    assert len(keys) == len(set(keys)) == len(expected)
    assert {it["race_id"] for it in items} == race_2026
    assert max(len(json.dumps(it)) for it in items) < 400_000          # DynamoDB item size limit


def test_load_round_trip(tmp_path, monkeypatch):
    import boto3
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with moto.mock_aws():
        fi.load_dynamodb([], "f1-lap-leaderboard", create=True)
        out = tmp_path / "lb.jsonl"
        ll.main(["--season", "2026", "--load", "--out", str(out)])
        written = [json.loads(line) for line in out.read_text().splitlines()]
        board = Leaderboard("f1-lap-leaderboard", boto3.resource("dynamodb"))
        last = max(it["lap_number"] for it in written if it["race_id"] == "2026_22_losail")
        latest = board.latest("2026_22_losail")
        assert latest["lap_number"] == last
        assert latest["positions"][0]["pos"] == 1
