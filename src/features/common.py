"""Shared paths and silver-layer loaders for the modelling pipeline."""
from __future__ import annotations

from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
SILVER = ROOT / "data" / "silver"
SILVER_EXT = ROOT / "data" / "silver_ext"      # src/ingest/parse_extras.py (sprints, standings, lap detail)
PROCESSED = ROOT / "data" / "processed"
REPORTS = ROOT / "reports"

SILVER_TABLES = ("season", "circuit", "constructor", "driver", "status", "tire_compound", "race", "driver_id_map",
                 "result", "qualifying", "lap", "pit_stop", "stint", "weather", "race_control",
                 "track_status_period")

# Season roles for modelling (time-based): fit on the past, choose on the next season, report on the newest.
TRAIN_SEASONS = (2023, 2024)
VAL_SEASON = 2025
TEST_SEASON = 2026


def load(table: str, silver_dir: Path = SILVER) -> pd.DataFrame:
    """Read one silver CSV (read-only)."""
    return pd.read_csv(silver_dir / f"{table}.csv")


def load_all(silver_dir: Path = SILVER) -> dict[str, pd.DataFrame]:
    return {t: load(t, silver_dir) for t in SILVER_TABLES if (silver_dir / f"{t}.csv").exists()}


def md_table(df: pd.DataFrame, floatfmt: str = "{:.4f}") -> str:
    """Render a DataFrame as a GitHub markdown table without the optional tabulate dependency."""
    def fmt(v):
        if isinstance(v, float):
            return "" if pd.isna(v) else floatfmt.format(v)
        return str(v)
    cols = [str(c) for c in df.columns]
    lines = ["| " + " | ".join(cols) + " |", "|" + "|".join("---" for _ in cols) + "|"]
    for row in df.itertuples(index=False):
        lines.append("| " + " | ".join(fmt(v) for v in row) + " |")
    return "\n".join(lines)
