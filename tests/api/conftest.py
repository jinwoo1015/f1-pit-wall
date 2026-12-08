from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from gold.build_gold import GOLD_TABLES
from toy import toy_gold, toy_odds
from toy_fanhub import toy_fan_hub


@pytest.fixture()
def gold_dir(tmp_path, monkeypatch):
    """Offline mode: toy gold CSVs in a temp folder, toy odds CSV, no live sources configured."""
    for name, df in toy_gold().items():
        df.reindex(columns=GOLD_TABLES[name]["cols"]).to_csv(tmp_path / f"{name}.csv", index=False)
    toy_odds().to_csv(tmp_path / "odds.csv", index=False)
    monkeypatch.setenv("GOLD_DIR", str(tmp_path))
    monkeypatch.setenv("ODDS_CSV", str(tmp_path / "odds.csv"))
    (tmp_path / "fan_hub.json").write_text(json.dumps(toy_fan_hub()))
    monkeypatch.setenv("FAN_HUB_URI", str(tmp_path / "fan_hub.json"))
    for var in ("MYSQL_HOST", "DB_SECRET_ID", "DYNAMO_TABLE", "S3_BUCKET"):
        monkeypatch.delenv(var, raising=False)
    from api import data
    data.clear_cache()
    yield tmp_path
    data.clear_cache()


@pytest.fixture()
def fan_hub_path(gold_dir):
    return gold_dir / "fan_hub.json"


@pytest.fixture()
def g(gold_dir):
    from api import data
    return data.gold(*GOLD_TABLES)


@pytest.fixture()
def client(gold_dir):
    from api.main import app
    return TestClient(app)
