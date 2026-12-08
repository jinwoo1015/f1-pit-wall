"""Toy fan_hub.json payload, consistent with the toy gold tables in toy.py (same races, drivers, grid/finish/points).

Races: 2025_10_silverstone, 2026_01_monza (with a sprint: VER 8, ANT 7), 2026_02_silverstone (wet); next race is round 3
at Monza. 2026 standings = GP points + sprint points: ANT 50, VER 48, NOR 27, RUS 18. Odds for both 2026 races, stints
for every driver, archetypes for both circuits, race simulations for Silverstone only, a Mercedes h2h, two undercut rows.
"""
from __future__ import annotations

TEAM = {"ANT": "mercedes", "RUS": "mercedes", "VER": "red_bull", "NOR": "mclaren"}
# race -> (code, grid, finish, points, signature, stops, retired); stints use the compounds in the signature
_RESULTS = {
    "2025_10_silverstone": [("ANT", 1, 1, 25, "M-H", 1, False), ("VER", 2, 2, 18, "S-M", 1, False),
                            ("RUS", 3, 3, 15, "M", 0, False), ("NOR", 4, 4, 12, "M", 0, False)],
    "2026_01_monza": [("VER", 1, 1, 25, "M-H", 1, False), ("ANT", 4, 2, 18, "S-M-H", 2, False),
                      ("NOR", 2, 3, 15, "M-H", 1, False), ("RUS", 3, 4, 0, "M", 0, True)],
    "2026_02_silverstone": [("ANT", 2, 1, 25, "I", 0, False), ("RUS", 1, 2, 18, "I", 0, False),
                            ("VER", 4, 3, 15, "I", 0, False), ("NOR", 3, 4, 12, "I", 0, False)],
}
_STINTS = {
    "2025_10_silverstone": {"ANT": [["M", 1, 5], ["H", 6, 10]], "VER": [["S", 1, 4], ["M", 5, 10]],
                            "RUS": [["M", 1, 10]], "NOR": [["M", 1, 10]]},
    "2026_01_monza": {"VER": [["M", 1, 5], ["H", 6, 10]], "ANT": [["S", 1, 3], ["M", 4, 7], ["H", 8, 10]],
                      "NOR": [["M", 1, 5], ["H", 6, 10]], "RUS": [["M", 1, 6]]},
    "2026_02_silverstone": {c: [["I", 1, 10]] for c in TEAM},
}


def toy_fan_hub() -> dict:
    races = [
        {"id": "2025_10_silverstone", "y": 2025, "rd": 10, "name": "British Grand Prix", "date": "2025-07-06",
         "c": "silverstone", "laps": 10, "wet": False, "sc": 1, "vsc": 0, "red": 0, "air": 20.0},
        {"id": "2026_01_monza", "y": 2026, "rd": 1, "name": "Italian Grand Prix", "date": "2026-03-08",
         "c": "monza", "laps": 10, "wet": False, "sc": 0, "vsc": 1, "red": 0, "air": 25.0},
        {"id": "2026_02_silverstone", "y": 2026, "rd": 2, "name": "British Grand Prix", "date": "2026-03-22",
         "c": "silverstone", "laps": 10, "wet": True, "sc": 2, "vsc": 0, "red": 0, "air": 15.0}]
    results = {rid: [[c, TEAM[c], grid, fin, pts, sig, stops, ret] for c, grid, fin, pts, sig, stops, ret in rows]
               for rid, rows in _RESULTS.items()}
    return {
        "generated": "2026-03-23",
        "season": {"year": 2026, "rounds": 3, "run": 2, "points_left": 25, "last": races[2]},
        "next": {"round": 3, "name": "Italian Grand Prix", "circuit_id": "monza",
                 "circuit_name": "Autodromo Nazionale di Monza", "date": "2026-03-29", "has_sprint": False,
                 "race_id": "2026_03_monza", "laps": 10, "estimate_source": "form",
                 "estimate": [{"d": "VER", "t": "red_bull", "p_podium": 0.6, "p_win": 0.35},
                              {"d": "ANT", "t": "mercedes", "p_podium": 0.5, "p_win": 0.3},
                              {"d": "RUS", "t": "mercedes", "p_podium": 0.4, "p_win": 0.2},
                              {"d": "NOR", "t": "mclaren", "p_podium": 0.3, "p_win": 0.15}]},
        "races": races,
        "results": results,
        "odds": {"2026_01_monza": {"VER": 0.6, "RUS": 0.3}, "2026_02_silverstone": {"RUS": 0.8, "ANT": 0.7, "NOR": 0.4, "VER": 0.1}},
        "stints": _STINTS,
        "sprints": {"2026_01_monza": {"VER": 8, "ANT": 7}},
        "standings": {"2026": {
            "driver": [["ANT", 50, 1], ["VER", 48, 1], ["NOR", 27, 0], ["RUS", 18, 0]],
            "constructor": [["mercedes", 68, 1], ["red_bull", 48, 1], ["mclaren", 27, 0]]}},
        "standings_round": {"2026": 2},
        "drivers": {"ANT": "Andrea Kimi Antonelli", "RUS": "George Russell", "VER": "Max Verstappen", "NOR": "Lando Norris"},
        "teams": {"mercedes": "Mercedes", "red_bull": "Red Bull", "mclaren": "McLaren"},
        "archetypes": {"silverstone": {"label": "high tyre wear · multi-stop", "ov": 3.1, "stops": 1.5, "neu": 0.6,
                                       "name": "Silverstone Circuit"},
                       "monza": {"label": "low downforce · one-stop", "ov": 2.0, "stops": 1.1, "neu": 0.3,
                                 "name": "Autodromo Nazionale di Monza"}},
        "h2h": [{"y": 2026, "t": "mercedes", "a": "ANT", "b": "RUS", "q": [4, 1], "r": [2, 0], "dnf": [0, 1], "gap": -0.2}],
        "sunday": [{"y": 2026, "d": "ANT", "n": 12, "m": 0.8}, {"y": 2026, "d": "VER", "n": 2, "m": 1.5}],   # VER has too few races
        "scluck": [{"y": 2026, "d": "ANT", "free": 5, "caught": 0, "s": 12.0}, {"y": 2026, "d": "RUS", "free": 3, "caught": 2, "s": -8.0},
                   {"y": 2026, "d": "NOR", "free": 1, "caught": 0, "s": -30.0}],   # NOR: too few stops to rank
        "undercut": [{"circuit_id": "silverstone", "kind": "undercut", "attempts": 10, "successes": 6,
                      "success_rate": 0.6, "ci_low": 0.3, "ci_high": 0.8},
                     {"circuit_id": "silverstone", "kind": "overcut", "attempts": 8, "successes": 2,
                      "success_rate": 0.25, "ci_low": 0.07, "ci_high": 0.59}],
        "sims": {"silverstone": {"laps": 52, "runs": 1000, "one": 0.0, "two": 6.5, "plans": [
            {"plan": "1-stop M-H (pit 20)", "stops": 1, "p": 0.8},
            {"plan": "2-stop M-H-H (pit 15, 35)", "stops": 2, "p": 0.2}]}},
        "sources": {"races": 3, "first": "2025-07-06", "last": "British Grand Prix"},
    }
