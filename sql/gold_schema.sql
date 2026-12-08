-- Race Strategy Analyzer: gold layer, a dimensional model (fact constellation: four fact tables sharing conformed
-- dimensions) for the analytical queries and the Streamlit app. Target: RDS for MySQL 8.0.16+, same database as
-- sql/schema.sql. Safe to run repeatedly.
--
-- Built from silver by src/gold/build_gold.py and rebuilt wholesale on every run (the loader empties the gold
-- tables first), so gold never drifts from silver.
--
-- Design choices (speed and storage):
--   * Surrogate keys are SMALLINT/TINYINT (2/1 bytes) instead of silver's VARCHAR natural keys (up to 140 bytes).
--     fact_lap has ~98k rows, so this keeps fact rows and their indexes small and joins on integers. Natural keys
--     stay in the dimensions (race_id, driver_id, ...) as unique business keys.
--   * Unknown members instead of NULL foreign keys: dim_strategy key 0 = no stint data, dim_tire_compound key 9 =
--     UNKNOWN, dim_track_status key 9 = UNKNOWN. Every fact row joins to every dimension.
--   * Race-level context (wet race, safety cars, red flags, pre-start weather) lives in dim_race, so the app can
--     filter unusual races in one join, as promised in Part A.
--   * Personal data minimisation: dim_driver has no date of birth (silver keeps it; nothing downstream needs it).
--   * Indexes: primary keys plus the foreign-key indexes InnoDB requires. fact_lap declares only its race FK (see
--     the note on that table); every fact key is still checked at build time. The query-specific optimisation
--     index is added and timed separately (before/after) in the analytical SQL script.
--
-- Grain of each fact:
--   fact_race_result  one row per driver per race                (1,794 rows for 2023-2026)
--   fact_stint        one row per tyre stint                     (~5,100)
--   fact_pit_stop     one row per pit stop                       (~3,300)
--   fact_lap          one row per driver per lap                 (~98,000)

