"""Parse the multi-season bronze layer (Jolpica + OpenF1, 2023 onward) into the silver CSVs.

Reads   data/bronze/source=jolpica/season=YYYY/{races,status}_offset*.json
        data/bronze/source=jolpica/season=YYYY/round=RR/{results,qualifying,laps,pitstops}_offset*.json
        data/bronze/source=openf1/season=YYYY/round=RR/{sessions,drivers,stints,pit,weather,race_control}.json
Writes  data/silver/<table>.csv for every table in sql/schema.sql, plus data/dq/parse_bronze_{warnings,rejections}.csv

Bronze is never modified. Jolpica is the backbone (race, result, qualifying, lap, pit stop); OpenF1 adds stints,
pit-lane times, weather, race control and the derived track status.

Track status (replaces the 107% lap-time proxy). Race control messages carry a UTC timestamp and the leader's lap
number. We turn the messages into SC / VSC / RED / sector-YELLOW periods in UTC, estimate the lights-out time from
the message lap numbers and the leader's cumulative lap times, place every driver lap on the UTC axis
(lights out + that driver's previous lap times) and give each lap the highest-priority period it overlaps.

Usage: python src/ingest/parse_bronze.py [--bronze DIR] [--silver DIR]
"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from collections import defaultdict
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from f1_ingest import TABLES as INGEST_TABLES  # noqa: E402
from f1_ingest import (COMPOUND_ID, STREET_CIRCUITS, TEAM_LINEAGE, TIRE_COMPOUNDS, make_race_id,  # noqa: E402
                       parse_time_ms, relative_compounds, stable_status_id, status_category, to_float, to_int)

LOG = logging.getLogger("parse_bronze")
ROOT = Path(__file__).resolve().parents[2]
BRONZE = ROOT / "data" / "bronze"
SILVER = ROOT / "data" / "silver"
DQ_DIR = ROOT / "data" / "dq"

LINEAGE = {**TEAM_LINEAGE, "audi": "sauber", "cadillac": "cadillac"}   # 2026 entries

# Column order of every silver CSV; matches sql/schema.sql. f1_ingest.TABLES is the single source of truth (it also
# drives the RDS loader), so the silver CSVs and the MySQL load cannot drift apart.
TABLES: dict[str, list[str]] = {t: spec["cols"] for t, spec in INGEST_TABLES.items()}

STATUS_PRIORITY = {"GREEN": 0, "YELLOW": 1, "VSC": 2, "SC": 3, "RED": 4}
NEUTRALISED = ("VSC", "SC", "RED")
VSC_END_LAG = pd.Timedelta(seconds=15)        # "VSC ENDING" -> green is announced 10-15 s later
YELLOW_MAX = pd.Timedelta(minutes=5)          # a sector yellow with no CLEAR message lapses after this
START_WINDOW = (pd.Timedelta(minutes=-10), pd.Timedelta(hours=4))   # lights out vs scheduled start


# --------------------------------------------------------------------------------------
# DQ log
# --------------------------------------------------------------------------------------
class DQ:
    def __init__(self) -> None:
        self.warnings: list[dict] = []
        self.rejections: list[dict] = []

    def warn(self, scope: str, message: str) -> None:
        LOG.warning("%s: %s", scope, message)
        self.warnings.append({"scope": scope, "message": message})

    def reject(self, table: str, rule: str, rows: pd.DataFrame) -> None:
        for rec in rows.to_dict(orient="records"):
            self.rejections.append({"table_name": table, "rule": rule, "record": json.dumps(rec, default=str)})


# --------------------------------------------------------------------------------------
# Bronze readers
# --------------------------------------------------------------------------------------
def _read(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))["data"]


def jolpica_pages(folder: Path, name: str) -> list[dict]:
    """Concatenate the Races[0] payload of every offset page of one Jolpica endpoint."""
    races = []
    for p in sorted(folder.glob(f"{name}_offset*.json")):
        rs = _read(p)["MRData"]["RaceTable"]["Races"]
        races.extend(rs[:1])
    return races


def jolpica_items(folder: Path, name: str, key: str) -> list[dict]:
    return [x for race in jolpica_pages(folder, name) for x in race.get(key, [])]


def jolpica_laps(folder: Path) -> dict[int, list[dict]]:
    """Lap number -> timings. A lap can be split across two offset pages, so timings are merged per lap."""
    laps: dict[int, list[dict]] = defaultdict(list)
    for race in jolpica_pages(folder, "laps"):
        for lap in race.get("Laps", []):
            laps[int(lap["number"])].extend(lap["Timings"])
    return dict(laps)


def openf1(folder: Path, name: str) -> list[dict]:
    p = folder / f"{name}.json"
    if not p.exists():
        return []
    return _read(p) or []


def utc(s) -> pd.Series | pd.Timestamp:
    return pd.to_datetime(s, utc=True, format="ISO8601")


EPOCH = pd.Timestamp("1970-01-01", tz="UTC")


def _epoch_ms(ts: pd.Series) -> pd.Series:
    """Milliseconds since epoch, independent of the datetime resolution pandas picked."""
    return (ts - EPOCH) / pd.Timedelta(milliseconds=1)


# --------------------------------------------------------------------------------------
# Track status from race control
# --------------------------------------------------------------------------------------
def is_red_flag(rc: pd.DataFrame) -> pd.Series:
    """Red-flag messages. Usually flag == RED, but some are published only as text with no flag field
    (2026 Monaco: "RED FLAG - RACE SUSPENDED"). Stewards' notes such as "... RED FLAG INFRINGEMENT" are not."""
    text = rc.message.fillna("").str.upper()
    by_text = text.str.match(r"RED FLAG(\s|$)") & ~text.str.contains("INFRINGEMENT")
    return rc.flag.eq("RED") | by_text


