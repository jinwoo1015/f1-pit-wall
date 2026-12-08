"""Synthetic gold tables small enough to check by hand.

Races: 1 = 2025 British GP (Silverstone, dry), 2 = 2026 Italian GP (Monza, dry), 3 = 2026 British GP (Silverstone,
wet). Drivers: 1 ANT and 3 RUS (Mercedes), 2 VER (Red Bull), 4 NOR (McLaren). 2026 points: ANT 43, VER 40, NOR 27,
RUS 18 (RUS retired at Monza).
"""
from __future__ import annotations

import pandas as pd


def toy_gold() -> dict[str, pd.DataFrame]:
    race = pd.DataFrame({
        "race_key": [1, 2, 3], "race_id": ["2025_10_silverstone", "2026_01_monza", "2026_02_silverstone"],
        "season_year": [2025, 2026, 2026], "round": [10, 1, 2],
        "race_name": ["British Grand Prix", "Italian Grand Prix", "British Grand Prix"],
        "race_date": ["2025-07-06", "2026-03-08", "2026-03-22"], "scheduled_laps": [10, 10, 10],
        "is_wet_race": [False, False, True], "race_rain_share": [0.0, 0.0, 0.4],
        "sc_periods": [1, 0, 2], "vsc_periods": [0, 1, 0], "red_flags": [0, 0, 0],
        "pre_air_temp_c": [20.0, 25.0, 15.0], "pre_track_temp_c": [30.0, 38.0, 22.0]})
    circuit = pd.DataFrame({"circuit_key": [1, 2], "circuit_id": ["silverstone", "monza"],
                            "circuit_name": ["Silverstone Circuit", "Autodromo Nazionale di Monza"],
                            "locality": ["Silverstone", "Monza"], "country": ["UK", "Italy"]})
    driver = pd.DataFrame({"driver_key": [1, 2, 3, 4],
                           "driver_id": ["antonelli", "max_verstappen", "russell", "norris"],
                           "driver_code": ["ANT", "VER", "RUS", "NOR"],
                           "driver_name": ["Andrea Kimi Antonelli", "Max Verstappen", "George Russell", "Lando Norris"]})
    constructor = pd.DataFrame({"constructor_key": [1, 2, 3], "constructor_id": ["mercedes", "red_bull", "mclaren"],
                                "constructor_name": ["Mercedes", "Red Bull", "McLaren"]})
    status = pd.DataFrame({"status_key": [1, 2], "status_id": [1, 2], "status_text": ["Finished", "Engine"],
                           "status_category": ["FINISHED", "DNF"]})
    compound = pd.DataFrame({"compound_key": [1, 2, 3, 4, 5, 9],
                             "compound_name": ["SOFT", "MEDIUM", "HARD", "INTERMEDIATE", "WET", "UNKNOWN"],
                             "compound_code": list("SMHIWU"), "is_slick": [True, True, True, False, False, False]})
    track = pd.DataFrame({"track_status_key": [0, 1, 2, 3, 4, 9],
                          "track_status": ["GREEN", "YELLOW", "VSC", "SC", "RED", "UNKNOWN"],
                          "is_neutralised": [False, False, True, True, True, False]})
    strategy = pd.DataFrame({"strategy_key": [1, 2, 3], "strategy_signature": ["M-H", "S-M-H", "M"],
                             "n_stints": [2, 3, 1], "stop_count": [1, 2, 0],
                             "start_compound": ["MEDIUM", "SOFT", "MEDIUM"], "uses_wet_tyres": [False, False, False]})

    # (race, driver, constructor, grid, quali, finish, points, status, strategy)
    rows = [(1, 1, 1, 1, 1, 1, 25, 1, 1), (1, 2, 2, 2, 2, 2, 18, 1, 2), (1, 3, 1, 3, 3, 3, 15, 1, 1),
            (1, 4, 3, 4, 4, 4, 12, 1, 3),
            (2, 2, 2, 1, 1, 1, 25, 1, 1), (2, 4, 3, 2, 2, 3, 15, 1, 1), (2, 3, 1, 3, 3, 4, 0, 2, 1),
            (2, 1, 1, 4, 4, 2, 18, 1, 2),
            (3, 3, 1, 1, 1, 2, 18, 1, 1), (3, 1, 1, 2, 2, 1, 25, 1, 1), (3, 4, 3, 3, 3, 4, 12, 1, 2),
            (3, 2, 2, 4, 4, 3, 15, 1, 2)]
    res = pd.DataFrame(rows, columns=["race_key", "driver_key", "constructor_key", "grid", "quali_position",
                                      "finish_position", "points", "status_key", "strategy_key"])
    circuit_of = {1: 1, 2: 2, 3: 1}
    res["circuit_key"] = res.race_key.map(circuit_of)
    res["positions_gained"] = res.grid - res.finish_position
    res["is_win"] = res.finish_position == 1
    res["is_podium"] = res.finish_position <= 3
    res["is_points_finish"] = res.points > 0
    res["is_dnf"] = res.status_key == 2

    # (race, driver, constructor, lap, pit_lane_ms, under SC/VSC)
    pits = pd.DataFrame([(1, 1, 1, 5, 22000, True), (1, 2, 2, 4, 21000, False),
                         (2, 1, 1, 4, 21000, False), (2, 4, 3, 5, 22000, False), (2, 2, 2, 5, 20500, False),
                         (3, 1, 1, 6, 21500, True), (3, 3, 1, 5, 23000, False)],
                        columns=["race_key", "driver_key", "constructor_key", "lap_number", "pit_lane_ms",
                                 "is_under_neutralisation"])
    pits["stop_number"] = 1
    pits["circuit_key"] = pits.race_key.map(circuit_of)

    # (race, driver, compound, lap_start, lap_end); race 3 is wet: everyone on intermediates
    stints = pd.DataFrame([(1, 1, 2, 1, 5), (1, 1, 3, 6, 10), (1, 2, 1, 1, 4), (1, 2, 2, 5, 10), (1, 3, 2, 1, 10),
                           (1, 4, 2, 1, 10)] + [(3, d, 4, 1, 10) for d in (1, 2, 3, 4)],
                          columns=["race_key", "driver_key", "compound_key", "lap_start", "lap_end"])
    stints["stint_number"] = stints.groupby(["race_key", "driver_key"]).cumcount() + 1
    stints["circuit_key"] = stints.race_key.map(circuit_of)

    # race 3: safety car on laps 3-4, virtual safety car on lap 8
    laps = pd.DataFrame({"race_key": 3, "driver_key": 1, "lap_number": range(1, 11),
                         "track_status_key": [0, 0, 3, 3, 0, 0, 0, 2, 0, 0]})
    laps["circuit_key"] = 1

    return {"dim_race": race, "dim_circuit": circuit, "dim_driver": driver, "dim_constructor": constructor,
            "dim_status": status, "dim_tire_compound": compound, "dim_track_status": track,
            "dim_strategy": strategy, "fact_race_result": res, "fact_pit_stop": pits, "fact_stint": stints,
            "fact_lap": laps}


