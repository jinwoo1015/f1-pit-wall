"""Shared data access for the API: gold tables cached for TTL_S, JSON-safe rows, and the 404 error type."""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from serving import warehouse

TTL_S = 600                      # data changes once per race weekend
_cache: dict[str, tuple[float, Any]] = {}


class NotFound(LookupError):
    """Unknown season, circuit, race or driver; becomes a 404 with the message as detail."""


class Unavailable(RuntimeError):
    """A source the endpoint needs is not reachable or not configured; becomes a 503 with the message."""


def cached(key: str, load: Callable[[], Any]) -> Any:
    hit = _cache.get(key)
    if hit is None or time.monotonic() - hit[0] > TTL_S:
        hit = (time.monotonic(), load())
        _cache[key] = hit
    return hit[1]


def clear_cache() -> None:
    _cache.clear()


def gold_dir() -> Path:
    return Path(os.getenv("GOLD_DIR", warehouse.GOLD))


def gold(*names: str) -> dict[str, pd.DataFrame]:
    """Gold tables from RDS (live) or CSV (offline); one read per table per TTL."""
    return {n: cached(f"gold:{n}", lambda n=n: warehouse.table(n, gold_dir())) for n in names}


def records(df: pd.DataFrame) -> list[dict]:
    """Rows as plain JSON values: numpy numbers become int/float and NaN becomes None."""
    return json.loads(df.to_json(orient="records", date_format="iso"))