def leader_cumulative(lap: pd.DataFrame) -> pd.Series:
    """Cumulative race time (ms) of the leader at the end of each lap number; index 0 = lights out = 0."""
    c = lap.sort_values(["result_id", "lap_number"]).assign(
        cum=lambda d: d.groupby("result_id").lap_time_ms.cumsum())
    lead = c.groupby("lap_number").cum.min()
    return pd.concat([pd.Series({0: 0.0}), lead.astype(float)]).sort_index()


def _sweep(m: pd.DataFrame, lead_cum: pd.Series, scheduled: pd.Timestamp | None) -> tuple:
    """Lights-out UTC time that agrees with the most race-control messages in `m`.

    A message stamped t on leader lap L implies lights out in [t - cum[L], t - cum[L-1]]. We sweep these intervals
    and take the middle of the region covered by the most of them. Returns (start, share agreeing, n agreeing).
    """
    m = m.dropna(subset=["lap_number"])
    m = m[m.lap_number.between(1, lead_cum.index.max())]
    if m.empty:
        return None, 0.0, 0
    t = _epoch_ms(m.message_utc).to_numpy()
    lo = t - lead_cum.reindex(m.lap_number.astype(int)).to_numpy()
    hi = t - lead_cum.reindex(m.lap_number.astype(int) - 1).to_numpy()
    if scheduled is not None:
        s = (scheduled - EPOCH) / pd.Timedelta(milliseconds=1)
        keep = (hi >= s + START_WINDOW[0].total_seconds() * 1e3) & (lo <= s + START_WINDOW[1].total_seconds() * 1e3)
        lo, hi = lo[keep], hi[keep]
    if len(lo) == 0:
        return None, 0.0, 0
    ev = sorted([(x, 1) for x in lo] + [(x, -1) for x in hi], key=lambda e: (e[0], -e[1]))
    best, cur, best_lo, best_hi = -1, 0, None, None
    for i, (x, d) in enumerate(ev):
        cur += d
        if d == 1 and cur > best:
            best, best_lo = cur, x
            best_hi = next(y for y, dd in ev[i + 1:] if dd == -1)
    start = pd.Timestamp((best_lo + best_hi) / 2, unit="ms", tz="UTC")
    return start, best / len(lo), best


class Clock:
    """Lights-out time for each lap number: one anchor, or two when a red flag splits the race.

    Jolpica usually folds a red-flag stoppage into that lap's time, so one anchor fits the whole race. When the
    messages after the last red flag imply a different anchor (stoppage not in the lap times, or the red flag fell
    before lights out, e.g. a delayed start), laps after the red flag use the post-red anchor.
    """

    def __init__(self, anchors: list[tuple[int, pd.Timestamp]], agree: float):
        self.anchors = sorted(anchors)
        self.agree = agree

    @property
    def start(self) -> pd.Timestamp | None:
        return self.anchors[0][1] if self.anchors else None

    def for_laps(self, lap_number: pd.Series) -> pd.Series:
        out = pd.Series(pd.NaT, index=lap_number.index, dtype="datetime64[ns, UTC]")
        for first_lap, t0 in self.anchors:
            out[lap_number >= first_lap] = t0
        return out

    def lap_end(self, lap: int, lead_cum: pd.Series) -> pd.Timestamp | None:
        if not self.anchors or lap not in lead_cum.index:
            return None
        t0 = [t for first, t in self.anchors if lap >= first][-1:] or [self.start]
        return t0[0] + pd.Timedelta(milliseconds=float(lead_cum[lap]))


MIN_AGREE, MIN_MSGS, SAME_ANCHOR_S = 0.8, 5, 5.0


def chequered_anchor(rc: pd.DataFrame, lead_cum: pd.Series) -> pd.Timestamp | None:
    """Lights out = chequered-flag message time minus the winner's total race time (needs the full lap count)."""
    cq = rc[rc.flag.eq("CHEQUERED")]
    last = int(lead_cum.index.max())
    if cq.empty or cq.lap_number.iat[0] != last:
        return None
    return cq.message_utc.iat[0] - pd.Timedelta(milliseconds=float(lead_cum[last]))


