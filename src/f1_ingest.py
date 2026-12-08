#!/usr/bin/env python3
"""
Race Strategy Analyzer: ingestion for Jolpica F1 and OpenF1 (FastF1 is no longer used).

For each race it:
  1. pulls raw data from both sources and keeps it unchanged (bronze),
  2. reshapes it into the races-only 3NF model in sql/schema.sql (silver) with the same per-race transform as
     src/ingest/parse_bronze.py, including qualifying, weather, race control and track-status periods,
  3. runs data-quality checks and writes a rejection log,
  4. builds one DynamoDB leaderboard item per lap,
  5. optionally loads the silver tables into RDS for MySQL and the items into DynamoDB.

Examples
  python src/f1_ingest.py --season 2024 --rounds 8                     # files only
  python src/f1_ingest.py --season 2024 --rounds 1-5 --s3-bucket my-bronze
  python src/f1_ingest.py --season 2024 --rounds 8 --load-rds --init-schema \
      --db-secret-id race-strategy/rds --load-dynamodb --create-table

MySQL connection: a Secrets Manager secret (host, port, username, password, dbname), or the
environment variables MYSQL_HOST, MYSQL_PORT, MYSQL_USER, MYSQL_PASSWORD, MYSQL_DATABASE.
Set MYSQL_SSL_CA to the RDS CA bundle path (global-bundle.pem) to require TLS.

Source coverage: Jolpica 1950+ (laps 1996+, pit stops 2011+), OpenF1 2023+.
OpenF1 is skipped automatically before 2023 (no stints, weather or track status for those seasons).
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import re
import sys
import time
import uuid
import zlib
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import pandas as pd
import requests

LOG = logging.getLogger("f1_ingest")

JOLPICA_BASE = "https://api.jolpi.ca/ergast/f1"
OPENF1_BASE = "https://api.openf1.org/v1"
OPENF1_FIRST_SEASON = 2023
USER_AGENT = "race-strategy-analyzer/1.0 (non-commercial F1 analysis)"
SCHEMA_PATH = Path(__file__).resolve().parent.parent / "sql" / "schema.sql"

# --------------------------------------------------------------------------------------
# Silver table definitions: one source of truth for column order, primary keys,
# CSV output, DQ duplicate checks and the MySQL upsert. Listed in foreign-key load order.
# --------------------------------------------------------------------------------------
TABLES: dict[str, dict[str, list[str]]] = {
    "season":        {"cols": ["season_year", "wiki_url"], "pk": ["season_year"]},
    "circuit":       {"cols": ["circuit_id", "circuit_name", "locality", "country", "lat", "lng", "circuit_type"],
                      "pk": ["circuit_id"]},
    "constructor":   {"cols": ["constructor_id", "constructor_name", "nationality", "team_lineage"],
                      "pk": ["constructor_id"]},
    "driver":        {"cols": ["driver_id", "driver_code", "permanent_number", "given_name", "family_name",
                               "nationality", "date_of_birth"], "pk": ["driver_id"]},
    "status":        {"cols": ["status_id", "status_text", "status_category"], "pk": ["status_id"]},
    "tire_compound": {"cols": ["compound_id", "compound_name", "is_slick", "colour_hex"], "pk": ["compound_id"]},
    "race":          {"cols": ["race_id", "season_year", "circuit_id", "round", "race_name", "race_date",
                               "start_time_utc", "scheduled_laps", "openf1_session_key", "quali_date",
                               "race_start_utc_est"], "pk": ["race_id"]},
    "driver_id_map": {"cols": ["source_system", "source_key", "valid_from_season", "driver_id", "valid_to_season"],
                      "pk": ["source_system", "source_key", "valid_from_season"]},
    "result":        {"cols": ["result_id", "race_id", "driver_id", "constructor_id", "status_id", "grid",
                               "finish_position", "points", "laps_completed", "car_number"], "pk": ["result_id"]},
    "qualifying":    {"cols": ["qualifying_id", "race_id", "driver_id", "constructor_id", "car_number",
                               "quali_position", "q1_ms", "q2_ms", "q3_ms", "best_ms"], "pk": ["qualifying_id"],
                      "generated": ["best_ms"]},
    "lap":           {"cols": ["result_id", "lap_number", "lap_time_ms", "position", "is_pit_in", "is_pit_out",
                               "track_status", "is_neutralised", "lap_start_utc"],
                      "pk": ["result_id", "lap_number"], "generated": ["is_neutralised"]},
    "pit_stop":      {"cols": ["result_id", "stop_number", "lap_number", "pit_lane_ms", "openf1_lane_ms"],
                      "pk": ["result_id", "stop_number"]},
    "stint":         {"cols": ["result_id", "stint_number", "compound_id", "lap_start", "lap_end", "tyre_age_start"],
                      "pk": ["result_id", "stint_number"]},
    "weather":       {"cols": ["race_id", "sample_utc", "air_temp_c", "track_temp_c", "humidity_pct", "pressure_mbar",
                               "rainfall", "wind_speed_ms", "wind_direction_deg", "is_pre_start"],
                      "pk": ["race_id", "sample_utc"]},
    "race_control":  {"cols": ["race_id", "message_seq", "message_utc", "lap_number", "category", "flag", "scope",
                               "sector", "driver_id", "message"], "pk": ["race_id", "message_seq"]},
    "track_status_period": {"cols": ["race_id", "period_seq", "status", "start_utc", "end_utc", "start_lap",
                                     "end_lap", "sector"], "pk": ["race_id", "period_seq"]},
}
# "generated": STORED generated columns in sql/schema.sql. They stay in the silver CSVs (computed the same way in
# parse_bronze) but the loader never writes them: MySQL computes them from their source columns.
# Race-scoped event tables keyed by a per-race sequence number. A re-pull can renumber or drop rows, so the
# loader replaces a race's rows wholesale instead of upserting them (stale tail rows would otherwise survive).
REPLACE_BY_RACE = ("weather", "race_control", "track_status_period")
# Allowed values; mirror the CHECK constraints in sql/schema.sql so bad rows are rejected before the load.
TRACK_STATUSES = ("GREEN", "YELLOW", "VSC", "SC", "RED")

# --------------------------------------------------------------------------------------
# Team-maintained reference values (marked † on the ER slide). Review these each season.
# --------------------------------------------------------------------------------------
TIRE_COMPOUNDS = [  # compound_id, compound_name, is_slick, colour_hex
    (1, "SOFT", True, "#DA291C"),
    (2, "MEDIUM", True, "#FFD12E"),
    (3, "HARD", True, "#F0F0EC"),
    (4, "INTERMEDIATE", False, "#43B02A"),
    (5, "WET", False, "#0067AD"),
    (9, "UNKNOWN", False, "#8E8E93"),
]
COMPOUND_ID = {name: cid for cid, name, _, _ in TIRE_COMPOUNDS}
# Softest to hardest, covering the 2018 named range. Used to turn names into relative labels.
DRY_HARDNESS = ["HYPERSOFT", "ULTRASOFT", "SUPERSOFT", "SOFT", "MEDIUM", "HARD", "SUPERHARD"]

STREET_CIRCUITS = {  # street and temporary circuits; everything else is "permanent"
    "monaco", "baku", "marina_bay", "jeddah", "vegas", "miami", "valencia", "adelaide", "detroit",
    "phoenix", "dallas", "long_beach", "montjuic", "monsanto", "pedralbes", "ain-diab", "boavista",
    "albert_park", "villeneuve", "madring",
}
TEAM_LINEAGE = {  # renamed teams share one lineage so points trends stay continuous
    "minardi": "racing_bulls", "toro_rosso": "racing_bulls", "alphatauri": "racing_bulls", "rb": "racing_bulls",
    "jordan": "aston_martin", "mf1": "aston_martin", "spyker": "aston_martin", "force_india": "aston_martin",
    "racing_point": "aston_martin", "aston_martin": "aston_martin",
    "toleman": "enstone", "benetton": "enstone", "renault": "enstone", "lotus_f1": "enstone", "alpine": "enstone",
    "sauber": "sauber", "bmw_sauber": "sauber", "alfa": "sauber",
    "stewart": "red_bull", "jaguar": "red_bull", "red_bull": "red_bull",
    "tyrrell": "mercedes", "bar": "mercedes", "honda": "mercedes", "brawn": "mercedes", "mercedes": "mercedes",
}


def status_category(text: str | None) -> str:
    """Map Jolpica free-text status to FINISHED / LAPPED / DNF / DNS / DSQ."""
    t = (text or "").strip().lower()
    if t == "finished":
        return "FINISHED"
    if t == "lapped" or re.fullmatch(r"\+\d+ laps?", t):
        return "LAPPED"
    if "disqualified" in t or t == "excluded":
        return "DSQ"
    if t in {"did not start", "withdrew", "did not qualify", "did not prequalify", "not qualified"}:
        return "DNS"
    return "DNF"


# --------------------------------------------------------------------------------------
# HTTP with rate limiting, retries and bronze capture
# --------------------------------------------------------------------------------------
class RateLimiter:
    """Minimum spacing between calls plus a rolling per-window cap."""

    def __init__(self, min_interval: float, max_calls: int, window_s: float):
        self.min_interval, self.max_calls, self.window_s = min_interval, max_calls, window_s
        self.calls: deque[float] = deque()

    def wait(self) -> None:
        now = time.monotonic()
        if self.calls and now - self.calls[-1] < self.min_interval:
            time.sleep(self.min_interval - (now - self.calls[-1]))
        while len(self.calls) >= self.max_calls:
            sleep_for = self.window_s - (time.monotonic() - self.calls[0])
            if sleep_for > 0:
                LOG.info("rate limit window full, sleeping %.0fs", sleep_for)
                time.sleep(sleep_for)
            self.calls.popleft()
        self.calls.append(time.monotonic())


class Bronze:
    """Writes every raw response unchanged, locally and optionally to S3."""

    def __init__(self, out_dir: Path, s3_bucket: str | None, s3_prefix: str = "bronze"):
        self.root = out_dir / "bronze"
        self.s3_bucket, self.s3_prefix = s3_bucket, s3_prefix
        self._s3 = None

    def put(self, source: str, season: int, rnd: int | None, name: str, payload: Any, meta: dict) -> None:
        rel = f"source={source}/season={season}/" + (f"round={rnd:02d}/" if rnd else "") + f"{name}.json"
        body = json.dumps({"_meta": meta, "data": payload}, default=str)
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body)
        if self.s3_bucket:
            if self._s3 is None:
                import boto3
                self._s3 = boto3.client("s3")
            self._s3.put_object(Bucket=self.s3_bucket, Key=f"{self.s3_prefix}/{rel}", Body=body.encode(),
                                ContentType="application/json")


class HttpSource:
    def __init__(self, name: str, base: str, limiter: RateLimiter, bronze: Bronze, licence: str):
        self.name, self.base, self.limiter, self.bronze, self.licence = name, base, limiter, bronze, licence
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT

    def get(self, path: str, params: dict | None = None, retries: int = 5) -> Any:
        url = f"{self.base}/{path.lstrip('/')}"
        for attempt in range(retries):
            self.limiter.wait()
            try:
                r = self.session.get(url, params=params, timeout=30)
            except requests.RequestException as exc:
                LOG.warning("%s request error %s (attempt %d)", self.name, exc, attempt + 1)
                time.sleep(2 ** attempt)
                continue
            if r.status_code == 429 or r.status_code >= 500:
                wait = float(r.headers.get("Retry-After", 2 ** (attempt + 1)))
                LOG.warning("%s HTTP %s on %s, retrying in %.0fs", self.name, r.status_code, url, wait)
                time.sleep(wait)
                continue
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.json()
        raise RuntimeError(f"{self.name}: giving up on {url} after {retries} attempts")

    def get_and_store(self, path: str, params: dict | None, season: int, rnd: int | None, name: str) -> Any:
        data = self.get(path, params)
        self.bronze.put(self.name, season, rnd, name, data, {
            "source": self.name, "url": f"{self.base}/{path}", "params": params, "licence": self.licence,
            "accessed_at": datetime.now(timezone.utc).isoformat()})
        return data


# --------------------------------------------------------------------------------------
# Extractors
# --------------------------------------------------------------------------------------
class Jolpica:
    PAGE = 100  # Jolpica's maximum page size

    def __init__(self, http: HttpSource):
        self.http = http

    def _paged(self, path: str, table: str, season: int, rnd: int | None, name: str) -> list[dict]:
        """Fetch every page; returns the list of MRData pages (each page also saved to bronze)."""
        pages, offset = [], 0
        while True:
            data = self.http.get_and_store(path, {"limit": self.PAGE, "offset": offset}, season, rnd,
                                           f"{name}_offset{offset:05d}")
            if not data:
                break
            mr = data["MRData"]
            pages.append(mr[table])
            offset += self.PAGE
            if offset >= int(mr.get("total", 0)):
                break
        return pages

    def season(self, season: int) -> dict:
        seasons = self._paged(f"{season}/seasons/", "SeasonTable", season, None, "seasons")
        races = self._paged(f"{season}/races/", "RaceTable", season, None, "races")
        statuses = self._paged(f"{season}/status/", "StatusTable", season, None, "status")
        return {
            "season": next((s for p in seasons for s in p.get("Seasons", [])), {"season": str(season)}),
            "races": [r for p in races for r in p.get("Races", [])],
            "status": [s for p in statuses for s in p.get("Status", [])],
        }

    def race(self, season: int, rnd: int) -> dict:
        def races_of(path, name):
            return [r for p in self._paged(path, "RaceTable", season, rnd, name) for r in p.get("Races", [])]

        results = races_of(f"{season}/{rnd}/results/", "results")
        races_of(f"{season}/{rnd}/qualifying/", "qualifying")      # bronze only; parsed by parse_race
        laps_by_number: dict[int, list] = {}
        for race in races_of(f"{season}/{rnd}/laps/", "laps"):
            for lap in race.get("Laps", []):          # a lap can be split across pages
                laps_by_number.setdefault(int(lap["number"]), []).extend(lap.get("Timings", []))
        pits = [p for race in races_of(f"{season}/{rnd}/pitstops/", "pitstops") for p in race.get("PitStops", [])]
        return {"results": results[0].get("Results", []) if results else [], "laps": laps_by_number, "pitstops": pits}


class OpenF1:
    def __init__(self, http: HttpSource):
        self.http = http

    def race(self, season: int, rnd: int, race_date: date) -> dict | None:
        sessions = self.http.get_and_store("sessions", {"year": season, "session_name": "Race"},
                                           season, rnd, "sessions") or []
        # Match on date with a one-day tolerance (night races cross midnight UTC)
        match = None
        for s in sessions:
            start = datetime.fromisoformat(s["date_start"]).date()
            if abs((start - race_date).days) <= 1:
                match = s
                break
        if not match:
            return None
        key = match["session_key"]
        out = {"session": match}
        for ep in OPENF1_ENDPOINTS:
            out[ep] = self.http.get_and_store(ep, {"session_key": key}, season, rnd, ep) or []
        return out


OPENF1_ENDPOINTS = ("drivers", "stints", "pit", "weather", "race_control")


# --------------------------------------------------------------------------------------
# Transform helpers
# --------------------------------------------------------------------------------------
def parse_time_ms(value: Any) -> int | None:
    """'1:31.447' -> 91447, '22.345' -> 22345, '1:02:03.5' -> 3723500. None if unparsable."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (int, float)):
        return int(round(float(value) * 1000))
    s = str(value).strip()
    if not s:
        return None
    try:
        parts = [float(p) for p in s.split(":")]
    except ValueError:
        return None
    secs = 0.0
    for p in parts:
        secs = secs * 60 + p
    return int(round(secs * 1000))


