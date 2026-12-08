from api import text as t


def test_points_left():
    assert t.points_left(grands_prix=1, sprints=0) == 25 and t.points_left(2, 1) == 58


def test_next_headline_states():
    assert t.next_headline("Antonelli", gap=111, left=25, place="Abu Dhabi", final=True) == \
        "Antonelli is champion. Who signs off the season in Abu Dhabi?"
    assert t.next_headline("Antonelli", 111, 50, "Qatar", final=False) == "Antonelli is champion. Who wins next in Qatar?"
    assert t.next_headline("Norris", 10, 25, "Abu Dhabi", final=True) == "Title decider in Abu Dhabi"
    assert t.next_headline("Norris", 10, 50, "Qatar", final=False) == "Norris leads into Qatar"


def test_title_pill_states():
    assert t.title_pill("Andrea Kimi Antonelli", "Max Verstappen", 111, 25, 2026, complete=False) == \
        "Andrea Kimi Antonelli has the title: 111 points clear with 25 left"
    assert t.title_pill("Lando Norris", "Oscar Piastri", 10, 25, 2025, complete=False) == \
        "Lando Norris leads Oscar Piastri by 10 points with 25 still to win"
    assert t.title_pill("Lando Norris", "Oscar Piastri", 2, 0, 2025, complete=True) == \
        "Lando Norris won the 2025 title by 2 points"


def test_points_sentence_states():
    assert t.points_sentence("Lando Norris", "Oscar Piastri", 10, False, "drivers") == "Lando Norris leads Oscar Piastri by 10 points"
    assert t.points_sentence("Max Verstappen", "Sergio Pérez", 290, True, "drivers") == "Max Verstappen beat Sergio Pérez by 290 points"
    assert t.points_sentence("Red Bull", None, 0, False, "constructors") == "Red Bull leads the constructors' standings."


def test_strategy_sentences():
    assert t.weather_sentence([22.0, 30.4], 3, 0, 2) == "Track 22 to 30°C; 3 safety cars and 0 VSCs in 2 races."
    assert t.weather_sentence(None, 1, 1, 1) == "1 safety car and 1 VSC in 1 race."
    assert t.start_tyre("MEDIUM") == "Most cars start on mediums."
    assert t.best_stops_sentence("1-stop", 1.25) == "One stop gained the most places here, +1.2 a race."
    assert t.best_stops_sentence("2-stop", -0.1) == "No plan gained places here; two stops lost the fewest (−0.1 a race)."
    assert t.ci_range(0.0, 0.0, 1) == "small sample" and t.ci_range(0.3, 0.8, 10) == "30%–80%"
    battles = [{"kind": "Pit first", "attempts": 1, "successes": 0, "rate": 0.0},
               {"kind": "Stay out", "attempts": 11, "successes": 3, "rate": 0.273}]
    assert t.pit_answer(battles) == {"figure": "Pit first 0% · Stay out 27%",
                                     "sentence": "How often pitting first or staying out won the place from a rival here."}
    assert t.pit_answer(battles[1:])["sentence"] == "How often staying out won the place from a rival here." and t.pit_answer([]) is None


def test_season_headline_states():
    assert t.season_headline("Lando Norris", "Oscar Piastri", 10, 25, 2025, complete=False) == \
        "Lando Norris leads Oscar Piastri by 10 points"
    assert t.season_headline("Andrea Kimi Antonelli", "Max Verstappen", 111, 25, 2026, complete=False) == \
        "Andrea Kimi Antonelli is champion"
    assert t.season_headline("Lando Norris", "Oscar Piastri", 2, 0, 2025, complete=True) == "Lando Norris won the 2025 title"


def test_past_headline():
    assert t.past_headline("Andrea Kimi Antonelli", "Monaco Grand Prix", 1) == \
        "Andrea Kimi Antonelli wins the Monaco Grand Prix from pole"
    assert t.past_headline("Max Verstappen", "Mexico City Grand Prix", 5) == \
        "Max Verstappen wins the Mexico City Grand Prix from P5"


def test_pole_sentence():
    assert t.pole_sentence(0, 0) == "First race at this track"
    assert t.pole_sentence(3, 3) == "Pole has won every race here"
    assert t.pole_sentence(3, 3, so_far=True) == "Pole has won every race here so far"
    assert t.pole_sentence(2, 4) == "Pole has won 2 of the 4 races here"


def test_chips():
    assert t.stops_chip(1.55) == "Usually a one-stop race"
    assert t.stops_chip(2.1) == "Usually a two-stop race"
    assert t.stops_chip(2.6) == "Lots of pit stops"
    assert t.overtaking_chip(0.4) == "Hard to overtake" and t.overtaking_chip(8.0) == "Good for overtaking"
    assert t.sc_chip(0.33) == "33% chance of a safety car"


def test_prediction_cards():
    tips = {"ANT": 0.84, "HAM": 0.60, "VER": 0.50, "LEC": 0.45, "RUS": 0.36, "HAD": 0.07}
    finish = {"ANT": 1, "HAM": 2, "HAD": 3, "LEC": 8, "RUS": 4, "VER": None}
    c = t.prediction_cards(tips, finish, names={k: k for k in tips})
    assert c["podium"] == "2 of 3"
    assert c["surprise"] == "HAD tipped 6th, finished P3"
    assert c["miss"] == "VER tipped 3rd, didn't finish"


def test_prediction_cards_no_miss_when_small_drops():
    c = t.prediction_cards({"A": .9, "B": .8, "C": .7}, {"A": 2, "B": 1, "C": 3}, names={"A": "A", "B": "B", "C": "C"})
    assert c["miss"] is None


def test_prediction_cards_drop_over_two_is_a_miss():
    c = t.prediction_cards({"A": .9, "B": .8, "C": .7, "D": .6}, {"A": 5, "B": 1, "C": 2, "D": 3},
                           names={k: k for k in "ABCD"})
    assert c["miss"] == "A tipped 1st, finished P5"


def test_parse_plan():
    p = t.parse_plan("1-stop M-H (pit 25)", laps=58)
    assert p == {"stops": 1, "compounds": ["M", "H"], "pits": [25], "stints": [["M", 1, 25], ["H", 26, 58]]}
    p = t.parse_plan("2-stop M-H-H (pit 15, 35)", laps=52)
    assert p["pits"] == [15, 35] and p["stints"] == [["M", 1, 15], ["H", 16, 35], ["H", 36, 52]]
    assert t.plan_sentence(t.parse_plan("1-stop M-H (pit 25)", 58)) == \
        "Start on Mediums, stop once around lap 25, then Hards to the end."
    assert t.plan_sentence(t.parse_plan("2-stop M-H-H (pit 15, 35)", 52)) == \
        "Start on Mediums, stop twice around laps 15 and 35, then Hards to the end."
    assert t.plan_b_title(t.parse_plan("1-stop H-M (pit 33)", 58)) == "Plan B: Hards first, stop around lap 33"


def test_pct_and_ordinal():
    assert t.pct(0.333) == "33%" and t.ordinal(1) == "1st" and t.ordinal(2) == "2nd" and t.ordinal(11) == "11th"
    assert t.ordinal(23) == "23rd" and t.ordinal(12) == "12th"


def test_replay_headline():
    assert t.replay_headline("VER", 2, 1) == "VER won from P2; the lead changed once."
    assert t.replay_headline("PIA", None, 0) == "PIA won; the lead never changed hands."
    assert t.replay_headline("NOR", 1, 3) == "NOR won from P1; the lead changed 3 times."
