"""Read the DynamoDB lap leaderboard (the non-relational store; design in docs/dynamodb_design.md).

Table `f1-lap-leaderboard`: partition key race_id (S), sort key lap_number (N); one item per race per lap holding the
whole running order. Written by src/f1_ingest.py (build_leaderboard / load_dynamodb). Every read below is a single
GetItem or Query on the key: no scans, no joins.

    from serving.leaderboard import Leaderboard
    lb = Leaderboard()                      # table name from DYNAMO_TABLE, default f1-lap-leaderboard
    lb.lap("2024_08_monaco", 30)            # running order after lap 30
    lb.latest("2024_08_monaco")             # last lap stored for the race
    lb.laps("2024_08_monaco", 1, 10)        # laps 1-10 in order, for a replay slider
"""
from __future__ import annotations

import os
from decimal import Decimal
from typing import Any

DEFAULT_TABLE = "f1-lap-leaderboard"


def _plain(v: Any) -> Any:
    """DynamoDB returns numbers as Decimal; convert to int for the app."""
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, list):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    return v


class Leaderboard:
    def __init__(self, table_name: str | None = None, resource=None):
        if resource is None:
            import boto3
            resource = boto3.resource("dynamodb")
        self.table = resource.Table(table_name or os.getenv("DYNAMO_TABLE", DEFAULT_TABLE))

    def lap(self, race_id: str, lap_number: int) -> dict | None:
        """Running order after one lap (GetItem; eventually consistent read = 0.5 RCU for a ~3 KB item)."""
        item = self.table.get_item(Key={"race_id": race_id, "lap_number": lap_number}).get("Item")
        return _plain(item) if item else None

    def latest(self, race_id: str) -> dict | None:
        """Last lap stored for a race (Query on the partition, sort key descending, Limit 1)."""
        from boto3.dynamodb.conditions import Key
        items = self.table.query(KeyConditionExpression=Key("race_id").eq(race_id), ScanIndexForward=False,
                                 Limit=1)["Items"]
        return _plain(items[0]) if items else None

    def laps(self, race_id: str, first: int, last: int) -> list[dict]:
        """Laps first..last in order (Query with a BETWEEN on the sort key; follows pagination)."""
        from boto3.dynamodb.conditions import Key
        cond = Key("race_id").eq(race_id) & Key("lap_number").between(first, last)
        out, kwargs = [], {"KeyConditionExpression": cond}
        while True:
            page = self.table.query(**kwargs)
            out.extend(page["Items"])
            if "LastEvaluatedKey" not in page:
                return [_plain(i) for i in out]
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
