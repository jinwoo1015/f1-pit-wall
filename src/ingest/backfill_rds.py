"""Rebuild silver and gold from the S3 bronze archive and load both into RDS for MySQL.

Runs inside the pipeline image as a one-off ECS task (the laptop never needs database access):
  1. download every bronze file under s3://BUCKET/bronze/ to the task's scratch disk,
  2. parse it to silver with src/ingest/parse_bronze.py (same code that built data/silver/),
  3. run the loader's data-quality rules (f1_ingest.validate) and upsert silver; rejections go to dq_rejection,
  4. build the gold star schema (src/gold/build_gold.py), check it against silver and load it,
  5. compare row counts in the database with the frames that were loaded.

Credentials come from Secrets Manager (--db-secret-id, default $DB_SECRET_ID); host, port and database from
MYSQL_HOST, MYSQL_PORT and MYSQL_DATABASE when the secret does not carry them (RDS-managed secrets hold only
username and password).
Set MYSQL_SSL_CA to the RDS CA bundle to require TLS. Every load is idempotent, so a rerun leaves the same rows.

--inspect only lists the schemas and tables already on the server (row estimates) and loads nothing.
--create-database creates MYSQL_DATABASE first if it does not exist.

Usage: python src/ingest/backfill_rds.py --bucket BUCKET --db-secret-id SECRET [--init-schema] [--inspect]
"""
from __future__ import annotations

import argparse
import logging
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import f1_ingest as fi  # noqa: E402
from features.common import load_all  # noqa: E402
from gold import build_gold as bg  # noqa: E402
from ingest import parse_bronze as pb  # noqa: E402

LOG = logging.getLogger("backfill_rds")
SYSTEM_SCHEMAS = ("information_schema", "mysql", "performance_schema", "sys")


def download_bronze(bucket: str, prefix: str, dest: Path, workers: int = 16) -> int:
    import boto3
    s3 = boto3.client("s3")
    keys = [o["Key"] for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "/")
            for o in page.get("Contents", []) if not o["Key"].endswith("/")]

    def get(key: str) -> None:
        path = dest / key[len(prefix) + 1:]
        path.parent.mkdir(parents=True, exist_ok=True)
        s3.download_file(bucket, key, str(path))
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(get, keys))
    return len(keys)


def inspect(secret_id: str | None) -> list[tuple]:
    conn = fi.db_connect(secret_id, database="")
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT VERSION()")
            LOG.info("server %s", cur.fetchone()[0])
            cur.execute("SELECT s.schema_name, t.table_name, t.table_rows FROM information_schema.schemata s "
                        "LEFT JOIN information_schema.tables t ON t.table_schema = s.schema_name "
                        f"WHERE s.schema_name NOT IN {SYSTEM_SCHEMAS} ORDER BY 1, 2")
            rows = cur.fetchall()
    finally:
        conn.close()
    for schema, table, n in rows:
        LOG.info("schema %-20s table %-28s ~rows %s", schema, table or "(empty schema)", n)
    return rows


def create_database(secret_id: str | None, name: str) -> None:
    if not name.replace("_", "").isalnum():
        raise ValueError(f"unsafe database name {name!r}")
    conn = fi.db_connect(secret_id, database="")
    try:
        with conn.cursor() as cur:
            cur.execute(f"CREATE DATABASE IF NOT EXISTS `{name}` CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci")
        conn.commit()
    finally:
        conn.close()
    LOG.info("database %s ready", name)


def db_counts(secret_id: str | None, tables: list[str]) -> dict[str, int]:
    conn = fi.db_connect(secret_id)
    try:
        with conn.cursor() as cur:
            out = {}
            for t in tables:
                cur.execute(f"SELECT COUNT(*) FROM `{t}`")
                out[t] = cur.fetchone()[0]
            return out
    finally:
        conn.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bucket", default="your-f1-bucket")
    ap.add_argument("--prefix", default="bronze")
    ap.add_argument("--bronze-dir", type=Path, help="use this local bronze folder instead of downloading from S3")
    ap.add_argument("--work", type=Path, default=Path("/tmp/f1"))
    ap.add_argument("--db-secret-id", default=os.getenv("DB_SECRET_ID"),
                    help="Secrets Manager secret (else MYSQL_* environment variables)")
    ap.add_argument("--init-schema", action="store_true", help="run sql/schema.sql and sql/gold_schema.sql first")
    ap.add_argument("--inspect", action="store_true", help="list existing schemas and tables, load nothing")
    ap.add_argument("--create-database", action="store_true", help="CREATE DATABASE IF NOT EXISTS $MYSQL_DATABASE")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        stream=sys.stdout)

    if a.inspect:
        inspect(a.db_secret_id)
        return 0
    if a.create_database:
        create_database(a.db_secret_id, os.getenv("MYSQL_DATABASE", "f1"))

    bronze, silver, dq_dir = a.bronze_dir or a.work / "bronze", a.work / "silver", a.work / "dq"
    if not a.bronze_dir:
        LOG.info("downloaded %d bronze files", download_bronze(a.bucket, a.prefix, bronze))
    frames, parse_dq = pb.parse_all(bronze, None)
    pb.write_silver(frames, parse_dq, silver, dq_dir)
    LOG.info("parsed silver: %d warnings, %d rejections", len(parse_dq.warnings), len(parse_dq.rejections))

    dq = fi.DQLog(run_id="backfill_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    checked = fi.validate(load_all(silver), dq)
    LOG.info("loader DQ: %d rejections", len(dq.rejections))
    # parse-stage rejections join the loader's in dq_rejection, so the database holds this run's full DQ log
    dq.rejections += [{"run_id": dq.run_id, "table_name": r["table_name"], "rule": "parse: " + r["rule"],
                       "record": r["record"], "logged_at": fi.utc_now_sql()} for r in parse_dq.rejections]
    fi.load_rds(checked, dq, a.db_secret_id, a.init_schema, fi.SCHEMA_PATH)

    s = bg.load_silver(silver)
    g = bg.build_gold(s)
    bg.check(g, s)
    fi.load_rds(g, None, a.db_secret_id, a.init_schema, bg.GOLD_SCHEMA_PATH, tables=bg.GOLD_TABLES)

    expected = {t: len(df) for t, df in checked.items()} | {t: len(df) for t, df in g.items()}
    got = db_counts(a.db_secret_id, list(expected))
    bad = {t: (expected[t], got[t]) for t in expected if got[t] < expected[t]}
    for t in expected:
        LOG.info("rds %-22s loaded %8d  in table %8d", t, expected[t], got[t])
    if bad:
        LOG.error("tables with fewer rows than loaded: %s", bad)
        return 1
    LOG.info("backfill complete: %d silver and %d gold tables", len(checked), len(g))
    return 0


if __name__ == "__main__":
    sys.exit(main())
