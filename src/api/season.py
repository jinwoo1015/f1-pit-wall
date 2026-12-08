"""Season page: standings, points race, headline tiles, hero sentence, quick facts, teammate duels and race winners.

Points are Grand Prix points from fact_race_result plus sprint points from the Fan Hub payload (hub["sprints"]).
"""
from __future__ import annotations

import logging

import pandas as pd

from api import facts, text
from api.data import NotFound, records

log = logging.getLogger("pitwall")
TABLES = ("fact_race_result", "dim_race", "dim_driver", "dim_constructor", "fact_pit_stop")
# shortcut: calendar sizes typed by hand because dim_race only holds races already run; confirm 2026 with the team.
SEASON_ROUNDS = {2023: 22, 2024: 24, 2025: 24, 2026: 24}
WIN_POINTS = 25


def title_status(gap: float, rounds_left: int, points_available: float | None = None) -> dict:
    available = rounds_left * WIN_POINTS if points_available is None else points_available
    return {"status": "decided" if gap > available else "open", "gap": gap, "points_available": available,
            "rounds_left": rounds_left}


def seasons(g: dict[str, pd.DataFrame]) -> list[int]:
    return sorted((int(y) for y in g["dim_race"].season_year.unique()), reverse=True)


def season(g: dict[str, pd.DataFrame], year: int, hub: dict) -> dict:
    races = g["dim_race"][g["dim_race"].season_year == year]
    if races.empty:
        raise NotFound(f"No races stored for season {year}. Seasons: {seasons(g)}")
    f = (g["fact_race_result"].merge(races[["race_key", "round", "race_name", "race_id"]], on="race_key")
         .merge(g["dim_driver"][["driver_key", "driver_code", "driver_name"]], on="driver_key")
         .merge(g["dim_constructor"][["constructor_key", "constructor_name"]], on="constructor_key"))
    # shortcut: a driver who scored in a sprint but did not start the Grand Prix has no result row and loses those points; add rows if it ever happens.
    f["sprint_points"] = [hub["sprints"].get(r, {}).get(c, 0) for r, c in zip(f.race_id, f.driver_code)]
    f["points"] = f.points + f.sprint_points
    expected = sum(sum(hub["sprints"].get(r, {}).values()) for r in races.race_id)
    if f.sprint_points.sum() != expected:            # a driver code that differs between RDS and the payload
        log.warning("season %s: %s sprint points matched of %s in fan_hub.json", year, f.sprint_points.sum(), expected)
    drivers = _driver_table(f)
    teams = _rank(_agg(f, ["constructor_name"]))
    rounds_run = int(races["round"].nunique())
    live = year == hub["season"]["year"]
    rounds_total = hub["season"]["rounds"] if live else SEASON_ROUNDS.get(year)
    rounds_left = max(0, (rounds_total or rounds_run) - rounds_run)
    available = hub["season"]["points_left"] if live else rounds_left * WIN_POINTS
    driver_leader = _leader(drivers, "driver_name", "team")
    winners = f[f.is_win].sort_values("round")[["round", "race_name", "driver_code", "constructor_name", "grid"]]
    title = title_status(driver_leader["gap"], rounds_left, available)
    complete = rounds_left == 0
    team_leader = _leader(teams, "constructor_name", "constructor_name")
    args = (driver_leader["name"], driver_leader["second"], driver_leader["gap"], available, year)
    return {
        "year": year, "rounds_run": rounds_run, "rounds_total": rounds_total,
        "hero": {"headline": text.season_headline(*args, complete), "pill": text.title_pill(*args, complete)},
        "tiles": {"driver_leader": driver_leader,
                  "constructor_leader": team_leader,
                  "title": title,
                  "so_far": {"races": len(races), "safety_cars": int(races.sc_periods.sum()),
                             "wet_races": int(races.is_wet_race.sum())}},
        "drivers": records(drivers),
        "constructors": records(teams),
        "points_race": {"rounds": sorted(int(r) for r in f["round"].unique()),
                        "drivers": _cumulative(f, "driver_code", drivers.head(5), "team"),
                        "constructors": _cumulative(f, "constructor_name", teams.head(5), "constructor_name"),
                        "lead": {k: text.points_sentence(l["name"], l["second"], l["gap"], complete, k)
                                 for k, l in (("drivers", driver_leader), ("constructors", team_leader))}},
        "facts": facts.season_facts(hub, year),
        "h2h": facts.teammates(hub, year),
        "winners": records(winners.rename(columns={"constructor_name": "team"})),
    }


def _agg(f: pd.DataFrame, keys: list[str]) -> pd.DataFrame:
    t = (f.assign(pole=f.quali_position == 1).groupby(keys)
         .agg(points=("points", "sum"), wins=("is_win", "sum"), podiums=("is_podium", "sum"), poles=("pole", "sum"),
              dnfs=("is_dnf", "sum"), starts=("race_key", "size"), avg_places_gained=("positions_gained", "mean"))
         .reset_index())
    t["avg_places_gained"] = t.avg_places_gained.round(2)
    return t


def _rank(t: pd.DataFrame) -> pd.DataFrame:
    t = t.sort_values(["points", "wins"], ascending=False, kind="stable").reset_index(drop=True)
    t.insert(0, "position", range(1, len(t) + 1))
    return t


def _driver_table(f: pd.DataFrame) -> pd.DataFrame:
    last_team = f.sort_values("round").groupby("driver_key").constructor_name.last()
    t = _agg(f, ["driver_key", "driver_code", "driver_name"])
    t["team"] = t.driver_key.map(last_team)
    return _rank(t.drop(columns="driver_key"))


def _leader(t: pd.DataFrame, name_col: str, team_col: str) -> dict:
    first = t.iloc[0]
    second = t.iloc[1] if len(t) > 1 else None
    return {"name": first[name_col], "team": first[team_col], "points": float(first.points),
            "gap": float(first.points - (second.points if second is not None else 0)),
            "second": second[name_col] if second is not None else None}


def _cumulative(f: pd.DataFrame, label: str, top: pd.DataFrame, team_col: str) -> list[dict]:
    rounds = sorted(f["round"].unique())
    pts = (f.pivot_table(index="round", columns=label, values="points", aggfunc="sum")
           .reindex(rounds).fillna(0).cumsum())
    return [{"name": r[label], "team": r[team_col], "cumulative": [float(v) for v in pts[r[label]]]}
            for _, r in top.iterrows()]

