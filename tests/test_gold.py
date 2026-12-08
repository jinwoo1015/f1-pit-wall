"""Tests for the gold star schema: DDL matches the builder, and gold reconciles with silver."""
from __future__ import annotations

import re

import pandas as pd
import pytest

from f1_ingest import sql_statements
from features.common import SILVER
from gold.build_gold import (FACT_DIMS, GOLD, GOLD_SCHEMA_PATH, GOLD_TABLES, NO_STRATEGY, build_gold, check,
                             load_silver, strategies)

needs_silver = pytest.mark.skipif(not (SILVER / "race_control.csv").exists(), reason="silver not built")


def ddl_columns(path=GOLD_SCHEMA_PATH) -> dict[str, list[str]]:
    out = {}
    for name, body in re.findall(r"CREATE TABLE IF NOT EXISTS (\w+) \((.*?)\n\) ENGINE", path.read_text(), re.S):
        cols = []
        for line in body.splitlines():
            m = re.match(r"\s+(\w+)\s+[A-Z]", line.split("--")[0])
            if m and m.group(1) not in ("PRIMARY", "UNIQUE", "KEY", "CONSTRAINT"):
                cols.append(m.group(1))
        out[name] = cols
    return out


def test_ddl_matches_builder():
    ddl = ddl_columns()
    assert list(ddl) == list(GOLD_TABLES), "same tables in the same (foreign-key) order"
    for table, spec in GOLD_TABLES.items():
        assert spec["cols"] == ddl[table], table
        assert spec["replace"] == "all"
    assert len(sql_statements(GOLD_SCHEMA_PATH)) == len(GOLD_TABLES)


def test_every_fact_key_has_a_foreign_key():
    """Declared FKs on every fact key, except fact_lap: there only race_key (the PK prefix, so no extra index) is
    declared and the other keys are enforced by build_gold.check (see sql/gold_schema.sql)."""
    text = GOLD_SCHEMA_PATH.read_text()
    for fact in (t for t in GOLD_TABLES if t.startswith("fact_")):
        body = re.search(rf"CREATE TABLE IF NOT EXISTS {fact} \((.*?)\n\) ENGINE", text, re.S).group(1)
        keys = [c for c in GOLD_TABLES[fact]["cols"] if c in FACT_DIMS]
        declared = [c for c in keys if re.search(rf"FOREIGN KEY \({c}\)\s+REFERENCES {FACT_DIMS[c]} ", body)]
        assert declared == (["race_key"] if fact == "fact_lap" else keys), fact


@needs_silver
def test_check_rejects_orphan_fact_keys():
    """Build-time integrity is what protects fact_lap's undeclared keys, so it must actually fail on an orphan."""
    s = load_silver()
    g = build_gold(s)
    g["fact_lap"].loc[0, "compound_key"] = 77
    with pytest.raises(ValueError, match="fact_lap.compound_key"):
        check(g, s)


def test_dim_driver_has_no_date_of_birth():
    assert "date_of_birth" not in GOLD_TABLES["dim_driver"]["cols"]


def test_strategy_signatures():
    stint = pd.DataFrame({"result_id": ["a", "a", "a", "b", "c", "c"], "stint_number": [2, 1, 3, 1, 1, 2],
                          "compound_id": [3, 2, 3, 1, 4, 2]})
    names = pd.Series({1: "SOFT", 2: "MEDIUM", 3: "HARD", 4: "INTERMEDIATE"})
    dim, sig = strategies(stint, names)
    assert sig.to_dict() == {"a": "M-H-H", "b": "S", "c": "I-M"}       # ordered by stint_number
    d = dim.set_index("strategy_signature")
    assert d.loc["N/A", "strategy_key"] == NO_STRATEGY
    assert d.loc["M-H-H", "stop_count"] == 2 and d.loc["M-H-H", "start_compound"] == "MEDIUM"
    assert bool(d.loc["I-M", "uses_wet_tyres"]) and not bool(d.loc["S", "uses_wet_tyres"])


@pytest.fixture(scope="module")
def built():
    s = load_silver()
    return build_gold(s), s


@needs_silver
def test_facts_reconcile_with_silver(built):
    g, s = built
    assert len(g["fact_race_result"]) == len(s["result"]) and len(g["fact_lap"]) == len(s["lap"])
    assert len(g["fact_stint"]) == len(s["stint"]) and len(g["fact_pit_stop"]) == len(s["pit_stop"])
    frr = g["fact_race_result"].merge(g["dim_race"][["race_key", "season_year"]], on="race_key")
    silver_pts = s["result"].merge(s["race"][["race_id", "season_year"]], on="race_id") \
        .groupby("season_year").points.sum()
    gold_pts = frr.groupby("season_year").points.sum()
    assert {int(k): round(v, 2) for k, v in gold_pts.items()} == {int(k): round(v, 2) for k, v in silver_pts.items()}
    assert (frr.groupby("race_key").is_podium.sum() == 3).all()
    assert (frr.groupby("race_key").is_win.sum() == 1).all()


@needs_silver
def test_no_null_foreign_keys(built):
    g, _ = built
    for fact in (t for t in g if t.startswith("fact_")):
        keys = [c for c in g[fact].columns if c in FACT_DIMS]
        assert g[fact][keys].notna().all().all(), fact


@needs_silver
def test_race_context(built):
    g, _ = built
    r = g["dim_race"].set_index("race_id")
    assert r.loc["2023_03_albert_park", "red_flags"] == 3      # a 4th red flag came after the chequered flag
    assert bool(r.loc["2024_21_interlagos", "is_wet_race"]) and not bool(r.loc["2023_01_bahrain", "is_wet_race"])
    assert 8 <= int(r.is_wet_race.sum()) <= 20
    assert r.race_date.is_monotonic_increasing                    # race_key follows the calendar


@needs_silver
def test_drivers_without_stints_get_the_unknown_strategy(built):
    g, s = built
    no_stints = set(s["result"].result_id) - set(s["stint"].result_id)
    assert no_stints, "expected a few DNS / no-data rows"
    frr = g["fact_race_result"].merge(g["dim_strategy"], on="strategy_key")
    assert (frr.strategy_signature == "N/A").sum() == len(no_stints)


@needs_silver
def test_saved_gold_matches_fresh_build(built):
    g, _ = built
    if not (GOLD / "fact_lap.csv").exists():
        pytest.skip("run src/gold/build_gold.py first")
    for t, df in g.items():
        saved = pd.read_csv(GOLD / f"{t}.csv")
        assert list(saved.columns) == list(df.columns) and len(saved) == len(df), t