def utc_now_sql() -> str:
    """Current UTC time in MySQL DATETIME(6) format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")


def to_int(value: Any) -> int | None:
    try:
        return None if value is None or value == "" or pd.isna(value) else int(float(value))
    except (TypeError, ValueError):
        return None


def to_float(value: Any) -> float | None:
    try:
        return None if value is None or value == "" or pd.isna(value) else float(value)
    except (TypeError, ValueError):
        return None


def make_race_id(season: int, rnd: int, circuit_id: str) -> str:
    return f"{season}_{rnd:02d}_{circuit_id}"


def stable_status_id(text: str) -> int:
    """Fallback key if Jolpica's status list lacks a value: deterministic, far above real ids."""
    return 100_000 + (zlib.crc32(text.encode()) % 900_000)


def relative_compounds(raw: pd.Series) -> tuple[pd.Series, list[str]]:
    """Convert a race's compound names to SOFT/MEDIUM/HARD by ranking its dry compounds by hardness.

    From 2019 sources already report relative labels, so they pass through unchanged. For 2018-style
    names (HYPERSOFT ... SUPERHARD) the softest compound used becomes SOFT, the next MEDIUM, the
    hardest HARD. Returns (mapped series, warnings).
    """
    names = raw.fillna("UNKNOWN").astype(str).str.upper().str.strip()
    names = names.replace({"TEST_UNKNOWN": "UNKNOWN", "NAN": "UNKNOWN", "": "UNKNOWN"})
    dry = sorted({n for n in names if n in DRY_HARDNESS}, key=DRY_HARDNESS.index)
    warnings: list[str] = []
    if dry and not set(dry) <= {"SOFT", "MEDIUM", "HARD"}:
        if len(dry) == 1:
            warnings.append(f"only one dry compound used ({dry[0]}); relative label unknown")
            mapping = {dry[0]: "UNKNOWN"}
        elif len(dry) == 2:
            warnings.append(f"only two dry compounds used ({dry}); softer mapped to SOFT, harder to HARD")
            mapping = {dry[0]: "SOFT", dry[1]: "HARD"}
        else:
            if len(dry) > 3:
                warnings.append(f"more than three dry compounds used ({dry}); middle ones mapped to MEDIUM")
            mapping = {n: "MEDIUM" for n in dry}
            mapping[dry[0]], mapping[dry[-1]] = "SOFT", "HARD"
        names = names.map(lambda n: mapping.get(n, n))
    names = names.where(names.isin(COMPOUND_ID.keys()), "UNKNOWN")
    return names, warnings