def estimate_clock(rc: pd.DataFrame, lead_cum: pd.Series, scheduled: pd.Timestamp | None) -> Clock:
    """Lights-out anchors from race control. Messages on leader lap 1 are ignored (many are pre-race).

    Order of preference per segment: interval sweep over lap-stamped messages; else the chequered-flag anchor
    (valid for the segment that ends the race, i.e. after the last red flag).
    """
    msgs = rc[rc.lap_number.fillna(0) >= 2]
    red = rc[is_red_flag(rc)]
    cq = chequered_anchor(rc, lead_cum)
    ok = lambda r: r[0] is not None and r[1] >= MIN_AGREE and r[2] >= MIN_MSGS          # noqa: E731
    if red.empty:
        whole = _sweep(msgs, lead_cum, scheduled)
        if ok(whole):
            return Clock([(1, whole[0])], whole[1])
        return Clock([(1, cq)], whole[1]) if cq is not None else Clock([], whole[1])
    pre = _sweep(msgs[msgs.message_utc < red.message_utc.min()], lead_cum, scheduled)
    post = _sweep(msgs[msgs.message_utc > red.message_utc.max()], lead_cum, scheduled)
    post_t0 = post[0] if ok(post) else cq
    red_lap = int(red.lap_number.dropna().max()) if red.lap_number.notna().any() else 1
    agree = min(r[1] for r in (pre, post) if ok(r)) if ok(pre) or ok(post) else max(pre[1], post[1])
    if ok(pre) and post_t0 is not None:
        if abs((pre[0] - post_t0).total_seconds()) < SAME_ANCHOR_S:
            return Clock([(1, pre[0])], agree)
        return Clock([(1, pre[0]), (red_lap + 1, post_t0)], agree)
    if ok(pre):
        return Clock([(1, pre[0])], agree)
    return Clock([(1, post_t0)], agree) if post_t0 is not None else Clock([], agree)


def status_periods(rc: pd.DataFrame, clock: Clock, lead_cum: pd.Series, race_end: pd.Timestamp) -> pd.DataFrame:
    """SC / VSC / RED / sector-YELLOW periods in UTC from race control messages (sorted by time)."""
    rows = []
    msgs = rc.sort_values("message_seq").reset_index(drop=True)
    text = msgs.message.str.upper()

    def first_after(i: int, mask: pd.Series):
        hit = msgs.index[(msgs.index > i) & mask]
        return int(hit[0]) if len(hit) else None

    red_mask = is_red_flag(msgs)
    is_sc_dep = msgs.category.eq("SafetyCar") & text.str.fullmatch(r"SAFETY CAR DEPLOYED")
    is_sc_in = msgs.category.eq("SafetyCar") & text.str.contains("SAFETY CAR IN THIS LAP")
    is_vsc_dep = msgs.category.eq("SafetyCar") & text.str.fullmatch(r"(VIRTUAL SAFETY CAR|VSC) DEPLOYED")
    is_vsc_end = msgs.category.eq("SafetyCar") & text.str.fullmatch(r"(VIRTUAL SAFETY CAR|VSC) ENDING")
    track_green = msgs.scope.eq("Track") & msgs.flag.isin(["GREEN", "CLEAR"])
    restart = track_green | msgs.category.eq("SessionStatus") & text.str.contains("STARTED") | is_sc_dep
    chequered = msgs.flag.eq("CHEQUERED")

    def end_of(i: int, *masks) -> tuple[pd.Timestamp, int | None]:
        cands = [j for j in (first_after(i, m) for m in masks) if j is not None]
        if not cands:
            return race_end, None
        j = min(cands)
        return msgs.message_utc[j], j

    for i, r in msgs.iterrows():
        if is_sc_dep[i]:
            j_in = first_after(i, is_sc_in)
            j_stop = first_after(i, red_mask | chequered | is_sc_dep)
            if j_in is not None and (j_stop is None or j_in < j_stop):
                lap = int(msgs.lap_number[j_in]) if pd.notna(msgs.lap_number[j_in]) else None
                end = clock.lap_end(lap, lead_cum) if lap is not None else None
                end_lap = lap
                if end is None or end < msgs.message_utc[j_in]:
                    end = msgs.message_utc[j_in] + pd.Timedelta(minutes=2)
            elif j_stop is not None:
                end, end_lap = msgs.message_utc[j_stop], msgs.lap_number[j_stop]
            else:
                end, end_lap = race_end, None
            rows.append(("SC", r.message_utc, end, r.lap_number, end_lap, None))
        elif is_vsc_dep[i]:
            end, j = end_of(i, is_vsc_end, red_mask, is_sc_dep, chequered)
            if j is not None and is_vsc_end[j]:
                end = end + VSC_END_LAG
            rows.append(("VSC", r.message_utc, end, r.lap_number, msgs.lap_number[j] if j is not None else None, None))
        elif red_mask[i]:
            end, j = end_of(i, restart)
            rows.append(("RED", r.message_utc, end, r.lap_number, msgs.lap_number[j] if j is not None else None, None))
        elif r.flag in ("YELLOW", "DOUBLE YELLOW") and r.scope == "Sector":
            same_clear = msgs.flag.eq("CLEAR") & msgs.scope.eq("Sector") & msgs.sector.eq(r.sector)
            end, j = end_of(i, same_clear, track_green, red_mask)
            end = min(end, r.message_utc + YELLOW_MAX)
            rows.append(("YELLOW", r.message_utc, end, r.lap_number, msgs.lap_number[j] if j is not None else None,
                         r.sector))
    out = pd.DataFrame(rows, columns=["status", "start_utc", "end_utc", "start_lap", "end_lap", "sector"])
    start = clock.start
    if start is not None and not out.empty:                     # periods before lights out do not touch any lap
        out = out[out.end_utc > start]
        out["start_utc"] = out.start_utc.where(out.start_utc > start, start)
    out = out[out.end_utc >= out.start_utc]
    return out.sort_values("start_utc").reset_index(drop=True)