-- ---------------------------------------------------------------- dimensions
CREATE TABLE IF NOT EXISTS dim_race (
    race_key           SMALLINT     NOT NULL PRIMARY KEY,
    race_id            VARCHAR(64)  NOT NULL,                     -- business key, e.g. 2024_08_monaco
    season_year        SMALLINT     NOT NULL,
    round              TINYINT      NOT NULL,
    race_name          VARCHAR(120),
    race_date          DATE         NOT NULL,
    start_time_utc     DATETIME,
    scheduled_laps     SMALLINT,                                  -- laps actually run (see sql/schema.sql)
    is_wet_race        BOOLEAN      NOT NULL,                     -- rain in > 5% of race-window weather samples
    race_rain_share    DECIMAL(4,3),                              -- share of race-window weather samples with rain
    sc_periods         TINYINT      NOT NULL,                     -- safety-car deployments
    vsc_periods        TINYINT      NOT NULL,                     -- virtual safety-car deployments
    red_flags          TINYINT      NOT NULL,
    pre_air_temp_c     DECIMAL(4,1),                              -- mean of weather samples before the start
    pre_track_temp_c   DECIMAL(4,1),
    UNIQUE KEY uq_dim_race_id (race_id),
    UNIQUE KEY uq_dim_race_season_round (season_year, round)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS dim_circuit (
    circuit_key        SMALLINT     NOT NULL PRIMARY KEY,
    circuit_id         VARCHAR(64)  NOT NULL,
    circuit_name       VARCHAR(120) NOT NULL,
    locality           VARCHAR(80),
    country            VARCHAR(80),
    lat                DECIMAL(9,6),
    lng                DECIMAL(9,6),
    circuit_type       VARCHAR(16),                               -- street | permanent
    UNIQUE KEY uq_dim_circuit_id (circuit_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS dim_driver (
    driver_key         SMALLINT     NOT NULL PRIMARY KEY,
    driver_id          VARCHAR(64)  NOT NULL,
    driver_code        CHAR(3),
    permanent_number   SMALLINT,
    driver_name        VARCHAR(160) NOT NULL,
    nationality        VARCHAR(60),
    UNIQUE KEY uq_dim_driver_id (driver_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS dim_constructor (
    constructor_key    SMALLINT     NOT NULL PRIMARY KEY,
    constructor_id     VARCHAR(64)  NOT NULL,
    constructor_name   VARCHAR(120) NOT NULL,
    nationality        VARCHAR(60),
    team_lineage       VARCHAR(64),                               -- renamed teams share one lineage
    UNIQUE KEY uq_dim_constructor_id (constructor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS dim_status (
    status_key         SMALLINT     NOT NULL PRIMARY KEY,
    status_id          INT          NOT NULL,
    status_text        VARCHAR(100) NOT NULL,
    status_category    VARCHAR(10)  NOT NULL,                     -- FINISHED | LAPPED | DNF | DNS | DSQ
    UNIQUE KEY uq_dim_status_id (status_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS dim_tire_compound (
    compound_key       TINYINT      NOT NULL PRIMARY KEY,         -- = silver compound_id, 9 = UNKNOWN
    compound_name      VARCHAR(16)  NOT NULL,
    compound_code      CHAR(1)      NOT NULL,                     -- S M H I W U, used in strategy signatures
    is_slick           BOOLEAN      NOT NULL,
    colour_hex         CHAR(7),
    UNIQUE KEY uq_dim_compound_name (compound_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS dim_track_status (
    track_status_key   TINYINT      NOT NULL PRIMARY KEY,         -- 0..4 in priority order, 9 = UNKNOWN
    track_status       VARCHAR(8)   NOT NULL,
    is_neutralised     BOOLEAN      NOT NULL,                     -- SC, VSC or RED
    UNIQUE KEY uq_dim_track_status (track_status)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Junk dimension: one row per distinct tyre sequence, e.g. "M-H" or "S-M-H". Key 0 = no stint data.
CREATE TABLE IF NOT EXISTS dim_strategy (
    strategy_key       SMALLINT     NOT NULL PRIMARY KEY,
    strategy_signature VARCHAR(40)  NOT NULL,
    n_stints           TINYINT      NOT NULL,
    stop_count         TINYINT      NOT NULL,                     -- n_stints - 1 (tyre changes, incl. red-flag swaps)
    start_compound     VARCHAR(16)  NOT NULL,
    uses_wet_tyres     BOOLEAN      NOT NULL,                     -- any INTERMEDIATE or WET stint
    UNIQUE KEY uq_dim_strategy_signature (strategy_signature)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- ---------------------------------------------------------------- facts
CREATE TABLE IF NOT EXISTS fact_race_result (
    race_key           SMALLINT     NOT NULL,
    driver_key         SMALLINT     NOT NULL,
    circuit_key        SMALLINT     NOT NULL,
    constructor_key    SMALLINT     NOT NULL,
    status_key         SMALLINT     NOT NULL,
    strategy_key       SMALLINT     NOT NULL,
    grid               TINYINT,                                   -- 0 = pit-lane start
    quali_position     TINYINT,
    finish_position    TINYINT,
    points             DECIMAL(5,2),
    laps_completed     SMALLINT,
    positions_gained   SMALLINT,                                  -- grid - finish (pit-lane start counts as last)
    is_win             BOOLEAN      NOT NULL,
    is_podium          BOOLEAN      NOT NULL,
    is_points_finish   BOOLEAN      NOT NULL,
    is_dnf             BOOLEAN      NOT NULL,                     -- status_category = DNF
    pit_stop_count     TINYINT      NOT NULL,                     -- Jolpica pit stops (incl. drive-throughs)
    total_pit_lane_ms  INT,
    best_lap_ms        INT,
    PRIMARY KEY (race_key, driver_key),
    CONSTRAINT fk_frr_race        FOREIGN KEY (race_key)        REFERENCES dim_race (race_key),
    CONSTRAINT fk_frr_driver      FOREIGN KEY (driver_key)      REFERENCES dim_driver (driver_key),
    CONSTRAINT fk_frr_circuit     FOREIGN KEY (circuit_key)     REFERENCES dim_circuit (circuit_key),
    CONSTRAINT fk_frr_constructor FOREIGN KEY (constructor_key) REFERENCES dim_constructor (constructor_key),
    CONSTRAINT fk_frr_status      FOREIGN KEY (status_key)      REFERENCES dim_status (status_key),
    CONSTRAINT fk_frr_strategy    FOREIGN KEY (strategy_key)    REFERENCES dim_strategy (strategy_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS fact_stint (
    race_key           SMALLINT     NOT NULL,
    driver_key         SMALLINT     NOT NULL,
    stint_number       TINYINT      NOT NULL,
    circuit_key        SMALLINT     NOT NULL,
    constructor_key    SMALLINT     NOT NULL,
    compound_key       TINYINT      NOT NULL,
    lap_start          SMALLINT,                                  -- NULL when OpenF1 omits the lap range
    lap_end            SMALLINT,
    stint_laps         SMALLINT,
    tyre_age_start     SMALLINT,                                  -- laps already on the set (used tyres > 0)
    green_laps         SMALLINT     NOT NULL,                     -- laps with a time, not neutralised, not in/out
    avg_green_lap_ms   INT,
    is_final_stint     BOOLEAN      NOT NULL,
    PRIMARY KEY (race_key, driver_key, stint_number),
    CONSTRAINT fk_fst_race        FOREIGN KEY (race_key)        REFERENCES dim_race (race_key),
    CONSTRAINT fk_fst_driver      FOREIGN KEY (driver_key)      REFERENCES dim_driver (driver_key),
    CONSTRAINT fk_fst_circuit     FOREIGN KEY (circuit_key)     REFERENCES dim_circuit (circuit_key),
    CONSTRAINT fk_fst_constructor FOREIGN KEY (constructor_key) REFERENCES dim_constructor (constructor_key),
    CONSTRAINT fk_fst_compound    FOREIGN KEY (compound_key)    REFERENCES dim_tire_compound (compound_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS fact_pit_stop (
    race_key                SMALLINT     NOT NULL,
    driver_key              SMALLINT     NOT NULL,
    stop_number             TINYINT      NOT NULL,
    circuit_key             SMALLINT     NOT NULL,
    constructor_key         SMALLINT     NOT NULL,
    lap_number              SMALLINT     NOT NULL,                -- in-lap
    lap_pct                 DECIMAL(5,2),                         -- lap_number / scheduled_laps * 100 (pit window)
    pit_lane_ms             INT,                                  -- pit entry to exit
    compound_before_key     TINYINT      NOT NULL,
    compound_after_key      TINYINT      NOT NULL,
    is_under_neutralisation BOOLEAN      NOT NULL,                -- in-lap or out-lap under SC / VSC / RED
    position_before         TINYINT,                              -- position at the end of the lap before the in-lap
    position_after          TINYINT,                              -- position 3 laps after the in-lap
    positions_change        SMALLINT,                             -- position_before - position_after (+ = gained)
    PRIMARY KEY (race_key, driver_key, stop_number),
    CONSTRAINT fk_fps_race        FOREIGN KEY (race_key)            REFERENCES dim_race (race_key),
    CONSTRAINT fk_fps_driver      FOREIGN KEY (driver_key)          REFERENCES dim_driver (driver_key),
    CONSTRAINT fk_fps_circuit     FOREIGN KEY (circuit_key)         REFERENCES dim_circuit (circuit_key),
    CONSTRAINT fk_fps_constructor FOREIGN KEY (constructor_key)     REFERENCES dim_constructor (constructor_key),
    CONSTRAINT fk_fps_cmp_before  FOREIGN KEY (compound_before_key) REFERENCES dim_tire_compound (compound_key),
    CONSTRAINT fk_fps_cmp_after   FOREIGN KEY (compound_after_key)  REFERENCES dim_tire_compound (compound_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS fact_lap (
    race_key           SMALLINT     NOT NULL,
    driver_key         SMALLINT     NOT NULL,
    lap_number         SMALLINT     NOT NULL,
    circuit_key        SMALLINT     NOT NULL,
    constructor_key    SMALLINT     NOT NULL,
    compound_key       TINYINT      NOT NULL,
    track_status_key   TINYINT      NOT NULL,
    lap_time_ms        INT,
    position           TINYINT,
    tyre_age           SMALLINT,                                  -- laps on the set at the start of this lap
    is_pit_in          BOOLEAN      NOT NULL,
    is_pit_out         BOOLEAN      NOT NULL,
    PRIMARY KEY (race_key, driver_key, lap_number),
    -- Only the race FK is declared: it is free (race_key leads the primary key). InnoDB builds a separate index for
    -- every other FK; on this 98k-row table those five indexes measured 10.6 MB against 4.5 MB of row data (MySQL
    -- 8.4). Integrity of driver/circuit/constructor/compound/track-status keys is enforced at build time instead
    -- (build_gold.check refuses to write gold if any fact row fails to join), the usual warehouse practice.
    CONSTRAINT fk_flp_race        FOREIGN KEY (race_key)         REFERENCES dim_race (race_key)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