# --------------------------------------------------------------------------------------
# Data quality
# --------------------------------------------------------------------------------------
@dataclass
class DQLog:
    run_id: str
    rejections: list[dict] = field(default_factory=list)
    warnings: list[dict] = field(default_factory=list)

    def reject(self, table: str, rule: str, rows: pd.DataFrame) -> None:
        for rec in rows.to_dict(orient="records"):
            self.rejections.append({"run_id": self.run_id, "table_name": table, "rule": rule,
                                    "record": json.dumps(rec, default=str),
                                    "logged_at": utc_now_sql()})

    def warn(self, scope: str, message: str) -> None:
        LOG.warning("DQ %s: %s", scope, message)
        self.warnings.append({"run_id": self.run_id, "scope": scope, "message": message,
                              "logged_at": utc_now_sql()})


INT_COLS = {"season_year", "permanent_number", "status_id", "compound_id", "round", "scheduled_laps",
            "openf1_session_key", "valid_from_season", "valid_to_season", "grid", "finish_position",
            "laps_completed", "lap_number", "lap_time_ms", "position", "stop_number", "pit_lane_ms",
            "stint_number", "lap_start", "lap_end", "tyre_age_start", "car_number", "quali_position", "q1_ms",
            "q2_ms", "q3_ms", "best_ms", "openf1_lane_ms", "wind_direction_deg", "message_seq", "sector",
            "period_seq", "start_lap", "end_lap"}
