"""Audit the multi-season silver layer and write reports/01_silver_audit.md.

Usage: python src/features/audit_silver.py      (run src/ingest/parse_bronze.py first)
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from features.common import REPORTS, ROOT, load_all, md_table  # noqa: E402

DQ_DIR = ROOT / "data" / "dq"
OPENF1 = ROOT / "data" / "bronze" / "source=openf1"
WEATHER_HINTS = ("weather", "air_temp", "track_temp", "rain", "humidity", "wind")


def table_overview(frames: dict[str, pd.DataFrame]) -> pd.DataFrame:
    rows = []
    for name, df in frames.items():
        nulls = df.isna().sum()
        rows.append({"table": name, "rows": len(df), "cols": df.shape[1], "null_cells": int(nulls.sum()),
                     "cols_with_nulls": ", ".join(f"{c} ({n})" for c, n in nulls.items() if n) or "-"})
    return pd.DataFrame(rows)


def column_nulls(df: pd.DataFrame) -> pd.DataFrame:
    return pd.DataFrame({"column": df.columns, "dtype": [str(t) for t in df.dtypes],
                         "nulls": df.isna().sum().values, "null_pct": (df.isna().mean().values * 100).round(1)})


def with_race(f: dict[str, pd.DataFrame], table: str) -> pd.DataFrame:
    """Attach race_id / season_year to a result-keyed table."""
    key = f["result"][["result_id", "race_id"]].merge(f["race"][["race_id", "season_year"]], on="race_id")
    return f[table].merge(key, on="result_id", how="left")


def per_race_coverage(f: dict[str, pd.DataFrame]) -> pd.DataFrame:
    lap, stint, pit = (with_race(f, t) for t in ("lap", "stint", "pit_stop"))
    wet_ids = set(f["tire_compound"].loc[~f["tire_compound"].is_slick.astype(bool), "compound_id"])
    out = f["race"][["season_year", "round", "race_id", "scheduled_laps"]].copy()
    cnt = lambda df, by="race_id": out.race_id.map(df.groupby(by).size()).fillna(0).astype(int)   # noqa: E731
    out["results"] = cnt(f["result"])
    out["quali"] = cnt(f["qualifying"])
    out["laps"] = cnt(lap)
    out["stints"] = cnt(stint)
    out["wet_stints"] = out.race_id.map(stint.assign(w=stint.compound_id.isin(wet_ids)).groupby("race_id").w.sum()) \
                           .fillna(0).astype(int)
    out["pits"] = cnt(pit)
    out["wx_samples"] = cnt(f["weather"])
    out["rc_msgs"] = cnt(f["race_control"])
    for s in ("SC", "VSC", "RED"):
        out[f"{s.lower()}_laps"] = out.race_id.map(lap[lap.track_status == s].groupby("race_id").size()) \
                                      .fillna(0).astype(int)
    return out


def per_season(cov: pd.DataFrame) -> pd.DataFrame:
    cols = ["results", "quali", "laps", "stints", "wet_stints", "pits", "wx_samples", "rc_msgs", "sc_laps",
            "vsc_laps", "red_laps"]
    g = cov.groupby("season_year")
    out = g[cols].sum()
    out.insert(0, "races", g.size())
    out.insert(1, "last_round", g["round"].max())
    out["races_w_weather"] = g.wx_samples.apply(lambda s: int((s > 0).sum()))
    out["races_w_race_control"] = g.rc_msgs.apply(lambda s: int((s > 0).sum()))
    return out.reset_index()


def integrity_checks(f: dict[str, pd.DataFrame]) -> list[str]:
    res = f["result"]
    notes = []
    for t in ("lap", "pit_stop", "stint"):
        notes.append(f"`{t}.result_id` → `result`: {(~f[t].result_id.isin(res.result_id)).sum()} orphan rows")
    for t in ("weather", "race_control", "track_status_period", "qualifying"):
        notes.append(f"`{t}.race_id` → `race`: {(~f[t].race_id.isin(f['race'].race_id)).sum()} orphan rows")
    for col, dim in (("driver_id", "driver"), ("constructor_id", "constructor"), ("status_id", "status")):
        notes.append(f"`result.{col}` → `{dim}`: {(~res[col].isin(f[dim][col])).sum()} orphan rows")
    notes.append(f"`race.circuit_id` → `circuit`: {(~f['race'].circuit_id.isin(f['circuit'].circuit_id)).sum()} "
                 "orphan rows")
    notes.append(f"duplicate (race_id, driver_id) in result: {res.duplicated(['race_id', 'driver_id']).sum()}; "
                 f"in qualifying: {f['qualifying'].duplicated(['race_id', 'driver_id']).sum()}")
    q = f["qualifying"].merge(res[["race_id", "driver_id"]], how="outer", indicator=True)
    notes.append(f"qualifying vs result (race, driver): {(q._merge == 'left_only').sum()} qualified but no result, "
                 f"{(q._merge == 'right_only').sum()} started without a qualifying row")
    notes.append(f"result rows with grid = 0 (pit-lane start): {(res.grid == 0).sum()}; "
                 f"null finish_position: {res.finish_position.isna().sum()}")
    notes.append(f"lap rows: {len(f['lap'])} vs sum(result.laps_completed) = {int(res.laps_completed.sum())}")
    pit_in = f["lap"].is_pit_in.astype(str).str.lower().eq("true").sum()
    notes.append(f"`lap.is_pit_in` True count = {pit_in} vs pit_stop rows = {len(f['pit_stop'])} "
                 "(pit flags are derived from Jolpica pit stops, so these match unless a stop lap has no lap row)")
    return notes


def weather_section(f: dict[str, pd.DataFrame]) -> list[str]:
    hits = {t: [c for c in df.columns if any(h in c.lower() for h in WEATHER_HINTS)] for t, df in f.items()}
    hits = {t: c for t, c in hits.items() if c}
    w = f["weather"]
    w = w.assign(rainfall=w.rainfall.astype(str).str.lower().eq("true"),
                 is_pre_start=w.is_pre_start.astype(str).str.lower().eq("true"))
    per = w.groupby("race_id").agg(pre=("is_pre_start", "sum"), during=("is_pre_start", lambda s: (~s).sum()),
                                   air=("air_temp_c", "mean"), track=("track_temp_c", "mean"),
                                   rain_share=("rainfall", "mean"))
    rainy = per[per.rain_share > 0].sort_values("rain_share", ascending=False)
    races = f["race"].race_id
    return [
        "- **Weather is PRESENT** (new in this build). Source: OpenF1 `weather.json` for every race, parsed into "
        f"`weather.csv` ({len(w)} samples, ~1 per minute). Weather columns found in silver: `{json.dumps(hits)}`.",
        "- `lap.csv` itself carries **no weather columns**; it carries `lap_start_utc`, so any lap can be joined to "
        "the nearest weather sample (`merge_asof`). Race-level summaries: `race_weather_summary` view in "
        "`sql/schema.sql` (same logic in `src/features/build_features.py`).",
        f"- Coverage: {per.index.nunique()}/{len(races)} races have weather; races without: "
        f"{', '.join(sorted(set(races) - set(per.index))) or 'none'}. Samples before the scheduled start "
        f"(`is_pre_start`): median {per.pre.median():.0f} per race (min {per.pre.min()}); during/after the "
        f"start: median {per.during.median():.0f}.",
        f"- Air temperature {w.air_temp_c.min():.1f}–{w.air_temp_c.max():.1f} °C, track temperature "
        f"{w.track_temp_c.min():.1f}–{w.track_temp_c.max():.1f} °C. Sensor glitches: {int((w.track_temp_c < 5).sum())} "
        "samples with track temperature < 5 °C (treated as missing in features).",
        f"- Races with any rainfall sample: {len(rainy)} — "
        + ", ".join(f"{r} ({s:.0%})" for r, s in rainy.rain_share.items()) + ".",
        "- Modelling rule: only **pre-start** weather is used as a feature for the race itself; race-window weather "
        "is only used for past races (e.g. in degradation fits).",
    ]


def timestamp_check(f: dict[str, pd.DataFrame]) -> pd.DataFrame:
    """Compare estimated lap_start_utc with OpenF1's own lap date_start (bronze laps.json, where present)."""
    lap = with_race(f, "lap").merge(f["result"][["result_id", "car_number"]], on="result_id") \
                             .merge(f["race"][["race_id", "round"]], on="race_id")
    lap["lap_start_utc"] = pd.to_datetime(lap.lap_start_utc)
    rows = []
    for (season, rnd), g in lap.groupby(["season_year", "round"]):
        p = OPENF1 / f"season={season}" / f"round={rnd:02d}" / "laps.json"
        if not p.exists():
            continue
        o = pd.DataFrame(json.loads(p.read_text(encoding="utf-8"))["data"])
        o["of1"] = pd.to_datetime(o.date_start, utc=True, format="ISO8601").dt.tz_localize(None)
        m = g.merge(o[["driver_number", "lap_number", "of1"]], left_on=["car_number", "lap_number"],
                    right_on=["driver_number", "lap_number"])
        err = (m.lap_start_utc - m.of1).dt.total_seconds()[m.lap_number > 1].dropna()
        rows.append({"race_id": g.race_id.iat[0], "laps_compared": len(err), "median_err_s": err.median(),
                     "p95_abs_err_s": err.abs().quantile(0.95)})
    return pd.DataFrame(rows)


