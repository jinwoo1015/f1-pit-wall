"""fan_hub.json, the Fan Hub payload the weekly pipeline publishes to S3 derived/ (src/serving/fan_hub.py builds it).

Order: FAN_HUB_URI (s3:// URI or local path) if set; else s3://$S3_BUCKET/derived/... when S3_BUCKET is set; then the
local copy data/processed/fan_hub.json. Cached for the API TTL; the browser never talks to S3.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from api import data

log = logging.getLogger("pitwall")
KEY = "derived/data/processed/fan_hub.json"
LOCAL = Path(__file__).resolve().parents[2] / "data" / "processed" / "fan_hub.json"


def _read_s3(uri: str) -> dict:
    import boto3
    bucket, key = uri.removeprefix("s3://").split("/", 1)
    body = boto3.client("s3", region_name=os.getenv("AWS_REGION", "us-east-1")).get_object(Bucket=bucket, Key=key)["Body"]
    return json.loads(body.read())


def _source() -> str | None:
    if os.getenv("FAN_HUB_URI"):
        return os.environ["FAN_HUB_URI"]
    return f"s3://{os.environ['S3_BUCKET']}/{KEY}" if os.getenv("S3_BUCKET") else None


def _load() -> dict:
    src = _source()
    if src:
        try:
            return _read_s3(src) if src.startswith("s3://") else json.loads(Path(src).read_text())
        except Exception:
            log.exception("fan_hub.json unreadable at %s; trying %s", src, LOCAL)
    try:
        return json.loads(LOCAL.read_text())
    except (OSError, ValueError) as e:
        raise data.Unavailable("Fan Hub data isn't available right now") from e


def load() -> dict:
    return data.cached("fan_hub", _load)
