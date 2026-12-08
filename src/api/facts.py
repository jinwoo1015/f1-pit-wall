"""Season quick facts, teammate duels and driver-vs-driver, built from fan_hub.json (never from gold)."""
from __future__ import annotations

from collections import Counter

from api import data, text

MIN_RACES = 10    # fewest races for the Sunday-driver ranking
MIN_STOPS = 5     # fewest stops for safety-car luck, so a stand-in with two stops doesn't top it


def _short(name: str) -> str:
    return name.removesuffix(" Grand Prix").removesuffix(" GP")


def _surname(full: str) -> str:
    return full.split()[-1]


def short_circuit(name: str) -> str:
    return name.removeprefix("Circuit de ").removesuffix(" Street Circuit").removesuffix(" Circuit")


def _run(hub: dict, year: int) -> list[tuple[dict, list]]:
    """Races of the season that have results, in round order, with their result rows."""
    return [(r, hub["results"][r["id"]]) for r in sorted(hub["races"], key=lambda r: r["rd"])
            if r["y"] == year and hub["results"].get(r["id"])]


def _team_of(run: list) -> dict[str, str]:
    return {row[0]: row[1] for _, rows in run for row in rows}      # last race wins


def _card(id: str, figure: str, sentence: str, colour: str, kind: str, rows: list, head: list, detail: list) -> dict:
    return {"id": id, "figure": figure, "sentence": sentence, "colour": colour,
            "chart": {"kind": kind, "rows": rows}, "detail": {"head": head, "rows": detail}}


def _pole(hub, year, run, team):
    wins = [(r, next((x for x in rows if x[3] == 1 and not x[7]), None)) for r, rows in run]
    wins = [(r, w) for r, w in wins if w]
    if not wins:
        return None
    on = [w[2] == 1 for _, w in wins]
    return _card("pole", f"{sum(on)} of {len(wins)}", f"races in {year} were won from pole.", "red", "squares",
                 [{"label": f"{_short(r['name'])}: {w[0]} from P{w[2]}", "on": o} for (r, w), o in zip(wins, on)],
                 ["Round", "Race", "Winner", "Started"],
                 [[r["rd"], _short(r["name"]), w[0], f"P{w[2]}"] for r, w in wins])


def _winners(hub, year, run, team):
    n = Counter(x[0] for _, rows in run for x in rows if x[3] == 1 and not x[7])
    if not n:
        return None
    top = n.most_common()
    return _card("winners", str(len(n)),
                 f"different winners in {year}. {_surname(hub['drivers'][top[0][0]])} won the most.",
                 team[top[0][0]], "split", [{"code": c, "team": team[c], "value": k} for c, k in top],
                 ["Driver", "Team", "Wins"], [[hub["drivers"][c], hub["teams"][team[c]], k] for c, k in top])


def _drive(hub, year, run, team):
    climbs = sorted(((x[2] - x[3], r, x) for r, rows in run for x in rows if not x[7] and x[2] > 0), key=lambda t: -t[0])[:10]
    if not climbs:
        return None
    g, r, x = climbs[0]
    return _card("drive", f"{g:+d}", f"places in one race: {hub['drivers'][x[0]]}, {_short(r['name'])}. Drive of the year.",
                 "green", "range", [{"from": x[2], "to": x[3]} for _, _, x in climbs],
                 ["Driver", "Race", "Started", "Finished", "Gained"],
                 [[hub["drivers"][x[0]], _short(r["name"]), x[2], x[3], g] for g, r, x in climbs])


def _sunday(hub, year, run, team):
    rows = sorted((s for s in hub["sunday"] if s["y"] == year and s["n"] >= MIN_RACES and s["d"] in team), key=lambda s: -s["m"])
    if not rows:
        return None
    best = rows[0]
    return _card("sunday", f"{best['m']:+.1f}",
                 f"places gained per race: {hub['drivers'][best['d']]} is the best Sunday driver.", team[best["d"]], "bars",
                 [{"label": _surname(hub["drivers"][s["d"]]), "value": round(s["m"], 1), "team": team[s["d"]]} for s in rows[:5]],
                 ["Driver", "Races", "Avg places gained"], [[hub["drivers"][s["d"]], s["n"], round(s["m"], 1)] for s in rows])


def _scluck(hub, year, run, team):
    rows = sorted((s for s in hub["scluck"] if s["y"] == year and s["free"] + s["caught"] >= MIN_STOPS and s["d"] in team), key=lambda s: -s["s"])
    if not rows:
        return None
    pick = rows[:3] + [s for s in rows[-2:] if s not in rows[:3]]
    return _card("scluck", f"{round(rows[0]['s'])}s",
                 f"saved by lucky safety-car timing: {hub['drivers'][rows[0]['d']]}. Unluckiest: {hub['drivers'][rows[-1]['d']]}.",
                 "gold", "diverging", [{"label": _surname(hub["drivers"][s["d"]]), "value": round(s["s"])} for s in pick],
                 ["Driver", "Free stops", "Caught out", "Seconds"],
                 [[hub["drivers"][s["d"]], s["free"], s["caught"], round(s["s"])] for s in rows])


def _reliability(hub, year, run, team):
    starts, out = Counter(), Counter()
    for _, rows in run:
        for x in rows:
            starts[x[1]] += 1
            out[x[1]] += bool(x[7])
    if not starts:
        return None
    rate = sorted(starts, key=lambda t: -out[t] / starts[t])
    w = rate[0]
    return _card("reliability", text.pct(out[w] / starts[w]),
                 f"of {hub['teams'][w]} starts ended in a retirement, the worst of {year}.", w, "bars",
                 [{"label": hub["teams"][t], "value": out[t] / starts[t], "team": t} for t in rate[:5]],
                 ["Team", "Starts", "Retirements", "Rate"],
                 [[hub["teams"][t], starts[t], out[t], text.pct(out[t] / starts[t])] for t in rate])


