"""Read-only smoke test of the three live sources. Run before the demo: .venv/bin/python scripts/check_live.py"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / ".env")
import boto3  # noqa: E402

from api.replay import dynamo_resource  # noqa: E402
from serving import warehouse  # noqa: E402
from serving.leaderboard import Leaderboard  # noqa: E402

n = warehouse.query("SELECT COUNT(*) AS n FROM fact_race_result").n.iat[0]
print(f"RDS: fact_race_result has {int(n):,} rows")
laps = Leaderboard(resource=dynamo_resource()).laps("2025_12_silverstone", 1, 200)
print(f"DynamoDB: {len(laps)} laps stored for 2025_12_silverstone")
page = boto3.client("s3", region_name=os.getenv("AWS_REGION", "us-east-1")).list_objects_v2(
    Bucket=os.environ["S3_BUCKET"], MaxKeys=5)
print(f"S3: listed {page.get('KeyCount', 0)} objects in {os.environ['S3_BUCKET']}")
