"""Build the gold star schema (sql/gold_schema.sql) from the silver CSVs.

Reads   data/silver/*.csv
Writes  data/gold/<table>.csv (same columns and order as sql/gold_schema.sql)
        and, with --load-rds, loads them into RDS for MySQL with the same staged loader as silver.

Gold is rebuilt wholesale from silver on every run, so surrogate keys only need to be deterministic within a build:
each dimension is numbered in a fixed sort order of its business key. Checks that every fact row joins to every
dimension and that fact row counts match silver run on every build (they raise on failure).

Usage: python src/gold/build_gold.py [--load-rds] [--init-schema] [--db-secret-id ID]
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.build_features import wet_races  # noqa: E402
from features.common import ROOT, SILVER, load  # noqa: E402

GOLD = ROOT / "data" / "gold"
GOLD_SCHEMA_PATH = ROOT / "sql" / "gold_schema.sql"
NEUTRAL = ("SC", "VSC", "RED")
TRACK_STATUS = {"GREEN": 0, "YELLOW": 1, "VSC": 2, "SC": 3, "RED": 4, "UNKNOWN": 9}
COMPOUND_CODE = {"SOFT": "S", "MEDIUM": "M", "HARD": "H", "INTERMEDIATE": "I", "WET": "W", "UNKNOWN": "U"}
UNKNOWN_COMPOUND = 9
NO_STRATEGY = 0
POSITION_AFTER_LAPS = 3

# Column order of every gold table (matches sql/gold_schema.sql), in foreign-key load order. "replace": "all" makes
# f1_ingest.load_rds empty the table before loading, so a rebuild leaves no stale rows.
_DIMS = {
    "dim_race": (["race_key", "race_id", "season_year", "round", "race_name", "race_date", "start_time_utc",
                  "scheduled_laps", "is_wet_race", "race_rain_share", "sc_periods", "vsc_periods", "red_flags",
                  "pre_air_temp_c", "pre_track_temp_c"], ["race_key"]),
    "dim_circuit": (["circuit_key", "circuit_id", "circuit_name", "locality", "country", "lat", "lng",
                     "circuit_type"], ["circuit_key"]),
    "dim_driver": (["driver_key", "driver_id", "driver_code", "permanent_number", "driver_name", "nationality"],
                   ["driver_key"]),
    "dim_constructor": (["constructor_key", "constructor_id", "constructor_name", "nationality", "team_lineage"],
                        ["constructor_key"]),
    "dim_status": (["status_key", "status_id", "status_text", "status_category"], ["status_key"]),
    "dim_tire_compound": (["compound_key", "compound_name", "compound_code", "is_slick", "colour_hex"],
                          ["compound_key"]),
    "dim_track_status": (["track_status_key", "track_status", "is_neutralised"], ["track_status_key"]),
    "dim_strategy": (["strategy_key", "strategy_signature", "n_stints", "stop_count", "start_compound",
                      "uses_wet_tyres"], ["strategy_key"]),
}
_FACTS = {
    "fact_race_result": (["race_key", "driver_key", "circuit_key", "constructor_key", "status_key", "strategy_key",
                          "grid", "quali_position", "finish_position", "points", "laps_completed",
                          "positions_gained", "is_win", "is_podium", "is_points_finish", "is_dnf", "pit_stop_count",
                          "total_pit_lane_ms", "best_lap_ms"], ["race_key", "driver_key"]),
    "fact_stint": (["race_key", "driver_key", "stint_number", "circuit_key", "constructor_key", "compound_key",
                    "lap_start", "lap_end", "stint_laps", "tyre_age_start", "green_laps", "avg_green_lap_ms",
                    "is_final_stint"], ["race_key", "driver_key", "stint_number"]),
    "fact_pit_stop": (["race_key", "driver_key", "stop_number", "circuit_key", "constructor_key", "lap_number",
                       "lap_pct", "pit_lane_ms", "compound_before_key", "compound_after_key",
                       "is_under_neutralisation", "position_before", "position_after", "positions_change"],
                      ["race_key", "driver_key", "stop_number"]),
    "fact_lap": (["race_key", "driver_key", "lap_number", "circuit_key", "constructor_key", "compound_key",
                  "track_status_key", "lap_time_ms", "position", "tyre_age", "is_pit_in", "is_pit_out"],
                 ["race_key", "driver_key", "lap_number"]),
}
GOLD_TABLES: dict[str, dict] = {t: {"cols": c, "pk": pk, "replace": "all"} for t, (c, pk) in {**_DIMS, **_FACTS}.items()}
FACT_DIMS = {"race_key": "dim_race", "driver_key": "dim_driver", "circuit_key": "dim_circuit",
             "constructor_key": "dim_constructor", "status_key": "dim_status", "strategy_key": "dim_strategy",
             "compound_key": "dim_tire_compound", "compound_before_key": "dim_tire_compound",
             "compound_after_key": "dim_tire_compound", "track_status_key": "dim_track_status"}
SILVER_TABLES = ("race", "circuit", "driver", "constructor", "status", "tire_compound", "result", "qualifying",
                 "lap", "pit_stop", "stint", "weather", "race_control", "track_status_period")
# DECIMAL columns in sql/gold_schema.sql; every other numeric column is an integer (written without ".0")
DECIMAL_COLS = {"points", "lap_pct", "race_rain_share", "pre_air_temp_c", "pre_track_temp_c", "lat", "lng"}
BOOL_COLS = {"is_wet_race", "is_slick", "is_neutralised", "uses_wet_tyres", "is_win", "is_podium",
             "is_points_finish", "is_dnf", "is_final_stint", "is_under_neutralisation", "is_pit_in", "is_pit_out"}


def typed(df: pd.DataFrame) -> pd.DataFrame:
    """Nullable integers and plain booleans, so the CSVs and the MySQL load match the DDL types."""
    df = df.copy()
    for c in df.columns:
        if c in BOOL_COLS:
            df[c] = df[c].astype(bool)
        elif c not in DECIMAL_COLS and pd.api.types.is_numeric_dtype(df[c]):
            df[c] = pd.to_numeric(df[c]).round().astype("Int64")
    return df


def _bool(s: pd.Series) -> pd.Series:
    return s.astype(str).str.lower().eq("true")


def _keyed(df: pd.DataFrame, sort_by: list[str], key: str, start: int = 1) -> pd.DataFrame:
    df = df.sort_values(sort_by).reset_index(drop=True)
    df.insert(0, key, np.arange(start, start + len(df)))
    return df


# --------------------------------------------------------------------------------------
# Dimensions
# --------------------------------------------------------------------------------------
def dim_race(s: dict[str, pd.DataFrame]) -> pd.DataFrame:
    r = s["race"].copy()
    w = s["weather"]
    pre, in_race = w[_bool(w.is_pre_start)], w[~_bool(w.is_pre_start)]
    # count periods that start before the chequered flag (e.g. 2023 Albert Park had a 4th, post-race red flag)
    rc = s["race_control"]
    chequered = pd.to_datetime(rc[rc.flag.eq("CHEQUERED")].groupby("race_id").message_utc.min())
    tsp = s["track_status_period"]
    end = tsp.race_id.map(chequered)
    tsp = tsp[end.isna() | (pd.to_datetime(tsp.start_utc) < end)]
    count = lambda status: r.race_id.map(tsp[tsp.status == status].groupby("race_id").size()).fillna(0)  # noqa: E731
    wet = wet_races(w)
    r["is_wet_race"] = r.race_id.map(wet).fillna(False).astype(bool)
    r["race_rain_share"] = r.race_id.map(_bool(in_race.rainfall).groupby(in_race.race_id).mean()).round(3)
    r["sc_periods"], r["vsc_periods"], r["red_flags"] = count("SC"), count("VSC"), count("RED")
    r["pre_air_temp_c"] = r.race_id.map(pre.groupby("race_id").air_temp_c.mean()).round(1)
    track = pre.track_temp_c.where(pre.track_temp_c >= 5)                    # sensor glitches, as in features
    r["pre_track_temp_c"] = r.race_id.map(track.groupby(pre.race_id).mean()).round(1)
    r["race_date"] = pd.to_datetime(r.race_date)
    return _keyed(r, ["race_date", "race_id"], "race_key")[GOLD_TABLES["dim_race"]["cols"]]


def dim_simple(s: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    d = s["driver"].assign(driver_name=lambda x: (x.given_name.fillna("") + " " + x.family_name).str.strip())
    tc = s["tire_compound"].rename(columns={"compound_id": "compound_key"})
    tc["compound_code"] = tc.compound_name.map(COMPOUND_CODE)
    tc["is_slick"] = _bool(tc.is_slick)
    ts = pd.DataFrame({"track_status": list(TRACK_STATUS), "track_status_key": list(TRACK_STATUS.values())})
    ts["is_neutralised"] = ts.track_status.isin(NEUTRAL)
    return {
        "dim_circuit": _keyed(s["circuit"], ["circuit_id"], "circuit_key")[GOLD_TABLES["dim_circuit"]["cols"]],
        "dim_driver": _keyed(d, ["driver_id"], "driver_key")[GOLD_TABLES["dim_driver"]["cols"]],
        "dim_constructor": _keyed(s["constructor"], ["constructor_id"], "constructor_key")[
            GOLD_TABLES["dim_constructor"]["cols"]],
        "dim_status": _keyed(s["status"], ["status_id"], "status_key")[GOLD_TABLES["dim_status"]["cols"]],
        "dim_tire_compound": tc.sort_values("compound_key")[GOLD_TABLES["dim_tire_compound"]["cols"]],
        "dim_track_status": ts.sort_values("track_status_key")[GOLD_TABLES["dim_track_status"]["cols"]],
    }


def strategies(stint: pd.DataFrame, compound_name: pd.Series) -> tuple[pd.DataFrame, pd.Series]:
    """dim_strategy plus result_id -> strategy_signature. A signature lists every stint in order (M-H-H)."""
    st = stint.sort_values(["result_id", "stint_number"]).assign(
        name=lambda d: d.compound_id.map(compound_name).fillna("UNKNOWN"))
    sig = st.groupby("result_id").name.agg(lambda n: "-".join(COMPOUND_CODE[x] for x in n))
    rows = [{"strategy_signature": "N/A", "n_stints": 0, "stop_count": 0, "start_compound": "N/A",
             "uses_wet_tyres": False}]
    for signature in sorted(sig.unique()):
        codes = signature.split("-")
        start = next(k for k, v in COMPOUND_CODE.items() if v == codes[0])
        rows.append({"strategy_signature": signature, "n_stints": len(codes), "stop_count": len(codes) - 1,
                     "start_compound": start, "uses_wet_tyres": bool({"I", "W"} & set(codes))})
    dim = pd.DataFrame(rows)
    dim.insert(0, "strategy_key", np.arange(NO_STRATEGY, NO_STRATEGY + len(dim)))
    return dim[GOLD_TABLES["dim_strategy"]["cols"]], sig


# --------------------------------------------------------------------------------------
# Facts
# --------------------------------------------------------------------------------------
def build_gold(s: dict[str, pd.DataFrame]) -> dict[str, pd.DataFrame]:
    g = {"dim_race": dim_race(s), **dim_simple(s)}
    compound_name = s["tire_compound"].set_index("compound_id").compound_name
    g["dim_strategy"], signature = strategies(s["stint"], compound_name)

    key = lambda dim, col: g[dim].set_index(col)[g[dim].columns[0]]  # noqa: E731  business key -> surrogate
    res = s["result"].merge(s["race"][["race_id", "circuit_id", "scheduled_laps"]], on="race_id")
    res = res.merge(s["status"][["status_id", "status_category"]], on="status_id", how="left")
    ent = pd.DataFrame({
        "result_id": res.result_id,
        "race_key": res.race_id.map(key("dim_race", "race_id")),
        "driver_key": res.driver_id.map(key("dim_driver", "driver_id")),
        "circuit_key": res.circuit_id.map(key("dim_circuit", "circuit_id")),
        "constructor_key": res.constructor_id.map(key("dim_constructor", "constructor_id")),
        "scheduled_laps": res.scheduled_laps})                   # one row per result: the conformed keys

    # ---- fact_race_result
    lap = s["lap"].merge(ent[["result_id", "race_key"]], on="result_id")
    pits = s["pit_stop"]
    q = s["qualifying"].set_index(["race_id", "driver_id"]).quali_position
    field = res.groupby("race_id").driver_id.transform("size")
    grid_filled = res.grid.where(res.grid > 0, field)
    frr = ent.assign(
        status_key=res.status_id.map(key("dim_status", "status_id")),
        strategy_key=res.result_id.map(signature).map(key("dim_strategy", "strategy_signature"))
                     .fillna(NO_STRATEGY),
        grid=res.grid,
        quali_position=pd.MultiIndex.from_frame(res[["race_id", "driver_id"]]).map(q),
        finish_position=res.finish_position, points=res.points, laps_completed=res.laps_completed,
        positions_gained=grid_filled - res.finish_position,
        is_win=res.finish_position.eq(1), is_podium=res.finish_position.le(3),
        is_points_finish=res.finish_position.le(10), is_dnf=res.status_category.eq("DNF"),
        pit_stop_count=res.result_id.map(pits.groupby("result_id").size()).fillna(0),
        total_pit_lane_ms=res.result_id.map(pits.groupby("result_id").pit_lane_ms.sum(min_count=1)),
        best_lap_ms=res.result_id.map(lap.groupby("result_id").lap_time_ms.min()))
    g["fact_race_result"] = frr

    # ---- fact_lap (compound and tyre age from the stint covering the lap; laps outside any stint -> UNKNOWN)
    st = s["stint"].dropna(subset=["lap_start", "lap_end"])
    m = lap[["result_id", "lap_number"]].merge(st, on="result_id")
    m = m[(m.lap_number >= m.lap_start) & (m.lap_number <= m.lap_end)].sort_values("stint_number") \
        .drop_duplicates(["result_id", "lap_number"])
    m["tyre_age"] = m.tyre_age_start + (m.lap_number - m.lap_start)
    lap = lap.merge(m[["result_id", "lap_number", "compound_id", "tyre_age", "stint_number"]],
                    on=["result_id", "lap_number"], how="left")
    lap = lap.merge(ent.drop(columns=["race_key"]), on="result_id")
    lap["track_status_key"] = lap.track_status.fillna("UNKNOWN").map(TRACK_STATUS)
    lap["is_pit_in"], lap["is_pit_out"] = _bool(lap.is_pit_in), _bool(lap.is_pit_out)
    lap["compound_key"] = lap.compound_id.fillna(UNKNOWN_COMPOUND)
    g["fact_lap"] = lap

    # ---- fact_stint
    green = lap[lap.lap_time_ms.notna() & ~lap.track_status.isin(NEUTRAL) & ~lap.is_pit_in & ~lap.is_pit_out
                & lap.lap_number.gt(1) & lap.stint_number.notna()]
    gstat = green.groupby(["result_id", "stint_number"]).lap_time_ms.agg(["size", "mean"])
    sti = s["stint"].merge(ent, on="result_id")
    idx = pd.MultiIndex.from_frame(sti[["result_id", "stint_number"]])
    sti["compound_key"] = sti.compound_id.fillna(UNKNOWN_COMPOUND)
    sti["stint_laps"] = sti.lap_end - sti.lap_start + 1
    sti["green_laps"] = idx.map(gstat["size"]).fillna(0)
    sti["avg_green_lap_ms"] = idx.map(gstat["mean"]).round()
    sti["is_final_stint"] = sti.stint_number.eq(sti.groupby("result_id").stint_number.transform("max"))
    g["fact_stint"] = sti

    # ---- fact_pit_stop
    pos = s["lap"].set_index(["result_id", "lap_number"]).position
    status = s["lap"].set_index(["result_id", "lap_number"]).track_status
    cmp_at = lap.set_index(["result_id", "lap_number"]).compound_key
    ps = pits.merge(ent, on="result_id")
    at = lambda series, offset: pd.MultiIndex.from_arrays([ps.result_id, ps.lap_number + offset]).map(series)  # noqa: E731
    ps["lap_pct"] = (ps.lap_number / ps.scheduled_laps * 100).round(2)
    ps["compound_before_key"] = pd.Series(at(cmp_at, 0), index=ps.index).fillna(UNKNOWN_COMPOUND)
    ps["compound_after_key"] = pd.Series(at(cmp_at, 1), index=ps.index).fillna(UNKNOWN_COMPOUND)
    ps["is_under_neutralisation"] = pd.Series(at(status, 0), index=ps.index).isin(NEUTRAL) | \
        pd.Series(at(status, 1), index=ps.index).isin(NEUTRAL)
    ps["position_before"] = at(pos, -1)
    ps["position_after"] = at(pos, POSITION_AFTER_LAPS)
    ps["positions_change"] = ps.position_before - ps.position_after
    g["fact_pit_stop"] = ps

    out = {t: typed(g[t].reindex(columns=spec["cols"]).reset_index(drop=True)) for t, spec in GOLD_TABLES.items()}
    check(out, s)
    return out


def check(g: dict[str, pd.DataFrame], s: dict[str, pd.DataFrame]) -> None:
    """Every fact row must join to every dimension; fact grains must match silver one-for-one."""
    for fact in _FACTS:
        for col, dim in FACT_DIMS.items():
            if col not in g[fact]:
                continue
            bad = ~g[fact][col].isin(g[dim][g[dim].columns[0]])
            if bad.any():
                raise ValueError(f"{fact}.{col}: {int(bad.sum())} rows do not join to {dim}")
        pk = GOLD_TABLES[fact]["pk"]
        if g[fact].duplicated(pk).any():
            raise ValueError(f"{fact}: duplicate primary key {pk}")
    for fact, silver in (("fact_race_result", "result"), ("fact_lap", "lap"), ("fact_stint", "stint"),
                         ("fact_pit_stop", "pit_stop")):
        if len(g[fact]) != len(s[silver]):
            raise ValueError(f"{fact} has {len(g[fact])} rows, silver {silver} has {len(s[silver])}")


def load_silver(silver_dir: Path = SILVER) -> dict[str, pd.DataFrame]:
    return {t: load(t, silver_dir) for t in SILVER_TABLES}


def write_gold(g: dict[str, pd.DataFrame], out_dir: Path = GOLD) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    for t, df in g.items():
        df.to_csv(out_dir / f"{t}.csv", index=False)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--load-rds", action="store_true", help="load the gold tables into RDS for MySQL")
    ap.add_argument("--init-schema", action="store_true", help="run sql/gold_schema.sql first")
    ap.add_argument("--db-secret-id", help="Secrets Manager secret (else MYSQL_* environment variables)")
    a = ap.parse_args(argv)
    g = build_gold(load_silver())
    write_gold(g)
    for t, df in g.items():
        print(f"gold {t:20s} {len(df):7d} rows")
    if a.load_rds:
        from f1_ingest import load_rds
        load_rds(g, None, a.db_secret_id, a.init_schema, GOLD_SCHEMA_PATH, tables=GOLD_TABLES)


if __name__ == "__main__":
    main()
