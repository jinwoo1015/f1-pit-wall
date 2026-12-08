"""Fixed sentence templates for the answer layer; if/else rules pick the wording (Fan Hub handover, 2026-12-06).
Every sentence the app shows is built here so a new race needs no edits."""
from __future__ import annotations

import re

GP_POINTS, SPRINT_POINTS = 25, 8
COMPOUND = {"S": "Softs", "M": "Mediums", "H": "Hards", "I": "Intermediates", "W": "Wets"}


def pct(x: float) -> str:
    return f"{round(x * 100)}%"


def ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def points_left(grands_prix: int, sprints: int) -> int:
    return GP_POINTS * grands_prix + SPRINT_POINTS * sprints


def next_headline(leader: str, gap: float, left: int, place: str, final: bool) -> str:
    if gap > left:
        return f"{leader} is champion. " + (f"Who signs off the season in {place}?" if final else f"Who wins next in {place}?")
    return f"Title decider in {place}" if final else f"{leader} leads into {place}"


def title_pill(leader: str, second: str, gap: float, left: int, year: int, complete: bool) -> str:
    gap = round(gap)
    if complete:
        return f"{leader} won the {year} title by {gap} points"
    if gap > left:
        return f"{leader} has the title: {gap} points clear with {left} left"
    return f"{leader} leads {second} by {gap} points with {left} still to win"


def season_headline(leader: str, second: str, gap: float, left: int, year: int, complete: bool) -> str:
    if complete:
        return f"{leader} won the {year} title"
    if gap > left:
        return f"{leader} is champion"
    return f"{leader} leads {second} by {round(gap)} points"


def points_sentence(leader: str, second: str | None, gap: float, complete: bool, table: str) -> str:
    """Line under the points-race chart; `table` is "drivers" or "constructors"."""
    if second is None:
        return f"{leader} {'won' if complete else 'leads'} the {table}' standings."
    return f"{leader} {'beat' if complete else 'leads'} {second} by {round(gap)} points"


def opener_headline(place: str) -> str:
    return f"The season starts in {place}"


def past_headline(winner: str, race_name: str, grid: int) -> str:
    return f"{winner} wins the {race_name} " + ("from pole" if grid == 1 else f"from P{grid}")


def pole_sentence(pole_wins: int, races: int, so_far: bool = False) -> str:
    if races == 0:
        return "First race at this track"
    if pole_wins == races:
        return "Pole has won every race here" + (" so far" if so_far else "")
    return f"Pole has won {pole_wins} of the {races} races here"


def stops_chip(stops_per_car: float) -> str:
    return "Usually a one-stop race" if stops_per_car < 1.8 else "Usually a two-stop race" if stops_per_car < 2.5 \
        else "Lots of pit stops"


def overtaking_chip(per_10_laps: float) -> str:
    return "Hard to overtake" if per_10_laps < 5 else "Good for overtaking"


def sc_chip(chance: float) -> str:
    return f"{pct(chance)} chance of a safety car"


def prediction_cards(tips: dict[str, float], finish: dict[str, int | None], names: dict[str, str]) -> dict:
    """tips: pre-race podium chance per driver; finish: classified place, None when the driver did not finish."""
    rank = {d: i + 1 for i, d in enumerate(sorted(tips, key=tips.get, reverse=True))}
    podium = {d for d, f in finish.items() if f is not None and f <= 3}
    tipped3 = {d for d, r in rank.items() if r <= 3}
    gains = {d: rank[d] - f for d, f in finish.items() if f is not None and d in rank}
    best = max(gains, key=gains.get, default=None)
    surprise = (f"{names[best]} tipped {ordinal(rank[best])}, finished P{finish[best]}"
                if best and gains[best] > 0 else None)
    out = [d for d in tipped3 if finish.get(d) is None]
    drops = {d: f - rank[d] for d, f in finish.items() if f is not None and d in rank}
    worst = max(drops, key=drops.get, default=None)
    if out:
        d = min(out, key=rank.get)
        miss = f"{names[d]} tipped {ordinal(rank[d])}, didn't finish"
    elif worst and drops[worst] > 2:
        miss = f"{names[worst]} tipped {ordinal(rank[worst])}, finished P{finish[worst]}"
    else:
        miss = None
    return {"podium": f"{len(podium & tipped3)} of 3", "surprise": surprise, "miss": miss}