def assign_track_status(lap: pd.DataFrame, periods: pd.DataFrame, clock: Clock) -> pd.DataFrame:
    """Add lap_start_utc, track_status and is_neutralised to one race's laps.

    Time-based when lights out is known and the driver's lap times are complete up to that lap; otherwise falls
    back to the leader-lap numbers on the periods. Assumes `lap` is one race.
    """
    lap = lap.sort_values(["result_id", "lap_number"]).copy()
    prev = lap.groupby("result_id").lap_time_ms.cumsum() - lap.lap_time_ms.fillna(0)
    broken = lap.lap_time_ms.isna().groupby(lap.result_id).cumsum() > 0          # times unknown after a gap
    lap["lap_start_utc"] = (clock.for_laps(lap.lap_number) + pd.to_timedelta(prev.astype(float), unit="ms")
                            ).where(~broken)
    lap_end = lap.lap_start_utc + pd.to_timedelta(lap.lap_time_ms, unit="ms")
    status = np.zeros(len(lap), dtype=int)
    timed = lap.lap_start_utc.notna().to_numpy()
    for p in periods.itertuples():
        pr = STATUS_PRIORITY[p.status]
        by_time = timed & (lap.lap_start_utc < p.end_utc).to_numpy() & (lap_end > p.start_utc).to_numpy()
        hi_lap = p.end_lap if pd.notna(p.end_lap) else lap.lap_number.max()
        lo_lap = p.start_lap if pd.notna(p.start_lap) else 1
        by_lap = ~timed & lap.lap_number.between(lo_lap, hi_lap).to_numpy()
        hit = by_time | by_lap
        status[hit] = np.maximum(status[hit], pr)
    # The lap after a red-flag lap holds the restart procedure (formation lap + start), so it is RED as well.
    red = STATUS_PRIORITY["RED"]
    prev_red = pd.Series(status == red, index=lap.index).groupby(lap.result_id).shift(1, fill_value=False)
    status[prev_red.to_numpy()] = red
    names = {v: k for k, v in STATUS_PRIORITY.items()}
    lap["track_status"] = [names[s] for s in status]
    lap["is_neutralised"] = lap.track_status.isin(NEUTRALISED)
    return lap


