"""Race weekend panel: the next race (preview) or a past round (recap), built from fan_hub.json with text.py wording."""
from __future__ import annotations

import datetime

from api import data, text


def _full(name: str) -> str:
    return name[:-3] + " Grand Prix" if name.endswith(" GP") else name


def _place(name: str) -> str:
    return name.removesuffix(" Grand Prix").removesuffix(" GP")


def _kicker(n: int, rounds: int, date: str, place: str) -> str:
    d = datetime.date.fromisoformat(date)
    return f"Round {n} of {rounds}, {d:%A} {d.day} {d:%B}, {place.removesuffix(' Circuit')}"


def _table(hub: dict, year: int, upto: int) -> list[tuple[str, float, int]]:
    """Driver standings after round `upto`, from results + sprints (never hub['standings'], which can run ahead)."""
    pts: dict[str, float] = {}
    wins: dict[str, int] = {}
    for r in hub["races"]:
        if r["y"] != year or r["rd"] > upto:
            continue
        for code, _, _, fin, p, _, _, ret in hub["results"].get(r["id"], []):
            pts[code] = pts.get(code, 0) + p
            wins[code] = wins.get(code, 0) + (fin == 1 and not ret)
        for code, p in hub["sprints"].get(r["id"], {}).items():
            pts[code] = pts.get(code, 0) + p
    return sorted(((c, p, wins.get(c, 0)) for c, p in pts.items()), key=lambda t: (-t[1], -t[2], t[0]))   # code last: ties stay stable


def _pill_inputs(hub: dict, upto: int):
    """Leader, runner-up and gap; None until two drivers have a result (no races run yet)."""
    top = _table(hub, hub["season"]["year"], upto)[:2]
    if len(top) < 2:
        return None
    (a, pa, _), (b, pb, _) = top
    return hub["drivers"][a], hub["drivers"][b], pa - pb


def _winner(rows: list) -> list | None:
    return next((r for r in rows if r[3] == 1 and not r[7]), None)


def _complete(hub: dict, race: dict) -> bool:
    """A race counts as run once it has results with a classified winner; partial data is left out, not a 500."""
    return _winner(hub["results"].get(race["id"], [])) is not None


def _finish(r: list) -> int | None:
    return None if r[7] else r[3]


def best_plan(sim: dict) -> dict | None:
    plans = [(text.parse_plan(p["plan"], sim["laps"]), p["p"]) for p in sim["plans"]]
    plans = [(q, p) for q, p in plans if q]
    if not plans:
        return None
    best, p = plans[0]
    out = {"laps": sim["laps"], "best": {
        "sentence": text.plan_sentence(best), "share": p, "stints": best["stints"], "pits": best["pits"],
        "share_sentence": f"{text.pct(p)} of our simulated races, safety cars included, this was the fastest way to the flag."}}
    if len(plans) > 1:
        b, pb = plans[1]
        out["b"] = {"title": text.plan_b_title(b), "share": pb, "stints": b["stints"], "pits": b["pits"],
                    "share_sentence": text.plan_b_share(pb)}
    if sim.get("two") is not None:
        out["extra_stop_s"] = round(sim["two"])
        out["extra_stop_sentence"] = text.extra_stop_sentence(out["extra_stop_s"])
    return out


def sc_chance(races: list[dict]) -> float:
    """Share of races with at least one safety car or virtual safety car (archetype `neu` is a per-race count)."""
    return sum(r["sc"] + r["vsc"] > 0 for r in races) / len(races)


def _track(hub: dict, circuit: str, before: str | None, past: bool) -> tuple[dict, dict | None]:
    earlier = sorted((r for r in hub["races"] if r["c"] == circuit and (before is None or r["date"] < before)
                      and _complete(hub, r)), key=lambda r: r["date"])
    winners, pole = [], 0
    for r in earlier:
        w = _winner(hub["results"][r["id"]])
        pole += w[2] == 1
        winners.append({"year": r["y"], "code": w[0], "name": hub["drivers"][w[0]], "team": w[1], "grid": w[2],
                        "stints": hub["stints"].get(r["id"], {}).get(w[0], []), "laps": r["laps"]})
    arch = hub["archetypes"].get(circuit, {})
    # safety-car chance from the earlier races here (as in the mock-up), so a past race never sees its own day
    chips = [{"kind": "sc", "text": text.sc_chip(sc_chance(earlier))}] if earlier else []
    # shortcut: stops and overtaking chips use the whole-history archetype; recompute per race if the pipeline exposes it.
    chips += [{"kind": k, "text": f(arch[key])} for k, key, f in
              (("stops", "stops", text.stops_chip), ("overtaking", "ov", text.overtaking_chip)) if key in arch]
    track = {"name": arch.get("name", circuit.replace("_", " ").title()),
             "pole_sentence": text.pole_sentence(pole, len(winners), so_far=past), "chips": chips, "winners": winners}
    sim = hub["sims"].get(circuit)
    return track, best_plan(sim) if sim else None


