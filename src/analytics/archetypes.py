"""Circuit archetypes: group circuits by how races there are won, not by what they look like.

Six measured traits per circuit (dry races only, 2023 onward):
  track_position   Spearman correlation of grid and finish among classified cars. High = qualifying decides it.
  overtakes_per_10 clean on-track passes per 10 race laps (pairs of cars swapping places between two consecutive
                   green laps, neither car pitting on either lap, so pit-cycle shuffles are not counted).
  pit_loss_s       green-flag pit-stop time loss (from src/strategy/sc_sim.py inputs).
  degradation      mean tyre degradation, s/lap per lap of tyre age, MEDIUM and HARD (same source).
  neutralisations  SC + VSC periods per race.
  stops            mean pit stops of classified finishers.
Traits are standardised and grouped with Ward hierarchical clustering (deterministic, no random seed). Each group is
named after its two most distinctive traits (largest mean z-score), so the label is the explanation.

pit_value_vs_track_position puts strategy freedom (overtaking + degradation, which make a different plan pay)
against qualifying lock-in (track_position + pit_loss): the chart for "where is strategy worth more than a grid
slot?". Circuits with one dry race carry a low_n flag.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from analytics.pace import spearman

TRAITS = ("track_position", "overtakes_per_10", "pit_loss_s", "degradation", "neutralisations", "stops")
CLASSIFIED = ("FINISHED", "LAPPED")
NAMES = {"track_position": ("grid decides", "grid matters less"),
         "overtakes_per_10": ("overtaking-friendly", "processional"),
         "pit_loss_s": ("expensive stops", "cheap stops"),
         "degradation": ("high tyre wear", "low tyre wear"),
         "neutralisations": ("safety-car prone", "few safety cars"),
         "stops": ("multi-stop", "one-stop")}


def overtakes(fact_lap: pd.DataFrame) -> pd.DataFrame:
    """Clean on-track passes per race (see module docstring)."""
    lap = fact_lap.dropna(subset=["position"])[["race_key", "driver_key", "lap_number", "position",
                                                "track_status_key", "is_pit_in", "is_pit_out"]].copy()
    lap["ok"] = (lap.track_status_key == 0) & ~lap.is_pit_in.astype(bool) & ~lap.is_pit_out.astype(bool)
    prev = lap.assign(lap_number=lap.lap_number + 1)[["race_key", "driver_key", "lap_number", "position", "ok"]]
    m = lap.merge(prev, on=["race_key", "driver_key", "lap_number"], suffixes=("", "_prev"))
    m = m[m.ok & m.ok_prev & (m.lap_number > 2)]
    rows = []
    for (race, ln), s in m.groupby(["race_key", "lap_number"]):
        p0, p1 = s.position_prev.to_numpy(), s.position.to_numpy()
        # count pairs whose order flipped: i behind j before, ahead after
        rows.append((race, int(((p0[:, None] > p0[None, :]) & (p1[:, None] < p1[None, :])).sum())))
    per = pd.DataFrame(rows, columns=["race_key", "passes"]).groupby("race_key").passes.sum()
    laps = lap.groupby("race_key").lap_number.max()
    return pd.DataFrame({"passes": per, "race_laps": laps}).fillna({"passes": 0}).reset_index()


def traits(g: dict[str, pd.DataFrame], strategy_params: dict) -> pd.DataFrame:
    race = g["dim_race"]
    dry = race[~race.is_wet_race.astype(bool)]
    res = g["fact_race_result"].merge(g["dim_status"][["status_key", "status_category"]], on="status_key")
    res = res[res.race_key.isin(dry.race_key)]
    cls = res[res.status_category.isin(CLASSIFIED)]
    tp = cls.groupby(["race_key", "circuit_key"]).apply(
        lambda s: spearman(s.grid.where(s.grid > 0), s.finish_position), include_groups=False).rename("rho")
    tp = tp.reset_index().groupby("circuit_key").rho.mean()
    ov = overtakes(g["fact_lap"][g["fact_lap"].race_key.isin(dry.race_key)]).merge(
        res[["race_key", "circuit_key"]].drop_duplicates(), on="race_key")
    ov = ov.groupby("circuit_key").apply(lambda s: 10 * s.passes.sum() / s.race_laps.sum(), include_groups=False)
    nz = (dry.assign(n=dry.sc_periods + dry.vsc_periods).merge(
        res[["race_key", "circuit_key"]].drop_duplicates(), on="race_key").groupby("circuit_key").n.mean())
    stops = cls.groupby("circuit_key").pit_stop_count.mean()
    races = res.groupby("circuit_key").race_key.nunique()
    out = pd.DataFrame({"races": races, "track_position": tp, "overtakes_per_10": ov, "neutralisations": nz,
                        "stops": stops})
    dim_c = g["dim_circuit"].set_index("circuit_key")
    out["circuit_id"] = dim_c.circuit_id.reindex(out.index)
    out["circuit_name"] = dim_c.circuit_name.reindex(out.index)
    pl, deg = {}, {}
    for cid, p in strategy_params.items():
        pl[cid] = p.get("pit_loss")
        slopes = [v for k, v in (p.get("slope") or {}).items() if k in ("MEDIUM", "HARD") and v == v and v is not None]
        deg[cid] = float(np.mean(slopes)) if slopes else np.nan
    out["pit_loss_s"] = out.circuit_id.map(pl)
    out["degradation"] = out.circuit_id.map(deg)
    out["low_n"] = out.races < 2
    return out.reset_index()


def cluster(t: pd.DataFrame, k: int = 5) -> pd.DataFrame:
    """Add archetype id and a plain-language label to the traits table (circuits missing a trait are left out)."""
    from scipy.cluster.hierarchy import fcluster, linkage
    t = t.dropna(subset=list(TRAITS)).copy()
    z = (t[list(TRAITS)] - t[list(TRAITS)].mean()) / t[list(TRAITS)].std(ddof=0)
    t["archetype"] = fcluster(linkage(z.to_numpy(), method="ward"), k, criterion="maxclust")
    labels = {}
    for a, zz in z.groupby(t.archetype):
        mz = zz.mean().sort_values(key=abs, ascending=False)
        labels[a] = " · ".join(NAMES[c][0 if mz[c] > 0 else 1] for c in mz.index[:2])
    t["archetype_label"] = t.archetype.map(labels)
    for c in TRAITS:
        t[f"z_{c}"] = z[c]
    t["strategy_freedom"] = (z.overtakes_per_10 + z.degradation) / 2
    t["position_lock"] = (z.track_position + z.pit_loss_s) / 2
    return t.sort_values(["archetype", "circuit_id"]).reset_index(drop=True)
