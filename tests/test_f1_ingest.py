"""Tests for f1_ingest.py. No network: Jolpica and OpenF1 are replaced with small fixtures.

Run:  pytest -q
Optional integration tests:
  - MySQL:    set MYSQL_HOST/MYSQL_USER/MYSQL_PASSWORD/MYSQL_DATABASE (MySQL 8.0+)
  - DynamoDB:   uses moto if installed
"""
import json
import os
import re

import pandas as pd
import pytest

import f1_ingest as fi

SEASON, ROUND = 2024, 8


def jolpica_payload(path: str, params: dict):
    """Minimal Jolpica-shaped responses for one race with three drivers and three laps."""
    mr = lambda key, body, total=1: {"MRData": {"total": str(total), "limit": "100", "offset": "0", key: body}}
    drv = {
        "leclerc": {"driverId": "leclerc", "permanentNumber": "16", "code": "LEC", "givenName": "Charles",
                    "familyName": "Leclerc", "dateOfBirth": "1997-10-16", "nationality": "Monegasque"},
        "piastri": {"driverId": "piastri", "permanentNumber": "81", "code": "PIA", "givenName": "Oscar",
                    "familyName": "Piastri", "dateOfBirth": "2001-04-06", "nationality": "Australian"},
        "perez": {"driverId": "perez", "permanentNumber": "11", "code": "PER", "givenName": "Sergio",
                  "familyName": "Pérez", "dateOfBirth": "1990-01-26", "nationality": "Mexican"},
    }
    cons = {"ferrari": {"constructorId": "ferrari", "name": "Ferrari", "nationality": "Italian"},
            "mclaren": {"constructorId": "mclaren", "name": "McLaren", "nationality": "British"},
            "red_bull": {"constructorId": "red_bull", "name": "Red Bull", "nationality": "Austrian"}}
    race = {"season": "2024", "round": "8", "raceName": "Monaco Grand Prix", "date": "2024-05-26", "time": "13:00:00Z",
            "Circuit": {"circuitId": "monaco", "circuitName": "Circuit de Monaco",
                        "Location": {"lat": "43.7347", "long": "7.42056", "locality": "Monte-Carlo", "country": "Monaco"}}}
    if path == "2024/seasons/":
        return mr("SeasonTable", {"Seasons": [{"season": "2024", "url": "https://en.wikipedia.org/wiki/2024"}]})
    if path == "2024/races/":
        return mr("RaceTable", {"Races": [race]})
    if path == "2024/status/":
        return mr("StatusTable", {"Status": [{"statusId": "1", "status": "Finished"},
                                             {"statusId": "3", "status": "Accident"}]}, 2)
    if path == "2024/8/results/":
        res = [
            {"number": "16", "position": "1", "points": "25", "Driver": drv["leclerc"], "Constructor": cons["ferrari"],
             "grid": "1", "laps": "3", "status": "Finished"},
            {"number": "81", "position": "2", "points": "18", "Driver": drv["piastri"], "Constructor": cons["mclaren"],
             "grid": "2", "laps": "3", "status": "Finished"},
            {"number": "11", "position": "3", "points": "0", "Driver": drv["perez"], "Constructor": cons["red_bull"],
             "grid": "18", "laps": "1", "status": "Collision damage"},   # not in status list -> fallback id
        ]
        return mr("RaceTable", {"Races": [{**race, "Results": res}]}, 3)
    if path == "2024/8/qualifying/":
        q = [{"number": "16", "position": "1", "Driver": drv["leclerc"], "Constructor": cons["ferrari"],
              "Q1": "1:11.584", "Q2": "1:10.825", "Q3": "1:10.270"},
             {"number": "81", "position": "2", "Driver": drv["piastri"], "Constructor": cons["mclaren"],
              "Q1": "1:11.500", "Q2": "1:10.756", "Q3": "1:10.424"},
             {"number": "11", "position": "18", "Driver": drv["perez"], "Constructor": cons["red_bull"],
              "Q1": "1:12.060"}]
        return mr("RaceTable", {"Races": [{**race, "QualifyingResults": q}]}, 3)
    if path == "2024/8/laps/":
        laps = [
            {"number": "1", "Timings": [{"driverId": "leclerc", "position": "1", "time": "1:20.000"},
                                         {"driverId": "piastri", "position": "2", "time": "1:21.000"},
                                         {"driverId": "perez", "position": "3", "time": "1:25.500"}]},
            {"number": "2", "Timings": [{"driverId": "leclerc", "position": "1", "time": "1:19.000"},
                                         {"driverId": "piastri", "position": "2", "time": "1:19.500"}]},
            {"number": "3", "Timings": [{"driverId": "leclerc", "position": "1", "time": "1:18.000"},
                                         {"driverId": "piastri", "position": "2", "time": "bad"}]},   # unparsable
        ]
        return mr("RaceTable", {"Races": [{**race, "Laps": laps}]}, 8)
    if path == "2024/8/pitstops/":
        return mr("RaceTable", {"Races": [{**race, "PitStops": [
            {"driverId": "leclerc", "lap": "2", "stop": "1", "time": "15:10:00", "duration": "24.123"},
            {"driverId": "piastri", "lap": "2", "stop": "1", "time": "15:10:05", "duration": "1:05.000"}]}]}, 2)
    raise AssertionError(f"unexpected Jolpica path {path}")


