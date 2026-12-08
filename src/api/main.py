"""Pit Wall API: one endpoint per dashboard panel group, plus /health.

Run locally:  .venv/bin/uvicorn api.main:app --app-dir src --env-file .env --port 8000
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from api import data, facts, fanhub, health, odds, replay, season, strategy, weekend

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
log = logging.getLogger("pitwall")
app = FastAPI(title="Pit Wall API")


@app.exception_handler(data.NotFound)
async def not_found(_: Request, e: data.NotFound) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(e)})


@app.exception_handler(data.Unavailable)
async def unavailable(_: Request, e: data.Unavailable) -> JSONResponse:
    return JSONResponse(status_code=503, content={"detail": str(e)})


@app.exception_handler(Exception)
async def failed(request: Request, e: Exception) -> JSONResponse:
    log.exception("request failed: %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Couldn't load data. Try again."})


@app.get("/health")
def get_health() -> JSONResponse:
    body = health.check()
    return JSONResponse(status_code=200 if body["ok"] else 503, content=body)


@app.get("/api/seasons")
def get_seasons() -> list[int]:
    return season.seasons(data.gold("dim_race"))


@app.get("/api/teams")
def get_teams(season: int | None = None) -> list[str]:
    """All teams, or only those that raced in `season` (the team picker on a season's pages)."""
    g = data.gold("dim_constructor", "dim_race", "fact_race_result")
    teams = g["dim_constructor"]
    if season is not None:
        races = g["dim_race"][g["dim_race"].season_year == season].race_key
        keys = g["fact_race_result"][g["fact_race_result"].race_key.isin(races)].constructor_key
        teams = teams[teams.constructor_key.isin(keys)]
    return sorted(teams.constructor_name.unique())


@app.get("/api/season/{year}")
def get_season(year: int) -> dict:
    return data.cached(f"season:{year}", lambda: season.season(data.gold(*season.TABLES), year, fanhub.load()))


@app.get("/api/h2h/{year}")
def get_h2h(year: int, a: str, b: str) -> dict:
    return facts.versus(fanhub.load(), year, a, b)


@app.get("/api/circuits")
def get_circuits() -> list[dict]:
    return strategy.circuits(data.gold("dim_circuit", "fact_race_result"))


@app.get("/api/strategy/{circuit_id}")
def get_strategy(circuit_id: str, include_wet: bool = False) -> dict:
    try:
        hub = fanhub.load()
    except data.Unavailable:          # the RDS panels still work; only the plain-answer layer needs the hub
        hub = None
    return data.cached(f"strategy:{circuit_id}:{include_wet}:{hub is not None}",
                       lambda: strategy.strategy(data.gold(*strategy.TABLES), circuit_id, include_wet, hub))


@app.get("/api/odds/{circuit_id}")
def get_odds(circuit_id: str, driver: str | None = None, grid: int | None = Query(None, ge=1, le=22)) -> dict:
    return odds.field_odds(data.gold("dim_circuit", "dim_race", "fact_race_result"), circuit_id, driver, grid)


@app.get("/api/races")
def get_races(season_year: int = Query(..., alias="season")) -> list[dict]:
    return replay.races(data.gold("dim_race", "dim_circuit", "fact_race_result"), season_year)


@app.get("/api/replay/{race_id}")
def get_replay(race_id: str) -> dict:
    return data.cached(f"replay:{race_id}", lambda: replay.replay(data.gold("dim_race", "fact_lap", "fact_race_result", "dim_driver"), race_id))


@app.get("/api/race-weekend")
def get_weekend(round: int | None = None) -> dict:
    return data.cached(f"weekend:{round}", lambda: weekend.weekend(fanhub.load(), round))
