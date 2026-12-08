"""Tests for src/ingest/parse_bronze.py: lights-out estimate, track-status periods and lap flags."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from features.common import SILVER
from ingest.parse_bronze import (Clock, assign_track_status, collapse_id_map, estimate_clock, leader_cumulative,
                                 status_periods, DQ)

T0 = pd.Timestamp("2025-06-01 13:03:00", tz="UTC")
LAP_MS = 90_000


def synthetic_race(n_drivers: int = 4, laps: int = 20, sc_laps=(8, 10)) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Laps of LAP_MS (SC laps 1.5x slower) and the race-control messages a real race would publish."""
    rows = []
    for d in range(n_drivers):
        for n in range(1, laps + 1):
            slow = sc_laps is not None and sc_laps[0] <= n <= sc_laps[1]
            rows.append({"result_id": f"d{d}", "lap_number": n, "lap_time_ms": float(LAP_MS * (1.5 if slow else 1)
                                                                                     + 300 * d)})
    lap = pd.DataFrame(rows)
    lead = leader_cumulative(lap)
    at = lambda lap_no, frac=0.5: T0 + pd.Timedelta(milliseconds=float(lead[lap_no - 1] + frac * (lead[lap_no]  # noqa: E731
                                                                                                  - lead[lap_no - 1])))
    msgs = [(T0 - pd.Timedelta(minutes=40), 1, "Flag", "GREEN", "Track", None, "GREEN LIGHT - PIT EXIT OPEN")]
    rng = np.random.default_rng(0)                                            # messages fall anywhere in a lap
    msgs += [(at(n, f), n, "Other", None, None, None, "TRACK LIMITS")
             for n in range(2, laps + 1) for f in rng.uniform(0.02, 0.98, 3)]
    if sc_laps is not None:
        msgs += [(at(sc_laps[0], 0.1), sc_laps[0], "SafetyCar", None, None, None, "SAFETY CAR DEPLOYED"),
                 (at(sc_laps[1], 0.3), sc_laps[1], "SafetyCar", None, None, None, "SAFETY CAR IN THIS LAP")]
    msgs += [(at(14, 0.2), 14, "Flag", "YELLOW", "Sector", 5, "YELLOW IN TRACK SECTOR 5"),
             (at(14, 0.4), 14, "Flag", "CLEAR", "Sector", 5, "CLEAR IN TRACK SECTOR 5"),
             (T0 + pd.Timedelta(milliseconds=float(lead[laps])), laps, "Flag", "CHEQUERED", "Track", None,
              "CHEQUERED FLAG")]
    rc = pd.DataFrame(msgs, columns=["message_utc", "lap_number", "category", "flag", "scope", "sector", "message"])
    rc = rc.sort_values("message_utc").reset_index(drop=True)
    rc["message_seq"] = np.arange(1, len(rc) + 1)
    rc["lap_number"] = rc.lap_number.astype("Int64")
    rc["sector"] = rc.sector.astype("Int64")
    return lap, rc


def test_estimate_clock_recovers_lights_out():
    lap, rc = synthetic_race()
    clock = estimate_clock(rc, leader_cumulative(lap), T0 - pd.Timedelta(minutes=3))
    assert clock.start is not None
    assert abs((clock.start - T0).total_seconds()) < 2.0          # resolution ~ spread of message timing
    assert clock.agree > 0.9


def test_chequered_anchor_used_when_messages_are_sparse():
    lap, rc = synthetic_race()
    sparse = rc[~rc.message.eq("TRACK LIMITS") & ~rc.category.eq("SafetyCar")]
    clock = estimate_clock(sparse, leader_cumulative(lap), T0)
    assert abs((clock.start - T0).total_seconds()) < 0.01


