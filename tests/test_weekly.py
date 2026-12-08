"""Tests for src/ingest/weekly.py against moto S3 (no network, no database)."""
from __future__ import annotations

import json

import pytest

from ingest import weekly

moto = pytest.importorskip("moto")
BUCKET = "bronze-test"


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
        for rnd in (21, 22):
            key = f"bronze/source=jolpica/season=2026/round={rnd:02d}/results_offset00000.json"
            c.put_object(Bucket=BUCKET, Key=key, Body=b"{}")
        for name in ("races", "status"):
            c.put_object(Bucket=BUCKET, Key=f"bronze/source=jolpica/season=2026/{name}_offset00000.json",
                         Body=json.dumps({"_meta": {"accessed_at": "2026-11-30T21:41:24+00:00"}, "data": name}))
        yield c


def test_missing_rounds_are_the_ones_without_results(s3):
    assert weekly.missing_rounds(s3, BUCKET, "bronze", 2026, [21, 22, 23]) == [23]
    assert weekly.missing_rounds(s3, BUCKET, "bronze", 2026, [21, 22]) == []


def test_archive_keeps_the_old_season_files(s3):
    copied = weekly.archive_season_files(s3, BUCKET, "bronze", 2026)
    assert copied == [f"bronze_history/retrieved=2026-11-30/source=jolpica/season=2026/{n}_offset00000.json"
                      for n in ("races", "status")]
    body = json.loads(s3.get_object(Bucket=BUCKET, Key=copied[0])["Body"].read())
    assert body["data"] == "races"
    assert weekly.archive_season_files(s3, BUCKET, "bronze", 2026) == []      # already archived: no rewrite


def test_no_new_race_stops_before_pulling(s3, monkeypatch):
    monkeypatch.setattr(weekly, "completed_rounds", lambda season: [21, 22])
    monkeypatch.setattr(weekly.fi, "run", lambda *a, **k: pytest.fail("must not pull"))
    monkeypatch.setattr(weekly.backfill_rds, "main", lambda *a, **k: pytest.fail("must not rebuild"))
    assert weekly.main(["--season", "2026", "--bucket", BUCKET]) == 0


def test_new_race_is_pulled_then_rebuilt(s3, monkeypatch, tmp_path):
    calls = {}
    monkeypatch.setattr(weekly, "completed_rounds", lambda season: [21, 22, 23])

    def fake_run(season, rounds, out, bucket):
        calls["run"] = (season, rounds, bucket)
        return {}, [{"race_id": "2026_23_yas_marina", "lap_number": 1}], weekly.fi.DQLog(run_id="t")
    monkeypatch.setattr(weekly.fi, "run", fake_run)
    monkeypatch.setattr(weekly.fi, "load_dynamodb",
                        lambda items, table, create: calls.setdefault("ddb", (len(items), table)))
    monkeypatch.setattr(weekly.backfill_rds, "main", lambda args: calls.setdefault("rebuild", args) and 0)
    monkeypatch.setattr(weekly.derived, "main", lambda args: calls.setdefault("derived", args) and 0)
    assert weekly.main(["--season", "2026", "--bucket", BUCKET, "--db-secret-id", "s", "--work", str(tmp_path)]) == 0
    assert calls["run"] == (2026, "23", BUCKET)
    assert calls["ddb"] == (1, "f1-lap-leaderboard")
    assert "--db-secret-id" in calls["rebuild"] and BUCKET in calls["rebuild"]
    assert calls["derived"] == ["--season", "2026", "--bucket", BUCKET]


def test_failed_rebuild_skips_the_derived_refresh(s3, monkeypatch, tmp_path):
    monkeypatch.setattr(weekly, "completed_rounds", lambda season: [21, 22])
    monkeypatch.setattr(weekly.backfill_rds, "main", lambda args: 1)
    monkeypatch.setattr(weekly.derived, "main", lambda args: pytest.fail("must not refresh derived data"))
    assert weekly.main(["--season", "2026", "--bucket", BUCKET, "--rebuild-anyway", "--work", str(tmp_path)]) == 1


def test_skip_derived_stops_after_the_rebuild(s3, monkeypatch, tmp_path):
    monkeypatch.setattr(weekly, "completed_rounds", lambda season: [21, 22])
    monkeypatch.setattr(weekly.backfill_rds, "main", lambda args: 0)
    monkeypatch.setattr(weekly.derived, "main", lambda args: pytest.fail("must not refresh derived data"))
    assert weekly.main(["--season", "2026", "--bucket", BUCKET, "--rebuild-anyway", "--skip-derived",
                        "--work", str(tmp_path)]) == 0
