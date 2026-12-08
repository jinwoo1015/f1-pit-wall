"""Load reports/05_driver_odds.csv into RDS table fact_podium_odds (replaces all rows).

Writes to the database, so it needs a user with CREATE/DELETE/INSERT on f1. Run after predict_odds.py:
    .venv/bin/python scripts/load_podium_odds.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
from f1_ingest import db_connect  # noqa: E402

CSV = ROOT / "reports" / "05_driver_odds.csv"
COLS = ["race_id", "season", "round", "race_name", "driver_id", "driver_code", "driver_name", "constructor_id",
        "grid", "p_podium", "actual_podium"]
DDL = """CREATE TABLE IF NOT EXISTS fact_podium_odds (
  race_id VARCHAR(64) NOT NULL, season SMALLINT NOT NULL, `round` SMALLINT NOT NULL, race_name VARCHAR(128),
  driver_id VARCHAR(64) NOT NULL, driver_code VARCHAR(8), driver_name VARCHAR(128), constructor_id VARCHAR(64),
  grid SMALLINT, p_podium DECIMAL(6,4) NOT NULL, actual_podium TINYINT,
  PRIMARY KEY (race_id, driver_id))"""

df = pd.read_csv(CSV)[COLS]
rows = [tuple(None if pd.isna(v) else v for v in r) for r in df.itertuples(index=False)]
conn = db_connect(os.getenv("DB_SECRET_ID"))
try:
    with conn.cursor() as cur:
        cur.execute(DDL)
        cur.execute("DELETE FROM fact_podium_odds")
        cur.executemany(f"INSERT INTO fact_podium_odds ({', '.join(f'`{c}`' for c in COLS)}) "
                        f"VALUES ({', '.join(['%s'] * len(COLS))})", rows)
    conn.commit()
finally:
    conn.close()
print(f"fact_podium_odds: loaded {len(rows)} rows from {CSV.name}")
