"""Sprint weekends: do they change the Grand Prix, and does the sprint tell you more than qualifying?

A sprint weekend has one practice session instead of three, so teams arrive at the Grand Prix with less long-run
tyre data. Two questions:

weekend_effects   per dry race: grid-to-finish correlation, clean passes per 10 laps, mean stops, distinct
                  strategies per classified car and the retirement share. compare() gives the pooled means for
                  sprint vs normal weekends AND the within-circuit difference (only circuits that hosted both
                  kinds), which removes the "sprints go to particular tracks" bias. n is small (about 6 sprints a
                  season); every row carries it.
sprint_signal     per sprint weekend: Spearman of the sprint finishing order with the Grand Prix result, against
                  Spearman of the Grand Prix grid with the result. If the sprint is the better predictor, it carries
                  race-pace information that one-lap qualifying does not.

Needs data/silver_ext/race_weekend.csv and sprint_result.csv (src/ingest/parse_extras.py).
"""
from __future__ import annotations

import pandas as pd

from analytics.archetypes import overtakes
from analytics.pace import spearman

CLASSIFIED = ("FINISHED", "LAPPED")
METRICS = ("grid_finish_rho", "passes_per_10", "mean_stops", "strategies_per_car", "dnf_share")


def weekend_effects(g: dict[str, pd.DataFrame], race_weekend: pd.DataFrame) -> pd.DataFrame:
    race = g["dim_race"].merge(race_weekend[["race_id", "has_sprint"]], on="race_id", how="left")
    race = race[~race.is_wet_race.astype(bool) & race.has_sprint.notna()]
    res = g["fact_race_result"].merge(g["dim_status"][["status_key", "status_category"]], on="status_key")
    res = res[res.race_key.isin(race.race_key)]
    ov = overtakes(g["fact_lap"][g["fact_lap"].race_key.isin(race.race_key)]).set_index("race_key")
    rows = []
    for rk, s in res.groupby("race_key"):
        c = s[s.status_category.isin(CLASSIFIED)]
        rows.append({"race_key": rk, "circuit_key": int(s.circuit_key.iloc[0]),
                     "grid_finish_rho": spearman(c.grid.where(c.grid > 0), c.finish_position),
                     "passes_per_10": 10 * ov.passes.get(rk, 0) / ov.race_laps.get(rk, float("nan")),
                     "mean_stops": c.pit_stop_count.mean(),
                     "strategies_per_car": c.strategy_key.nunique() / max(len(c), 1),
                     "dnf_share": (s.status_category == "DNF").mean()})
    out = pd.DataFrame(rows).merge(race[["race_key", "race_id", "season_year", "has_sprint"]], on="race_key")
    out["has_sprint"] = out.has_sprint.astype(bool)
    return out


def compare(effects: pd.DataFrame) -> pd.DataFrame:
    """Pooled sprint vs normal means, plus the mean within-circuit difference (sprint minus normal)."""
    pooled = effects.groupby("has_sprint")[list(METRICS)].mean().T
    pooled.columns = ["normal" if not c else "sprint" for c in pooled.columns]
    both = effects.groupby("circuit_key").has_sprint.nunique()
    paired = effects[effects.circuit_key.isin(both[both == 2].index)]
    per_c = paired.groupby(["circuit_key", "has_sprint"])[list(METRICS)].mean().unstack("has_sprint")
    diff = pd.DataFrame({m: per_c[(m, True)] - per_c[(m, False)] for m in METRICS})
    pooled["within_circuit_diff"] = diff.mean()
    pooled["within_circuit_circuits"] = len(diff)
    pooled["n_sprint"] = int(effects.has_sprint.sum())
    pooled["n_normal"] = int((~effects.has_sprint).sum())
    return pooled.reset_index(names="metric")


def sprint_signal(g: dict[str, pd.DataFrame], sprint_result: pd.DataFrame) -> pd.DataFrame:
    race = g["dim_race"][["race_key", "race_id", "season_year", "is_wet_race"]]
    drv = g["dim_driver"][["driver_key", "driver_id"]]
    sp = sprint_result.merge(race, on="race_id").merge(drv, on="driver_id")
    res = g["fact_race_result"].merge(g["dim_status"][["status_key", "status_category"]], on="status_key")
    res = res[res.status_category.isin(CLASSIFIED)]
    rows = []
    for rk, s in sp.groupby("race_key"):
        m = res[res.race_key == rk].merge(s[["driver_key", "finish_position"]].rename(
            columns={"finish_position": "sprint_finish"}), on="driver_key")
        rows.append({"race_key": rk, "race_id": s.race_id.iloc[0], "season_year": s.season_year.iloc[0],
                     "is_wet_race": bool(s.is_wet_race.iloc[0]), "cars": len(m),
                     "rho_sprint": spearman(m.sprint_finish, m.finish_position),
                     "rho_grid": spearman(m.grid.where(m.grid > 0), m.finish_position)})
    out = pd.DataFrame(rows, columns=["race_key", "race_id", "season_year", "is_wet_race", "cars", "rho_sprint",
                                      "rho_grid"])
    out["sprint_better"] = out.rho_sprint > out.rho_grid
    return out
