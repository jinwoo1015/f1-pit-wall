"""f1_ingest.db_connect: where the MySQL connection settings come from (no database needed)."""
from __future__ import annotations

import json

import pytest

import f1_ingest as fi

moto = pytest.importorskip("moto")


@pytest.fixture
def captured(monkeypatch):
    import pymysql
    seen = {}
    monkeypatch.setattr(pymysql, "connect", lambda **kw: seen.update(kw) or "conn")
    for k, v in {"AWS_ACCESS_KEY_ID": "testing", "AWS_SECRET_ACCESS_KEY": "testing",
                 "AWS_DEFAULT_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    for k in ("MYSQL_HOST", "MYSQL_PORT", "MYSQL_DATABASE", "MYSQL_SSL_CA", "AWS_PROFILE"):
        monkeypatch.delenv(k, raising=False)
    with moto.mock_aws():
        yield seen


def put_secret(value: dict) -> str:
    import boto3
    return boto3.client("secretsmanager").create_secret(Name="s", SecretString=json.dumps(value))["ARN"]


def test_rds_managed_secret_takes_endpoint_from_environment(captured, monkeypatch):
    arn = put_secret({"username": "admin", "password": "pw"})
    monkeypatch.setenv("MYSQL_HOST", "db.example")
    monkeypatch.setenv("MYSQL_DATABASE", "f1")
    monkeypatch.setenv("MYSQL_SSL_CA", "/ca.pem")
    fi.db_connect(arn)
    assert (captured["host"], captured["port"], captured["user"], captured["database"]) == ("db.example", 3306,
                                                                                           "admin", "f1")
    assert captured["ssl"] == {"ca": "/ca.pem"}


def test_full_secret_wins_over_environment(captured, monkeypatch):
    arn = put_secret({"username": "u", "password": "pw", "host": "h", "port": 3307, "dbname": "d"})
    monkeypatch.setenv("MYSQL_HOST", "ignored")
    fi.db_connect(arn)
    assert (captured["host"], captured["port"], captured["database"]) == ("h", 3307, "d")


def test_empty_database_connects_without_selecting_one(captured):
    arn = put_secret({"username": "u", "password": "pw", "host": "h", "dbname": "d"})
    fi.db_connect(arn, database="")
    assert captured["database"] is None
