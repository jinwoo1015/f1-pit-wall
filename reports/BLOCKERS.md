# Blockers and data gaps — 2023–2026 multi-year build

Status as of 2026-11-30 (data through 2026 R22, Qatar). B1, B2 and B6 are resolved; B3–B5 are data gaps that remain. The 2025-only blockers (no weather, null `track_status`, single season, no qualifying) are **resolved** by the new bronze pull; the old file is archived at `archive/2025_only/reports/BLOCKERS.md`.

## B1 — Project brief and ingestion scope (RESOLVED 2026-10-29)

- **Previous scope:** The project initially began with a 2025-only scope, which meant the ingestion pipeline (`src/f1_ingest.py`) was out of bounds, and the RDS loader could not be extended.
- **Now:** The project brief was expanded to the "Multi-Year Model Upgrade (2023–2026)" scope: Jolpica and OpenF1 only (FastF1 permanently removed), and `src/f1_ingest.py` was modified to support the expanded tables. The ingestion fix it unblocked is described under B2.

## B2 — RDS loader and schema for the new tables (RESOLVED 2026-10-29; validated on MySQL 8.4 on 2026-11-09)

- `src/f1_ingest.py` `TABLES` now covers every table in `sql/schema.sql` in foreign-key order, including
  `qualifying`, `weather`, `race_control`, `track_status_period` and the new columns on `race`, `result`, `lap`,
  `pit_stop`. `src/ingest/parse_bronze.py` derives its column lists from it, so the silver CSVs and the MySQL load
  share one definition.
- `load_rds` upserts all of them. The race-scoped event tables (`weather`, `race_control`, `track_status_period`)
  first delete the staged races' rows, so a re-pull with fewer messages leaves nothing stale. It refuses a frame
  dict that is missing a table.
- The live pull now fetches Jolpica qualifying and OpenF1 weather + race control, and transforms each race with
  `parse_bronze.parse_race` (the same code that built `data/silver/`). The legacy FastF1 path is removed.
- `ck_lap_track_status` accepts only GREEN/YELLOW/VSC/SC/RED. The loader's DQ rules mirror it (legacy FastF1
  numeric codes are rejected before the load), plus `ck_tsp_status` and `quali_position`.
- Tests: `tests/test_f1_ingest.py` checks `TABLES` against the `CREATE TABLE` columns parsed from `schema.sql`,
  foreign-key load order, the CHECK constraint values, and an end-to-end fixture run that produces qualifying,
  weather, race-control, track-status periods and lap track status. All 2023–2026 silver rows pass the loader's
  DQ validation with zero rejections.
- **Validated 2026-11-09 on MySQL 8.4.13** (local Docker container, `mysql:8.4`): `sql/schema.sql` and
  `sql/gold_schema.sql` apply cleanly; all 2023–2026 silver and gold rows load, and a second load leaves identical
  counts (idempotent); the stored generated columns (`lap.is_neutralised`, `qualifying.best_ms`) match the silver CSVs
  on every row; gold points per season equal silver; `test_load_rds_idempotent` passes (full suite: 109 passed,
  0 skipped). Not yet run on **Amazon RDS** itself; re-run the same checks there after deployment:
  `MYSQL_HOST=... MYSQL_USER=... MYSQL_PASSWORD=... MYSQL_DATABASE=<empty test db> pytest tests/test_f1_ingest.py -k rds`.

## B3 — 2026 is a partial season (test set = 22 races)

- Jolpica calendar lists 23 rounds. Rounds 19–22 were added on 2026-11-30 (pull of 2026-10-29 ended at R18); R23
  Abu Dhabi runs on 2026-12-06, so the 2026 test fold has 22 races. `reports/DATA_FRESHNESS.md` lists what is pending. OpenF1 lists two cancelled 2026 sessions; they are not
  in Jolpica's calendar and are ignored.

## B4 — Known track-status gaps (race control)

- `2025_13_spa`: the race started behind the safety car after a red-flag delay, but OpenF1 race control has **no**
  SC message for the restart, so laps 1–4 are GREEN. It is a wet race and excluded from degradation anyway.
- Five races needed a fallback or a red-flag split for the lights-out anchor (listed in `01_silver_audit.md`);
  `2024_17_baku` has only 42% message agreement and uses the chequered-flag anchor.
- OpenF1 `laps.json` is now in bronze for every season (2023, 2024 and 2026 added on 2026-11-30 by
  `src/ingest/fetch_extras.py`), so the timestamp check in `01_silver_audit.md` covers all four seasons.

## B5 — Smaller data gaps

- OpenF1 `pit.json` is empty for 2023 R1–R6 → `pit_stop.openf1_lane_ms` null there (Jolpica `pit_lane_ms` complete
  except 2 rows).
- 29 OpenF1 stints have null `lap_start/lap_end`; 11 stints with `lap_end < lap_start` were rejected
  (`data/dq/parse_bronze_rejections.csv`); 9 stints have compound UNKNOWN.
- `lap.is_accurate` is a legacy FastF1 column, 100% null.
- 6 weather samples with track temperature < 5 °C (sensor glitches) are treated as missing.
- Compound labels are relative (SOFT/MEDIUM/HARD); the Pirelli C1–C6 allocation per event is not in bronze, so
  pooled and per-circuit offsets average over different allocations.
- No forecast data: "pre-start weather" (samples before the scheduled start) stands in for the forecast a
  pre-race model would really have. No practice sessions or tyre-allocation data in bronze.
- Sprint results and official standings are in bronze since 2026-11-30 and parsed to `data/silver_ext/` (not yet in
  `sql/schema.sql`). Official standings equal silver race points + sprint points for every driver and constructor,
  2023–2026. Before this, the standings features left out sprint points.

## B6 — Environment (RESOLVED 2026-10-29)

- `fastf1` removed from `requirements.txt`; `moto[dynamodb]` pinned at 5.2.5 and installed. The DynamoDB test
  `test_load_dynamodb_with_moto` now runs and passes.