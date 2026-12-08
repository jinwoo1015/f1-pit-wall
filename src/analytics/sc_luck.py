"""Safety-car luck ledger: who got cheap pit stops from safety cars, and who had just pitted when one came out?

A stop made while the field is neutralised costs only part of a green stop (measured in src/strategy/sc_sim.py:
about 68% under an SC, 81% under a VSC), because everyone else is driving slowly too. So for every SC / VSC
deployment in a dry race:
  free stop   a car that pitted on a neutralised lap saved   pit_loss x (1 - ratio)   seconds on the field.
  caught out  a car that made a green-flag stop in the CAUGHT_LAPS laps before the deployment, and did not stop
              again under it, gave up the same amount relative to the cars that waited.
Net = seconds saved - seconds given up, per driver or team and season; vs_field_seconds subtracts that season's
average, because a free stop that every rival also took is no advantage. It is luck, not skill, only in part:
teams that keep a car ready to react convert more deployments. Red flags are left out (everyone gets a free tyre
change). The pit loss per circuit is the green-flag loss from strategy_inputs.json; seconds are on-track time.
"""
from __future__ import annotations

import pandas as pd

NEUTRAL = {2: "VSC", 3: "SC"}
CAUGHT_LAPS = 3


def deployments(fact_lap: pd.DataFrame) -> pd.DataFrame:
    """Runs of consecutive SC / VSC laps per race (status of a lap = the most severe any car reported on it)."""
    st = fact_lap.groupby(["race_key", "lap_number"]).track_status_key.max().reset_index()
    st = st[st.track_status_key.isin(NEUTRAL)].sort_values(["race_key", "lap_number"])
    new = (st.lap_number.diff() != 1) | (st.race_key != st.race_key.shift()) | \
          (st.track_status_key != st.track_status_key.shift())
    st["dep"] = new.cumsum()
    return st.groupby("dep").agg(race_key=("race_key", "first"), kind_key=("track_status_key", "first"),
                                 start_lap=("lap_number", "min"), end_lap=("lap_number", "max")).reset_index(
        drop=True).assign(kind=lambda d: d.kind_key.map(NEUTRAL))


def events(g: dict[str, pd.DataFrame], strategy_inputs: dict) -> pd.DataFrame:
    race = g["dim_race"]
    dry = set(race.loc[~race.is_wet_race.astype(bool), "race_key"])
    lap = g["fact_lap"][g["fact_lap"].race_key.isin(dry)]
    dep = deployments(lap)
    circuit = g["dim_circuit"].set_index("circuit_key").circuit_id
    loss = {cid: p.get("pit_loss") for cid, p in strategy_inputs["params"].items()}
    ratio = strategy_inputs["pit_loss_ratio"]
    stops = g["fact_pit_stop"][g["fact_pit_stop"].race_key.isin(dry)]
    rows = []
    for d in dep.itertuples():
        rs = stops[stops.race_key == d.race_key]
        if rs.empty:
            continue
        pit_loss = loss.get(circuit.get(int(rs.circuit_key.iloc[0])))
        if pit_loss is None:
            continue
        swing = pit_loss * (1 - ratio[d.kind])
        under = rs[(rs.lap_number >= d.start_lap) & (rs.lap_number <= d.end_lap)]
        before = rs[(rs.lap_number >= d.start_lap - CAUGHT_LAPS) & (rs.lap_number < d.start_lap)]
        before = before[~before.driver_key.isin(under.driver_key)]
        for kind, s, sign in (("free_stop", under, 1), ("caught_out", before, -1)):
            for r in s.drop_duplicates("driver_key").itertuples():
                rows.append({"race_key": d.race_key, "deployment": d.kind, "start_lap": d.start_lap,
                             "driver_key": r.driver_key, "constructor_key": r.constructor_key, "event": kind,
                             "seconds": sign * swing})
    return pd.DataFrame(rows, columns=["race_key", "deployment", "start_lap", "driver_key", "constructor_key",
                                       "event", "seconds"])


def ledger(ev: pd.DataFrame, dim_race: pd.DataFrame, by: str = "driver_key") -> pd.DataFrame:
    """Net seconds of safety-car luck per `by` ("driver_key" or "constructor_key") and season."""
    e = ev.merge(dim_race[["race_key", "season_year"]], on="race_key")
    out = e.groupby(["season_year", by]).agg(
        free_stops=("event", lambda s: (s == "free_stop").sum()),
        caught_out=("event", lambda s: (s == "caught_out").sum()),
        net_seconds=("seconds", "sum")).reset_index()
    # every car gets cheap stops when the field is neutralised; luck is what you got beyond the season's average
    out["vs_field_seconds"] = out.net_seconds - out.groupby("season_year").net_seconds.transform("mean")
    return out.sort_values(["season_year", "vs_field_seconds"], ascending=[True, False]).reset_index(drop=True)