FLOAT_COLS = {"lat", "lng", "points", "air_temp_c", "track_temp_c", "humidity_pct", "pressure_mbar", "wind_speed_ms"}
BOOL_COLS = {"is_slick", "is_pit_in", "is_pit_out", "is_neutralised", "rainfall", "is_pre_start"}
# UTC instants; stored naive (MySQL DATETIME has no zone, and the loader session runs at +00:00)
TIME_COLS = {"race_start_utc_est", "lap_start_utc", "sample_utc", "message_utc", "start_utc", "end_utc"}
DIMENSIONS = ("season", "circuit", "constructor", "driver", "status", "tire_compound", "driver_id_map")


def coerce_types(table: str, df: pd.DataFrame) -> pd.DataFrame:
    """Nullable integer/boolean dtypes so CSV and COPY see 91447, not 91447.0; UTC times made naive."""
    df = df.copy()
    for c in df.columns:
        if c in INT_COLS:
            df[c] = pd.to_numeric(df[c], errors="coerce").round().astype("Int64")
        elif c in FLOAT_COLS:
            df[c] = pd.to_numeric(df[c], errors="coerce")
        elif c in BOOL_COLS:
            df[c] = df[c].map(lambda v: None if v is None or pd.isna(v) else bool(v)).astype("boolean")
        elif c in TIME_COLS:
            df[c] = pd.to_datetime(df[c], utc=True, format="ISO8601").dt.tz_convert(None)
    return df


RANGE_RULES: dict[str, list[tuple[str, Any]]] = {
    "lap": [("lap_number >= 1", lambda d: d.lap_number >= 1),
            ("lap_time_ms between 1s and 1h", lambda d: d.lap_time_ms.isna() | d.lap_time_ms.between(1_000, 3_600_000)),
            ("position between 1 and 40", lambda d: d.position.isna() | d.position.between(1, 40)),
            # ck_lap_track_status: names only; legacy FastF1 numeric codes ("1", "4", ...) are no longer valid
            ("track_status in GREEN/YELLOW/VSC/SC/RED",
             lambda d: d.track_status.isna() | d.track_status.isin(TRACK_STATUSES))],
    "track_status_period": [("status in YELLOW/VSC/SC/RED", lambda d: d.status.isin(TRACK_STATUSES[1:])),
                            ("end_utc >= start_utc", lambda d: d.end_utc >= d.start_utc)],
    "qualifying": [("quali_position between 1 and 40", lambda d: d.quali_position.between(1, 40))],
    "result": [("grid between 0 and 40", lambda d: d.grid.isna() | d.grid.between(0, 40)),
               ("points >= 0", lambda d: d.points.isna() | (d.points >= 0)),
               ("laps_completed >= 0", lambda d: d.laps_completed.isna() | (d.laps_completed >= 0))],
    "pit_stop": [("pit_lane_ms > 0", lambda d: d.pit_lane_ms.isna() | (d.pit_lane_ms > 0)),
                 ("lap_number >= 1", lambda d: d.lap_number >= 1)],
    "stint": [("tyre_age_start >= 0", lambda d: d.tyre_age_start.isna() | (d.tyre_age_start >= 0)),
              ("lap_end >= lap_start", lambda d: d.lap_end.isna() | d.lap_start.isna() | (d.lap_end >= d.lap_start))],
}


