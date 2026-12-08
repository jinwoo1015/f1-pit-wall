"""Fetch the bronze sources the core pull does not cover: sprint results, official standings, OpenF1 lap detail.

Writes (raw responses, unchanged, with the same {"_meta", "data"} envelope as f1_ingest.Bronze):
    data/bronze/source=jolpica/season=YYYY/round=RR/sprint_offset*.json        sprint rounds only
    data/bronze/source=jolpica/season=YYYY/{driverstandings,constructorstandings}_offset*.json
    data/bronze/source=openf1/season=YYYY/round=RR/laps.json                   sector times, speed traps

Bronze is append-only: a file that already exists is never overwritten, except the season-level standings, which
are a moving snapshot (the previous copy is moved to data/bronze_history/retrieved=<date>/ first). The race
session key comes from the sessions.json the core pull already stored, so no extra session lookups are made.

Rate limits are the ones in f1_ingest.run (Jolpica 500/h sustained; OpenF1 free tier 30/min).

Usage: python src/ingest/fetch_extras.py --seasons 2023-2026 [--what sprint,standings,laps] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import logging
import shutil
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from f1_ingest import JOLPICA_BASE, OPENF1_BASE, Bronze, HttpSource, Jolpica, RateLimiter  # noqa: E402

LOG = logging.getLogger("fetch_extras")
ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
JOLPICA_LICENCE = "Jolpica F1 API, community-maintained (see jolpica-f1 repository terms)"
OPENF1_LICENCE = "OpenF1 API, free historical tier (see openf1.org terms)"
WHAT = ("sprint", "standings", "laps")


def schedule(bronze: Path, season: int) -> dict[int, dict]:
    sdir = bronze / "source=jolpica" / f"season={season}"
    return {int(r["round"]): r for p in sorted(sdir.glob("races_offset*.json"))
            for r in json.loads(p.read_text(encoding="utf-8"))["data"]["MRData"]["RaceTable"]["Races"]}


def pulled_rounds(bronze: Path, season: int) -> list[int]:
    """Rounds the core pull has results for (the extras follow the core pull, never run ahead of it)."""
    sdir = bronze / "source=jolpica" / f"season={season}"
    return sorted(int(d.name.split("=")[1]) for d in sdir.glob("round=*") if any(d.glob("results_offset*.json")))


def race_session_key(bronze: Path, season: int, rnd: int, race_date: date) -> int | None:
    p = bronze / "source=openf1" / f"season={season}" / f"round={rnd:02d}" / "sessions.json"
    if not p.exists():
        return None
    for s in json.loads(p.read_text(encoding="utf-8"))["data"] or []:
        if abs((date.fromisoformat(s["date_start"][:10]) - race_date).days) <= 1:
            return int(s["session_key"])
    return None


def plan(bronze: Path, seasons: list[int], what: tuple[str, ...]) -> list[tuple[str, int, int | None]]:
    """(kind, season, round) jobs still missing from bronze. Standings are always refreshed for the latest season."""
    jobs = []
    for season in seasons:
        sched, rounds = schedule(bronze, season), pulled_rounds(bronze, season)
        sdir = bronze / "source=jolpica" / f"season={season}"
        for rnd in rounds:
            rdir = sdir / f"round={rnd:02d}"
            if "sprint" in what and "Sprint" in sched.get(rnd, {}) and not any(rdir.glob("sprint_offset*.json")):
                jobs.append(("sprint", season, rnd))
            odir = bronze / "source=openf1" / f"season={season}" / f"round={rnd:02d}"
            if "laps" in what and (odir / "sessions.json").exists() and not (odir / "laps.json").exists():
                jobs.append(("laps", season, rnd))
        if "standings" in what and rounds:
            have = (sdir / "driverstandings_offset00000.json").exists()
            if not have or season == max(seasons):
                jobs.append(("standings", season, None))
    return jobs


def archive_snapshot(bronze: Path, season: int, names: tuple[str, ...]) -> None:
    sdir = bronze / "source=jolpica" / f"season={season}"
    for name in names:
        for p in sdir.glob(f"{name}_offset*.json"):
            accessed = json.loads(p.read_text(encoding="utf-8"))["_meta"]["accessed_at"][:10]
            dest = bronze.parent / "bronze_history" / f"retrieved={accessed}" / p.relative_to(bronze)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), dest)


def run(seasons: list[int], what: tuple[str, ...], data_dir: Path = DATA, dry_run: bool = False) -> list[tuple]:
    bronze_dir = data_dir / "bronze"
    jobs = plan(bronze_dir, seasons, what)
    LOG.info("%d jobs: %s", len(jobs), jobs)
    if dry_run or not jobs:
        return jobs
    bronze = Bronze(data_dir, None)
    jolpica = Jolpica(HttpSource("jolpica", JOLPICA_BASE, RateLimiter(0.5, 450, 3600), bronze, JOLPICA_LICENCE))
    openf1 = HttpSource("openf1", OPENF1_BASE, RateLimiter(2.1, 28, 60), bronze, OPENF1_LICENCE)
    for kind, season, rnd in jobs:
        if kind == "sprint":
            jolpica._paged(f"{season}/{rnd}/sprint/", "RaceTable", season, rnd, "sprint")
        elif kind == "standings":
            archive_snapshot(bronze_dir, season, ("driverstandings", "constructorstandings"))
            jolpica._paged(f"{season}/driverstandings/", "StandingsTable", season, None, "driverstandings")
            jolpica._paged(f"{season}/constructorstandings/", "StandingsTable", season, None,
                           "constructorstandings")
        elif kind == "laps":
            race_date = date.fromisoformat(schedule(bronze_dir, season)[rnd]["date"])
            key = race_session_key(bronze_dir, season, rnd, race_date)
            if key is None:
                LOG.warning("%s R%02d: no OpenF1 race session in sessions.json; laps skipped", season, rnd)
                continue
            openf1.get_and_store("laps", {"session_key": key}, season, rnd, "laps")
        LOG.info("fetched %s %s %s", kind, season, rnd or "")
    return jobs


def parse_seasons(spec: str) -> list[int]:
    if "-" in spec:
        a, b = spec.split("-")
        return list(range(int(a), int(b) + 1))
    return [int(s) for s in spec.split(",")]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--seasons", default="2023-2026")
    ap.add_argument("--what", default=",".join(WHAT), help="comma list of: " + ", ".join(WHAT))
    ap.add_argument("--data", type=Path, default=DATA)
    ap.add_argument("--dry-run", action="store_true", help="list the missing files and stop")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s",
                        stream=sys.stdout)
    what = tuple(w for w in a.what.split(",") if w)
    unknown = set(what) - set(WHAT)
    if unknown:
        ap.error(f"unknown --what: {sorted(unknown)}")
    run(parse_seasons(a.seasons), what, a.data, a.dry_run)


if __name__ == "__main__":
    main()
