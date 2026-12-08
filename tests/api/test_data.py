import numpy as np
import pandas as pd

from api import data


def test_gold_reads_offline_and_caches(gold_dir):
    g = data.gold("dim_race", "fact_race_result")
    assert list(g["dim_race"].race_id) == ["2025_10_silverstone", "2026_01_monza", "2026_02_silverstone"]
    assert g["fact_race_result"].is_dnf.dtype == bool
    assert data.gold("dim_race")["dim_race"] is g["dim_race"]          # second read comes from the cache


def test_records_are_json_safe():
    df = pd.DataFrame({"a": [np.int64(1), np.int64(2)], "b": [0.5, np.nan]})
    assert data.records(df) == [{"a": 1, "b": 0.5}, {"a": 2, "b": None}]