SESSION = 9523


def openf1_payload(path: str, params: dict):
    """OpenF1-shaped responses. Lights out 13:00:00; Leclerc's laps end at 13:01:20, 13:02:39 and 13:03:57."""
    sk = {"session_key": SESSION, "meeting_key": 1236}
    if path == "sessions":
        return [{**sk, "session_name": "Race", "date_start": "2024-05-26T13:00:00+00:00",
                 "circuit_short_name": "Monte Carlo"}]
    if path == "drivers":
        return [{**sk, "driver_number": 16, "name_acronym": "LEC"}, {**sk, "driver_number": 81, "name_acronym": "PIA"},
                {**sk, "driver_number": 11, "name_acronym": "PER"}]
    if path == "stints":
        return [{**sk, "driver_number": 16, "stint_number": 1, "compound": "MEDIUM", "lap_start": 1, "lap_end": 2,
                 "tyre_age_at_start": 0},
                {**sk, "driver_number": 16, "stint_number": 2, "compound": "HARD", "lap_start": 3, "lap_end": 3,
                 "tyre_age_at_start": 0},
                {**sk, "driver_number": 81, "stint_number": 1, "compound": "MEDIUM", "lap_start": 1, "lap_end": 3,
                 "tyre_age_at_start": 3},                                  # used set from qualifying
                {**sk, "driver_number": 11, "stint_number": 1, "compound": "SOFT", "lap_start": None,
                 "lap_end": None, "tyre_age_at_start": 0}]                 # OpenF1 sometimes omits the laps
    if path == "pit":
        return [{**sk, "driver_number": 16, "lap_number": 2, "pit_duration": 24.1}]
    if path == "weather":
        base = {**sk, "air_temperature": 21.0, "track_temperature": 30.0, "humidity": 70.0, "pressure": 1012.0,
                "wind_speed": 1.5, "wind_direction": 200}
        return [{**base, "date": "2024-05-26T12:50:00+00:00", "rainfall": 0},
                {**base, "date": "2024-05-26T13:02:00+00:00", "rainfall": 1}]
    if path == "race_control":
        m = lambda t, lap, cat, flag, scope, sector, msg: {  # noqa: E731
            **sk, "date": f"2024-05-26T{t}+00:00", "lap_number": lap, "category": cat, "flag": flag, "scope": scope,
            "sector": sector, "driver_number": None, "message": msg}
        return [m("12:20:00", 1, "Flag", "GREEN", "Track", None, "GREEN LIGHT - PIT EXIT OPEN"),
                m("13:01:30", 2, "Flag", "YELLOW", "Sector", 5, "YELLOW IN TRACK SECTOR 5"),
                m("13:01:40", 2, "Flag", "CLEAR", "Sector", 5, "CLEAR IN TRACK SECTOR 5"),
                m("13:03:57", 3, "Flag", "CHEQUERED", "Track", None, "CHEQUERED FLAG")]
    raise AssertionError(f"unexpected OpenF1 path {path}")


