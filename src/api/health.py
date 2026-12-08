"""Per-source health for /health: up, down, offline (no database configured) or not configured."""
from __future__ import annotations

import logging
import os

from api import fanhub
from serving import warehouse

log = logging.getLogger("pitwall")


def _rds() -> str:
    if not warehouse.live():
        return "offline"
    try:
        warehouse.query("SELECT 1")
        return "up"
    except Exception:
        log.exception("RDS health check failed")
        return "down"


def _dynamodb() -> str:
    table = os.getenv("DYNAMO_TABLE")
    if not table:
        return "not configured"
    try:
        from api.replay import dynamo_resource
        dynamo_resource().meta.client.describe_table(TableName=table)
        return "up"
    except Exception:
        log.exception("DynamoDB health check failed")
        return "down"


def _s3() -> str:
    bucket = os.getenv("S3_BUCKET")
    if not bucket:
        return "not configured"
    try:
        import boto3
        boto3.client("s3", region_name=os.getenv("AWS_REGION", "us-east-1")).head_bucket(Bucket=bucket)
        return "up"
    except Exception:
        log.exception("S3 health check failed")
        return "down"


def _fan_hub() -> tuple[str, str | None]:
    try:
        return "up", fanhub.load().get("generated")
    except Exception as e:                      # fanhub already logged the traceback
        log.warning("fan_hub.json health check failed: %s", e)
        return "down", None


def check() -> dict:
    fan_hub, generated = _fan_hub()
    sources = {"rds": _rds(), "dynamodb": _dynamodb(), "s3": _s3(), "fan_hub": fan_hub}
    return {"ok": sources["rds"] != "down", "sources": sources, "fan_hub_generated": generated}      # the app is unusable only without RDS