# --------------------------------------------------------------------------------------
# One race
# --------------------------------------------------------------------------------------
def parse_race(season: int, meta: dict, jdir: Path, odir: Path | None, status_ids: dict[str, int],
               dq: DQ) -> dict[str, pd.DataFrame]:
    rnd = int(meta["round"])
    circ = meta["Circuit"]
    circuit_id = circ["circuitId"]
    race_id = make_race_id(season, rnd, circuit_id)
    loc = circ.get("Location", {})
    out: dict[str, pd.DataFrame] = {}
    out["circuit"] = pd.DataFrame([{
        "circuit_id": circuit_id, "circuit_name": circ.get("circuitName"), "locality": loc.get("locality"),
        "country": loc.get("country"), "lat": to_float(loc.get("lat")), "lng": to_float(loc.get("long")),
        "circuit_type": "street" if circuit_id in STREET_CIRCUITS else "permanent"}])

    # ---- results, drivers, constructors
    drivers, constructors, results = {}, {}, []
    for r in jolpica_items(jdir, "results", "Results"):
        d, c = r["Driver"], r["Constructor"]
        drivers[d["driverId"]] = {
            "driver_id": d["driverId"], "driver_code": d.get("code"),
            "permanent_number": to_int(d.get("permanentNumber")), "given_name": d.get("givenName"),
            "family_name": d.get("familyName"), "nationality": d.get("nationality"),
            "date_of_birth": d.get("dateOfBirth")}
        constructors[c["constructorId"]] = {
            "constructor_id": c["constructorId"], "constructor_name": c.get("name"),
            "nationality": c.get("nationality"), "team_lineage": LINEAGE.get(c["constructorId"], c["constructorId"])}
        text = r.get("status", "")
        if text not in status_ids:
            status_ids[text] = stable_status_id(text)
            dq.warn(race_id, f"status '{text}' not in Jolpica status list; assigned {status_ids[text]}")
        results.append({
            "result_id": f"{race_id}_{d['driverId']}", "race_id": race_id, "driver_id": d["driverId"],
            "constructor_id": c["constructorId"], "status_id": status_ids[text], "grid": to_int(r.get("grid")),
            "finish_position": to_int(r.get("position")), "points": to_float(r.get("points")),
            "laps_completed": to_int(r.get("laps")), "car_number": to_int(r.get("number"))})
    result = pd.DataFrame(results, columns=TABLES["result"])
    result_of = dict(zip(result.driver_id, result.result_id))
    num_to_driver = {int(n): d for n, d in zip(result.car_number, result.driver_id) if pd.notna(n)}
    code_to_driver = {v["driver_code"]: k for k, v in drivers.items() if v["driver_code"]}

    # ---- qualifying (drivers who qualified but are missing from results still need a driver row)
    quali = []
    for q in jolpica_items(jdir, "qualifying", "QualifyingResults"):
        d, c = q["Driver"], q["Constructor"]
        drivers.setdefault(d["driverId"], {
            "driver_id": d["driverId"], "driver_code": d.get("code"),
            "permanent_number": to_int(d.get("permanentNumber")), "given_name": d.get("givenName"),
            "family_name": d.get("familyName"), "nationality": d.get("nationality"),
            "date_of_birth": d.get("dateOfBirth")})
        constructors.setdefault(c["constructorId"], {
            "constructor_id": c["constructorId"], "constructor_name": c.get("name"),
            "nationality": c.get("nationality"), "team_lineage": LINEAGE.get(c["constructorId"], c["constructorId"])})
        times = [parse_time_ms(q.get(k)) for k in ("Q1", "Q2", "Q3")]
        valid = [t for t in times if t]
        quali.append({"qualifying_id": f"{race_id}_{d['driverId']}", "race_id": race_id, "driver_id": d["driverId"],
                      "constructor_id": c["constructorId"], "car_number": to_int(q.get("number")),
                      "quali_position": to_int(q.get("position")), "q1_ms": times[0], "q2_ms": times[1],
                      "q3_ms": times[2], "best_ms": min(valid) if valid else None})
    out["qualifying"] = pd.DataFrame(quali, columns=TABLES["qualifying"])
    if out["qualifying"].empty:
        dq.warn(race_id, "no qualifying results in bronze")

    # ---- laps (Jolpica) + pit flags from Jolpica pit stops
    laps = jolpica_laps(jdir)
    lap = pd.DataFrame([{"result_id": result_of.get(t["driverId"]), "driver_id": t["driverId"], "lap_number": n,
                         "lap_time_ms": parse_time_ms(t.get("time")), "position": to_int(t.get("position"))}
                        for n, ts in laps.items() for t in ts])
    if lap.empty:
        dq.warn(race_id, "no lap data in bronze")
        lap = pd.DataFrame(columns=["result_id", "driver_id", "lap_number", "lap_time_ms", "position"])
    orphan = lap.result_id.isna()
    if orphan.any():
        dq.reject("lap", "driver has laps but no result", lap[orphan])
        lap = lap[~orphan]
    lap = lap.drop(columns="driver_id").astype({"lap_number": int, "lap_time_ms": "Float64"})
    pits = pd.DataFrame([{"result_id": result_of.get(p["driverId"]), "stop_number": to_int(p.get("stop")),
                          "lap_number": to_int(p.get("lap")), "pit_lane_ms": parse_time_ms(p.get("duration"))}
                         for p in jolpica_items(jdir, "pitstops", "PitStops")],
                        columns=["result_id", "stop_number", "lap_number", "pit_lane_ms"])
    pit_laps = set(zip(pits.result_id, pits.lap_number))
    lap["is_pit_in"] = [(r, n) in pit_laps for r, n in zip(lap.result_id, lap.lap_number)]
    lap["is_pit_out"] = [(r, n - 1) in pit_laps for r, n in zip(lap.result_id, lap.lap_number)]

    # ---- race
    sched_start = utc(f"{meta['date']}T{meta['time']}") if meta.get("time") else None
    # laps actually run (the winner's laps): neither API publishes the planned distance, which is 1-2 laps more
    # when a start is aborted or an extra formation lap is added
    scheduled_laps = int(result.laps_completed.max()) if result.laps_completed.notna().any() else None
    race = {"race_id": race_id, "season_year": season, "circuit_id": circuit_id, "round": rnd,
            "race_name": meta.get("raceName"), "race_date": meta.get("date"),
            "start_time_utc": sched_start.strftime("%Y-%m-%d %H:%M:%S") if sched_start is not None else None,
            "scheduled_laps": scheduled_laps, "openf1_session_key": None,
            "quali_date": (meta.get("Qualifying") or {}).get("date"), "race_start_utc_est": None}

    # ---- OpenF1
    idmap = [{"source_system": "jolpica_car_number", "source_key": str(n), "driver_id": d}
             for n, d in num_to_driver.items()]
    of1_driver: dict[int, str] = {}
    stint = pd.DataFrame(columns=TABLES["stint"])
    weather = pd.DataFrame(columns=TABLES["weather"])
    rc = pd.DataFrame(columns=TABLES["race_control"])
    periods = pd.DataFrame(columns=TABLES["track_status_period"])
    sched_ref = sched_start
    pits["openf1_lane_ms"] = pd.NA
    if odir is not None and odir.exists():
        keys = {x.get("session_key") for name in ("drivers", "stints", "weather", "race_control")
                for x in openf1(odir, name)}
        keys.discard(None)
        if len(keys) != 1:
            dq.warn(race_id, f"OpenF1 folder holds session keys {sorted(keys)}; expected exactly one")
        sk = min(keys) if keys else None
        sess = next((s for s in openf1(odir, "sessions") if s.get("session_key") == sk), None)
        if sess is None:
            dq.warn(race_id, f"OpenF1 session {sk} not in sessions.json")
        elif sess["date_start"][:10] != meta["date"]:
            dq.warn(race_id, f"OpenF1 session {sk} date {sess['date_start'][:10]} != Jolpica {meta['date']}")
        race["openf1_session_key"] = sk
        if sess is not None:                                    # Jolpica times can be stale for moved races
            sched_ref = utc(sess["date_start"])

        for d in openf1(odir, "drivers"):
            num = to_int(d.get("driver_number"))
            drv = num_to_driver.get(num) or code_to_driver.get(d.get("name_acronym"))
            if drv is None:
                dq.warn(race_id, f"OpenF1 driver #{num} {d.get('name_acronym')} not matched to a Jolpica result")
                continue
            of1_driver[num] = drv
            idmap.append({"source_system": "openf1_driver_number", "source_key": str(num), "driver_id": drv})

        def rid(num) -> str | None:
            return result_of.get(of1_driver.get(to_int(num)))

        # stints
        raw = pd.DataFrame(openf1(odir, "stints"))
        if not raw.empty:
            raw["result_id"] = raw.driver_number.map(rid)
            bad = raw.result_id.isna()
            if bad.any():
                dq.reject("stint", "driver_number not matched", raw[bad])
            raw = raw[~bad]
            rel, notes = relative_compounds(raw.compound)
            for n in notes:
                dq.warn(race_id, n)
            stint = pd.DataFrame({"result_id": raw.result_id, "stint_number": raw.stint_number.map(to_int),
                                  "compound_id": rel.map(COMPOUND_ID).to_numpy(),
                                  "lap_start": raw.lap_start.map(to_int), "lap_end": raw.lap_end.map(to_int),
                                  "tyre_age_start": raw.tyre_age_at_start.map(to_int)})
            inverted = stint.lap_end < stint.lap_start
            if inverted.any():
                dq.reject("stint", "lap_end < lap_start", stint[inverted])
                stint = stint[~inverted]
            dup = stint.duplicated(["result_id", "stint_number"], keep="first")
            if dup.any():
                dq.reject("stint", "duplicate (result_id, stint_number)", stint[dup])
                stint = stint[~dup]
            if (stint.compound_id == COMPOUND_ID["UNKNOWN"]).any():
                dq.warn(race_id, f"{int((stint.compound_id == COMPOUND_ID['UNKNOWN']).sum())} stint(s) with "
                                 "unknown compound")

        # pit lane duration
        op = pd.DataFrame(openf1(odir, "pit"))
        if not op.empty:
            op["result_id"] = op.driver_number.map(rid)
            dur = op["lane_duration"] if "lane_duration" in op else op.get("pit_duration")
            lane = dict(zip(zip(op.result_id, op.lap_number.map(to_int)), dur.map(parse_time_ms)))
            pits["openf1_lane_ms"] = [lane.get((r, n)) for r, n in zip(pits.result_id, pits.lap_number)]
        else:
            dq.warn(race_id, "OpenF1 pit.json empty; openf1_lane_ms left null")

        # weather
        w = pd.DataFrame(openf1(odir, "weather"))
        if not w.empty:
            ts = utc(w.date)
            weather = pd.DataFrame({
                "race_id": race_id, "sample_utc": ts, "air_temp_c": w.air_temperature,
                "track_temp_c": w.track_temperature, "humidity_pct": w.humidity, "pressure_mbar": w.pressure,
                "rainfall": w.rainfall.fillna(0).astype(int).gt(0), "wind_speed_ms": w.wind_speed,
                "wind_direction_deg": w.wind_direction,
                "is_pre_start": ts < sched_ref if sched_ref is not None else False})
            weather = weather.drop_duplicates(["race_id", "sample_utc"]).sort_values("sample_utc")
        else:
            dq.warn(race_id, "no OpenF1 weather")

        # race control -> periods -> lap track status
        m = pd.DataFrame(openf1(odir, "race_control"))
        if not m.empty:
            m["message_utc"] = utc(m.date)
            m = m.sort_values("message_utc", kind="stable").reset_index(drop=True)
            rc = pd.DataFrame({
                "race_id": race_id, "message_seq": np.arange(1, len(m) + 1), "message_utc": m.message_utc,
                "lap_number": m.lap_number.map(to_int).astype("Int64"), "category": m.category, "flag": m.flag,
                "scope": m.scope, "sector": m.sector.map(to_int).astype("Int64"),
                "driver_id": m.driver_number.map(lambda n: of1_driver.get(to_int(n))), "message": m.message})
        else:
            dq.warn(race_id, "no OpenF1 race control; track_status left null")
    else:
        # downstream code reads an empty event table as "dry, no safety car", so say it loudly
        dq.warn(race_id, "no OpenF1 folder: stints, weather, race control and track status are empty")

    lap_done = lap.dropna(subset=["lap_time_ms"])
    if not rc.empty and not lap_done.empty:
        lead = leader_cumulative(lap_done)
        clock = estimate_clock(rc, lead, sched_ref)
        if clock.start is None:
            dq.warn(race_id, f"no lights-out estimate (agreement {clock.agree:.0%}); track status uses leader laps")
        elif clock.agree < MIN_AGREE or len(clock.anchors) > 1:
            dq.warn(race_id, f"lights-out anchors {[(n, str(t)) for n, t in clock.anchors]} "
                             f"(message agreement {clock.agree:.0%})")
        last = clock.lap_end(int(lead.index.max()), lead) or rc.message_utc.max()
        periods = status_periods(rc, clock, lead, max(last, rc.message_utc.max()))
        periods.insert(0, "race_id", race_id)
        periods.insert(1, "period_seq", np.arange(1, len(periods) + 1))
        lap = assign_track_status(lap, periods, clock)
        race["race_start_utc_est"] = clock.start
    else:
        lap["track_status"], lap["is_neutralised"], lap["lap_start_utc"] = None, None, pd.NaT

    idmap_df = pd.DataFrame(idmap, columns=["source_system", "source_key", "driver_id"]).drop_duplicates()
    idmap_df["valid_from_season"] = season
    idmap_df["valid_to_season"] = season

    out.update({
        "race": pd.DataFrame([race], columns=TABLES["race"]),
        "driver": pd.DataFrame(drivers.values(), columns=TABLES["driver"]),
        "constructor": pd.DataFrame(constructors.values(), columns=TABLES["constructor"]),
        "result": result, "lap": lap[TABLES["lap"]], "pit_stop": pits[TABLES["pit_stop"]],
        "stint": stint[TABLES["stint"]], "weather": weather[TABLES["weather"]], "race_control": rc,
        "track_status_period": periods[TABLES["track_status_period"]] if not periods.empty
        else pd.DataFrame(columns=TABLES["track_status_period"]),
        "driver_id_map": idmap_df[TABLES["driver_id_map"]],
    })
    return out