@pytest.fixture
def pipeline(tmp_path, monkeypatch):
    def fake_get(self, path, params=None, retries=5):
        return jolpica_payload(path, params) if self.name == "jolpica" else openf1_payload(path, params)
    monkeypatch.setattr(fi.HttpSource, "get", fake_get)
    monkeypatch.setattr(fi.RateLimiter, "wait", lambda self: None)
    frames, items, dq = fi.run(SEASON, "8", tmp_path)
    return frames, items, dq, tmp_path


# ---------------------------------------------------------------- unit tests
@pytest.mark.parametrize("raw,ms", [("1:31.447", 91447), ("22.345", 22345), ("1:02:03.5", 3723500),
                                    ("", None), (None, None), ("bad", None), (24.1, 24100)])
def test_parse_time_ms(raw, ms):
    assert fi.parse_time_ms(raw) == ms


@pytest.mark.parametrize("text,cat", [("Finished", "FINISHED"), ("+1 Lap", "LAPPED"), ("+3 Laps", "LAPPED"),
                                      ("Lapped", "LAPPED"), ("Engine", "DNF"), ("Disqualified", "DSQ"),
                                      ("Did not start", "DNS")])
def test_status_category(text, cat):
    assert fi.status_category(text) == cat


def test_relative_compounds_2018_names():
    mapped, notes = fi.relative_compounds(pd.Series(["ULTRASOFT", "SUPERSOFT", "SOFT", "INTERMEDIATE", None]))
    assert list(mapped) == ["SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "UNKNOWN"]
    assert notes == []


def test_relative_compounds_modern_names_unchanged():
    mapped, _ = fi.relative_compounds(pd.Series(["SOFT", "MEDIUM", "HARD", "TEST_UNKNOWN"]))
    assert list(mapped) == ["SOFT", "MEDIUM", "HARD", "UNKNOWN"]


def test_parse_rounds():
    assert fi.parse_rounds("1-3,8", [1, 2, 3, 4, 8]) == [1, 2, 3, 8]
    assert fi.parse_rounds("latest", [1, 2, 3]) == [3]
    assert fi.parse_rounds("all", [1, 2]) == [1, 2]


# ---------------------------------------------------------------- pipeline tests
def test_silver_tables_have_expected_rows(pipeline):
    frames, _, _, _ = pipeline
    assert list(frames["race"]["race_id"]) == ["2024_08_monaco"]
    assert frames["race"].iloc[0]["openf1_session_key"] == SESSION
    assert frames["race"].iloc[0]["scheduled_laps"] == 3
    assert len(frames["result"]) == 3 and len(frames["driver"]) == 3
    assert frames["circuit"].iloc[0]["circuit_type"] == "street"
    assert set(frames["tire_compound"]["compound_name"]) >= {"SOFT", "MEDIUM", "HARD"}
    for table, spec in fi.TABLES.items():
        assert list(frames[table].columns) == spec["cols"], table


def test_lap_pit_flags_from_jolpica(pipeline):
    lap = pipeline[0]["lap"].set_index(["result_id", "lap_number"])
    assert bool(lap.loc[("2024_08_monaco_leclerc", 2)]["is_pit_in"])          # Jolpica stop on lap 2
    assert bool(lap.loc[("2024_08_monaco_leclerc", 3)]["is_pit_out"])
    assert not bool(lap.loc[("2024_08_monaco_leclerc", 1)]["is_pit_in"])
    assert lap.loc[("2024_08_monaco_leclerc", 2)]["lap_time_ms"] == 79000
    assert pd.isna(lap.loc[("2024_08_monaco_piastri", 3)]["lap_time_ms"])   # "bad" kept as null, not invented
    assert "is_accurate" not in lap.columns                                   # FastF1 leftover dropped


def test_stints_and_tyre_age(pipeline):
    st = pipeline[0]["stint"].set_index(["result_id", "stint_number"])
    assert st.loc[("2024_08_monaco_leclerc", 2)]["compound_id"] == fi.COMPOUND_ID["HARD"]
    assert st.loc[("2024_08_monaco_piastri", 1)]["tyre_age_start"] == 3
    assert pd.isna(st.loc[("2024_08_monaco_perez", 1)]["lap_start"])         # kept; lap range unknown


def test_qualifying(pipeline):
    q = pipeline[0]["qualifying"].set_index("driver_id")
    assert q.loc["leclerc", "quali_position"] == 1 and q.loc["leclerc", "best_ms"] == 70270
    assert pd.isna(q.loc["perez", "q2_ms"]) and q.loc["perez", "best_ms"] == 72060
    assert set(q["race_id"]) == {"2024_08_monaco"}


def test_weather(pipeline):
    w = pipeline[0]["weather"]
    assert list(w["is_pre_start"]) == [True, False]                           # before / after the session start
    assert list(w["rainfall"]) == [False, True]
    assert str(w["sample_utc"].iat[0]) == "2024-05-26 12:50:00"               # naive UTC for MySQL DATETIME


def test_race_control_and_track_status(pipeline):
    frames = pipeline[0]
    rc, tsp = frames["race_control"], frames["track_status_period"]
    assert list(rc["message_seq"]) == [1, 2, 3, 4]
    assert list(tsp["status"]) == ["YELLOW"] and tsp["sector"].iat[0] == 5
    assert str(frames["race"]["race_start_utc_est"].iat[0]) == "2024-05-26 13:00:00"   # chequered-flag anchor
    lap = frames["lap"].set_index(["result_id", "lap_number"])
    assert lap.loc[("2024_08_monaco_leclerc", 2), "track_status"] == "YELLOW"
    assert lap.loc[("2024_08_monaco_leclerc", 1), "track_status"] == "GREEN"
    assert lap.loc[("2024_08_monaco_perez", 1), "track_status"] == "GREEN"
    assert set(frames["lap"]["track_status"]) <= set(fi.TRACK_STATUSES)


def test_driver_id_map(pipeline):
    m = pipeline[0]["driver_id_map"]
    row = m[(m.source_system == "openf1_driver_number") & (m.source_key == "81")].iloc[0]
    assert row.driver_id == "piastri" and row.valid_from_season == 2024


def test_dq_log(pipeline):
    _, _, dq, out = pipeline
    msgs = " | ".join(w["message"] for w in dq.warnings)
    assert "Collision damage" in msgs                        # unknown status flagged
    assert "65000 ms pit-lane time" in msgs                  # long stop flagged, not rejected
    assert (out / "dq" / f"warnings_{dq.run_id}.csv").exists()
    assert pipeline[0]["status"]["status_text"].is_unique


def test_bronze_saved_unchanged(pipeline):
    out = pipeline[3]
    f = out / "bronze/source=jolpica/season=2024/round=08/results_offset00000.json"
    body = json.loads(f.read_text())
    assert body["_meta"]["source"] == "jolpica" and "accessed_at" in body["_meta"]
    assert body["data"]["MRData"]["RaceTable"]["Races"][0]["Results"][0]["Driver"]["code"] == "LEC"


def test_leaderboard_items(pipeline):
    _, items, _, out = pipeline
    by_lap = {i["lap_number"]: i for i in items}
    assert sorted(by_lap) == [1, 2, 3]
    lap2 = by_lap[2]["positions"]
    assert [p["driver"] for p in lap2] == ["LEC", "PIA"]
    assert lap2[1]["gap_ms"] == 1500 and lap2[1]["interval_ms"] == 1500   # (81+79.5) - (80+79)
    assert lap2[0]["pitted"] is True and lap2[0]["compound"] == "MEDIUM" and lap2[0]["tyre_age"] == 2
    assert lap2[1]["tyre_age"] == 5                                           # 3 laps old at the start
    assert by_lap[1]["positions"][2]["compound"] is None                      # Perez: stint has no lap range
    assert by_lap[3]["positions"][1]["gap_ms"] is None                    # missing lap time -> no gap
    lines = (out / "dynamodb/race_leaderboard.jsonl").read_text().splitlines()
    assert len(lines) == 3
    for it in items:   # DynamoDB rejects Python floats
        assert all(not isinstance(v, float) for p in it["positions"] for v in p.values())


# ---------------------------------------------------------------- schema consistency (B2)
def schema_columns() -> dict[str, list[str]]:
    """Column names of every CREATE TABLE in sql/schema.sql, in order."""
    out = {}
    for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\) ENGINE", fi.SCHEMA_PATH.read_text(),
                                 re.S):
        cols = []
        for line in body.splitlines():
            m = re.match(r"\s+(\w+)\s+[A-Z]", line.split("--")[0])
            if m and m.group(1) not in ("PRIMARY", "UNIQUE", "KEY", "CONSTRAINT"):
                cols.append(m.group(1))
        out[name] = cols
    return out


