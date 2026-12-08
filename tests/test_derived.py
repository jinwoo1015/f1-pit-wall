"""Tests for src/ingest/derived.py: S3 sync rules (moto), step order and failure handling (no build is run)."""
from __future__ import annotations

import json

import pytest

from ingest import derived

moto = pytest.importorskip("moto")
BUCKET = "derived-test"
STANDINGS = "bronze/source=jolpica/season=2026/driverstandings_offset00000.json"


@pytest.fixture
def s3(monkeypatch):
    import boto3
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_DEFAULT_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with moto.mock_aws():
        c = boto3.client("s3")
        c.create_bucket(Bucket=BUCKET)
        c.put_object(Bucket=BUCKET, Key=STANDINGS, Body=b'{"round": 21}')
        c.put_object(Bucket=BUCKET, Key="bronze/source=jolpica/season=2026/round=22/sprint_offset00000.json", Body=b"{}")
        yield c


def test_download_then_only_new_or_replaced_files_are_uploaded(s3, tmp_path):
    index = {k: v for p in derived.SYNC_PREFIXES for k, v in derived.remote_index(s3, BUCKET, p).items()}
    assert derived.download(s3, BUCKET, index, tmp_path) == 2
    assert derived.changed_files(tmp_path, index) == []                       # a fresh download is in sync

    old = tmp_path / STANDINGS                                                # what fetch_extras does to a snapshot
    hist = tmp_path / "bronze_history/retrieved=2026-11-30" / STANDINGS.removeprefix("bronze/")
    hist.parent.mkdir(parents=True)
    hist.write_bytes(old.read_bytes())
    old.write_bytes(b'{"round": 22}')
    new = tmp_path / "bronze/source=openf1/season=2026/round=22/laps.json"
    new.parent.mkdir(parents=True)
    new.write_bytes(b"[]")
    changed = derived.changed_files(tmp_path, index)
    assert sorted(changed) == sorted([STANDINGS, "bronze/source=openf1/season=2026/round=22/laps.json",
                                      hist.relative_to(tmp_path).as_posix()])

    derived.upload(s3, BUCKET, [(tmp_path / k, k) for k in changed])
    assert s3.get_object(Bucket=BUCKET, Key=STANDINGS)["Body"].read() == b'{"round": 22}'
    kept = hist.relative_to(tmp_path).as_posix()
    assert s3.get_object(Bucket=BUCKET, Key=kept)["Body"].read() == b'{"round": 21}'


def test_steps_run_in_build_order():
    names = [n for n, _ in derived.steps(2026, fetch=True)]
    assert names == ["fetch_extras", "silver", "gold", "extras", "degradation", "strategy_inputs", "features",
                     "models", "odds", "insights", "fan_hub"]
    assert [n for n, _ in derived.steps(2026, fetch=False)][0] == "silver"


def test_a_failed_step_stops_the_run_and_is_named():
    ran, log = [], []

    def boom():
        raise ValueError("bad input")
    plan = [("a", lambda: ran.append("a")), ("b", boom), ("c", lambda: ran.append("c"))]
    assert derived.run_steps(plan, log) == "b"
    assert ran == ["a"]
    assert [(x["step"], x["ok"]) for x in log] == [("a", True), ("b", False)]


def test_outputs_are_published_with_a_manifest(s3, monkeypatch, tmp_path):
    (tmp_path / "data/processed").mkdir(parents=True)
    (tmp_path / "data/processed/fan_hub.json").write_text("{}")
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports/05_driver_odds.csv").write_text("race_id\n")
    monkeypatch.setattr(derived, "ROOT", tmp_path)
    monkeypatch.setattr(derived, "DATA", tmp_path / "data")
    monkeypatch.setattr(derived, "download", lambda *a, **k: 0)
    monkeypatch.setattr(derived, "steps", lambda season, fetch: [("silver", lambda: None), ("odds", lambda: None)])
    assert derived.main(["--bucket", BUCKET, "--season", "2026", "--skip-fetch"]) == 0
    keys = {o["Key"] for o in s3.list_objects_v2(Bucket=BUCKET, Prefix="derived/")["Contents"]}
    assert keys == {"derived/data/processed/fan_hub.json", "derived/reports/05_driver_odds.csv", "derived/_run.json"}
    run = json.loads(s3.get_object(Bucket=BUCKET, Key="derived/_run.json")["Body"].read())
    assert run["failed_step"] is None and [s["step"] for s in run["steps"]] == ["silver", "odds"]
