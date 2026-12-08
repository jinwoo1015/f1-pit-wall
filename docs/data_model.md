# Data model — Race Strategy Analyzer (2023–2026)

Owner: Obaro Erigha (data modeling). Physical DDL: [`sql/schema.sql`](../sql/schema.sql) (silver, 3NF) and
[`sql/gold_schema.sql`](../sql/gold_schema.sql) (gold, dimensional). Non-relational model:
[`docs/dynamodb_design.md`](dynamodb_design.md). Diagrams below are Mermaid (GitHub renders them; paste into
mermaid.live to export images for slides).

| Layer | Store | Built by | Shape |
|---|---|---|---|
| Bronze | S3 / `data/bronze/` | `src/f1_ingest.py` | Raw API JSON, unchanged, with source URL, licence and access time |
| Silver | RDS MySQL / `data/silver/` | `src/ingest/parse_bronze.py` | 16 tables, 3NF (this document, sections 1–4) |
| Gold | RDS MySQL / `data/gold/` | `src/gold/build_gold.py` | Star schema: 8 dimensions, 4 facts (section 5) |
| Serving | DynamoDB `f1-lap-leaderboard` | `src/f1_ingest.py` | One item per race per lap ([design](dynamodb_design.md)) |

## 1. Conceptual model

Entities and relationships only. Scope: Formula 1 **race** sessions, 2023 onward.

```mermaid
erDiagram
    SEASON ||--o{ RACE : "has"
    CIRCUIT ||--o{ RACE : "hosts"
    RACE ||--o{ RESULT : "produces"
    DRIVER ||--o{ RESULT : "earns"
    CONSTRUCTOR ||--o{ RESULT : "enters"
    STATUS ||--o{ RESULT : "classifies"
    RACE ||--o{ QUALIFYING : "sets the grid for"
    DRIVER ||--o{ QUALIFYING : "sets"
    CONSTRUCTOR ||--o{ QUALIFYING : "enters"
    RESULT ||--o{ LAP : "consists of"
    RESULT ||--o{ PIT_STOP : "includes"
    RESULT ||--o{ STINT : "is run in"
    TIRE_COMPOUND ||--o{ STINT : "is fitted for"
    RACE ||--o{ WEATHER : "is sampled by"
    RACE ||--o{ RACE_CONTROL : "is governed by"
    DRIVER |o--o{ RACE_CONTROL : "is named in"
    RACE ||--o{ TRACK_STATUS_PERIOD : "is neutralised by"
    DRIVER ||--o{ DRIVER_ID_MAP : "is identified by"
```

Business rules behind the cardinalities:
- A race belongs to exactly one season and one circuit; a circuit hosts many races over the years.
- **RESULT** is the associative entity between RACE, DRIVER and CONSTRUCTOR: one row per car entered in a race.
  A driver can change team between races, so the team belongs to the result, not to the driver.
- LAP, PIT_STOP and STINT are **weak entities**: they only exist for a result and are identified by the result plus
  a sequence number.
- A race-control message names at most one driver (many name none: track-wide flags, safety car).
- DRIVER_ID_MAP is the crosswalk from source-specific identifiers (car numbers, OpenF1 driver numbers) to our
  driver_id, valid for a range of seasons because car numbers get reused.

## 2. Logical model (3NF)

PK = primary key, FK = foreign key, UK = unique (candidate) key. `[derived]` / `[generated]` / `[redundant]` labels are
explained in section 3.