# --------------------------------------------------------------------------------------
# All seasons
# --------------------------------------------------------------------------------------
def collapse_id_map(m: pd.DataFrame, dq: DQ) -> pd.DataFrame:
    """Merge per-season rows into validity periods; flag source keys that point at two drivers in one season."""
    m = m.drop_duplicates(["source_system", "source_key", "valid_from_season", "driver_id"])
    clash = m.duplicated(["source_system", "source_key", "valid_from_season"], keep=False)
    for (sys_, key, season), g in m[clash].groupby(["source_system", "source_key", "valid_from_season"]):
        dq.warn(f"{season}", f"{sys_} {key} maps to {sorted(g.driver_id)}; first race's driver kept")
    m = m[~m.duplicated(["source_system", "source_key", "valid_from_season"], keep="first")]
    rows = []
    for (sys_, key, drv), g in m.sort_values("valid_from_season").groupby(["source_system", "source_key", "driver_id"]):
        seasons = sorted(g.valid_from_season)
        lo = prev = seasons[0]
        for s in seasons[1:] + [None]:
            if s is not None and s == prev + 1:
                prev = s
                continue
            rows.append({"source_system": sys_, "source_key": key, "valid_from_season": lo, "driver_id": drv,
                         "valid_to_season": prev})
            if s is not None:
                lo = prev = s
    return pd.DataFrame(rows, columns=TABLES["driver_id_map"]).sort_values(
        ["source_system", "source_key", "valid_from_season"]).reset_index(drop=True)