def _next_view(hub: dict, nxt: dict, base: dict) -> dict:
    year, season = hub["season"]["year"], hub["season"]
    pill = _pill_inputs(hub, season["run"])
    left, place = season["points_left"], _place(nxt["name"])
    track, plan = _track(hub, nxt["circuit_id"], None, False)
    hero = {"kicker": _kicker(nxt["round"], season["rounds"], nxt["date"], track["name"]),
            "headline": text.opener_headline(place)}
    if pill:
        leader, second, gap = pill
        hero |= {"headline": text.next_headline(leader.split()[-1], gap, left, place, nxt["round"] == season["rounds"]),
                 "pill": text.title_pill(leader, second, gap, left, year, complete=False)}
    rows = sorted(nxt["estimate"], key=lambda e: -e["p_podium"])
    field = [{"code": e["d"], "name": hub["drivers"][e["d"]], "team": e["t"], "team_name": hub["teams"].get(e["t"], e["t"]),
              "p_podium": e["p_podium"],
              "p_win": e.get("p_win")} for e in rows]
    out = base | {
        "view": "next", "round": nxt["round"], "race_id": nxt["race_id"], "circuit_id": nxt["circuit_id"],
        "hero": hero,
        "podium": {"place": place, "show_win": nxt["estimate_source"] == "form" and all(e["p_win"] is not None for e in field),
                   "source": nxt["estimate_source"], "rows": field[:10], "field": field},
        "track": track}
    if plan:
        out["plan"] = plan
    return out


def _past_view(hub: dict, race: dict, base: dict) -> dict:
    rid, rows, names = race["id"], hub["results"][race["id"]], hub["drivers"]
    season = hub["season"]
    w = _winner(rows)
    leader, second, gap = _pill_inputs(hub, race["rd"])
    # shortcut: points still to win assume 25 per remaining GP and ignore sprints still to come.
    left = text.GP_POINTS * (season["rounds"] - race["rd"])
    pill = (f"{leader} leads {second} by {round(gap)} points" if gap <= left and race["rd"] < season["rounds"]
            else text.title_pill(leader, second, gap, left, season["year"], complete=race["rd"] == season["rounds"]))
    track, plan = _track(hub, race["c"], race["date"], True)
    sprint, odds, stints = hub["sprints"].get(rid, {}), hub["odds"].get(rid), hub["stints"].get(rid, {})
    ordered = sorted(rows, key=lambda r: (r[7], r[3]))
    out = base | {
        "view": "past", "round": race["rd"], "race_id": rid, "circuit_id": race["c"],
        "hero": {"kicker": _kicker(race["rd"], season["rounds"], race["date"], track["name"]),
                 "headline": text.past_headline(names[w[0]], _full(race["name"]), w[2]),
                 "pill": f"After round {race['rd']}: {pill}"},
        "track": track,
        "on_the_day": {"weather": ("Wet" if race["wet"] else "Dry") + (f", air {round(race['air'])}°C" if race["air"] is not None else ""),
                       "safety_cars": race["sc"], "vscs": race["vsc"], "red_flags": race["red"], "laps": race["laps"],
                       "retirements": sum(bool(r[7]) for r in rows)},
        "result": {"podium": [{"code": r[0], "name": names[r[0]], "team": r[1]} for r in ordered[:3]],
                   "rows": [{"pos": i + 1, "code": r[0], "name": names[r[0]], "team": r[1],
                             "team_name": hub["teams"].get(r[1], r[1]), "grid": r[2],
                             "gained": None if r[7] else r[2] - r[3], "finish": _finish(r), "points": r[4],
                             "sprint_points": sprint.get(r[0], 0), "tyres": r[5], "stops": r[6],
                             "p_podium": (odds or {}).get(r[0]), "stints": stints.get(r[0], [])}
                            for i, r in enumerate(ordered)]},
        "replay_race_id": rid}
    if odds:
        finish = {r[0]: _finish(r) for r in rows}
        top = sorted(odds, key=odds.get, reverse=True)[:10]
        out["prediction"] = {
            # cards use the top-10 tips only, so a backmarker's rise doesn't beat a real surprise
            "cards": text.prediction_cards({c: odds[c] for c in top}, finish, names),
            "rows": [{"code": c, "name": names[c], "team": next((r[1] for r in rows if r[0] == c), None), "tip": i + 1,
                      "p_podium": odds[c], "finish": finish.get(c)} for i, c in enumerate(top)]}
    if plan:
        out["plan"] = plan
    return out


def weekend(hub: dict, round_: int | None) -> dict:
    season, nxt = hub["season"], hub["next"]
    year = season["year"]
    races = sorted((r for r in hub["races"] if r["y"] == year and _complete(hub, r)), key=lambda r: r["rd"])
    by_rd = {r["rd"]: r for r in races}
    rounds = [{"round": r["rd"], "name": _full(r["name"]), "race_id": r["id"], "run": True} for r in races]
    if nxt:
        rounds.append({"round": nxt["round"], "name": nxt["name"], "race_id": nxt["race_id"], "run": False})
    sources = hub["sources"]
    footer = f"Built from {sources['races']} races, {sources['first']} to the {_full(sources['last'])}. Updated {hub['generated']}."
    r = round_ if round_ is not None else (nxt["round"] if nxt else races[-1]["rd"])
    if nxt and r == nxt["round"]:
        if nxt["estimate_source"] == "form":
            footer += " The next-race board is a form estimate until the model prices the race."
        return _next_view(hub, nxt, {"season": year, "rounds": rounds, "footer": footer})
    if r not in by_rd:
        valid = ", ".join(str(x["round"]) for x in rounds)
        raise data.NotFound(f"No round {r} in {year}. Rounds: {valid}")
    return _past_view(hub, by_rd[r], {"season": year, "rounds": rounds, "footer": footer})
