"""Podium odds for the Strategy page: the published walk-forward odds, a calibration table and the grid what-if.

Odds come from RDS table fact_podium_odds (scripts/load_podium_odds.py) in live mode, else from
S3 derived/reports/05_driver_odds.csv when S3_BUCKET is set, else from reports/05_driver_odds.csv. The response says which in "source".
"""
from __future__ import annotations

import io
import logging
import os
from pathlib import Path

import pandas as pd

from api import data
from api.data import NotFound, records
from api.strategy import circuit_row, races_at
from serving import warehouse

log = logging.getLogger("pitwall")
ROOT = Path(__file__).resolve().parents[2]
COLS = ["race_id", "season", "round", "race_name", "driver_id", "driver_code", "driver_name", "constructor_id",
        "grid", "p_podium", "actual_podium"]
NUMERIC = ["season", "round", "grid", "p_podium", "actual_podium"]


def _odds_csv() -> Path:
    return Path(os.getenv("ODDS_CSV", ROOT / "reports" / "05_driver_odds.csv"))


def _read_s3_csv(uri: str) -> pd.DataFrame:
    import boto3
    bucket, key = uri.removeprefix("s3://").split("/", 1)
    body = boto3.client("s3", region_name=os.getenv("AWS_REGION", "us-east-1")).get_object(Bucket=bucket, Key=key)["Body"]
    return pd.read_csv(io.BytesIO(body.read()))


def _load() -> tuple[pd.DataFrame, str]:
    source = "csv"
    if warehouse.live():
        try:
            o, source = warehouse.query(f"SELECT {', '.join(f'`{c}`' for c in COLS)} FROM fact_podium_odds"), "rds"
        except Exception as e:  # table not loaded yet: say so in the log and in "source"
            log.warning("fact_podium_odds unreadable (%s); using %s", e, _odds_csv())
    if source == "csv" and os.getenv("S3_BUCKET"):
        uri = f"s3://{os.environ['S3_BUCKET']}/derived/reports/05_driver_odds.csv"
        try:
            o, source = _read_s3_csv(uri)[COLS].copy(), "s3"
        except Exception as e:
            log.warning("%s unreadable (%s); using %s", uri, e, _odds_csv())
    if source == "csv":
        o = pd.read_csv(_odds_csv())[COLS].copy()
    o[NUMERIC] = o[NUMERIC].apply(pd.to_numeric)       # MySQL DECIMAL arrives as Decimal objects
    return o, source


def odds_table() -> tuple[pd.DataFrame, str]:
    return data.cached("odds", _load)


def field_odds(g: dict[str, pd.DataFrame], circuit_id: str, driver: str | None = None,
               grid: int | None = None) -> dict:
    c = circuit_row(g, circuit_id)
    o, source = odds_table()
    here = o[o.race_id.isin(races_at(g, int(c.circuit_key)).race_id)]
    out = {"race": None, "field": [], "source": source, "calibration": calibration(o)}
    if here.empty:
        return out
    last = here.sort_values(["season", "round"]).race_id.iloc[-1]
    r = here[here.race_id == last].sort_values("p_podium", ascending=False)
    out["race"] = {"race_id": last, "race_name": r.race_name.iloc[0], "season": int(r.season.iloc[0])}
    out["field"] = records(r[["driver_id", "driver_code", "driver_name", "constructor_id", "grid", "p_podium",
                              "actual_podium"]])
    if driver is not None and grid is not None:
        if driver not in set(r.driver_id):
            raise NotFound(f"{driver} did not start {last}. Drivers: {sorted(r.driver_id)}")
        out["what_if"] = what_if(last, driver, grid)
    return out


def calibration(o: pd.DataFrame) -> list[dict]:
    """Predicted vs observed podium rate in 10-point probability bins."""
    o = o.dropna(subset=["p_podium", "actual_podium"])
    bins = pd.cut(o.p_podium, [i / 10 for i in range(11)], include_lowest=True)
    t = (o.groupby(bins, observed=True)
         .agg(predicted=("p_podium", "mean"), happened=("actual_podium", "mean"), n=("p_podium", "size"))
         .reset_index(drop=True))
    return records(t.round(3))


def _run_what_if(race_id: str, driver_id: str, grid: int) -> pd.DataFrame:
    from models import what_if as wi        # imports LightGBM; only loaded when the slider is used
    return wi.what_if(race_id, driver_id, grid)


def what_if(race_id: str, driver_id: str, grid: int) -> dict:
    try:
        df = _run_what_if(race_id, driver_id, grid)
    except (FileNotFoundError, ImportError) as e:
        log.warning("what-if unavailable: %s", e)
        return {"available": False,
                "note": "The grid what-if needs the model files in data/processed. "
                        "Run: python scripts/sync_model_artifacts.py download"}
    except (IndexError, KeyError) as e:       # race or driver missing from an older feature table
        log.warning("what-if has no features for %s/%s: %s", race_id, driver_id, e)
        return {"available": False, "note": "The model files don't cover this race yet. Download newer ones."}
    row = df[df.moved].iloc[0]
    return {"available": True, "driver_id": driver_id, "grid": int(grid),
            "p_podium_before": round(float(row.p_podium_before), 4),
            "p_podium_after": round(float(row.p_podium_after), 4)}
