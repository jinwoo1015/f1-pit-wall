from __future__ import annotations

import json

import pytest

from api import data, text


def _edit(fan_hub_path, fn):
    hub = json.loads(fan_hub_path.read_text())
    fn(hub)
    fan_hub_path.write_text(json.dumps(hub))


def test_next_view(client):
    b = client.get("/api/race-weekend").json()
    assert (b["view"], b["round"], b["season"]) == ("next", 3, 2026)
    assert [(r["round"], r["run"]) for r in b["rounds"]] == [(1, True), (2, True), (3, False)]
    ps = [r["p_podium"] for r in b["podium"]["rows"]]
    assert ps == sorted(ps, reverse=True) and b["podium"]["show_win"] is True
    assert {r["team_name"] for r in b["podium"]["field"]} <= {"Mercedes", "Red Bull", "McLaren"}   # names, not ids
    assert b["hero"]["kicker"] == "Round 3 of 3, Sunday 29 March, Autodromo Nazionale di Monza"
    # ANT 50 vs VER 48: gap 2, left 25, final round
    assert b["hero"]["headline"] == "Title decider in Italian"
    assert b["hero"]["pill"] == text.title_pill("Andrea Kimi Antonelli", "Max Verstappen", 2, 25, 2026, complete=False)
    assert "form estimate" in b["footer"] and b["footer"].startswith("Built from 3 races, 2025-07-06 to the British Grand Prix")
    assert "plan" not in b and "result" not in b and b["track"]["pole_sentence"].startswith("Pole has won")


def test_model_estimate_hides_win(client, fan_hub_path):
    def edit(h):
        h["next"]["estimate_source"] = "model"
        for e in h["next"]["estimate"]:
            e["p_win"] = None
    _edit(fan_hub_path, edit)
    b = client.get("/api/race-weekend").json()
    assert b["podium"]["show_win"] is False and "form estimate" not in b["footer"]


def test_season_complete_opens_last_round(client, fan_hub_path):
    _edit(fan_hub_path, lambda h: (h.update(next=None), h["season"].update(run=3)))
    # a third run race is not needed: the last run round is 2, rounds listed run-only
    b = client.get("/api/race-weekend").json()
    assert b["view"] == "past" and b["round"] == 2 and all(r["run"] for r in b["rounds"])


def test_past_round(client):
    b = client.get("/api/race-weekend?round=1").json()
    assert b["view"] == "past" and b["replay_race_id"] == "2026_01_monza"
    assert b["hero"]["headline"] == text.past_headline("Max Verstappen", "Italian Grand Prix", 1)
    assert b["hero"]["pill"].startswith("After round 1: ")
    assert " leads " in b["hero"]["pill"] and "still to win" not in b["hero"]["pill"]
    assert b["prediction"]["cards"]["podium"] == "1 of 3"
    ver, ant = b["result"]["rows"][0], b["result"]["rows"][1]
    assert (ver["code"], ver["points"], ver["sprint_points"]) == ("VER", 25, 8)
    assert (ant["points"], ant["sprint_points"], ant["gained"], ant["tyres"]) == (18, 7, 2, "S-M-H")
    assert b["result"]["rows"][-1]["code"] == "RUS" and b["result"]["rows"][-1]["finish"] is None
    assert b["on_the_day"]["retirements"] == 1 and b["on_the_day"]["weather"] == "Dry, air 25°C"
    assert b["track"]["winners"] == [] and b["track"]["pole_sentence"] == "First race at this track"
    assert "plan" not in b and "podium" not in b


def test_past_track_history_and_plan(client):
    b = client.get("/api/race-weekend?round=2").json()
    assert [w["year"] for w in b["track"]["winners"]] == [2025]
    assert b["track"]["winners"][0]["code"] == "ANT"
    assert b["plan"]["best"]["pits"] == [20] and b["plan"]["b"]["share"] == 0.2
    assert b["plan"]["extra_stop_s"] == round(6.5)
    assert b["plan"]["extra_stop_sentence"] == "+6s is what a second pit stop costs here, so two-stoppers rarely win."
    assert b["plan"]["b"]["share_sentence"] == "The next best, fastest in 20% of races."
    assert {c["kind"] for c in b["track"]["chips"]} == {"sc", "stops", "overtaking"}


def test_next_round_param_and_404(client):
    assert client.get("/api/race-weekend?round=3").json()["view"] == "next"
    r = client.get("/api/race-weekend?round=9")
    assert r.status_code == 404 and "1, 2, 3" in r.json()["detail"]


def test_race_without_results_or_winner_is_left_out(gold_dir, monkeypatch):
    import copy
    from api import fanhub, weekend
    from toy_fanhub import toy_fan_hub
    hub = copy.deepcopy(toy_fan_hub())
    hub["results"]["2026_01_monza"] = [r for r in hub["results"]["2026_01_monza"] if r[3] != 1]
    del hub["results"]["2025_10_silverstone"]
    w = weekend.weekend(hub, 2)
    assert w["track"]["winners"] == [] and [r["round"] for r in w["rounds"] if r["run"]] == [2]
    with pytest.raises(data.NotFound):
        weekend.weekend(hub, 1)


def test_next_view_before_any_race_has_results():
    from api import weekend
    from toy_fanhub import toy_fan_hub
    hub = toy_fan_hub()
    for rid in ("2026_01_monza", "2026_02_silverstone"):
        del hub["results"][rid]
    hub["season"]["run"] = 0
    w = weekend.weekend(hub, None)
    assert w["view"] == "next" and [r["run"] for r in w["rounds"]] == [False]
    assert w["hero"]["headline"] == "The season starts in Italian" and "pill" not in w["hero"]
    assert w["podium"]["rows"]


def test_sc_chance_counts_races_with_any_safety_car():
    from api.weekend import sc_chance
    races = [{"sc": 0, "vsc": 0}, {"sc": 0, "vsc": 1}, {"sc": 2, "vsc": 0}, {"sc": 0, "vsc": 0}]
    assert sc_chance(races) == 0.5