def test_periods_and_lap_status():
    lap, rc = synthetic_race()
    lead = leader_cumulative(lap)
    clock = Clock([(1, T0)], 1.0)
    periods = status_periods(rc, clock, lead, T0 + pd.Timedelta(hours=2))
    assert set(periods.status) == {"SC", "YELLOW"}
    sc = periods[periods.status == "SC"].iloc[0]
    assert sc.end_utc == T0 + pd.Timedelta(milliseconds=float(lead[10]))     # SC in at the end of leader lap 10
    out = assign_track_status(lap, periods, clock)
    leader = out[out.result_id == "d0"].set_index("lap_number").track_status
    assert (leader.loc[8:10] == "SC").all()
    assert (leader.loc[[1, 5, 12, 20]] == "GREEN").all()
    assert leader.loc[14] == "YELLOW"
    assert out.is_neutralised.sum() == out.track_status.eq("SC").sum()
    assert (out.lap_start_utc[out.result_id == "d0"].iloc[0] == T0)


def test_lap_after_red_flag_is_red():
    lap, rc = synthetic_race(sc_laps=None)
    lead = leader_cumulative(lap)
    red_at = T0 + pd.Timedelta(milliseconds=float(lead[5] + 1000))
    extra = pd.DataFrame([{"message_utc": red_at, "lap_number": 6, "category": "Flag", "flag": "RED", "scope": "Track",
                           "sector": pd.NA, "message": "RED FLAG"},
                          {"message_utc": red_at + pd.Timedelta(seconds=30), "lap_number": 6,
                           "category": "SessionStatus", "flag": None, "scope": None, "sector": pd.NA,
                           "message": "SESSION STARTED"}])
    rc = pd.concat([rc, extra]).sort_values("message_utc").reset_index(drop=True)
    rc["message_seq"] = np.arange(1, len(rc) + 1)
    clock = Clock([(1, T0)], 1.0)
    out = assign_track_status(lap, status_periods(rc, clock, lead, T0 + pd.Timedelta(hours=2)), clock)
    leader = out[out.result_id == "d0"].set_index("lap_number").track_status
    assert leader.loc[6] == "RED" and leader.loc[7] == "RED" and leader.loc[8] == "GREEN"


def test_collapse_id_map_merges_consecutive_seasons():
    m = pd.DataFrame({"source_system": ["s"] * 4, "source_key": ["44"] * 4, "driver_id": ["ham"] * 4,
                      "valid_from_season": [2023, 2024, 2026, 2026], "valid_to_season": [2023, 2024, 2026, 2026]})
    out = collapse_id_map(m, DQ())
    assert out[["valid_from_season", "valid_to_season"]].values.tolist() == [[2023, 2024], [2026, 2026]]


@pytest.mark.skipif(not (SILVER / "track_status_period.csv").exists(), reason="silver not built")
def test_silver_track_status_is_real_and_plausible():
    lap = pd.read_csv(SILVER / "lap.csv")
    res = pd.read_csv(SILVER / "result.csv")[["result_id", "race_id"]]
    lap = lap.merge(res, on="result_id")
    assert lap.track_status.notna().all()
    assert set(lap.track_status) <= {"GREEN", "YELLOW", "VSC", "SC", "RED"}
    ratio = (lap.lap_time_ms / lap.groupby("race_id").lap_time_ms.transform("median"))[lap.lap_number > 1]
    med = ratio.groupby(lap.track_status).median()
    assert med["SC"] > 1.25 and med["VSC"] > 1.12 and abs(med["GREEN"] - 1) < 0.01
    race = pd.read_csv(SILVER / "race.csv")
    assert race.season_year.nunique() >= 4 and race.race_start_utc_est.notna().all()


def test_red_flag_detected_from_text_without_flag_field():
    from ingest.parse_bronze import is_red_flag
    rc = pd.DataFrame({"flag": ["RED", None, None, None, "CHEQUERED"],
                       "message": ["RED FLAG", "RED FLAG - RACE SUSPENDED",
                                   "INCIDENT INVOLVING CAR 6 (HAD) NOTED - RED FLAG INFRINGEMENT", "TRACK LIMITS",
                                   "CHEQUERED FLAG"]})
    assert list(is_red_flag(rc)) == [True, True, False, False, False]
