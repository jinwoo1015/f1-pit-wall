# Strategy analytics for the dashboard — methods, findings and integration notes (2023–2026)

Owner of these modules: data modeling (Obaro). The dashboard itself belongs to the app owner; these are
UI-independent functions it can call. Each one takes gold tables (DataFrames) and returns a DataFrame or dict, so
it works the same in Streamlit, Dash or FastAPI. Logic tests: `tests/test_analytics.py`.

Each feature answers a question from Part A for one of its three audiences: team strategists, broadcasters, and
fantasy / prediction players.

## Integration quick start
```python
from serving.warehouse import tables            # gold from RDS when MYSQL_HOST / DB_SECRET_ID is set, else data/gold/*.csv
from analytics import strategy_explorer, undercut, value
from strategy import sc_sim
from models import what_if

g = tables("fact_race_result", "dim_strategy", "dim_status", "dim_race", "dim_circuit", "fact_lap", "fact_pit_stop")
rows = strategy_explorer.explorer_rows(g)                       # cache this: one pass over the facts
strategy_explorer.explore(rows, circuit_key, grid_from=1, grid_to=10, group_by="stops")   # "signature" | "start"

d = sc_sim.load_inputs()                                        # data/processed/strategy_inputs.json
p = sc_sim.params_from(d, "bahrain")
plans, facts = sc_sim.simulate(p, d["hazard"], d["pit_loss_ratio"], circuit_key, n=1000)
plans, facts = sc_sim.simulate(..., forced=("SC", 19))          # "a safety car is out on lap 19"
sc_sim.pit_now_or_stay(p, d["pit_loss_ratio"], lap=19, kind="SC", compound="MEDIUM", tyre_age=18)

what_if.what_if("2026_18_americas", "hamilton", new_slot=15)    # whole field re-priced
what_if.calibration("podium")                                   # predicted vs observed, for a trust chart

undercut.success_rates(undercut.battles(g), by_circuit=True)

times = value.finish_times(g["fact_lap"], g["fact_race_result"], g["dim_race"])   # cache this
value.places_for_seconds(times, position=5, seconds=6.0, circuit_key=circuit_key)
```
Build order: `src/gold/build_gold.py` → `src/strategy/degradation.py` → `src/strategy/sc_sim.py` (writes
`data/processed/strategy_inputs.json`); the what-if also needs `src/features/build_features.py`,
`src/models/train.py` and `src/models/predict_odds.py` to have run. Runtime: everything above returns in well under a
second except `simulate` (~1 s for 1,000 races) and the first `what_if` per race (~0.2 s to fit the model).
Suggested UI controls are described per feature below.

## 1. Strategy Explorer (per circuit) — `src/analytics/strategy_explorer.py`
**Question:** which tyre strategies gained places at *this* circuit, from *this* part of the grid?
- Raw podium rate by strategy mostly measures where those cars started. Across all dry races, H-M has one of the
  lowest podium rates (5%, n = 83) yet gains almost a place on its expected finish (+0.9), as much as any common
  strategy, because it is a recovery plan for cars starting around P14.
