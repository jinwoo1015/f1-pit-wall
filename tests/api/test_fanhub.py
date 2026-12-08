import pytest

from api import data, fanhub
from toy import toy_gold
from toy_fanhub import toy_fan_hub


def test_loads_from_path(fan_hub_path):
    assert fanhub.load()["season"]["year"] == 2026


def test_s3_failure_falls_back_to_local_copy(monkeypatch, fan_hub_path):
    monkeypatch.setenv("FAN_HUB_URI", "s3://bucket/derived/data/processed/fan_hub.json")
    monkeypatch.setattr(fanhub, "LOCAL", fan_hub_path)
    monkeypatch.setattr(fanhub, "_read_s3", lambda uri: (_ for _ in ()).throw(RuntimeError("denied")))
    data.clear_cache()
    assert fanhub.load()["season"]["year"] == 2026


def test_unavailable_when_nothing_loads(tmp_path, monkeypatch, gold_dir):
    monkeypatch.setenv("FAN_HUB_URI", str(tmp_path / "missing.json"))
    monkeypatch.setattr(fanhub, "LOCAL", tmp_path / "also-missing.json")
    data.clear_cache()
    with pytest.raises(data.Unavailable):
        fanhub.load()


def test_health_reports_fan_hub(client):
    body = client.get("/health").json()
    assert body["sources"]["fan_hub"] == "up" and body["fan_hub_generated"] == "2026-03-23"


def test_health_reports_fan_hub_down(tmp_path, monkeypatch, client):
    monkeypatch.setenv("FAN_HUB_URI", str(tmp_path / "missing.json"))
    monkeypatch.setattr(fanhub, "LOCAL", tmp_path / "also-missing.json")
    data.clear_cache()
    r = client.get("/health")
    assert r.json()["sources"]["fan_hub"] == "down" and r.json()["fan_hub_generated"] is None


def test_toy_payload_agrees_with_toy_gold():
    gold, hub = toy_gold(), toy_fan_hub()
    res = gold["fact_race_result"].merge(gold["dim_race"], on="race_key").merge(gold["dim_driver"], on="driver_key")
    for rid, rows in hub["results"].items():
        want = {r.driver_code: (r.grid, r.finish_position, r.points) for r in res[res.race_id == rid].itertuples()}
        assert {r[0]: (r[2], r[3], r[4]) for r in rows} == want
    totals = {}
    for rid, rows in hub["results"].items():
        if rid.startswith("2026"):
            for r in rows:
                totals[r[0]] = totals.get(r[0], 0) + r[4] + hub["sprints"].get(rid, {}).get(r[0], 0)
    assert dict((c, p) for c, p, _ in hub["standings"]["2026"]["driver"]) == totals


def test_unavailable_becomes_503(gold_dir):
    from fastapi.testclient import TestClient
    from api.main import app

    @app.get("/_test/unavailable")
    def boom():
        raise data.Unavailable("Fan Hub data isn't available right now")

    r = TestClient(app).get("/_test/unavailable")
    app.router.routes.pop()
    assert r.status_code == 503 and r.json() == {"detail": "Fan Hub data isn't available right now"}


def test_corrupt_local_copy_is_unavailable(tmp_path, monkeypatch, gold_dir):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    monkeypatch.setenv("FAN_HUB_URI", str(tmp_path / "missing.json"))
    monkeypatch.setattr(fanhub, "LOCAL", bad)
    data.clear_cache()
    with pytest.raises(data.Unavailable):
        fanhub.load()
