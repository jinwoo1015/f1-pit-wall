"""Rebuild the derived data the app reads after each race and publish it to S3 under derived/.

The weekly refresh (src/ingest/weekly.py) runs this after the RDS rebuild; it can also run on its own. It replays
the local build order in the image's working tree, so the same code produces the same files as on a laptop:
  1. download s3://BUCKET/bronze/ (and bronze_history/) into data/
  2. fetch the extra sources for the season (sprints, official standings, OpenF1 lap detail; only missing files)
     and upload what is new to bronze, keeping replaced snapshots in bronze_history (append-only, as locally)
  3. silver (parse_bronze), gold (build_gold), extension tables (parse_extras)
  4. tyre degradation and the safety-car simulator inputs
  5. model features, model selection and the walk-forward podium odds (every priced race stays pre-race)
  6. insight tables, then the Fan Hub payload (src/serving/fan_hub.py)
  7. upload the outputs to s3://BUCKET/derived/ with a _run.json manifest (step timings, row counts)

A failed step stops the run with exit code 1; files from earlier steps are still uploaded, and the manifest names
the step that failed. --local skips both S3 transfers (and --skip-fetch the network pull), for a laptop dry run.

Usage: python src/ingest/derived.py [--bucket B] [--season 2026] [--local] [--skip-fetch]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
LOG = logging.getLogger("derived")
SYNC_PREFIXES = ("bronze", "bronze_history")
# Published under derived/, keyed by their path relative to the repository root
OUTPUTS = ("data/silver_ext/*.csv", "data/processed/insights/*.csv", "data/processed/strategy_inputs.json",
           "data/processed/model_selection.json", "data/processed/fan_hub.json", "reports/05_driver_odds.csv")


def _md5(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def remote_index(s3, bucket: str, prefix: str) -> dict[str, tuple[int, str]]:
    """key -> (size, etag) for every object under prefix/."""
    out = {}
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix + "/"):
        for o in page.get("Contents", []):
            out[o["Key"]] = (o["Size"], o["ETag"].strip('"'))
    return out


def download(s3, bucket: str, index: dict[str, tuple[int, str]], data: Path, workers: int = 16) -> int:
    def get(key: str) -> None:
        path = data / key
        path.parent.mkdir(parents=True, exist_ok=True)
        s3.download_file(bucket, key, str(path))
    keys = [k for k in index if not k.endswith("/")]
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(get, keys))
    return len(keys)


def changed_files(data: Path, index: dict[str, tuple[int, str]], prefixes=SYNC_PREFIXES) -> list[str]:
    """Local files under data/<prefix>/ that S3 lacks or holds with different content (size or MD5)."""
    out = []
    for prefix in prefixes:
        for path in sorted((data / prefix).rglob("*")):
            if not path.is_file():
                continue
            key = path.relative_to(data).as_posix()
            remote = index.get(key)
            if remote is None or remote[0] != path.stat().st_size or ("-" not in remote[1] and remote[1] != _md5(path)):
                out.append(key)
    return out


def upload(s3, bucket: str, files: list[tuple[Path, str]], workers: int = 8) -> int:
    def put(item: tuple[Path, str]) -> None:
        path, key = item
        ctype = "application/json" if path.suffix == ".json" else "text/csv"
        s3.upload_file(str(path), bucket, key, ExtraArgs={"ContentType": ctype})
    with ThreadPoolExecutor(workers) as pool:
        list(pool.map(put, files))
    return len(files)


def outputs(root: Path | None = None) -> list[Path]:
    root = root or ROOT
    return sorted(p for pattern in OUTPUTS for p in root.glob(pattern) if p.is_file())


def steps(season: int, fetch: bool):
    """(name, callable) in build order. Imports stay inside so a missing optional input fails one step, not all."""
    def fetch_extras():
        from ingest import fetch_extras as fx
        fx.run([season], fx.WHAT, DATA)

    def silver():
        from ingest import parse_bronze
        parse_bronze.main([])

    def gold():
        from gold import build_gold
        build_gold.main([])

    def extras():
        from ingest import parse_extras
        parse_extras.main([])

    def degradation():
        from strategy import degradation as dg
        dg.main()

    def strategy_inputs():
        from strategy import sc_sim
        sc_sim.build_inputs()

    def features():
        from features import build_features
        build_features.main()

    def models():
        from models import train
        train.main()

    def odds():
        from models import predict_odds
        predict_odds.main()

    def insights():
        from analytics import insights_report
        insights_report.main()

    def fan_hub():
        from serving import fan_hub as fh
        fh.main(["--season", str(season)])

    out = [("fetch_extras", fetch_extras)] if fetch else []
    return out + [("silver", silver), ("gold", gold), ("extras", extras), ("degradation", degradation),
                  ("strategy_inputs", strategy_inputs), ("features", features), ("models", models),
                  ("odds", odds), ("insights", insights), ("fan_hub", fan_hub)]


def run_steps(plan, log: list[dict]) -> str | None:
    """Run each step in order, timing it; return the name of the first step that failed (None if all passed)."""
    for name, fn in plan:
        t = time.monotonic()
        try:
            fn()
        except Exception:
            LOG.exception("step %s failed", name)
            log.append(dict(step=name, ok=False, seconds=round(time.monotonic() - t, 1)))
            return name
        log.append(dict(step=name, ok=True, seconds=round(time.monotonic() - t, 1)))
        LOG.info("step %s done in %.1fs", name, log[-1]["seconds"])
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--season", type=int, default=datetime.now(timezone.utc).year)
    ap.add_argument("--bucket", default="your-f1-bucket")
    ap.add_argument("--derived-prefix", default="derived")
    ap.add_argument("--local", action="store_true", help="use data/ as it is: no S3 download or upload")
    ap.add_argument("--skip-fetch", action="store_true", help="do not pull the extra sources from the network")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        stream=sys.stdout)
    started = datetime.now(timezone.utc)
    s3 = index = None
    if not a.local:
        import boto3
        s3 = boto3.client("s3")
        index = {k: v for p in SYNC_PREFIXES for k, v in remote_index(s3, a.bucket, p).items()}
        LOG.info("downloaded %d bronze files", download(s3, a.bucket, index, DATA))

    log: list[dict] = []
    plan = steps(a.season, fetch=not a.skip_fetch)
    failed = run_steps(plan[:1], log) if plan[0][0] == "fetch_extras" else None
    if s3 is not None and failed is None:
        new = changed_files(DATA, index)
        LOG.info("uploaded %d new or replaced bronze files", upload(s3, a.bucket, [(DATA / k, k) for k in new]))
    if failed is None:
        failed = run_steps(plan[1:] if plan[0][0] == "fetch_extras" else plan, log)

    files = outputs()
    manifest = dict(season=a.season, started=started.isoformat(timespec="seconds"),
                    finished=datetime.now(timezone.utc).isoformat(timespec="seconds"), failed_step=failed,
                    steps=log, files=[p.relative_to(ROOT).as_posix() for p in files])
    if s3 is not None:
        n = upload(s3, a.bucket, [(p, f"{a.derived_prefix}/{p.relative_to(ROOT).as_posix()}") for p in files])
        s3.put_object(Bucket=a.bucket, Key=f"{a.derived_prefix}/_run.json", Body=json.dumps(manifest, indent=1),
                      ContentType="application/json")
        LOG.info("published %d files to s3://%s/%s/", n, a.bucket, a.derived_prefix)
    LOG.info("derived refresh %s", f"failed at {failed}" if failed else "complete")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