def parse_all(bronze: Path = BRONZE, seasons: list[int] | None = None) -> tuple[dict[str, pd.DataFrame], DQ]:
    dq = DQ()
    parts: dict[str, list[pd.DataFrame]] = defaultdict(list)
    status_rows: dict[str, int] = {}
    season_rows = []
    jroot = bronze / "source=jolpica"
    for sdir in sorted(jroot.glob("season=*")):
        season = int(sdir.name.split("=")[1])
        if seasons and season not in seasons:
            continue
        sched = {int(r["round"]): r for p in sorted(sdir.glob("races_offset*.json"))
                 for r in _read(p)["MRData"]["RaceTable"]["Races"]}
        season_info = _read(sdir / "seasons_offset00000.json")["MRData"]["SeasonTable"]["Seasons"] \
            if (sdir / "seasons_offset00000.json").exists() else []
        wiki = next((s.get("url") for s in season_info if str(s.get("season")) == str(season)), None)
        season_rows.append({"season_year": season, "wiki_url": wiki})
        for p in sorted(sdir.glob("status_offset*.json")):
            for s in _read(p)["MRData"]["StatusTable"]["Status"]:
                status_rows.setdefault(s["status"], int(s["statusId"]))
        rounds = sorted(int(d.name.split("=")[1]) for d in sdir.glob("round=*"))
        for rnd in rounds:
            if rnd not in sched:
                dq.warn(f"{season}_{rnd:02d}", "round folder not in Jolpica schedule; skipped")
                continue
            jdir = sdir / f"round={rnd:02d}"
            if not jolpica_items(jdir, "results", "Results"):
                dq.warn(f"{season}_{rnd:02d}", "no results yet; skipped")
                continue
            odir = bronze / "source=openf1" / f"season={season}" / f"round={rnd:02d}"
            frames = parse_race(season, sched[rnd], jdir, odir, status_rows, dq)
            for t, df in frames.items():
                parts[t].append(df)
            LOG.info("parsed %s", frames["race"].race_id.iat[0])

    def cat(t: str) -> pd.DataFrame:
        dfs = [d for d in parts[t] if not d.empty]
        return pd.concat(dfs, ignore_index=True) if dfs else pd.DataFrame(columns=TABLES[t])

    frames = {t: cat(t) for t in TABLES if t not in ("season", "status", "tire_compound")}
    frames["season"] = pd.DataFrame(season_rows, columns=TABLES["season"])
    frames["status"] = pd.DataFrame([{"status_id": i, "status_text": t, "status_category": status_category(t)}
                                     for t, i in status_rows.items()], columns=TABLES["status"])
    frames["tire_compound"] = pd.DataFrame(TIRE_COMPOUNDS, columns=TABLES["tire_compound"])
    # reference tables: latest season's attributes win (permanent numbers and team names change)
    for t, key in (("circuit", "circuit_id"), ("driver", "driver_id"), ("constructor", "constructor_id")):
        frames[t] = frames[t].drop_duplicates(key, keep="last").sort_values(key).reset_index(drop=True)
    frames["driver_id_map"] = collapse_id_map(frames["driver_id_map"], dq)
    validate(frames, dq)
    return {t: frames[t][TABLES[t]] for t in TABLES}, dq