def toy_odds() -> pd.DataFrame:
    rows = [(2026, 2, "2026_02_silverstone", "British Grand Prix", "russell", "RUS", "George Russell", "mercedes", 1, 0.80, 1),
            (2026, 2, "2026_02_silverstone", "British Grand Prix", "antonelli", "ANT", "Andrea Kimi Antonelli", "mercedes", 2, 0.70, 1),
            (2026, 2, "2026_02_silverstone", "British Grand Prix", "norris", "NOR", "Lando Norris", "mclaren", 3, 0.40, 0),
            (2026, 2, "2026_02_silverstone", "British Grand Prix", "max_verstappen", "VER", "Max Verstappen", "red_bull", 4, 0.10, 1),
            (2026, 1, "2026_01_monza", "Italian Grand Prix", "max_verstappen", "VER", "Max Verstappen", "red_bull", 1, 0.60, 1),
            (2026, 1, "2026_01_monza", "Italian Grand Prix", "russell", "RUS", "George Russell", "mercedes", 3, 0.30, 0),
            (2025, 10, "2025_10_silverstone", "British Grand Prix", "antonelli", "ANT", "Andrea Kimi Antonelli", "mercedes", 1, 0.90, 1)]
    return pd.DataFrame(rows, columns=["season", "round", "race_id", "race_name", "driver_id", "driver_code",
                                       "driver_name", "constructor_id", "grid", "p_podium", "actual_podium"])


def toy_items(race_id: str) -> list[dict]:
    """Five laps, three drivers. B takes the lead on lap 3, C pits under the safety car on lap 3 and leads by lap 5."""
    order = {1: "ABC", 2: "ABC", 3: "BAC", 4: "BCA", 5: "CBA"}
    team = {"A": "Mercedes", "B": "Red Bull", "C": "McLaren"}
    items = []
    for lap, drivers in order.items():
        positions = [{"pos": i + 1, "driver": d, "team": team[d], "gap_ms": i * 1000,
                      "interval_ms": None if i == 0 else 1000, "compound": "MEDIUM", "tyre_age": lap,
                      "pitted": lap == 3 and d == "C"} for i, d in enumerate(drivers)]
        items.append({"race_id": race_id, "lap_number": lap, "positions": positions})
    return items