def parse_plan(plan: str, laps: int) -> dict | None:
    m = re.match(r"(\d)-stop ([A-Z](?:-[A-Z])*) \(pit ([\d, ]+)\)", plan)
    if not m:
        return None
    compounds = m.group(2).split("-")
    pits = [int(x) for x in m.group(3).split(",")]
    starts = [1] + [p + 1 for p in pits]
    ends = pits + [laps]
    return {"stops": int(m.group(1)), "compounds": compounds, "pits": pits,
            "stints": [[c, s, e] for c, s, e in zip(compounds, starts, ends)]}


def _laps(pits: list[int]) -> str:
    nums = [str(p) for p in pits]
    if len(nums) == 1:
        return f"lap {nums[0]}"
    return f"laps {', '.join(nums[:-1])} and {nums[-1]}"


def plan_sentence(p: dict) -> str:
    stop = {1: "once", 2: "twice"}.get(p["stops"], f"{p['stops']} times")
    return (f"Start on {COMPOUND[p['compounds'][0]]}, stop {stop} around {_laps(p['pits'])}, "
            f"then {COMPOUND[p['compounds'][-1]]} to the end.")


def plan_b_title(p: dict) -> str:
    return f"Plan B: {COMPOUND[p['compounds'][0]]} first, stop around {_laps(p['pits'])}"


def fastest_in(share: float) -> str:
    return f"Fastest in {pct(share)} of our simulated races, safety cars included."


def plan_b_share(share: float) -> str:
    return f"The next best, fastest in {pct(share)} of races."


def extra_stop_sentence(seconds: int) -> str:
    return f"+{seconds}s is what a second pit stop costs here, so two-stoppers rarely win."


def signed(x: float) -> str:
    return f"{'+' if x > 0 else '−' if x < 0 else ''}{abs(x):.1f}"


def _span(r: list[float]) -> str:
    lo, hi = round(r[0]), round(r[1])
    return f"{lo}" if lo == hi else f"{lo} to {hi}"


def count(n: int, word: str, plural: str | None = None) -> str:
    """'1 race', '3 races'; pass `plural` for irregular words."""
    return f"{n} {word if n == 1 else plural or word + 's'}"


def weather_sentence(track_c: list[float] | None, safety_cars: int, vscs: int, races: int) -> str:
    return ((f"Track {_span(track_c)}°C; " if track_c else "")
            + f"{count(safety_cars, 'safety car')} and {count(vscs, 'VSC')} in {count(races, 'race')}.")


def rain_card(wet: int, races: int) -> dict:
    return {"figure": pct(wet / races), "sentence": "of races here were wet"}


def start_tyre(compound: str) -> str:
    return f"Most cars start on {compound.lower()}s."


STOP_WORDS = {"0-stop": "No stop", "1-stop": "One stop", "2-stop": "Two stops", "3-stop": "Three stops", "4-stop": "Four stops"}


def best_stops_sentence(strategy: str, gained: float) -> str:
    """gained: places a car made up on a usual race from the same grid slot."""
    name = STOP_WORDS.get(strategy, strategy)
    if gained > 0:
        return f"{name} gained the most places here, {signed(gained)} a race."
    return f"No plan gained places here; {name[0].lower()}{name[1:]} lost the fewest ({signed(gained)} a race)."


def ci_range(low: float, high: float, attempts: int) -> str:
    return "small sample" if attempts < 5 else f"{pct(low)}–{pct(high)}"


def pit_answer(battles: list[dict]) -> dict | None:
    """battles: pit first, then stay out, with kind already in words. Percentages only, no try counts."""
    if not battles:
        return None
    moves = " or ".join({"Pit first": "pitting first", "Stay out": "staying out"}[b["kind"]] for b in battles)
    return {"figure": " · ".join(f"{b['kind']} {pct(b['rate'])}" for b in battles),
            "sentence": f"How often {moves} won the place from a rival here."}


def replay_headline(winner: str, grid: int | None, lead_changes: int) -> str:
    start = f" from P{grid}" if grid else ""
    lead = {0: "the lead never changed hands", 1: "the lead changed once", 2: "the lead changed twice"}.get(
        lead_changes, f"the lead changed {lead_changes} times")
    return f"{winner} won{start}; {lead}."
