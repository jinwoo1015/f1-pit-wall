"""Weekly refresh: pull any newly completed race, then rebuild silver and gold in RDS.

Started every Monday by an EventBridge rule as an ECS Fargate task (infra/ecs/pipeline-schedule.json). Steps:
  1. Read the season calendar from Jolpica (not stored) and list the completed rounds whose results are not yet in
     S3 bronze. None: log it and stop with exit 0 (a week without a race, or the race is already in).
  2. Archive the season-level bronze files that the pull replaces (seasons, races, status) under
     bronze_history/retrieved=<their access date>/, so bronze stays append-only, as it is locally.
  3. Pull the new rounds with f1_ingest.run (raw responses to S3 bronze) and load their lap leaderboard into
     DynamoDB.
  4. Rebuild silver and gold in RDS from the whole bronze archive (src/ingest/backfill_rds.py); parse and loader
     rejections go to the dq_rejection table under this run's id.
  5. Refresh the derived data the app reads (src/ingest/derived.py): extra sources, podium odds, insight tables and
     the Fan Hub payload, published to s3://BUCKET/derived/. --skip-derived stops after step 4.

A round whose results Jolpica has not published yet is skipped by f1_ingest and picked up the following week.

The database secret comes from --db-secret-id or DB_SECRET_ID (set in the pipeline task definition).

Usage: python src/ingest/weekly.py [--season 2026] [--bucket B] [--db-secret-id SECRET] [--rebuild-anyway]
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import f1_ingest as fi  # noqa: E402
from ingest import backfill_rds, derived  # noqa: E402

LOG = logging.getLogger("weekly")
SEASON_FILES = ("seasons", "races", "status")


def completed_rounds(season: int, today: date | None = None) -> list[int]:
    """Rounds of the season whose race date is before today (the same rule f1_ingest.run uses)."""
    today = today or datetime.now(timezone.utc).date()
    r = requests.get(f"{fi.JOLPICA_BASE}/{season}/races/", params={"limit": 100},
                     headers={"User-Agent": fi.USER_AGENT}, timeout=30)
    r.raise_for_status()
    races = r.json()["MRData"]["RaceTable"]["Races"]
    return sorted(int(x["round"]) for x in races if date.fromisoformat(x["date"]) < today)


def _exists(s3, bucket: str, key: str) -> bool:
    from botocore.exceptions import ClientError
    try:
        s3.head_object(Bucket=bucket, Key=key)
        return True
    except ClientError as exc:
        if exc.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def missing_rounds(s3, bucket: str, prefix: str, season: int, rounds: list[int]) -> list[int]:
    return [rnd for rnd in rounds if not _exists(
        s3, bucket, f"{prefix}/source=jolpica/season={season}/round={rnd:02d}/results_offset00000.json")]


def archive_season_files(s3, bucket: str, prefix: str, season: int) -> list[str]:
    """Copy the season-level files the pull will overwrite to bronze_history/retrieved=<accessed date>/."""
    copied = []
    for name in SEASON_FILES:
        rel = f"source=jolpica/season={season}/{name}_offset00000.json"
        key = f"{prefix}/{rel}"
        if not _exists(s3, bucket, key):
            continue
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        accessed = json.loads(body)["_meta"]["accessed_at"][:10]
        dest = f"{prefix}_history/retrieved={accessed}/{rel}"
        if not _exists(s3, bucket, dest):
            s3.put_object(Bucket=bucket, Key=dest, Body=body, ContentType="application/json")
            copied.append(dest)
    return copied


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--season", type=int, default=datetime.now(timezone.utc).year)
    ap.add_argument("--bucket", default="your-f1-bucket")
    ap.add_argument("--prefix", default="bronze")
    ap.add_argument("--work", type=Path, default=Path("/tmp/f1"))
    ap.add_argument("--db-secret-id", default=os.getenv("DB_SECRET_ID"),
                    help="Secrets Manager secret for RDS (else MYSQL_* environment variables)")
    ap.add_argument("--dynamo-table", default="f1-lap-leaderboard")
    ap.add_argument("--rebuild-anyway", action="store_true", help="rebuild RDS even when no new race was pulled")
    ap.add_argument("--skip-derived", action="store_true",
                    help="stop after the RDS rebuild (no odds, insights or Fan Hub refresh)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        stream=sys.stdout)
    import boto3
    s3 = boto3.client("s3")

    done = completed_rounds(a.season)
    new = missing_rounds(s3, a.bucket, a.prefix, a.season, done)
    LOG.info("season %s: %d completed rounds, new: %s", a.season, len(done), new or "none")
    if new:
        for key in archive_season_files(s3, a.bucket, a.prefix, a.season):
            LOG.info("archived %s", key)
        _, items, dq = fi.run(a.season, ",".join(map(str, new)), a.work / "pull", a.bucket)
        LOG.info("pulled rounds %s: %d leaderboard items, %d rejections", new, len(items), len(dq.rejections))
        if items:
            fi.load_dynamodb(items, a.dynamo_table, create=False)
    elif not a.rebuild_anyway:
        LOG.info("nothing new to load")
        return 0

    args = ["--bucket", a.bucket, "--prefix", a.prefix, "--work", str(a.work / "rebuild")]
    if a.db_secret_id:
        args += ["--db-secret-id", a.db_secret_id]
    rc = backfill_rds.main(args)
    if rc or a.skip_derived:
        return rc
    return derived.main(["--season", str(a.season), "--bucket", a.bucket])


if __name__ == "__main__":
    sys.exit(main())