def validate(frames: dict[str, pd.DataFrame], dq: DQLog) -> dict[str, pd.DataFrame]:
    """Null keys, duplicate keys, ranges and orphan foreign keys. Failing rows go to the log."""
    out = {}
    for table, spec in TABLES.items():
        df = coerce_types(table, frames.get(table, pd.DataFrame(columns=spec["cols"])).reindex(columns=spec["cols"]))
        if table in DIMENSIONS:  # the same driver/circuit arrives once per race: drop exact repeats silently
            df = df.drop_duplicates()
        null_key = df[spec["pk"]].isna().any(axis=1)
        dq.reject(table, "null primary key", df[null_key])
        df = df[~null_key]
        dup = df.duplicated(subset=spec["pk"], keep="first")
        dq.reject(table, "duplicate primary key", df[dup])
        df = df[~dup]
        for rule, test in RANGE_RULES.get(table, []):
            ok = test(df).fillna(False).astype(bool)
            dq.reject(table, f"range: {rule}", df[~ok])
            df = df[ok]
        out[table] = df.reset_index(drop=True)
    # orphan children (no parent result) cannot be loaded because of the foreign key
    result_ids = set(out["result"]["result_id"])
    for child in ("lap", "pit_stop", "stint"):
        orphan = ~out[child]["result_id"].isin(result_ids)
        dq.reject(child, "foreign key: result_id not in result", out[child][orphan])
        out[child] = out[child][~orphan].reset_index(drop=True)
    race_ids = set(out["race"]["race_id"])
    for child in ("qualifying",) + REPLACE_BY_RACE:
        orphan = ~out[child]["race_id"].isin(race_ids)
        dq.reject(child, "foreign key: race_id not in race", out[child][orphan])
        out[child] = out[child][~orphan].reset_index(drop=True)
    long_stops = out["pit_stop"][out["pit_stop"]["pit_lane_ms"] > 60_000]
    for _, r in long_stops.iterrows():
        dq.warn("pit_stop", f"{r.result_id} stop {r.stop_number}: {r.pit_lane_ms} ms pit-lane time "
                            "(likely red flag or penalty), kept but flagged")
    return out


# --------------------------------------------------------------------------------------
# Transform one race into silver frames
# --------------------------------------------------------------------------------------
def build_reference_frames(season_meta: dict) -> dict[str, pd.DataFrame]:
    s = season_meta["season"]
    statuses = pd.DataFrame([{"status_id": int(x["statusId"]), "status_text": x["status"],
                              "status_category": status_category(x["status"])} for x in season_meta["status"]],
                            columns=TABLES["status"]["cols"])
    return {
        "season": pd.DataFrame([{"season_year": int(s["season"]), "wiki_url": s.get("url")}]),
        "status": statuses,
        "tire_compound": pd.DataFrame(TIRE_COMPOUNDS, columns=TABLES["tire_compound"]["cols"]),
    }


def transform_race(season: int, race_meta: dict, bronze_root: Path, has_openf1: bool, status_ids: dict[str, int],
                   dq: DQLog) -> dict[str, pd.DataFrame]:
    """Silver frames for one race, parsed from the bronze files this run just wrote.

    Delegates to `parse_bronze.parse_race`, so the live pipeline and the batch rebuild of data/silver share one
    transform (lap pit flags from Jolpica pit stops, OpenF1 stints/weather/race control, track status from race
    control). DQLog has the same warn/reject interface as parse_bronze.DQ.
    """
    from ingest.parse_bronze import parse_race      # lazy: parse_bronze imports helpers from this module
    rnd = int(race_meta["round"])
    jdir = bronze_root / "source=jolpica" / f"season={season}" / f"round={rnd:02d}"
    odir = bronze_root / "source=openf1" / f"season={season}" / f"round={rnd:02d}" if has_openf1 else None
    return parse_race(season, race_meta, jdir, odir, status_ids, dq)