def validate(f: dict[str, pd.DataFrame], dq: DQ) -> None:
    """Primary-key uniqueness and foreign keys; violations are logged (and dropped for PK duplicates)."""
    pks = {"race": ["race_id"], "result": ["result_id"], "qualifying": ["qualifying_id"],
           "lap": ["result_id", "lap_number"], "pit_stop": ["result_id", "stop_number"],
           "stint": ["result_id", "stint_number"], "weather": ["race_id", "sample_utc"],
           "race_control": ["race_id", "message_seq"], "track_status_period": ["race_id", "period_seq"]}
    for t, pk in pks.items():
        dup = f[t].duplicated(pk, keep="first")
        if dup.any():
            dq.reject(t, f"duplicate primary key {pk}", f[t][dup])
            f[t] = f[t][~dup].reset_index(drop=True)
    for t in ("lap", "pit_stop", "stint"):
        orphan = ~f[t].result_id.isin(f["result"].result_id)
        if orphan.any():
            dq.reject(t, "result_id not in result", f[t][orphan])
            f[t] = f[t][~orphan].reset_index(drop=True)
    for col, dim in (("driver_id", "driver"), ("constructor_id", "constructor")):
        for t in ("result", "qualifying"):
            missing = ~f[t][col].isin(f[dim][col])
            if missing.any():
                dq.warn(t, f"{int(missing.sum())} rows with {col} not in {dim}")
    # controlled redundancy (sql/schema.sql): qualifying repeats the entry's team and car number from result
    both = f["qualifying"].merge(f["result"], on=["race_id", "driver_id"], suffixes=("_q", "_r"))
    for col in ("constructor_id", "car_number"):
        differ = both[f"{col}_q"].ne(both[f"{col}_r"]) & both[[f"{col}_q", f"{col}_r"]].notna().all(axis=1)
        if differ.any():
            dq.warn("qualifying", f"{int(differ.sum())} rows where {col} differs from result")


def write_silver(frames: dict[str, pd.DataFrame], dq: DQ, silver: Path = SILVER, dq_dir: Path = DQ_DIR) -> None:
    silver.mkdir(parents=True, exist_ok=True)
    for t, df in frames.items():
        df = df.copy()
        for c in df.columns:                                    # UTC timestamps in MySQL DATETIME(3) text form
            if isinstance(df[c].dtype, pd.DatetimeTZDtype):
                df[c] = df[c].dt.tz_localize(None).dt.strftime("%Y-%m-%d %H:%M:%S.%f").str[:-3]
            elif df[c].dtype == object and df[c].map(lambda v: isinstance(v, pd.Timestamp)).any():
                df[c] = df[c].map(lambda v: v.tz_localize(None).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                                  if isinstance(v, pd.Timestamp) else v)
        df.to_csv(silver / f"{t}.csv", index=False)
    dq_dir.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(dq.warnings, columns=["scope", "message"]).to_csv(dq_dir / "parse_bronze_warnings.csv", index=False)
    pd.DataFrame(dq.rejections, columns=["table_name", "rule", "record"]).to_csv(
        dq_dir / "parse_bronze_rejections.csv", index=False)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--bronze", type=Path, default=BRONZE)
    ap.add_argument("--silver", type=Path, default=SILVER)
    ap.add_argument("--seasons", type=int, nargs="*")
    args = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    frames, dq = parse_all(args.bronze, args.seasons)
    write_silver(frames, dq, args.silver)
    for t, df in frames.items():
        LOG.info("silver %-20s %8d rows", t, len(df))
    LOG.info("dq: %d warnings, %d rejections", len(dq.warnings), len(dq.rejections))


if __name__ == "__main__":
    main()