def _pit_first(hub, year, run, team):
    def rate(kind):
        rows = [u for u in hub["undercut"] if u["kind"] == kind]
        return sum(u["successes"] for u in rows) / sum(u["attempts"] for u in rows) if rows else None
    first, stay = rate("undercut"), rate("overcut")
    if first is None or stay is None:
        return None
    arch = hub["archetypes"]
    kind = {"undercut": "Pit first", "overcut": "Stay out"}
    return _card("pit_first", f"{text.pct(first)} vs {text.pct(stay)}",
                 "Fighting a rival? Pitting first wins the place far more often than staying out.", "purple", "rings",
                 [{"label": "Pit first", "value": first}, {"label": "Stay out", "value": stay}],
                 ["Circuit", "Kind", "Attempts", "Successes", "Rate", "95% range"],
                 [[short_circuit(arch.get(u["circuit_id"], {}).get("name", u["circuit_id"])), kind[u["kind"]], u["attempts"],
                   u["successes"], text.pct(u["success_rate"]), f"{text.pct(u['ci_low'])}–{text.pct(u['ci_high'])}"]
                  for u in hub["undercut"]])


def _overtake(hub, year, run, team):
    raced = {r["c"] for r, _ in run}
    rows = sorted((a for c, a in hub["archetypes"].items() if c in raced and a.get("ov") is not None), key=lambda a: a["ov"])
    if not rows:
        return None
    pick = rows[:3] + [a for a in rows[-2:] if a not in rows[:3]]
    return _card("overtake", short_circuit(rows[0]["name"]),
                 f"is the hardest place to overtake. {short_circuit(rows[-1]['name'])} is the easiest.", "blue", "bars",
                 [{"label": short_circuit(a["name"]), "value": round(a["ov"], 1)} for a in pick],
                 ["Circuit", "Overtakes per 10 laps", "Stops per car", "Safety cars per race"],
                 [[short_circuit(a["name"]), round(a["ov"], 1), a["stops"], round(a["neu"], 1)] for a in rows])


def _safety_cars(hub, year, run, team):
    if not run:
        return None
    return _card("safety_cars", str(sum(r["sc"] + r["vsc"] for r, _ in run)),
                 f"safety cars and virtual safety cars in {year}.", "gold", "columns",
                 [{"label": _short(r["name"]), "sc": r["sc"], "vsc": r["vsc"]} for r, _ in run],
                 ["Round", "Race", "SC", "VSC", "Red flags"],
                 [[r["rd"], _short(r["name"]), r["sc"], r["vsc"], r["red"]] for r, _ in run])


CARDS = (_pole, _winners, _drive, _sunday, _scluck, _reliability, _pit_first, _overtake, _safety_cars)


def season_facts(hub: dict, year: int) -> list[dict]:
    run = _run(hub, year)
    team = _team_of(run)
    return [c for c in (card(hub, year, run, team) for card in CARDS) if c]


MIN_TOGETHER = 5


def teammates(hub: dict, year: int) -> list[dict]:
    def one(h):
        a, b = h["a"], h["b"]
        who = _surname(hub["drivers"][b if h["gap"] > 0 else a])
        return {"team": h["t"], "team_name": hub["teams"][h["t"]],
                "a": {"code": a, "name": hub["drivers"][a]}, "b": {"code": b, "name": hub["drivers"][b]},
                "q": h["q"], "r": h["r"], "dnf": h["dnf"], "gap": h["gap"],
                "sentence": f"{who} is {abs(h['gap']):.2f}s a lap faster" if abs(h["gap"]) >= 0.005 else "Level on pace"}
    # pairings with fewer than MIN_TOGETHER races side by side (stand-ins, mid-season swaps) are noise
    return [one(h) for h in hub["h2h"] if h["y"] == year and sum(h["q"]) >= MIN_TOGETHER]


def versus(hub: dict, year: int, a: str, b: str) -> dict:
    run = _run(hub, year)
    team = _team_of(run)
    for code in (a, b):
        if code not in team:
            raise data.NotFound(f"No driver {code} in {year}. Drivers: {', '.join(sorted(team))}")
    rows = {c: {r["id"]: x for r, rs in run for x in rs if x[0] == c} for c in (a, b)}
    fin = {c: {rid: None if x[7] else x[3] for rid, x in rows[c].items()} for c in (a, b)}
    # ahead at the flag = higher in the classification; a retired car is still placed by distance covered
    both = [(rows[a][r["id"]][3], rows[b][r["id"]][3]) for r, _ in run if r["id"] in rows[a] and r["id"] in rows[b]]
    score = [sum(x < y for x, y in both), sum(y < x for x, y in both)]

    def stat(c):
        got = [v for v in fin[c].values() if v]
        sprint = sum(hub["sprints"].get(r["id"], {}).get(c, 0) for r, _ in run)
        return [sum(x[4] for x in rows[c].values()) + sprint, sum(v == 1 for v in got), sum(v <= 3 for v in got),
                round(sum(got) / len(got), 1) if got else None, len(fin[c]) - len(got)]
    labels = ["Points", "Wins", "Podiums", "Average finish", "Retirements"]
    return {"a": {"code": a, "name": hub["drivers"][a], "team": team[a]}, "b": {"code": b, "name": hub["drivers"][b], "team": team[b]},
            "score": score, "bars": [{"label": l, "a": x, "b": y} for l, x, y in zip(labels, stat(a), stat(b))],
            "strip": [{"round": r["rd"], "name": _short(r["name"]), "a": fin[a].get(r["id"]), "b": fin[b].get(r["id"])}
                      for r, _ in run]}
