"""Read gold tables for the app and the analytics modules.

Live mode (MYSQL_HOST set, or a Secrets Manager id in DB_SECRET_ID): every call runs SELECT against RDS for MySQL,
so the app queries the warehouse live. Local mode (no database configured): reads data/gold/*.csv written by
src/gold/build_gold.py. Both return the same columns (sql/gold_schema.sql), so analytics code never knows which.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gold.build_gold import BOOL_COLS, GOLD, GOLD_TABLES  # noqa: E402


def live() -> bool:
    return bool(os.getenv("MYSQL_HOST") or os.getenv("DB_SECRET_ID"))


def _typed(df: pd.DataFrame) -> pd.DataFrame:
    for c in df.columns:
        if c in BOOL_COLS:
            df[c] = df[c].astype(str).str.lower().isin(["true", "1"])
        elif df[c].dtype == object and c not in ("race_date",):
            converted = pd.to_numeric(df[c], errors="coerce")       # MySQL DECIMAL arrives as Decimal objects
            if converted.notna().sum() == df[c].notna().sum() and df[c].notna().any():
                df[c] = converted
    return df


def query(sql: str, params: tuple | None = None) -> pd.DataFrame:
    """Run a read query against RDS for MySQL."""
    from f1_ingest import db_connect
    conn = db_connect(os.getenv("DB_SECRET_ID"))
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            cols = [d[0] for d in cur.description]
            return pd.DataFrame(list(cur.fetchall()), columns=cols)
    finally:
        conn.close()


def table(name: str, gold_dir: Path = GOLD) -> pd.DataFrame:
    if name not in GOLD_TABLES:
        raise ValueError(f"unknown gold table {name}")
    cols = GOLD_TABLES[name]["cols"]
    if live():
        df = query(f"SELECT {', '.join(f'`{c}`' for c in cols)} FROM `{name}`")
    else:
        df = pd.read_csv(gold_dir / f"{name}.csv")
    return _typed(df[cols])


def tables(*names: str, gold_dir: Path = GOLD) -> dict[str, pd.DataFrame]:
    return {n: table(n, gold_dir) for n in names}