```mermaid
erDiagram
    SEASON ||--o{ RACE : ""
    CIRCUIT ||--o{ RACE : ""
    RACE ||--o{ RESULT : ""
    DRIVER ||--o{ RESULT : ""
    CONSTRUCTOR ||--o{ RESULT : ""
    STATUS ||--o{ RESULT : ""
    RACE ||--o{ QUALIFYING : ""
    DRIVER ||--o{ QUALIFYING : ""
    CONSTRUCTOR ||--o{ QUALIFYING : ""
    RESULT ||--o{ LAP : ""
    RESULT ||--o{ PIT_STOP : ""
    RESULT ||--o{ STINT : ""
    TIRE_COMPOUND ||--o{ STINT : ""
    RACE ||--o{ WEATHER : ""
    RACE ||--o{ RACE_CONTROL : ""
    DRIVER |o--o{ RACE_CONTROL : ""
    RACE ||--o{ TRACK_STATUS_PERIOD : ""
    DRIVER ||--o{ DRIVER_ID_MAP : ""

    SEASON {
        smallint season_year PK
        varchar wiki_url
    }
    CIRCUIT {
        varchar circuit_id PK
        varchar circuit_name
        varchar locality
        varchar country
        decimal lat
        decimal lng
        varchar circuit_type "team-maintained"
    }
    CONSTRUCTOR {
        varchar constructor_id PK
        varchar constructor_name
        varchar nationality
        varchar team_lineage "team-maintained"
    }
    DRIVER {
        varchar driver_id PK
        char driver_code
        smallint permanent_number
        varchar given_name
        varchar family_name
        varchar nationality
        date date_of_birth "personal data"
    }
    STATUS {
        int status_id PK
        varchar status_text UK
        varchar status_category "team-maintained"
    }
    TIRE_COMPOUND {
        smallint compound_id PK
        varchar compound_name UK
        boolean is_slick "team-maintained"
        char colour_hex "team-maintained"
    }
    RACE {
        varchar race_id PK "season_round_circuit"
        smallint season_year FK
        varchar circuit_id FK
        smallint round "UK with season_year"
        varchar race_name
        date race_date
        datetime start_time_utc
        smallint scheduled_laps "derived: laps actually run"
        int openf1_session_key UK
        date quali_date
        datetime race_start_utc_est "derived"
    }
    DRIVER_ID_MAP {
        varchar source_system PK
        varchar source_key PK
        smallint valid_from_season PK
        varchar driver_id FK
        smallint valid_to_season
    }
    RESULT {
        varchar result_id PK "race_id + driver_id"
        varchar race_id FK "UK with driver_id"
        varchar driver_id FK
        varchar constructor_id FK
        int status_id FK
        smallint grid
        smallint finish_position
        decimal points
        smallint laps_completed
        smallint car_number
    }
    QUALIFYING {
        varchar qualifying_id PK "race_id + driver_id"
        varchar race_id FK "UK with driver_id"
        varchar driver_id FK
        varchar constructor_id FK "redundant"
        smallint car_number "redundant"
        smallint quali_position
        int q1_ms
        int q2_ms
        int q3_ms
        int best_ms "generated"
    }
    LAP {
        varchar result_id PK,FK
        smallint lap_number PK
        int lap_time_ms
        smallint position
        boolean is_pit_in "derived"
        boolean is_pit_out "derived"
        varchar track_status "derived"
        boolean is_neutralised "generated"
        datetime lap_start_utc "derived"
    }
    PIT_STOP {
        varchar result_id PK,FK
        smallint stop_number PK
        smallint lap_number
        int pit_lane_ms
        int openf1_lane_ms
    }
    STINT {
        varchar result_id PK,FK
        smallint stint_number PK
        smallint compound_id FK
        smallint lap_start
        smallint lap_end
        smallint tyre_age_start
    }
    WEATHER {
        varchar race_id PK,FK
        datetime sample_utc PK
        decimal air_temp_c
        decimal track_temp_c
        decimal humidity_pct
        decimal pressure_mbar
        boolean rainfall
        decimal wind_speed_ms
        smallint wind_direction_deg
        boolean is_pre_start
    }
    RACE_CONTROL {
        varchar race_id PK,FK
        smallint message_seq PK
        datetime message_utc
        smallint lap_number
        varchar category
        varchar flag
        varchar scope
        smallint sector
        varchar driver_id FK "nullable"
        varchar message
    }
    TRACK_STATUS_PERIOD {
        varchar race_id PK,FK
        smallint period_seq PK
        varchar status
        datetime start_utc
        datetime end_utc
        smallint start_lap
        smallint end_lap
        smallint sector
    }
```

