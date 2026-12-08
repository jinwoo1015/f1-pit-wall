"""Strategy page for one circuit: weather to expect, tyres by lap, which stop plans gained places, pit window."""
from __future__ import annotations

import pandas as pd

from analytics import strategy_explorer as se
from api import text
from api.data import NotFound, records
from api.facts import short_circuit
from api.weekend import best_plan, sc_chance

TABLES = ("dim_race", "dim_circuit", "fact_race_result", "fact_stint", "fact_pit_stop", "dim_tire_compound",
          "dim_strategy", "dim_status")
COMPOUND_ORDER = ["SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET"]


def circuits(g: dict[str, pd.DataFrame]) -> list[dict]:
    per = g["fact_race_result"].drop_duplicates("race_key").groupby("circuit_key").size()
    c = g["dim_circuit"].assign(races=lambda d: d.circuit_key.map(per).fillna(0).astype(int))
    return records(c[c.races > 0].sort_values("circuit_name")[["circuit_id", "circuit_name", "country", "races"]])


def circuit_row(g: dict[str, pd.DataFrame], circuit_id: str) -> pd.Series:
    c = g["dim_circuit"][g["dim_circuit"].circuit_id == circuit_id]
    if c.empty:
        raise NotFound(f"Unknown circuit {circuit_id!r}. Circuits: {sorted(g['dim_circuit'].circuit_id)}")
    return c.iloc[0]


def races_at(g: dict[str, pd.DataFrame], circuit_key: int) -> pd.DataFrame:
    keys = g["fact_race_result"].loc[g["fact_race_result"].circuit_key == circuit_key, "race_key"].unique()
    return g["dim_race"][g["dim_race"].race_key.isin(keys)]


def strategy(g: dict[str, pd.DataFrame], circuit_id: str, include_wet: bool = False, hub: dict | None = None) -> dict:
    c = circuit_row(g, circuit_id)
    ck = int(c.circuit_key)
    races = races_at(g, ck)
    pits = g["fact_pit_stop"][g["fact_pit_stop"].circuit_key == ck]
    tyre_races = races if include_wet else races[~races.is_wet_race]
    stints = g["fact_stint"][g["fact_stint"].race_key.isin(tyre_races.race_key)]
    laps = int(tyre_races.scheduled_laps.max()) if len(tyre_races) else 0
    plans = se.explore(se.explorer_rows(g, include_wet=include_wet), ck, group_by="stops")
    out = {"circuit": {"circuit_id": c.circuit_id, "circuit_name": c.circuit_name, "country": c.country},
           "weather": weather(races, pits),
           "tyres": tyre_usage(stints, g["dim_tire_compound"], laps),
           "plans": records(plans[["strategy", "n", "races", "places_gained_vs_expected", "podium_rate",
                                   "low_n"]].round(3)),
           "plans_sentence": best_stops(plans),
           # same races as the plans table: no red flags, wet only when asked
           "pit_window": pit_window(pits[pits.race_key.isin(tyre_races[tyre_races.red_flags == 0].race_key)])}
    if hub is not None:
        out |= plain_answer(hub, circuit_id, str(c.circuit_name), out["weather"])
    return out