def test_tables_match_schema():
    """Every table the loader writes exists in schema.sql with exactly these columns in this order."""
    schema = schema_columns()
    for table, spec in fi.TABLES.items():
        assert table in schema, f"{table} missing from schema.sql"
        assert spec["cols"] == schema[table], table
    assert set(schema) - set(fi.TABLES) == {"dq_rejection"}                   # written separately by load_rds
    for t in ("weather", "qualifying", "race_control", "track_status_period"):
        assert t in fi.TABLES


def test_tables_in_foreign_key_order():
    order = list(fi.TABLES)
    for child, parents in {"race": ["season", "circuit"], "result": ["race", "driver", "constructor", "status"],
                           "qualifying": ["race", "driver", "constructor"], "lap": ["result"],
                           "stint": ["result", "tire_compound"], "weather": ["race"],
                           "race_control": ["race", "driver"], "track_status_period": ["race"]}.items():
        for p in parents:
            assert order.index(p) < order.index(child), f"{p} must load before {child}"


def test_track_status_check_constraint():
    """ck_lap_track_status accepts only the race-control names; the Python DQ rule mirrors it."""
    ddl = fi.SCHEMA_PATH.read_text()
    m = re.search(r"CONSTRAINT ck_lap_track_status CHECK \(track_status IN \(([^)]*)\)\)", ddl)
    assert m, "ck_lap_track_status missing"
    assert {v.strip(" '") for v in m.group(1).split(",")} == set(fi.TRACK_STATUSES) == \
        {"GREEN", "YELLOW", "VSC", "SC", "RED"}
    rule = dict(fi.RANGE_RULES["lap"])["track_status in GREEN/YELLOW/VSC/SC/RED"]
    d = pd.DataFrame({"track_status": ["GREEN", "SC", None, "4", "1", "SCVSC"]})
    assert list(rule(d)) == [True, True, True, False, False, False]           # legacy FastF1 codes rejected