# --------------------------------------------------------------------------------------
# DynamoDB leaderboard items (one per race per lap)
# --------------------------------------------------------------------------------------
def build_leaderboard(frames: dict[str, pd.DataFrame], race_id: str) -> list[dict]:
    laps = frames["lap"]
    if laps.empty:
        return []
    res = frames["result"].merge(frames["driver"][["driver_id", "driver_code"]], on="driver_id", how="left") \
                          .merge(frames["constructor"][["constructor_id", "constructor_name"]], on="constructor_id", how="left")
    res = res[res["race_id"] == race_id]
    lp = laps[laps["result_id"].isin(res["result_id"])].merge(
        res[["result_id", "driver_id", "driver_code", "constructor_name"]], on="result_id")
    lp = lp.sort_values(["result_id", "lap_number"])
    lp["cum_ms"] = lp.groupby("result_id")["lap_time_ms"].cumsum()      # NaN propagates if a lap is missing
    stints = frames["stint"]
    comp_name = {cid: name for cid, name, _, _ in TIRE_COMPOUNDS}
    pit_laps = set(zip(frames["pit_stop"]["result_id"], frames["pit_stop"]["lap_number"]))
    now = datetime.now(timezone.utc).isoformat()
    items = []
    for lap_no, grp in lp.groupby("lap_number"):
        grp = grp.sort_values(["position", "cum_ms"], na_position="last")
        leader = grp["cum_ms"].iloc[0]
        prev = None
        positions = []
        for row in grp.itertuples():
            # OpenF1 leaves lap_start/lap_end null on some stints; those never match a lap
            st = stints[((stints["result_id"] == row.result_id) & (stints["lap_start"] <= lap_no) &
                         (stints["lap_end"] >= lap_no)).fillna(False).astype(bool)]
            compound = tyre_age = None
            if not st.empty:
                s0 = st.iloc[0]
                compound = comp_name.get(to_int(s0["compound_id"]))
                if pd.notna(s0["tyre_age_start"]):
                    tyre_age = int(s0["tyre_age_start"]) + int(lap_no) - int(s0["lap_start"]) + 1
            cum = row.cum_ms
            positions.append({
                "pos": to_int(row.position), "driver": row.driver_code or row.driver_id,
                "team": row.constructor_name,
                "gap_ms": None if pd.isna(cum) or pd.isna(leader) else int(cum - leader),
                "interval_ms": None if prev is None or pd.isna(cum) or pd.isna(prev) else int(cum - prev),
                "compound": compound, "tyre_age": tyre_age,
                "pitted": bool((pd.notna(row.is_pit_in) and bool(row.is_pit_in)) or (row.result_id, lap_no) in pit_laps)})
            prev = cum
        items.append({"race_id": race_id, "lap_number": int(lap_no), "positions": positions, "updated_at": now})
    return items


# --------------------------------------------------------------------------------------
# Output and loaders
# --------------------------------------------------------------------------------------
def write_outputs(out_dir: Path, frames: dict[str, pd.DataFrame], items: list[dict], dq: DQLog) -> None:
    silver = out_dir / "silver"
    silver.mkdir(parents=True, exist_ok=True)
    for table, df in frames.items():
        df = df.copy()
        for c in TIME_COLS.intersection(df.columns):             # MySQL DATETIME(3) text, same as parse_bronze
            df[c] = df[c].dt.strftime("%Y-%m-%d %H:%M:%S.%f").str[:-3]
        df.to_csv(silver / f"{table}.csv", index=False)
    dyn = out_dir / "dynamodb"
    dyn.mkdir(parents=True, exist_ok=True)
    with open(dyn / "race_leaderboard.jsonl", "w") as fh:
        for it in items:
            fh.write(json.dumps(it) + "\n")
    dqd = out_dir / "dq"
    dqd.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(dq.rejections, columns=["run_id", "table_name", "rule", "record", "logged_at"]) \
        .to_csv(dqd / f"rejections_{dq.run_id}.csv", index=False)
    pd.DataFrame(dq.warnings, columns=["run_id", "scope", "message", "logged_at"]) \
        .to_csv(dqd / f"warnings_{dq.run_id}.csv", index=False)


def db_connect(secret_id: str | None, database: str | None = None):
    """Credentials from Secrets Manager (preferred) or MYSQL_* environment variables. Never hard-coded.
    database overrides the configured one; "" connects without selecting a database."""
    import pymysql
    if secret_id:
        import boto3
        sec = json.loads(boto3.client("secretsmanager").get_secret_value(SecretId=secret_id)["SecretString"])
        # an RDS-managed master secret holds only username and password: the endpoint then comes from MYSQL_*
        cfg = {"host": sec.get("host") or os.environ["MYSQL_HOST"],
               "port": int(sec.get("port") or os.getenv("MYSQL_PORT", "3306")),
               "user": sec["username"], "password": sec["password"],
               "database": sec.get("dbname") or os.getenv("MYSQL_DATABASE", "f1")}
    else:
        cfg = {"host": os.getenv("MYSQL_HOST", "localhost"), "port": int(os.getenv("MYSQL_PORT", "3306")),
               "user": os.environ["MYSQL_USER"], "password": os.getenv("MYSQL_PASSWORD", ""),
               "database": os.getenv("MYSQL_DATABASE", "f1")}
        if os.getenv("MYSQL_UNIX_SOCKET"):
            cfg["unix_socket"] = os.environ["MYSQL_UNIX_SOCKET"]
    if database is not None:
        cfg["database"] = database or None
    if os.getenv("MYSQL_SSL_CA"):
        cfg["ssl"] = {"ca": os.environ["MYSQL_SSL_CA"]}
    conn = pymysql.connect(charset="utf8mb4", autocommit=False, init_command="SET time_zone = '+00:00'", **cfg)
    return conn


def sql_statements(path: Path) -> list[str]:
    """Split schema.sql into statements (no procedures or semicolons inside strings in this file)."""
    lines = [ln.split("--", 1)[0] for ln in path.read_text().splitlines()]
    return [st.strip() for st in "\n".join(lines).split(";") if st.strip()]


def py_rows(df: pd.DataFrame) -> list[tuple]:
    """DataFrame -> tuples of plain Python values (PyMySQL cannot escape numpy or pandas NA types)."""
    def conv(v):
        if v is None or (not isinstance(v, (list, dict, str)) and pd.isna(v)):
            return None
        if isinstance(v, pd.Timestamp):
            return v.to_pydatetime()
        return v.item() if hasattr(v, "item") else v
    return [tuple(conv(v) for v in row) for row in df.itertuples(index=False, name=None)]


