import pandas as pd
import pytest

from api import odds
from api.data import NotFound


def test_field_uses_latest_race_at_circuit(g):
    o = odds.field_odds(g, "silverstone")
    assert o["race"] == {"race_id": "2026_02_silverstone", "race_name": "British Grand Prix", "season": 2026}
    assert [f["driver_code"] for f in o["field"]] == ["RUS", "ANT", "NOR", "VER"]
    assert o["source"] == "csv"
    assert "what_if" not in o


def test_calibration_bins(g):
    cal = odds.field_odds(g, "silverstone")["calibration"]
    assert sum(b["n"] for b in cal) == 7
    assert [b["predicted"] for b in cal] == sorted(b["predicted"] for b in cal)
    assert all(0 <= b["happened"] <= 1 for b in cal)


def test_what_if_unavailable_without_model_files(g, monkeypatch):
    def missing(*_):
        raise FileNotFoundError("data/processed/features.parquet")
    monkeypatch.setattr(odds, "_run_what_if", missing)
    w = odds.field_odds(g, "silverstone", driver="norris", grid=1)["what_if"]
    assert w["available"] is False and "sync_model_artifacts.py" in w["note"]


def test_what_if_unavailable_when_features_miss_the_race(g, monkeypatch):
    def stale(*_):
        raise IndexError("single positional indexer is out-of-bounds")
    monkeypatch.setattr(odds, "_run_what_if", stale)
    w = odds.field_odds(g, "silverstone", driver="norris", grid=1)["what_if"]
    assert w["available"] is False and "don't cover this race" in w["note"]


def test_what_if_result(g, monkeypatch):
    fake = pd.DataFrame({"driver_id": ["norris", "russell"], "moved": [True, False],
                         "p_podium_before": [0.4, 0.8], "p_podium_after": [0.72, 0.6]})
    monkeypatch.setattr(odds, "_run_what_if", lambda race_id, driver, grid: fake)
    w = odds.field_odds(g, "silverstone", driver="norris", grid=1)["what_if"]
    assert w == {"available": True, "driver_id": "norris", "grid": 1, "p_podium_before": 0.4, "p_podium_after": 0.72}


def test_unknown_driver(g):
    with pytest.raises(NotFound):
        odds.field_odds(g, "silverstone", driver="senna", grid=1)


def test_odds_from_s3_then_csv_fallback(g, gold_dir, monkeypatch):
    from api import data
    monkeypatch.setenv("S3_BUCKET", "b")
    monkeypatch.setattr(odds, "_read_s3_csv", lambda uri: pd.read_csv(gold_dir / "odds.csv"))
    assert odds.odds_table()[1] == "s3"
    def boom(uri):
        raise OSError("denied")
    data.clear_cache()
    monkeypatch.setattr(odds, "_read_s3_csv", boom)
    assert odds.odds_table()[1] == "csv"