def test_generated_columns_are_declared_and_not_loaded():
    """STORED generated columns: declared AS (...) STORED in schema.sql, listed as generated, never inserted."""
    ddl = fi.SCHEMA_PATH.read_text()
    for table, spec in fi.TABLES.items():
        for col in spec.get("generated", []):
            assert col in spec["cols"], (table, col)
            assert re.search(rf"\n\s+{col}\s+\w+\s+AS \(", ddl), f"{table}.{col} is not a generated column"
    assert fi.TABLES["lap"]["generated"] == ["is_neutralised"]
    assert fi.TABLES["qualifying"]["generated"] == ["best_ms"]


def test_load_rds_skips_generated_columns(pipeline, monkeypatch):
    """The loader's INSERT column lists leave out generated columns (MySQL rejects writes to them)."""
    sql = []

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, q, *a): sql.append(q)
        def executemany(self, q, rows): sql.append(q)

    class Conn:
        def cursor(self): return Cur()
        def commit(self): pass
        def rollback(self): pass
        def close(self): pass

    monkeypatch.setattr(fi, "db_connect", lambda secret_id: Conn())
    fi.load_rds(pipeline[0], pipeline[2], None, False, fi.SCHEMA_PATH)
    inserts = [q for q in sql if q.startswith("INSERT INTO `lap`") or q.startswith("INSERT INTO `qualifying`")]
    assert len(inserts) == 2
    assert all("`is_neutralised`" not in q and "`best_ms`" not in q for q in inserts)
    assert any("`track_status`" in q for q in inserts)


