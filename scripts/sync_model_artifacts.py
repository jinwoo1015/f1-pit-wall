"""Copy the podium model's inputs (data/processed/*) to or from S3 so any API host can run the grid what-if.

    .venv/bin/python scripts/sync_model_artifacts.py upload     # after training: writes models/podium/<today>/
    .venv/bin/python scripts/sync_model_artifacts.py download   # on the API host: fetches the latest dated folder
"""
from __future__ import annotations

import datetime
import os
import sys
from pathlib import Path

import boto3
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
PROCESSED = ROOT / "data" / "processed"
BASE = "models/podium/"
load_dotenv(ROOT / ".env")
s3 = boto3.client("s3", region_name=os.getenv("AWS_REGION", "us-east-1"))
bucket = os.environ["S3_BUCKET"]


def upload() -> None:
    prefix = f"{BASE}{datetime.date.today():%Y-%m-%d}/"
    files = [p for p in PROCESSED.glob("*") if p.is_file()]
    if not files:
        sys.exit(f"Nothing in {PROCESSED}. Run src/models/train.py and src/models/predict_odds.py first.")
    for p in files:
        s3.upload_file(str(p), bucket, prefix + p.name)
        print("uploaded", prefix + p.name)


def download() -> None:
    folders = [c["Prefix"] for c in
               s3.list_objects_v2(Bucket=bucket, Prefix=BASE, Delimiter="/").get("CommonPrefixes", [])]
    if not folders:
        sys.exit(f"No model folders under s3://{bucket}/{BASE}")
    latest = max(folders)
    PROCESSED.mkdir(parents=True, exist_ok=True)
    for obj in s3.list_objects_v2(Bucket=bucket, Prefix=latest).get("Contents", []):
        name = obj["Key"][len(latest):]
        if name and "/" not in name:
            s3.download_file(bucket, obj["Key"], str(PROCESSED / name))
            print("downloaded", name)


if __name__ == "__main__":
    {"upload": upload, "download": download}[sys.argv[1]]()