- So each finish is compared with the finish **expected from that grid slot at this circuit**, blended with the
  all-circuit pattern (3 races' weight) because each circuit has only 3–4 races.
- Retirements are excluded: a crash on lap 5 makes any plan look like "no stop", which would blame the strategy.
  Wet and red-flag races are excluded by default (`include_wet` / `include_red` arguments; suggested UI: two toggles).
- Group by stop count (default; most robust per circuit), exact tyre sequence, or starting tyre. Every row shows n;
  groups under 5 cars are flagged `low_n` (suggested UI: grey them out).

## 2. Safety-car strategy — `src/strategy/sc_sim.py`
**Question:** 1-stop or 2-stop here, once you allow for safety cars, and what do I do when one comes out?
- **A third of all pit stops (34% of 3,459) were made under an SC or VSC.** The original pit simulator ignored this.
- Measured cost of a stop with both the in-lap and out-lap neutralised: **72% of a green stop under SC, 76% under
  VSC**. A stop that is only half under a VSC costs at least a full green stop.
- How often: SC/VSC deployments per circuit (dry races), shrunk towards the all-circuit rate. When and how long:
  drawn from every deployment 2023–2026. 1,000–2,000 simulated races; every plan faces the same safety cars.
- Teams follow their plan but pit on the first SC/VSC lap within 8 laps before or 4 after a planned stop.
- **"A safety car is out now"** (`forced=("SC" | "VSC", lap)`; suggested UI: a toggle plus a lap slider) forces a
  deployment on that lap and re-runs the odds. Example, Bahrain:
  2-stop is fastest in 30% of races before the start; with an SC on lap 19 that becomes 89%.
- **Pit now or stay out?** For a car on a given tyre and age under SC/VSC: pit now (cheap stop, then best finish)
  vs stay out (finish on these tyres if legal, or a green stop later). The answer is in seconds and in places and
  points (feature 5).

## 3. Podium odds what-if — `src/models/what_if.py`
**Question (fantasy / prediction players):** how would a driver's podium chance change from a different grid slot?
- Uses the model selected in `reports/04_model_eval.md` (LightGBM with Platt calibration), retrained on races strictly before the chosen
  race, so no information from the race itself is used. The "actual grid" column reproduces the published odds in
  `reports/05_driver_odds.csv` exactly.
- Moving one driver shifts the cars in between; all grid-dependent features are recomputed for the whole field and
  probabilities are re-normalised (3 podium places per race).
- **Trust chart:** predicted vs observed podium rate for every 2025–2026 race priced before it happened. Examples:
  predicted 58% → happened 57%; predicted 73% → happened 74%. The top bin is overconfident: predicted about 93% →
  happened 73%, on only 11 cars.

## 4. Undercut vs overcut — `src/analytics/undercut.py`
**Question (Part A Q3):** when two cars fight for a place through the stops, does pitting first or later win?
- Battle: adjacent cars within 3 s on the lap before the first stop, the other pitting within 5 laps. The car behind
  pitting first = undercut; staying out longer = overcut. Success = ahead 2 laps after the second stop. Battles with
  an SC, VSC or red flag in between, wet races and lap-1 stops are excluded.
- **Overall: undercut 50% success (216 attempts) vs overcut 22% (223).** It varies by circuit: Bahrain undercut
  67% / overcut 18%; Losail is the one track where the overcut usually works (64%, 14 attempts), then Las Vegas (38%). `success_rates` returns 95% intervals; suggested UI:
  a minimum-attempts filter.

## 5. Seconds → places → points — `src/analytics/value.py`
**Question:** what is a strategy's time gain worth?
- For each dry race at the circuit, take the car in position p and count cars that finished within the time gain
  ahead of it (or behind, for a loss). Points = the change on the 25-18-15-12-10-8-6-4-2-1 scale. Only lead-lap cars
  with every lap timed are used, so gaps are real; thin circuits fall back to all circuits and say so.
- Example, P5 with a 5 s swing: about +1.0 place / +2.3 points gained at Monaco, but only +0.3 / +0.7 at Bahrain.
  Losing 5 s costs about −1.3 places / −2.7 points at both.
- Suggested UI: put it next to every seconds figure, e.g. the gap between the best two plans and the pit-now saving.

## Data fix found while building this
Three 2026 red flags (Monaco, Zandvoort, Monza) were published by OpenF1 only as message text ("RED FLAG - RACE
SUSPENDED") with no flag field, so they were missed and their red-flag tyre swaps looked like extra pit stops.
`parse_bronze.is_red_flag` now reads the text too (stewards' "red flag infringement" notes excluded); silver, gold,
degradation and the strategy reports were rebuilt. The model features changed only by floating-point rounding
(< 1e-13), so the models were not retrained then. They have since been retrained on 92 races with sprint points
in the standings features (`reports/04_model_eval.md`).

## Limits to state in the presentation
- 92 races in total (79 dry) and 3–4 per circuit: per-circuit numbers are indicative, which is why every result carries n and
  intervals and blends thin circuits with the overall pattern.
- The strategy simulator models tyre degradation and pit losses, not traffic, track position or tyre warm-up.
- Odds and strategies are for dry races; wet-race strategy is the separate crossover model (`reports/09_wet_strategy.md`).