def load_rds(frames: dict[str, pd.DataFrame], dq: DQLog | None, secret_id: str | None, init_schema: bool,
             schema_path: Path, tables: dict[str, dict[str, list[str]]] | None = None) -> None:
    """Idempotent load into RDS for MySQL: bulk insert into a temporary staging table, then
    INSERT ... SELECT ... ON DUPLICATE KEY UPDATE into the real table. One transaction per run.

    Covers every table in `tables` (default: the silver TABLES) in foreign-key order, including qualifying,
    weather, race_control and track_status_period. The REPLACE_BY_RACE tables first delete the staged races'
    existing rows, so a re-pull with fewer messages or samples leaves no stale rows behind. Generated columns are
    never written. src/gold/build_gold.py passes the gold star-schema tables with sql/gold_schema.sql.
    """
    tables = TABLES if tables is None else tables
    missing = [t for t in tables if t not in frames]
    if missing:
        raise ValueError(f"load_rds: frames missing tables {missing}")
    conn = db_connect(secret_id)
    try:
        with conn.cursor() as cur:
            if init_schema:   # DDL auto-commits in MySQL, so it runs before the data transaction
                for st in sql_statements(schema_path):
                    cur.execute(st)
            # tables rebuilt wholesale (gold): empty them children-first so foreign keys never block the delete
            for table in reversed([t for t, s in tables.items() if s.get("replace") == "all"]):
                cur.execute(f"DELETE FROM `{table}`")
            for table, spec in tables.items():
                cols = [c for c in spec["cols"] if c not in spec.get("generated", [])]
                df = frames[table].reindex(columns=cols)
                if df.empty:
                    continue
                pk = spec["pk"]
                col_list = ", ".join(f"`{c}`" for c in cols)
                stg = f"stg_{table}"
                cur.execute(f"DROP TEMPORARY TABLE IF EXISTS {stg}")
                cur.execute(f"CREATE TEMPORARY TABLE {stg} LIKE `{table}`")   # LIKE copies no foreign keys
                cur.executemany(f"INSERT INTO {stg} ({col_list}) VALUES ({', '.join(['%s'] * len(cols))})",
                                py_rows(df))
                if table == "driver_id_map":
                    # extend an existing mapping period instead of creating a new row each season
                    cur.execute(f"""
                        UPDATE driver_id_map m JOIN {stg} s
                          ON m.source_system = s.source_system AND m.source_key = s.source_key
                         AND m.driver_id = s.driver_id
                         AND s.valid_from_season BETWEEN m.valid_from_season AND m.valid_to_season + 1
                        SET m.valid_to_season = GREATEST(m.valid_to_season, s.valid_to_season)""")
                    cur.execute(f"""
                        INSERT IGNORE INTO driver_id_map ({col_list})
                        SELECT {", ".join(f"s.`{c}`" for c in cols)} FROM {stg} s
                        WHERE NOT EXISTS (SELECT 1 FROM driver_id_map m
                                          WHERE m.source_system = s.source_system AND m.source_key = s.source_key
                                            AND s.valid_from_season BETWEEN m.valid_from_season AND m.valid_to_season)""")
                else:
                    if table in REPLACE_BY_RACE:
                        cur.execute(f"DELETE t FROM `{table}` t JOIN (SELECT DISTINCT race_id FROM {stg}) s "
                                    f"ON t.race_id = s.race_id")
                    updates = [c for c in cols if c not in pk]
                    set_clause = ", ".join(f"`{c}` = s.`{c}`" for c in updates) or f"`{pk[0]}` = s.`{pk[0]}`"
                    cur.execute(f"INSERT INTO `{table}` ({col_list}) "
                                f"SELECT {', '.join(f's.`{c}`' for c in cols)} FROM {stg} s "
                                f"ON DUPLICATE KEY UPDATE {set_clause}")
                cur.execute(f"DROP TEMPORARY TABLE {stg}")
                LOG.info("rds upsert %s: %d rows", table, len(df))
            if dq is not None and dq.rejections:
                rej = pd.DataFrame(dq.rejections)[["run_id", "table_name", "rule", "record", "logged_at"]]
                cur.executemany("INSERT INTO dq_rejection (run_id, table_name, `rule`, record, logged_at) "
                                "VALUES (%s, %s, %s, %s, %s)", py_rows(rej))
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def load_dynamodb(items: list[dict], table_name: str, create: bool) -> None:
    import boto3
    ddb = boto3.resource("dynamodb")
    if create:
        existing = {t.name for t in ddb.tables.all()}
        if table_name not in existing:
            t = ddb.create_table(
                TableName=table_name, BillingMode="PAY_PER_REQUEST",
                KeySchema=[{"AttributeName": "race_id", "KeyType": "HASH"},
                           {"AttributeName": "lap_number", "KeyType": "RANGE"}],
                AttributeDefinitions=[{"AttributeName": "race_id", "AttributeType": "S"},
                                      {"AttributeName": "lap_number", "AttributeType": "N"}],
                Tags=[{"Key": "project", "Value": "race-strategy"}])
            t.wait_until_exists()
    table = ddb.Table(table_name)
    with table.batch_writer(overwrite_by_pkeys=["race_id", "lap_number"]) as bw:
        for it in items:
            bw.put_item(Item=it)   # only ints, strings, bools and None, so no Decimal conversion needed
    LOG.info("dynamodb put %d items into %s", len(items), table_name)


# --------------------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------------------
def parse_rounds(spec: str | None, available: list[int]) -> list[int]:
    if not spec or spec == "all":
        return available
    if spec == "latest":
        return available[-1:]
    rounds: set[int] = set()
    for part in spec.split(","):
        if "-" in part:
            a, b = part.split("-")
            rounds.update(range(int(a), int(b) + 1))
        else:
            rounds.add(int(part))
    return [r for r in sorted(rounds) if r in available]


