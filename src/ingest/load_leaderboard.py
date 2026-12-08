"""Rebuild the DynamoDB lap leaderboard from silver and optionally load it into DynamoDB.

f1_ingest.py builds leaderboard items only for the races it has just pulled. This backfills every race already in
data/silver/ with the same build_leaderboard code, so the table matches silver without re-calling the APIs.

Writes data/dynamodb/race_leaderboard.jsonl (one item per race per lap). With --load, also upserts the items into
the DynamoDB table (default f1-lap-leaderboard; credentials and region from the usual AWS settings, e.g.
AWS_PROFILE). Upserts are keyed on (race_id, lap_number), so a rerun overwrites rather than duplicates.

Usage: python src/ingest/load_leaderboard.py [--season 2026] [--load] [--table NAME]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from f1_ingest import build_leaderboard, load_dynamodb  # noqa: E402
from features.common import ROOT, SILVER, load  # noqa: E402

LOG = logging.getLogger("load_leaderboard")
NEEDED = ("race", "driver", "constructor", "result", "lap", "stint", "pit_stop")


def build_items(silver_dir: Path = SILVER, seasons: list[int] | None = None) -> list[dict]:
    frames = {t: load(t, silver_dir) for t in NEEDED}
    races = frames["race"]
    if seasons:
        races = races[races["season_year"].isin(seasons)]
    items = []
    for race_id in races.sort_values(["season_year", "round"])["race_id"]:
        items.extend(build_leaderboard(frames, race_id))
    return items


def write_jsonl(items: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w") as fh:
        for it in items:
            fh.write(json.dumps(it) + "\n")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--silver", type=Path, default=SILVER)
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "dynamodb" / "race_leaderboard.jsonl")
    ap.add_argument("--season", type=int, action="append", help="limit to a season (repeatable); default all")
    ap.add_argument("--load", action="store_true", help="upsert the items into DynamoDB")
    ap.add_argument("--table", default="f1-lap-leaderboard")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        stream=sys.stdout)

    items = build_items(a.silver, a.season)
    write_jsonl(items, a.out)
    races = pd.Series([it["race_id"] for it in items]).nunique() if items else 0
    LOG.info("built %d items for %d races -> %s", len(items), races, a.out)
    if a.load:
        load_dynamodb(items, a.table, create=False)


if __name__ == "__main__":
    main()