def track_status_section(f: dict[str, pd.DataFrame]) -> tuple[list[str], pd.DataFrame]:
    lap = with_race(f, "lap")
    lap["ratio"] = lap.lap_time_ms / lap.groupby("race_id").lap_time_ms.transform("median")
    infl = (lap[lap.lap_number > 1].groupby("track_status").ratio
               .agg(laps="size", median_ratio="median", p25=lambda s: s.quantile(.25), p75=lambda s: s.quantile(.75))
               .reindex(["GREEN", "YELLOW", "VSC", "SC", "RED"]).reset_index())
    tsp = f["track_status_period"]
    per_type = tsp.groupby("status").size().to_dict()
    ts = timestamp_check(f)
    warn = pd.read_csv(DQ_DIR / "parse_bronze_warnings.csv") if (DQ_DIR / "parse_bronze_warnings.csv").exists() \
        else pd.DataFrame(columns=["scope", "message"])
    anchors = warn[warn.message.str.contains("lights-out|leader laps", na=False)]
    slow_green = lap[(lap.track_status == "GREEN") & (lap.ratio > 1.3) & (lap.lap_number > 1)
                     & ~lap.is_pit_in.astype(str).str.lower().eq("true")
                     & ~lap.is_pit_out.astype(str).str.lower().eq("true")]
    sg = slow_green.groupby("race_id").size().sort_values(ascending=False)
    lines = [
        "- `lap.track_status` is now a **real flag** derived from OpenF1 race control (no 107% proxy). "
        f"{len(tsp)} periods: {json.dumps(per_type)}. Lap mix: "
        f"{json.dumps(lap.track_status.value_counts().to_dict())}; null: {int(lap.track_status.isna().sum())}.",
        "- Method: lights-out time is estimated from the race-control message timestamps + leader lap numbers "
        "(and the chequered flag), each lap is placed on the UTC axis using that driver's cumulative Jolpica lap "
        "times, and gets the highest-priority overlapping period (RED > SC > VSC > YELLOW > GREEN). The lap after "
        "a red-flag lap (restart procedure) is RED too.",
        f"- **Timestamp validation** against OpenF1's own `laps.json` (bronze; {len(ts)} races, "
        f"{int(ts.laps_compared.sum())} laps): median per-race error {ts.median_err_s.abs().median():.2f} s, worst race "
        f"p95 {ts.p95_abs_err_s.max():.2f} s. A lap is ~70–110 s, so status assignment is only sensitive to this for "
        f"laps that start within that error of an SC/VSC boundary. Races with a median error over 5 s: "
        f"{', '.join(ts.loc[ts.median_err_s.abs() > 5, 'race_id']) or 'none'}.",
        "- **Sanity check — lap time / race median by status** (laps 2+): neutralised laps are clearly slower, "
        "green laps are not:",
    ]
    tail = [
        "",
        f"- Races whose lights-out anchor needed a fallback or a red-flag split ({len(anchors)}):",
        *[f"  - `{r.scope}`: {r.message}" for r in anchors.itertuples()],
        f"- Residual: {len(slow_green)} green, non-pit laps run > 130% of the race median "
        f"({len(slow_green) / max((lap.track_status == 'GREEN').sum(), 1):.2%} of green laps). Concentrated in: "
        + ", ".join(f"{r} ({n})" for r, n in sg.head(6).items())
        + ". Known cause for `2025_13_spa`: the race started behind the safety car after a delay, but OpenF1 race "
          "control publishes no SC message for that restart, so laps 1–4 stay GREEN. Most of the rest are rain "
          "laps (2023 Zandvoort/Monaco, 2026 Zandvoort/Sepang) — slow for weather, not neutralised. Degradation fits additionally "
          "drop laps > 107% of the driver-stint median as outliers (not as a neutralisation proxy).",
    ]
    return lines, infl, ts, tail