def concat_frames(parts: Iterable[dict[str, pd.DataFrame]]) -> dict[str, pd.DataFrame]:
    parts = list(parts)
    out = {}
    for table, spec in TABLES.items():
        dfs = [p[table] for p in parts if table in p and not p[table].empty]
        out[table] = pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame(columns=spec["cols"])
    return out


def run(season: int, rounds_spec: str | None, out_dir: Path, s3_bucket: str | None = None,
        use_openf1: bool = True, only_completed: bool = True) -> tuple[dict[str, pd.DataFrame], list[dict], DQLog]:
    dq = DQLog(run_id=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + uuid.uuid4().hex[:6])
    bronze = Bronze(out_dir, s3_bucket)
    # Jolpica: burst 4/s, sustained 500/h. OpenF1 free tier: 3/s and 30/min. Stay under both.
    jolpica = Jolpica(HttpSource("jolpica", JOLPICA_BASE, RateLimiter(0.5, 450, 3600), bronze,
                                 "Jolpica F1 API, community-maintained (see jolpica-f1 repository terms)"))
    openf1 = OpenF1(HttpSource("openf1", OPENF1_BASE, RateLimiter(2.1, 28, 60), bronze,
                               "OpenF1 API, free historical tier (see openf1.org terms)"))

    season_meta = jolpica.season(season)
    races = {int(r["round"]): r for r in season_meta["races"]}
    if only_completed:
        today = date.today()
        races = {k: v for k, v in races.items() if date.fromisoformat(v["date"]) < today}
    rounds = parse_rounds(rounds_spec, sorted(races))
    if not rounds:
        raise SystemExit(f"No completed races match rounds '{rounds_spec}' in {season}")
    ref = build_reference_frames(season_meta)
    status_ids = dict(zip(ref["status"]["status_text"], ref["status"]["status_id"]))

    parts = [ref]
    for rnd in rounds:
        meta = races[rnd]
        race_date = date.fromisoformat(meta["date"])
        LOG.info("season %s round %s: %s", season, rnd, meta.get("raceName"))
        jol = jolpica.race(season, rnd)
        if not jol["results"]:
            dq.warn(f"{season}_{rnd:02d}", "no Jolpica results yet; race skipped")
            continue
        of1 = openf1.race(season, rnd, race_date) if use_openf1 and season >= OPENF1_FIRST_SEASON else None
        if use_openf1 and season >= OPENF1_FIRST_SEASON and of1 is None:
            dq.warn(f"{season}_{rnd:02d}", "no matching OpenF1 race session")
        parts.append(transform_race(season, meta, bronze.root, of1 is not None, status_ids, dq))

    # statuses first seen in results (fallback ids) need STATUS rows too
    known = set(ref["status"]["status_text"])
    extra = [{"status_id": i, "status_text": t, "status_category": status_category(t)}
             for t, i in status_ids.items() if t not in known]
    if extra:
        parts.append({"status": pd.DataFrame(extra)})

    frames = validate(concat_frames(parts), dq)
    items = []
    for race_id in frames["race"]["race_id"]:
        items.extend(build_leaderboard(frames, race_id))
    write_outputs(out_dir, frames, items, dq)
    LOG.info("done: %s", {t: len(df) for t, df in frames.items()} | {"leaderboard_items": len(items),
             "rejections": len(dq.rejections), "warnings": len(dq.warnings)})
    return frames, items, dq


def lambda_handler(event: dict, context: Any) -> dict:
    """AWS Lambda entry point (container image). Event: {"season": 2024, "rounds": "8"}; defaults to the
    latest completed race of the current season. Configure with environment variables."""
    season = int(event.get("season", date.today().year))
    frames, items, dq = run(season, event.get("rounds") or "latest", Path(os.getenv("WORK_DIR", "/tmp/f1")),
                            os.getenv("BRONZE_BUCKET"))
    if os.getenv("DB_SECRET_ID"):
        load_rds(frames, dq, os.getenv("DB_SECRET_ID"), False, SCHEMA_PATH)
    if os.getenv("DYNAMO_TABLE"):
        load_dynamodb(items, os.environ["DYNAMO_TABLE"], create=False)
    return {"run_id": dq.run_id, "rows": {t: len(df) for t, df in frames.items()},
            "leaderboard_items": len(items), "rejections": len(dq.rejections)}


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--season", type=int, required=True)
    p.add_argument("--rounds", default="all", help='e.g. "8", "1-5", "1,3,8", "latest" or "all" (default)')
    p.add_argument("--out", type=Path, default=Path("./data"))
    p.add_argument("--s3-bucket", help="also write bronze files to this S3 bucket")
    p.add_argument("--skip-openf1", action="store_true")
    p.add_argument("--load-rds", action="store_true", help="upsert silver tables into RDS for MySQL")
    p.add_argument("--init-schema", action="store_true", help="run schema.sql before loading")
    p.add_argument("--db-secret-id", help="Secrets Manager secret with host/username/password/dbname")
    p.add_argument("--load-dynamodb", action="store_true")
    p.add_argument("--dynamo-table", default="f1-lap-leaderboard")
    p.add_argument("--create-table", action="store_true", help="create the DynamoDB table if missing")
    p.add_argument("-v", "--verbose", action="store_true")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s", stream=sys.stdout)

    frames, items, dq = run(a.season, a.rounds, a.out, a.s3_bucket, not a.skip_openf1)
    if a.load_rds:
        load_rds(frames, dq, a.db_secret_id, a.init_schema, SCHEMA_PATH)
    if a.load_dynamodb:
        load_dynamodb(items, a.dynamo_table, a.create_table)


if __name__ == "__main__":
    main()
