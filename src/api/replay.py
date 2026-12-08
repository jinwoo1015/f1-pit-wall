"""Race replay: the lap-by-lap running order from DynamoDB (one Query per race), safety-car periods from the gold
laps, and a short list of key moments."""
from __future__ import annotations

import os

import pandas as pd

from api import text
from api.data import NotFound, Unavailable, records
from serving.leaderboard import Leaderboard

SC, VSC = 3, 2                      # dim_track_status keys
FIELDS = ("pos", "driver", "team", "gap_ms", "interval_ms", "compound", "tyre_age", "pitted")
MAX_LAPS = 200


def races(g: dict[str, pd.DataFrame], season: int) -> list[dict]:
    r = g["dim_race"][g["dim_race"].season_year == season]
    if r.empty:
        raise NotFound(f"No races stored for season {season}")
    circuit_of = g["fact_race_result"].drop_duplicates("race_key").set_index("race_key").circuit_key
    name = g["dim_circuit"].set_index("circuit_key").circuit_name
    out = r.assign(circuit_name=r.race_key.map(circuit_of).map(name), race_date=r.race_date.astype(str))
    return records(out.sort_values("round")[["race_id", "round", "race_name", "circuit_name", "race_date"]])


def neutralised_periods(g: dict[str, pd.DataFrame], race_id: str) -> list[dict]:
    race = g["dim_race"][g["dim_race"].race_id == race_id]
    if race.empty:
        return []
    laps = g["fact_lap"]
    laps = laps[(laps.race_key == race.race_key.iat[0]) & laps.track_status_key.isin([SC, VSC])]
    periods: list[dict] = []
    for lap, key in laps.groupby("lap_number").track_status_key.max().sort_index().items():
        kind = "SC" if key == SC else "VSC"
        if periods and periods[-1]["kind"] == kind and periods[-1]["to_lap"] == lap - 1:
            periods[-1]["to_lap"] = int(lap)
        else:
            periods.append({"kind": kind, "from_lap": int(lap), "to_lap": int(lap)})
    return periods


def dynamo_resource():
    import boto3
    return boto3.resource("dynamodb", region_name=os.getenv("AWS_REGION", "us-east-1"))


def result_of(g: dict[str, pd.DataFrame], race_id: str) -> tuple[dict[str, int], str | None]:
    """Grid slot per driver code and the classified winner, from the gold results."""
    race = g["dim_race"][g["dim_race"].race_id == race_id]
    if race.empty:
        return {}, None
    r = g["fact_race_result"][g["fact_race_result"].race_key == race.race_key.iat[0]]
    code = g["dim_driver"].drop_duplicates("driver_key").set_index("driver_key").driver_code
    grid = {code[k]: int(v) for k, v in zip(r.driver_key, r.grid) if k in code.index and pd.notna(v)}
    won = r[r.is_win.astype(bool)].driver_key
    return grid, (code.get(won.iat[0]) if len(won) else None)


def replay(g: dict[str, pd.DataFrame], race_id: str) -> dict:
    table = os.getenv("DYNAMO_TABLE")
    if not table:                            # never fall back to the default profile or table name
        raise Unavailable("Replay isn't available offline")
    items = Leaderboard(table_name=table, resource=dynamo_resource()).laps(race_id, 1, MAX_LAPS)
    if not items:
        raise NotFound(f"No laps stored in DynamoDB for {race_id}")
    grid, winner = result_of(g, race_id)
    return build_replay(race_id, items, neutralised_periods(g, race_id), grid, winner)


def build_replay(race_id: str, items: list[dict], periods: list[dict], grid: dict[str, int] | None = None,
                 winner: str | None = None) -> dict:
    items = sorted(items, key=lambda i: int(i["lap_number"]))
    laps = [int(i["lap_number"]) for i in items]
    order = [[{k: p.get(k) for k in FIELDS} for p in sorted(i["positions"], key=lambda p: p["pos"])] for i in items]
    teams = {p["driver"]: p["team"] for lap in order for p in lap}
    positions = {d: [next((p["pos"] for p in lap if p["driver"] == d), None) for lap in order] for d in teams}
    moments = key_moments(laps, order, periods)
    winner = winner or (order[-1][0]["driver"] if order and order[-1] else None)   # stored laps, if gold has no result
    return {"race_id": race_id, "laps": laps, "order": order,
            "drivers": [{"code": d, "team": t} for d, t in teams.items()],
            "positions": positions, "neutralised": periods, "moments": moments,
            "headline": text.replay_headline(winner, (grid or {}).get(winner), sum(m["kind"] == "lead" for m in moments))
                        if winner else None}


def key_moments(laps: list[int], order: list[list[dict]], periods: list[dict]) -> list[dict]:
    out = []
    for i in range(1, len(order)):
        before, now = order[i - 1][0]["driver"], order[i][0]["driver"]
        if before != now:
            out.append({"lap": laps[i], "kind": "lead", "text": f"{now} takes the lead from {before}"})
    neutral = {lap: p["kind"] for p in periods for lap in range(p["from_lap"], p["to_lap"] + 1)}

    def pos(idx: int, driver: str) -> int | None:
        return next((p["pos"] for p in order[idx] if p["driver"] == driver), None)

    for i, lap in enumerate(laps):
        if lap not in neutral:
            continue
        for p in order[i]:
            if p.get("pitted"):
                j = min(i + 3, len(order) - 1)
                was, now = pos(max(i - 1, 0), p["driver"]), pos(j, p["driver"])
                if was and now:
                    out.append({"lap": lap, "kind": "pit",
                                "text": f"{p['driver']} pits under the {neutral[lap]}: P{was} before, P{now} by lap {laps[j]}"})
    first = {p["driver"]: p["pos"] for p in order[0]}
    last = {p["driver"]: p["pos"] for p in order[-1]}
    gains = {d: first[d] - last[d] for d in last if d in first}
    if gains:
        best = max(gains, key=gains.get)
        if gains[best] > 0:
            out.append({"lap": laps[-1], "kind": "climb",
                        "text": f"{best} gained {gains[best]} {'place' if gains[best] == 1 else 'places'}: P{first[best]} to P{last[best]}"})
    return sorted(out, key=lambda m: m["lap"])