def dq_section() -> list[str]:
    w = DQ_DIR / "parse_bronze_warnings.csv"
    r = DQ_DIR / "parse_bronze_rejections.csv"
    lines = []
    if r.exists():
        rej = pd.read_csv(r)
        by = rej.groupby(["table_name", "rule"]).size()
        lines.append(f"- Rejections ({len(rej)}): " + "; ".join(f"{t}/{rule}: {n}" for (t, rule), n in by.items())
                     + " (OpenF1 stints with `lap_end < lap_start`, mostly Monaco/red-flag races).")
    if w.exists():
        warn = pd.read_csv(w)
        kinds = warn.message.str.replace(r"\d+", "#", regex=True).str.replace(r"\[.*\]", "[...]", regex=True) \
                    .str[:70].value_counts()
        lines.append(f"- Warnings ({len(warn)}):")
        lines += [f"  - {n} × {k}" for k, n in kinds.items()]
    return lines


def main() -> None:
    f = load_all()
    REPORTS.mkdir(exist_ok=True)
    res = f["result"]
    status = res.merge(f["status"], on="status_id").status_category.value_counts()
    cov = per_race_coverage(f)
    seasons = per_season(cov)
    stint_comp = with_race(f, "stint").merge(f["tire_compound"], on="compound_id") \
        .pivot_table(index="season_year", columns="compound_name", values="result_id", aggfunc="size", fill_value=0)
    circ_years = f["race"].groupby("circuit_id").season_year.nunique()
    ts_lines, infl, ts, ts_tail = track_status_section(f)
    drv_seasons = res.merge(f["race"], on="race_id").groupby("driver_id").season_year.agg(lambda s: sorted(set(s)))

    parts = [
        "# 01 — Silver Layer Audit (2023–2026)",
        "",
        "Generated by `src/features/audit_silver.py` from `data/silver/*.csv` (built by `src/ingest/parse_bronze.py` "
        "from `data/bronze/`; bronze is read-only).",
        "",
        "## Summary",
        f"- Seasons: {sorted(f['race'].season_year.unique().tolist())}; races: {len(f['race'])} "
        f"({f['race'].race_date.min()} → {f['race'].race_date.max()}).",
        f"- 2026 is **in progress**: rounds 1–{int(cov[cov.season_year == 2026]['round'].max())} of the 23 "
        "scheduled in the Jolpica calendar have results (OpenF1 lists two cancelled 2026 sessions; Jolpica's "
        "calendar already omits them).",
        f"- Results: {len(res)} rows, {res.driver_id.nunique()} drivers, {res.constructor_id.nunique()} constructor "
        f"ids ({f['constructor'].team_lineage.nunique()} lineages: alfa→sauber→audi and alphatauri→rb are linked "
        "via `team_lineage`; cadillac is new in 2026). 2026 grids have 22 cars (20 before).",
        f"- Status mix: {json.dumps(status.to_dict())}.",
        f"- Circuits: {len(circ_years)}; hosted in all 4 seasons: {int((circ_years == 4).sum())}, in 3: "
        f"{int((circ_years == 3).sum())}, in ≤ 2: {', '.join(f'{c} ({n})' for c, n in circ_years[circ_years <= 2].items())}.",
        "  Multi-year **circuit history is now available** (the 2025-only build had none).",
        f"- Drivers appearing in only one season: "
        f"{', '.join(f'{d} {s[0]}' for d, s in drv_seasons.items() if len(s) == 1)}.",
        "",
        "## Coverage by season",
        md_table(seasons),
        "",
        "### Stint compounds by season",
        md_table(stint_comp.reset_index()),
        "",
        "## Weather data",
        *weather_section(f),
        "",
        "## Track status (from race control)",
        *ts_lines,
        "",
        md_table(infl, "{:.3f}"),
        "",
        "Per-race timestamp check:",
        "",
        md_table(ts, "{:.2f}"),
        *ts_tail,
        "",
        "## Qualifying (Jolpica)",
        f"- {len(f['qualifying'])} rows across {f['qualifying'].race_id.nunique()} races. `q1_ms` null "
        f"{f['qualifying'].q1_ms.isna().sum()} (no time set / deleted), `q2_ms` null {f['qualifying'].q2_ms.isna().sum()} "
        f"and `q3_ms` null {f['qualifying'].q3_ms.isna().sum()} by design (eliminated drivers).",
        f"- Grid ≠ qualifying position for {int((res.merge(f['qualifying'], on=['race_id', 'driver_id']).pipe(lambda d: d.grid != d.quali_position)).sum())} "
        "driver-races (penalties, pit-lane starts, DSQ from qualifying).",
        "",
        "## Table shapes and nulls",
        md_table(table_overview(f)),
        "",
        *sum([["", f"### Column-level nulls — {t}.csv", md_table(column_nulls(f[t]), "{:.1f}")]
              for t in ("lap", "stint", "pit_stop", "result", "qualifying", "weather")], []),
        "",
        "## Referential integrity",
        *[f"- {n}" for n in integrity_checks(f)],
        "",
        "## Data-quality log (parse_bronze)",
        *dq_section(),
        "",
        "## Per-race coverage",
        md_table(cov),
        "",
        "## Implications for modelling",
        "- Train 2023–2024 (46 races), validate 2025 (24), test 2026 (18 so far). 2026 is a new technical "
        "regulation era with two new teams, so the test fold measures robustness to a regime change.",
        "- `lap.is_accurate` (legacy FastF1 column, always null) was dropped; FastF1 is removed.",
        f"- `stint.lap_start/lap_end` null on {f['stint'].lap_start.isna().sum()} rows (OpenF1); those stints are "
        "dropped from degradation work. OpenF1 `pit.json` is empty for 2023 R1–R6, so `openf1_lane_ms` is null "
        "there; Jolpica `pit_lane_ms` is complete except 2 rows.",
        "- Pre-race information available for the race itself: grid, qualifying (position, gap to pole, Q3 "
        "reached), pre-start weather. Everything else must come from strictly earlier races.",
        "",
    ]
    out = REPORTS / "01_silver_audit.md"
    out.write_text("\n".join(parts), encoding="utf-8")
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