Also in the schema, not drawn: `dq_rejection` (the data-quality rejection log) and the view
`race_weather_summary` (per-race pre-start and race-window weather).

## 3. Normalization and design decisions

The silver model is in **third normal form**: every non-key column depends on the whole key and nothing but the
key. The deliberate exceptions are labeled in the DDL and listed here, each chosen for read speed or storage.

| Column | Label | Decision and reason |
|---|---|---|
| `lap.is_accurate` | — | **Dropped.** FastF1 leftover, null in all 98,357 laps. |
| `lap.is_neutralised` | `[generated]` | Fully determined by `track_status` (agrees on 100% of laps). Kept as a MySQL `STORED` generated column: MySQL computes it, so it can never disagree with `track_status` (no update anomaly), and the clean-lap filters can index a boolean instead of an `IN` list. The loader never writes it. |
| `qualifying.best_ms` | `[generated]` | Fastest of Q1/Q2/Q3 (agrees on 100% of rows). Same treatment: stored generated column, so reads need no `LEAST`/`COALESCE` gymnastics (MySQL's `LEAST` returns NULL if any argument is NULL). |
| `qualifying.constructor_id`, `qualifying.car_number` | `[redundant]` | Repeat the matching result row and agree in all 1,788 races that have both. **Kept:** 1 driver qualified without a result row, so qualifying must name the team itself. A separate ENTRY table would save ~1,800 short values but add a join to the hottest result queries. `parse_bronze.validate` warns if they ever disagree (0 today). |
| `race.scheduled_laps` | `[derived]` | **Laps actually run** = the winner's `laps_completed` (true for all 88 races). Neither API publishes the planned distance; this is 1–2 laps short of it when a start is aborted or an extra formation lap is added: 2023 Monza 51 (planned 53), 2024 Interlagos 69 (71), 2025 Albert Park 57 (58), 2025 Red Bull Ring 70 (71), 2026 Villeneuve 68 (70). Name kept for compatibility; use it as the race distance for "lap % of race". |
| `race.race_start_utc_est`, `lap.lap_start_utc` | `[derived]` | Lights-out estimated from race-control messages; lap start = lights out + the driver's previous lap times. |
| `lap.track_status`, `lap.is_pit_in`, `lap.is_pit_out` | `[derived]` | Track status from race-control periods; pit flags from Jolpica pit stops. |
| `track_status_period` | `[derived table]` | Computed from `race_control`; rebuilt with it. |
| `circuit.circuit_type`, `constructor.team_lineage`, `status.status_category`, `tire_compound.is_slick` / `colour_hex` | team-maintained | Reference values no API provides; reviewed each season. |

Key choices:
- **Natural keys in silver** (`race_id` = `2024_08_monaco`, `result_id` = race + driver): readable, stable across
  re-pulls, and they make loads idempotent (upsert on the key). The cost is width (up to 140 bytes), which is why gold
  switches to small integer surrogate keys.
- **Weak entities** (lap, pit_stop, stint) use composite keys `(result_id, sequence)` and cascade-delete with their
  result.
- **Race-scoped event tables** (weather, race_control, track_status_period) are replaced per race on reload, because a
  re-pull can renumber their sequence keys.

## 4. Data dictionary and sensitivity labels

Sensitivity scale: **Public** (published by the sources, no restriction beyond the source licence) · **Personal —
public figure** (identifies a person, but published in their professional role) · **Personal — minimise** (personal
and not needed downstream) · **Internal** (operational data) · **Secret** (credentials).

On drivers: F1 drivers are public figures and their names, nationalities, car numbers and dates of birth are
published by F1, the FIA and the sources themselves. That makes the risk low, but it is still personal data (under
GDPR, being public lowers the risk, it does not remove the category), so we apply **data minimisation** rather than
access control: date of birth stays in silver only and is excluded from gold, the app and DynamoDB. No special-category
data (health, etc.) is stored; race-control text mentions incidents and penalties, which are the drivers' public
professional conduct.

| Table | One row per | Rows | Source | Sensitivity |
|---|---|---:|---|---|
| season | championship year | 4 | Jolpica | Public |
| circuit | circuit | 26 | Jolpica (+ team `circuit_type`) | Public |
| constructor | team entry name | 14 | Jolpica (+ team `team_lineage`) | Public |
| driver | driver | 31 | Jolpica | Personal — public figure; `date_of_birth`: **Personal — minimise** |
| status | finishing-status text | 9 | Jolpica (+ team category) | Public |
| tire_compound | relative compound | 6 | Team reference | Public |
| race | race | 92 | Jolpica + OpenF1 | Public |
| driver_id_map | source id per season range | 78 | Built by team | Public |
| result | driver per race | 1,882 | Jolpica | Personal — public figure |
| qualifying | driver per race | 1,877 | Jolpica | Personal — public figure |
| lap | driver per lap | 103,280 | Jolpica + derived | Public |
| pit_stop | pit stop | 3,459 | Jolpica + OpenF1 | Public |
| stint | tyre stint | 5,353 | OpenF1 | Public |
| weather | weather sample (~1/min) | 14,744 | OpenF1 | Public |
| race_control | race-control message | 10,294 | OpenF1 | Personal — public figure (names drivers in incidents) |
| track_status_period | SC / VSC / red / yellow period | 877 | Derived from race_control | Public |
| dq_rejection | rejected row | varies | Pipeline | Internal (copies of raw rows) |
| gold `dim_*` / `fact_*` | see section 5 | — | Built from silver | Public / Personal — public figure; **no date of birth** |
| DynamoDB `f1-lap-leaderboard` | race lap | 5,541 | Built from silver | Personal — public figure (driver codes) |
| RDS credentials | — | — | Secrets Manager | Secret (never in code, logs or images) |

Row counts are as loaded into RDS on 2026-12-03 (2023 through 2026 R22). Licence, retention, refresh policy and
access control per source and store are in the [data catalog](data_catalog.md). Each bronze file also records its
source URL, licence string and access time in `_meta`.

## 5. Star schema (gold)

A **fact constellation**: four fact tables at different grains sharing conformed dimensions. All keys are small
integer surrogates (2-byte `SMALLINT`, 1-byte `TINYINT`) instead of silver's text keys, so joins compare integers.
Every fact row joins to every dimension: unknowns point at an "unknown member" row instead of NULL.

Measured on MySQL 8.4 with the 2023–2026 data (data + indexes):

| Table | Silver | Gold | Change |
|---|---:|---:|---:|
| lap → fact_lap (98,357 rows) | 12.1 MB (`lap`) | 4.5 MB | −63% |
| result → fact_race_result (1,794 rows) | 672 KB (`result`) | 368 KB | −45% |

`fact_lap` declares only its race foreign key. InnoDB builds a separate index for every foreign key, and on this table
the five other FK indexes measured 10.6 MB, more than twice the 4.5 MB of row data. As is usual in warehouses, those keys are
enforced at build time instead: `build_gold.check` refuses to write gold if any fact row fails to join a dimension,
and `tests/test_gold.py` proves it rejects an orphan key. The three smaller facts keep every foreign key declared.

```mermaid
erDiagram
    dim_race ||--o{ fact_race_result : ""
    dim_driver ||--o{ fact_race_result : ""
    dim_circuit ||--o{ fact_race_result : ""
    dim_constructor ||--o{ fact_race_result : ""
    dim_status ||--o{ fact_race_result : ""
    dim_strategy ||--o{ fact_race_result : ""
    dim_race ||--o{ fact_stint : ""
    dim_driver ||--o{ fact_stint : ""
    dim_tire_compound ||--o{ fact_stint : ""
    dim_race ||--o{ fact_pit_stop : ""
    dim_driver ||--o{ fact_pit_stop : ""
    dim_tire_compound ||--o{ fact_pit_stop : "before / after"
    dim_race ||--o{ fact_lap : ""
    dim_driver ||--o{ fact_lap : ""
    dim_tire_compound ||--o{ fact_lap : ""
    dim_track_status ||--o{ fact_lap : ""

    fact_race_result {
        smallint race_key PK,FK
        smallint driver_key PK,FK
        smallint circuit_key FK
        smallint constructor_key FK
        smallint status_key FK
        smallint strategy_key FK
        tinyint grid
        tinyint quali_position
        tinyint finish_position
        decimal points
        smallint positions_gained
        boolean is_podium
        boolean is_dnf
        tinyint pit_stop_count
        int best_lap_ms
    }
    fact_stint {
        smallint race_key PK,FK
        smallint driver_key PK,FK
        tinyint stint_number PK
        tinyint compound_key FK
        smallint stint_laps
        smallint tyre_age_start
        int avg_green_lap_ms
    }
    fact_pit_stop {
        smallint race_key PK,FK
        smallint driver_key PK,FK
        tinyint stop_number PK
        smallint lap_number
        decimal lap_pct
        int pit_lane_ms
        tinyint compound_before_key FK
        tinyint compound_after_key FK
        smallint positions_change
    }
    fact_lap {
        smallint race_key PK,FK
        smallint driver_key PK,FK
        smallint lap_number PK
        tinyint compound_key FK
        tinyint track_status_key FK
        int lap_time_ms
        tinyint position
        smallint tyre_age
    }
    dim_race {
        smallint race_key PK
        varchar race_id UK
        boolean is_wet_race
        tinyint sc_periods
        tinyint red_flags
    }
    dim_strategy {
        smallint strategy_key PK
        varchar strategy_signature UK "e.g. M-H"
        tinyint stop_count
    }
```

(Fact tables also carry `circuit_key` and `constructor_key`; abbreviated above. Full columns in `sql/gold_schema.sql`.)

| Fact | Grain | Rows | Answers |
|---|---|---:|---|
| fact_race_result | driver × race | 1,794 | Core question (which tyre strategy reaches the podium at each circuit: join `dim_strategy` + `dim_circuit`); constructor points trajectory; DNF rate by constructor and year |
| fact_stint | tyre stint | 5,085 | Stint length and pace by compound and circuit |
| fact_pit_stop | pit stop | 3,279 | Pit-stop window by circuit (`lap_pct`); positions gained or lost around a stop; stops under SC/VSC |
| fact_lap | driver × lap | 98,357 | Undercut vs overcut (positions of two cars around their stops); lap-by-lap pace |

| Dimension | Rows | Notes |
|---|---:|---|
| dim_race | 88 | Race context: `is_wet_race` (rain in > 5% of race-window weather samples, 12 races), `sc_periods`, `vsc_periods`, `red_flags` (counted before the chequered flag), pre-start temperatures. Lets the app exclude unusual races by default, as planned in Part A. |
| dim_circuit | 26 | |
| dim_driver | 29 | No date of birth (minimisation). |
| dim_constructor | 14 | `team_lineage` groups renamed teams. |
| dim_status | 9 | `status_category` = FINISHED / LAPPED / DNF / DNS / DSQ. |
| dim_tire_compound | 6 | Key 9 = UNKNOWN member. |
| dim_track_status | 6 | GREEN … RED in priority order; key 9 = UNKNOWN member. |
| dim_strategy | 203 | Junk dimension: one row per distinct tyre sequence (`M-H`, `S-M-H`, …). Key 0 = no stint data (4 drivers with no OpenF1 stints). Every stint counts, including red-flag tyre swaps, so `M-H-H` and `M-H` are different strategies. |

Build and load: `python src/gold/build_gold.py` writes `data/gold/*.csv`; `--load-rds --init-schema` creates the gold
tables and loads them with the same staged loader as silver (gold tables are emptied first, children before parents,
so a rebuild never leaves stale rows). `tests/test_gold.py` checks the DDL matches the builder and that gold
reconciles with silver (row counts, points per season, 3 podiums and 1 win per race, no NULL foreign keys).
