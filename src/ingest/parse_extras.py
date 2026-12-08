"""Parse the extra bronze files (src/ingest/fetch_extras.py) into extension tables next to silver.

Writes data/silver_ext/:
  race_weekend.csv          race_id, season_year, round, has_sprint, sprint_date            (every scheduled round)
  sprint_result.csv         race_id, driver_id, constructor_id, grid, finish_position, points, laps_completed,
                            status_text, sprint_time_ms
  standings_official.csv    season_year, after_round, kind (driver|constructor), entity_id, position, points, wins
  lap_detail.csv            race_id, driver_id, lap_number, sector_1_ms, sector_2_ms, sector_3_ms,
                            i1_kph, i2_kph, speed_trap_kph                                  (OpenF1 laps.json)
  points_check.csv          official standings points vs the sum of silver result + sprint points

These are kept out of sql/schema.sql for now (see docs/insights.md, "Promoting the extension tables"); keys match
silver (race_id, driver_id, constructor_id) so they join directly. Missing values stay empty, never filled.

Usage: python src/ingest/parse_extras.py [--bronze DIR] [--silver DIR] [--out DIR]
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from f1_ingest import make_race_id, to_float, to_int  # noqa: E402

LOG = logging.getLogger("parse_extras")
ROOT = Path(__file__).resolve().parents[2]
BRONZE, SILVER, OUT = ROOT / "data" / "bronze", ROOT / "data" / "silver", ROOT / "data" / "silver_ext"

COLUMNS = {
    "race_weekend": ["race_id", "season_year", "round", "has_sprint", "sprint_date"],
    "sprint_result": ["race_id", "driver_id", "constructor_id", "grid", "finish_position", "points",
                      "laps_completed", "status_text", "sprint_time_ms"],
    "standings_official": ["season_year", "after_round", "kind", "entity_id", "position", "points", "wins"],
    "lap_detail": ["race_id", "driver_id", "lap_number", "sector_1_ms", "sector_2_ms", "sector_3_ms", "i1_kph",
                   "i2_kph", "speed_trap_kph"],
    "points_check": ["season_year", "after_round", "kind", "entity_id", "official_points", "derived_points",
                     "difference"],
}


def _data(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))["data"]


def _ms(seconds) -> int | None:
    v = to_float(seconds)
    return None if v is None else int(round(v * 1000))


def parse(bronze: Path = BRONZE, silver: Path = SILVER) -> dict[str, pd.DataFrame]:
    rows = {k: [] for k in COLUMNS}
    result = pd.read_csv(silver / "result.csv", usecols=["race_id", "driver_id", "car_number"])
    by_number = {(r.race_id, int(r.car_number)): r.driver_id for r in result.dropna().itertuples()}
    for sdir in sorted((bronze / "source=jolpica").glob("season=*")):
        season = int(sdir.name.split("=")[1])
        sched = {int(r["round"]): r for p in sorted(sdir.glob("races_offset*.json"))
                 for r in _data(p)["MRData"]["RaceTable"]["Races"]}
        for rnd, meta in sorted(sched.items()):
            race_id = make_race_id(season, rnd, meta["Circuit"]["circuitId"])
            rows["race_weekend"].append({"race_id": race_id, "season_year": season, "round": rnd,
                                         "has_sprint": "Sprint" in meta,
                                         "sprint_date": meta.get("Sprint", {}).get("date")})
            for p in sorted((sdir / f"round={rnd:02d}").glob("sprint_offset*.json")):
                for race in _data(p)["MRData"]["RaceTable"]["Races"]:
                    for r in race.get("SprintResults", []):
                        rows["sprint_result"].append({
                            "race_id": race_id, "driver_id": r["Driver"]["driverId"],
                            "constructor_id": r["Constructor"]["constructorId"], "grid": to_int(r.get("grid")),
                            "finish_position": to_int(r["position"]) if r.get("positionText", "").isdigit() else None,
                            "points": to_float(r.get("points")), "laps_completed": to_int(r.get("laps")),
                            "status_text": r.get("status"),
                            "sprint_time_ms": to_int((r.get("Time") or {}).get("millis"))})
            ldir = bronze / "source=openf1" / f"season={season}" / f"round={rnd:02d}" / "laps.json"
            if ldir.exists():
                for x in _data(ldir) or []:
                    drv = by_number.get((race_id, to_int(x.get("driver_number"))))
                    if drv is None:
                        continue
                    rows["lap_detail"].append({
                        "race_id": race_id, "driver_id": drv, "lap_number": to_int(x.get("lap_number")),
                        "sector_1_ms": _ms(x.get("duration_sector_1")), "sector_2_ms": _ms(x.get("duration_sector_2")),
                        "sector_3_ms": _ms(x.get("duration_sector_3")), "i1_kph": to_float(x.get("i1_speed")),
                        "i2_kph": to_float(x.get("i2_speed")), "speed_trap_kph": to_float(x.get("st_speed"))})
        for kind, key, list_key in (("driver", "Driver", "DriverStandings"),
                                    ("constructor", "Constructor", "ConstructorStandings")):
            for p in sorted(sdir.glob(f"{kind}standings_offset*.json")):
                for sl in _data(p)["MRData"]["StandingsTable"].get("StandingsLists", []):
                    for s in sl.get(list_key, []):
                        rows["standings_official"].append({
                            "season_year": season, "after_round": to_int(sl.get("round")), "kind": kind,
                            "entity_id": s[key][f"{kind}Id"], "position": to_int(s.get("position")),
                            "points": to_float(s.get("points")), "wins": to_int(s.get("wins"))})
    out = {k: pd.DataFrame(v, columns=COLUMNS[k]) for k, v in rows.items()}
    out["lap_detail"] = out["lap_detail"].drop_duplicates(["race_id", "driver_id", "lap_number"])
    out["points_check"] = points_check(out, silver)
    return out


def points_check(out: dict[str, pd.DataFrame], silver: Path) -> pd.DataFrame:
    """Official standings vs silver race points + sprint points, through the standings' round."""
    st = out["standings_official"]
    if st.empty:
        return pd.DataFrame(columns=COLUMNS["points_check"])
    race = pd.read_csv(silver / "race.csv", usecols=["race_id", "season_year", "round"])
    res = pd.read_csv(silver / "result.csv", usecols=["race_id", "driver_id", "constructor_id", "points"])
    pts = pd.concat([res, out["sprint_result"][["race_id", "driver_id", "constructor_id", "points"]]])
    pts = pts.merge(race, on="race_id")
    rows = []
    for (season, rnd, kind), s in st.groupby(["season_year", "after_round", "kind"]):
        col = "driver_id" if kind == "driver" else "constructor_id"
        derived = pts[(pts.season_year == season) & (pts["round"] <= rnd)].groupby(col).points.sum()
        for r in s.itertuples():
            d = float(derived.get(r.entity_id, 0.0))
            rows.append({"season_year": season, "after_round": rnd, "kind": kind, "entity_id": r.entity_id,
                         "official_points": r.points, "derived_points": d, "difference": r.points - d})
    return pd.DataFrame(rows, columns=COLUMNS["points_check"])


def write(frames: dict[str, pd.DataFrame], out: Path = OUT) -> None:
    out.mkdir(parents=True, exist_ok=True)
    for name, df in frames.items():
        df.to_csv(out / f"{name}.csv", index=False)
        LOG.info("%s: %d rows", name, len(df))


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--bronze", type=Path, default=BRONZE)
    ap.add_argument("--silver", type=Path, default=SILVER)
    ap.add_argument("--out", type=Path, default=OUT)
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s", stream=sys.stdout)
    frames = parse(a.bronze, a.silver)
    bad = frames["points_check"][frames["points_check"].difference.abs() > 0.01]
    if len(bad):
        LOG.warning("%d standings rows differ from derived points:\n%s", len(bad), bad.to_string(index=False))
    write(frames, a.out)


if __name__ == "__main__":
    main()
