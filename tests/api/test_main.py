import boto3
from moto import mock_aws

from toy import toy_items


def test_health_offline(client):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json() == {"ok": True, "sources": {"rds": "offline", "dynamodb": "not configured",
                                                "s3": "not configured", "fan_hub": "up"},
                         "fan_hub_generated": "2026-03-23"}


def test_pickers(client):
    assert client.get("/api/seasons").json() == [2026, 2025]
    assert [c["circuit_id"] for c in client.get("/api/circuits").json()] == ["monza", "silverstone"]
    assert client.get("/api/teams").json() == ["McLaren", "Mercedes", "Red Bull"]
    assert client.get("/api/teams", params={"season": 2030}).json() == []        # no races that season, no teams
    assert set(client.get("/api/teams", params={"season": 2026}).json()) <= {"McLaren", "Mercedes", "Red Bull"}
    assert len(client.get("/api/races", params={"season": 2026}).json()) == 2


def test_pages(client):
    assert client.get("/api/season/2026").json()["drivers"][0]["driver_code"] == "ANT"
    s = client.get("/api/strategy/silverstone", params={"include_wet": True}).json()
    assert "INTERMEDIATE" in s["tyres"]["series"]
    assert len(client.get("/api/odds/silverstone").json()["field"]) == 4


def test_not_found_lists_choices(client):
    r = client.get("/api/season/1999")
    assert r.status_code == 404 and "2026" in r.json()["detail"]
    assert client.get("/api/strategy/nowhere").status_code == 404
    assert client.get("/api/odds/silverstone", params={"driver": "norris", "grid": 30}).status_code == 422


def test_replay_reads_dynamodb(client, monkeypatch):
    monkeypatch.setenv("DYNAMO_TABLE", "f1-lap-leaderboard")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="f1-lap-leaderboard", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "race_id", "KeyType": "HASH"},
                       {"AttributeName": "lap_number", "KeyType": "RANGE"}],
            AttributeDefinitions=[{"AttributeName": "race_id", "AttributeType": "S"},
                                  {"AttributeName": "lap_number", "AttributeType": "N"}])
        for item in toy_items("2026_02_silverstone"):
            table.put_item(Item=item)
        r = client.get("/api/replay/2026_02_silverstone")
        missing = client.get("/api/replay/2026_01_monza")
        health = client.get("/health").json()
    assert r.status_code == 200
    body = r.json()
    assert body["laps"] == [1, 2, 3, 4, 5]
    assert body["neutralised"] == [{"kind": "SC", "from_lap": 3, "to_lap": 4},
                                   {"kind": "VSC", "from_lap": 8, "to_lap": 8}]
    assert missing.status_code == 404
    assert health["sources"]["dynamodb"] == "up"
