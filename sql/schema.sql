-- Race Strategy Analyzer: silver layer (3NF), races only, multi-season (2023 onward).
-- Target: Amazon RDS for MySQL 8.0 or later (CHECK constraints need 8.0.16+). Safe to run repeatedly.
-- Times are stored in UTC; the loader sets the session time zone to +00:00.
--
-- Sources (bronze, read-only):
--   Jolpica  data/bronze/source=jolpica/season=YYYY/...  schedule, results, qualifying, laps, pit stops, status
--   OpenF1   data/bronze/source=openf1/season=YYYY/...   sessions, drivers, stints, pit lane, weather, race control
-- Silver CSVs are produced by src/ingest/parse_bronze.py (one file per table below, same column order).
-- Every season-scoped table carries season_year through race_id (YYYY_RR_circuit), so the model spans years
-- without any season-specific tables. Changes vs the 2025-only schema are additive: new columns are nullable.

CREATE TABLE IF NOT EXISTS season (
    season_year      SMALLINT      NOT NULL PRIMARY KEY,
    wiki_url         VARCHAR(255)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS circuit (
    circuit_id       VARCHAR(64)   NOT NULL PRIMARY KEY,
    circuit_name     VARCHAR(120)  NOT NULL,
    locality         VARCHAR(80),
    country          VARCHAR(80),
    lat              DECIMAL(9,6),
    lng              DECIMAL(9,6),
    circuit_type     VARCHAR(16),                                           -- team-maintained
    CONSTRAINT ck_circuit_type CHECK (circuit_type IN ('street', 'permanent'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS constructor (
    constructor_id   VARCHAR(64)   NOT NULL PRIMARY KEY,
    constructor_name VARCHAR(120)  NOT NULL,
    nationality      VARCHAR(60),
    team_lineage     VARCHAR(64)                                            -- team-maintained: alfa/sauber/audi share one
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS driver (
    driver_id        VARCHAR(64)   NOT NULL PRIMARY KEY,
    driver_code      CHAR(3),
    permanent_number SMALLINT,
    given_name       VARCHAR(80),
    family_name      VARCHAR(80)   NOT NULL,
    nationality      VARCHAR(60),
    date_of_birth    DATE                                                   -- personal data: not exposed to the app
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS status (
    status_id        INT           NOT NULL PRIMARY KEY,
    status_text      VARCHAR(100)  COLLATE utf8mb4_bin NOT NULL,            -- exact match, no case/accent folding
    status_category  VARCHAR(10)   NOT NULL,
    UNIQUE KEY uq_status_text (status_text),
    CONSTRAINT ck_status_category CHECK (status_category IN ('FINISHED', 'LAPPED', 'DNF', 'DNS', 'DSQ'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS tire_compound (
    compound_id      SMALLINT      NOT NULL PRIMARY KEY,
    compound_name    VARCHAR(16)   NOT NULL,
    is_slick         BOOLEAN       NOT NULL,                                -- team-maintained
    colour_hex       CHAR(7),                                               -- team-maintained
    UNIQUE KEY uq_compound_name (compound_name)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS race (
    race_id            VARCHAR(64)  NOT NULL PRIMARY KEY,                   -- e.g. 2024_08_monaco
    season_year        SMALLINT     NOT NULL,
    circuit_id         VARCHAR(64)  NOT NULL,
    round              SMALLINT     NOT NULL,
    race_name          VARCHAR(120),
    race_date          DATE         NOT NULL,
    start_time_utc     DATETIME,                                            -- scheduled start (Jolpica)
    scheduled_laps     SMALLINT,               -- [derived] laps actually run = the winner's laps_completed. Neither API
                                               -- publishes the planned distance; this is 1-2 laps short of it when a
                                               -- start is aborted or an extra formation lap is added (e.g. 2023 Monza 51/53)
    openf1_session_key INT,
    quali_date         DATE,                                                -- scheduled qualifying session (Jolpica)
    race_start_utc_est DATETIME(3),                                         -- [derived] lights out, estimated from race control
    UNIQUE KEY uq_race_season_round (season_year, round),
    UNIQUE KEY uq_race_openf1_session (openf1_session_key),
    KEY ix_race_circuit (circuit_id),
    KEY ix_race_date (race_date),
    CONSTRAINT fk_race_season  FOREIGN KEY (season_year) REFERENCES season (season_year),
    CONSTRAINT fk_race_circuit FOREIGN KEY (circuit_id)  REFERENCES circuit (circuit_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS driver_id_map (
    source_system      VARCHAR(32)  NOT NULL,     -- jolpica_car_number | openf1_driver_number (fastf1_code: legacy)
    source_key         VARCHAR(32)  NOT NULL,
    valid_from_season  SMALLINT     NOT NULL,
    driver_id          VARCHAR(64)  NOT NULL,
    valid_to_season    SMALLINT     NOT NULL,
    PRIMARY KEY (source_system, source_key, valid_from_season),
    KEY ix_map_driver (driver_id),
    CONSTRAINT fk_map_driver FOREIGN KEY (driver_id) REFERENCES driver (driver_id),
    CONSTRAINT ck_map_period CHECK (valid_to_season >= valid_from_season)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS result (
    result_id        VARCHAR(140)  NOT NULL PRIMARY KEY,                    -- race_id + driver_id
    race_id          VARCHAR(64)   NOT NULL,
    driver_id        VARCHAR(64)   NOT NULL,
    constructor_id   VARCHAR(64)   NOT NULL,
    status_id        INT           NOT NULL,
    grid             SMALLINT,                                              -- 0 = pit-lane start
    finish_position  SMALLINT,
    points           DECIMAL(5,2),
    laps_completed   SMALLINT,
    car_number       SMALLINT,                                              -- race-day number (joins to OpenF1)
    UNIQUE KEY uq_result_race_driver (race_id, driver_id),
    KEY ix_result_driver (driver_id),
    KEY ix_result_constructor (constructor_id),
    KEY ix_result_status (status_id),
    CONSTRAINT fk_result_race        FOREIGN KEY (race_id)        REFERENCES race (race_id),
    CONSTRAINT fk_result_driver      FOREIGN KEY (driver_id)      REFERENCES driver (driver_id),
    CONSTRAINT fk_result_constructor FOREIGN KEY (constructor_id) REFERENCES constructor (constructor_id),
    CONSTRAINT fk_result_status      FOREIGN KEY (status_id)      REFERENCES status (status_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Qualifying (Jolpica). Keyed by race + driver, not by result: a driver can set a qualifying time and then not
-- start, and a driver can start without a qualifying time. Pre-race information for the race it belongs to.
-- Controlled redundancy: constructor_id and car_number repeat the matching result row (they agree in every
-- 2023-2026 race). They stay here because 1 driver qualified without a result row; a separate ENTRY table would
-- remove ~1,800 short values but add a join to the hottest result queries. parse_bronze.validate checks they agree.
CREATE TABLE IF NOT EXISTS qualifying (
    qualifying_id    VARCHAR(140)  NOT NULL PRIMARY KEY,                    -- race_id + driver_id
    race_id          VARCHAR(64)   NOT NULL,
    driver_id        VARCHAR(64)   NOT NULL,
    constructor_id   VARCHAR(64)   NOT NULL,                                -- [redundant] = result.constructor_id
    car_number       SMALLINT,                                              -- [redundant] = result.car_number
    quali_position   SMALLINT      NOT NULL,
    q1_ms            INT,
    q2_ms            INT,
    q3_ms            INT,
    -- [generated] fastest of Q1/Q2/Q3, computed by MySQL so it can never disagree with them (NULL if none set)
    best_ms          INT AS (NULLIF(LEAST(COALESCE(q1_ms, 2147483647), COALESCE(q2_ms, 2147483647),
                                          COALESCE(q3_ms, 2147483647)), 2147483647)) STORED,
    UNIQUE KEY uq_quali_race_driver (race_id, driver_id),
    KEY ix_quali_driver (driver_id),
    CONSTRAINT fk_quali_race        FOREIGN KEY (race_id)        REFERENCES race (race_id),
    CONSTRAINT fk_quali_driver      FOREIGN KEY (driver_id)      REFERENCES driver (driver_id),
    CONSTRAINT fk_quali_constructor FOREIGN KEY (constructor_id) REFERENCES constructor (constructor_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Weak entities: identified by their owning result plus a sequence number
-- track_status is derived from OpenF1 race control (see track_status_period). Priority when a lap overlaps
-- several periods: RED > SC > VSC > YELLOW > GREEN.
CREATE TABLE IF NOT EXISTS lap (
    result_id        VARCHAR(140)  NOT NULL,
    lap_number       SMALLINT      NOT NULL,
    lap_time_ms      INT,
    position         SMALLINT,
    is_pit_in        BOOLEAN,                                               -- [derived] Jolpica pit stop on this lap
    is_pit_out       BOOLEAN,                                               -- [derived] Jolpica pit stop on the lap before
    track_status     VARCHAR(16),                                           -- [derived] from race control periods
    -- [generated] SC, VSC or RED; stored so the clean-lap filters can use an index instead of an IN list
    is_neutralised   BOOLEAN AS (track_status IN ('SC', 'VSC', 'RED')) STORED,
    lap_start_utc    DATETIME(3),                                           -- [derived] race_start_utc_est + prior lap times
    PRIMARY KEY (result_id, lap_number),
    KEY ix_lap_status (track_status),
    CONSTRAINT fk_lap_result FOREIGN KEY (result_id) REFERENCES result (result_id) ON DELETE CASCADE,
    CONSTRAINT ck_lap_track_status CHECK (track_status IN ('GREEN', 'YELLOW', 'VSC', 'SC', 'RED'))
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS pit_stop (
    result_id        VARCHAR(140)  NOT NULL,
    stop_number      SMALLINT      NOT NULL,
    lap_number       SMALLINT      NOT NULL,
    pit_lane_ms      INT,                                                   -- Jolpica duration (entry to exit)
    openf1_lane_ms   INT,                                                   -- OpenF1 lane_duration, when published
    PRIMARY KEY (result_id, stop_number),
    CONSTRAINT fk_pit_result FOREIGN KEY (result_id) REFERENCES result (result_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

CREATE TABLE IF NOT EXISTS stint (
    result_id        VARCHAR(140)  NOT NULL,
    stint_number     SMALLINT      NOT NULL,
    compound_id      SMALLINT,
    lap_start        SMALLINT,
    lap_end          SMALLINT,
    tyre_age_start   SMALLINT,
    PRIMARY KEY (result_id, stint_number),
    KEY ix_stint_compound (compound_id),
    CONSTRAINT fk_stint_result   FOREIGN KEY (result_id)   REFERENCES result (result_id) ON DELETE CASCADE,
    CONSTRAINT fk_stint_compound FOREIGN KEY (compound_id) REFERENCES tire_compound (compound_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- OpenF1 weather: one sample per ~minute from about an hour before the start to the end of the race session
CREATE TABLE IF NOT EXISTS weather (
    race_id            VARCHAR(64)  NOT NULL,
    sample_utc         DATETIME(3)  NOT NULL,
    air_temp_c         DECIMAL(4,1),
    track_temp_c       DECIMAL(4,1),
    humidity_pct       DECIMAL(4,1),
    pressure_mbar      DECIMAL(6,1),
    rainfall           BOOLEAN,
    wind_speed_ms      DECIMAL(4,1),
    wind_direction_deg SMALLINT,
    is_pre_start       BOOLEAN      NOT NULL,                               -- sampled before the scheduled start
    PRIMARY KEY (race_id, sample_utc),
    CONSTRAINT fk_weather_race FOREIGN KEY (race_id) REFERENCES race (race_id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- OpenF1 race control messages, unchanged apart from driver_number resolved to driver_id
CREATE TABLE IF NOT EXISTS race_control (
    race_id          VARCHAR(64)   NOT NULL,
    message_seq      SMALLINT      NOT NULL,                                -- order within the race
    message_utc      DATETIME(3)   NOT NULL,
    lap_number       SMALLINT,                                              -- leader's lap
    category         VARCHAR(20)   NOT NULL,
    flag             VARCHAR(20),
    scope            VARCHAR(10),
    sector           SMALLINT,
    driver_id        VARCHAR(64),
    message          VARCHAR(255)  NOT NULL,
    PRIMARY KEY (race_id, message_seq),
    KEY ix_rc_category (category),
    CONSTRAINT fk_rc_race   FOREIGN KEY (race_id)   REFERENCES race (race_id) ON DELETE CASCADE,
    CONSTRAINT fk_rc_driver FOREIGN KEY (driver_id) REFERENCES driver (driver_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- [derived table] Track-status periods computed from race_control by src/ingest/parse_bronze.py
-- (one row per SC / VSC / red flag / sector yellow); rebuilt whenever race_control is reloaded
CREATE TABLE IF NOT EXISTS track_status_period (
    race_id          VARCHAR(64)   NOT NULL,
    period_seq       SMALLINT      NOT NULL,
    status           VARCHAR(16)   NOT NULL,
    start_utc        DATETIME(3)   NOT NULL,
    end_utc          DATETIME(3)   NOT NULL,
    start_lap        SMALLINT,                                              -- leader's lap
    end_lap          SMALLINT,
    sector           SMALLINT,                                              -- marshalling sector, yellows only
    PRIMARY KEY (race_id, period_seq),
    KEY ix_tsp_status (status),
    CONSTRAINT fk_tsp_race FOREIGN KEY (race_id) REFERENCES race (race_id) ON DELETE CASCADE,
    CONSTRAINT ck_tsp_status CHECK (status IN ('YELLOW', 'VSC', 'SC', 'RED')),
    CONSTRAINT ck_tsp_period CHECK (end_utc >= start_utc)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Rejection log from the Python DQ checks
CREATE TABLE IF NOT EXISTS dq_rejection (
    rejection_id     BIGINT        NOT NULL AUTO_INCREMENT PRIMARY KEY,
    run_id           VARCHAR(40)   NOT NULL,
    table_name       VARCHAR(32)   NOT NULL,
    rule             VARCHAR(120)  NOT NULL,
    record           JSON          NOT NULL,
    logged_at        DATETIME(6)   NOT NULL,
    KEY ix_dq_run (run_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;

-- Per-race weather summary. Pre-start columns are known before lights out and are safe as model features;
-- race-window columns describe the race itself and must only be used for races strictly before a target race.
CREATE OR REPLACE VIEW race_weather_summary AS
SELECT w.race_id,
       AVG(CASE WHEN w.is_pre_start THEN w.air_temp_c END)                AS pre_air_temp_c,
       AVG(CASE WHEN w.is_pre_start THEN w.track_temp_c END)              AS pre_track_temp_c,
       AVG(CASE WHEN w.is_pre_start THEN w.humidity_pct END)              AS pre_humidity_pct,
       MAX(CASE WHEN w.is_pre_start THEN w.rainfall END)                  AS pre_rainfall,
       AVG(CASE WHEN NOT w.is_pre_start THEN w.air_temp_c END)            AS race_air_temp_c,
       AVG(CASE WHEN NOT w.is_pre_start THEN w.track_temp_c END)          AS race_track_temp_c,
       AVG(CASE WHEN NOT w.is_pre_start THEN CAST(w.rainfall AS DECIMAL(3,2)) END) AS race_rain_share
FROM weather w
GROUP BY w.race_id;