def plain_answer(hub: dict, circuit_id: str, circuit_name: str, w: dict) -> dict:
    """Hero sentence and chips, simulator plans and pit battles from the Fan Hub payload."""
    arch = hub["archetypes"].get(circuit_id, {})
    sim = hub["sims"].get(circuit_id)
    best = best_plan(sim) if sim else None
    stops = text.stops_chip(arch["stops"]).lower().replace(" race", "") if "stops" in arch else None
    name = short_circuit(arch.get("name", circuit_name))
    # the best plan leads when there is one: "usually a two-stop" next to a one-stop plan read as a contradiction
    plan = best["best"]["sentence"] if best else None
    head = f"{name}: {plan[0].lower()}{plan[1:]}" if plan else name + (f": {stops}." if stops else ".")
    here = [r for r in hub["races"] if r["c"] == circuit_id]
    chips = [{"kind": "sc", "text": text.sc_chip(sc_chance(here))}] if here else []
    chips += [{"kind": k, "text": f(arch[key])} for k, key, f in
              (("stops", "stops", text.stops_chip), ("overtaking", "ov", text.overtaking_chip)) if key in arch]
    parsed = [(p, text.parse_plan(p["plan"], sim["laps"])) for p in sim["plans"]] if sim else []
    kind = {"undercut": "Pit first", "overcut": "Stay out"}
    battles = [{"kind": kind[u["kind"]], "attempts": u["attempts"], "successes": u["successes"],
                "rate": u["success_rate"], "ci_low": u["ci_low"], "ci_high": u["ci_high"],
                "range": text.ci_range(u["ci_low"], u["ci_high"], u["attempts"])}
               for u in sorted((u for u in hub["undercut"] if u["circuit_id"] == circuit_id),
                               key=lambda u: u["kind"] != "undercut")]       # pit first, then stay out
    return {"hero": {"sentence": head, "chips": chips},
            "sim": {"runs": sim["runs"], "laps": sim["laps"], "extra_stop_s": best.get("extra_stop_s") if best else None,
                    "plans": [{"plan": p["plan"], "share": p["p"], "sentence": text.plan_sentence(q),
                               "share_sentence": text.fastest_in(p["p"]), "stints": q["stints"], "pits": q["pits"]}
                              for p, q in parsed if q]} if sim else None,
            "pit_battles": battles, "pit_answer": text.pit_answer(battles)}


def best_stops(plans: pd.DataFrame) -> str | None:
    """Sentence for the stop count that gained the most places, ignoring groups too small to trust."""
    ok = plans[~plans.low_n]
    if ok.empty:
        return None
    best = ok.loc[ok.places_gained_vs_expected.idxmax()]
    return text.best_stops_sentence(best.strategy, float(best.places_gained_vs_expected))


def _span(s: pd.Series) -> list[float] | None:
    s = s.dropna()
    return [float(s.min()), float(s.max())] if len(s) else None


def weather(races: pd.DataFrame, pits: pd.DataFrame) -> dict:
    """Pre-race temperatures from dim_race (race-day averages live in the race_weather_summary view)."""
    w = {"races": len(races), "wet_races": int(races.is_wet_race.sum()),
         "air_c": _span(races.pre_air_temp_c), "track_c": _span(races.pre_track_temp_c),
         "safety_cars": int(races.sc_periods.sum()), "vscs": int(races.vsc_periods.sum()), "stops": len(pits),
         "stops_under_neutralisation_share":
             round(float(pits.is_under_neutralisation.mean()), 3) if len(pits) else None}
    return w | {"sentence": text.weather_sentence(w["track_c"], w["safety_cars"], w["vscs"], w["races"]),
                "rain": text.rain_card(w["wet_races"], w["races"])}


def tyre_usage(stints: pd.DataFrame, compounds: pd.DataFrame, laps: int) -> dict:
    """Share of running cars on each compound at every lap (each lap sums to 1)."""
    if stints.empty or laps == 0:
        return {"laps": [], "series": {}}
    name = stints.compound_key.map(compounds.set_index("compound_key").compound_name)
    counts = pd.DataFrame({lap: name[(stints.lap_start <= lap) & (stints.lap_end >= lap)].value_counts()
                           for lap in range(1, laps + 1)}).T.fillna(0)
    share = counts.div(counts.sum(axis=1), axis=0).fillna(0)
    order = [c for c in COMPOUND_ORDER if c in share.columns] + [c for c in share.columns if c not in COMPOUND_ORDER]
    start = max(order, key=lambda c: share[c].iloc[0])
    return {"laps": list(range(1, laps + 1)), "series": {c: [round(float(v), 3) for v in share[c]] for c in order},
            "sentence": text.start_tyre(start)}


def pit_window(pits: pd.DataFrame) -> dict | None:
    if pits.empty:
        return None
    q = pits.lap_number.quantile([0.25, 0.5, 0.75])
    return {"median_lap": float(q[0.5]), "p25": float(q[0.25]), "p75": float(q[0.75])}