def test_validate_rejects_legacy_track_status():
    dq = fi.DQLog("t")
    lap = pd.DataFrame({"result_id": ["r1", "r1"], "lap_number": [1, 2], "track_status": ["GREEN", "4"]})
    frames = {"result": pd.DataFrame({"result_id": ["r1"], "race_id": ["x"], "driver_id": ["d"],
                                      "constructor_id": ["c"], "status_id": [1]}),
              "race": pd.DataFrame({"race_id": ["x"]}), "lap": lap}
    out = fi.validate(frames, dq)
    assert list(out["lap"]["track_status"]) == ["GREEN"]
    assert any(r["table_name"] == "lap" and "track_status" in r["rule"] for r in dq.rejections)


def test_load_rds_requires_every_table(pipeline):
    frames = {t: df for t, df in pipeline[0].items() if t != "weather"}
    with pytest.raises(ValueError, match="weather"):
        fi.load_rds(frames, pipeline[2], None, False, fi.SCHEMA_PATH)


def test_sql_statements_parse_new_tables():
    stmts = fi.sql_statements(fi.SCHEMA_PATH)
    for t in ("weather", "qualifying", "race_control", "track_status_period"):
        assert any(st.startswith(f"CREATE TABLE IF NOT EXISTS {t} ") for st in stmts), t


# ---------------------------------------------------------------- optional integration tests
@pytest.mark.skipif(not os.getenv("MYSQL_USER"), reason="set MYSQL_HOST, MYSQL_USER etc. to run against MySQL")
def test_load_rds_idempotent(pipeline):
    frames, _, dq, _ = pipeline
    schema = fi.SCHEMA_PATH
    fi.load_rds(frames, dq, None, True, schema)
    fi.load_rds(frames, dq, None, False, schema)       # second run must not duplicate anything
    conn = fi.db_connect(None)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM result WHERE race_id = '2024_08_monaco'")
        assert cur.fetchone()[0] == 3
        cur.execute("SELECT count(*) FROM lap WHERE result_id LIKE '2024_08_monaco_%'")
        assert cur.fetchone()[0] == len(frames["lap"])
        cur.execute("SELECT valid_from_season, valid_to_season FROM driver_id_map "
                    "WHERE source_system = 'openf1_driver_number' AND source_key = '16'")
        assert list(cur.fetchall()) == [(2024, 2024)]
        cur.execute("SELECT family_name FROM driver WHERE driver_id = 'perez'")
        assert cur.fetchone()[0] == "Pérez"                                   # utf8mb4 round trip
        cur.execute("SELECT start_time_utc FROM race WHERE race_id = '2024_08_monaco'")
        assert str(cur.fetchone()[0]) == "2024-05-26 13:00:00"
        for t in ("qualifying", "weather", "race_control", "track_status_period"):
            cur.execute(f"SELECT count(*) FROM {t} WHERE race_id = '2024_08_monaco'")
            assert cur.fetchone()[0] == len(frames[t]), t
    conn.close()


def test_load_dynamodb_with_moto(pipeline, monkeypatch):
    moto = pytest.importorskip("moto")
    import boto3
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with moto.mock_aws():
        fi.load_dynamodb(pipeline[1], "race_leaderboard", create=True)
        t = boto3.resource("dynamodb").Table("race_leaderboard")
        item = t.get_item(Key={"race_id": "2024_08_monaco", "lap_number": 2})["Item"]
        assert item["positions"][0]["driver"] == "LEC"
        q = t.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("race_id").eq("2024_08_monaco"),
                    ScanIndexForward=False, Limit=1)
        assert q["Items"][0]["lap_number"] == 3
