# 10 — Insights worth showing (2023–2026)

Data through **2026_22_losail** (2026-11-29); 92 races, 79 dry. 2026 is the season in progress. Freshness and sources: `reports/DATA_FRESHNESS.md`. Rebuild: `python src/analytics/insights_report.py` (tables for the app in `data/processed/insights/`). Methods are in each module's docstring; every table shows its n.

## 1. The 2026 rules spread the field out, but not at the front

Lap-normalised race pace (fuel, track evolution and circuit removed). In 2026 the median gap from the fastest to the slowest team is **3.78%** of a lap vs 1.70–1.99% in 2023–2025; the spread (std) of team pace is 1.20% vs 0.59%. Excluding the slowest team it is still 3.16%. Yet the top three teams are covered by **0.43%**, the tightest of the four seasons (0.47–0.60% before).

| season_year | races | teams | best_to_worst_pct | best_to_second_worst_pct | std_pct | top3_gap_pct |
|---|---|---|---|---|---|---|
| 2023 | 19 | 10.000 | 1.702 | 1.547 | 0.564 | 0.599 |
| 2024 | 21 | 10.000 | 1.988 | 1.784 | 0.663 | 0.467 |
| 2025 | 20 | 10.000 | 1.700 | 1.626 | 0.535 | 0.501 |
| 2026 | 19 | 11.000 | 3.776 | 3.163 | 1.205 | 0.430 |

**Straight-line speed** (OpenF1 speed trap, 90th percentile of clean laps, faster car per team): median spread from the fastest to the slowest team per race, and the median correlation between a team's top-speed deficit and its lap-time deficit.

| season_year | races | spread_kph | speed_pace_corr |
|---|---|---|---|
| 2023 | 19 | 19.00 | -0.09 |
| 2024 | 21 | 14.60 | -0.16 |
| 2025 | 20 | 17.55 | -0.12 |
| 2026 | 19 | 19.80 | 0.38 |

## 2. In-season development: who found (or lost) pace, and from when

Biggest sustained step in each team's race pace per season (permutation test over race order). Negative = faster relative to the field. 5 of 41 team-seasons have a step with p < 0.05; at that threshold about 2 would appear by chance, so read single entries with care.

| season_year | team | races | from_round | before_pct | after_pct | step_pct | p_value |
|---|---|---|---|---|---|---|---|
| 2023 | mclaren | 19 | 10 | 0.221 | -0.527 | -0.748 | 0.027 |
| 2024 | mercedes | 21 | 7 | -0.181 | -0.661 | -0.480 | 0.009 |
| 2025 | alpine | 20 | 5 | 0.173 | 0.637 | 0.464 | 0.034 |
| 2024 | aston_martin | 21 | 6 | -0.166 | 0.301 | 0.466 | 0.039 |
| 2023 | aston_martin | 19 | 5 | -0.608 | -0.041 | 0.567 | 0.013 |

## 3. Circuit archetypes: how races are won, by track

Five groups from six measured traits (Ward clustering on z-scores; the label is the group's two most distinctive traits). `overtakes_per_10` counts clean on-track passes only (no pit-cycle swaps).

| archetype_label | circuits | track_position | overtakes_per_10 | pit_loss_s | degradation | neutralisations | stops |
|---|---|---|---|---|---|---|---|
| grid matters less · overtaking-friendly | vegas | 0.45 | 11.75 | 23.87 | 0.01 | 1.50 | 1.50 |
| high tyre wear · multi-stop | bahrain, catalunya, hungaroring, interlagos, red_bull_ring | 0.78 | 4.58 | 22.88 | 0.08 | 0.93 | 2.39 |
| one-stop · few safety cars | americas, baku, imola, jeddah, marina_bay, miami, monza, shanghai, spa, suzuka, yas_marina | 0.81 | 5.63 | 23.42 | 0.03 | 0.97 | 1.42 |
| processional · low tyre wear | losail, madring, monaco | 0.88 | 2.07 | 24.43 | 0.01 | 1.25 | 2.20 |
| safety-car prone · cheap stops | albert_park, rodriguez, silverstone, villeneuve, zandvoort | 0.72 | 4.43 | 21.59 | 0.04 | 2.35 | 2.10 |

Where strategy is worth most (overtaking + tyre wear): vegas, yas_marina, bahrain, catalunya. Where the grid locks the result (track position + costly stops): madring, losail, imola, suzuka.

## 4. Teammate head-to-head without the reliability noise (2026)

Race record only where both cars were classified; pace = median gap on laps both ran clean (negative = driver a faster). Retirements after lap 1 are priced at the points of the position held.

| team | a | b | races | quali | race (both classified) | dnf_a | dnf_b | pace gap a−b (s/lap) | ± se |
|---|---|---|---|---|---|---|---|---|---|
| alpine | COL | GAS | 22 | 5–17 | 8–10 | 3 | 2 | 0.332 | 0.083 |
| aston_martin | ALO | STR | 22 | 18–2 | 3–2 | 9 | 14 | -0.130 | 0.090 |
| audi | BOR | HUL | 22 | 10–12 | 6–10 | 2 | 4 | 0.031 | 0.084 |
| cadillac | BOT | PER | 22 | 10–12 | 1–6 | 11 | 6 | 0.694 | 0.160 |
| ferrari | HAM | LEC | 22 | 9–13 | 9–9 | 1 | 3 | 0.044 | 0.078 |
| haas | BEA | OCO | 18 | 13–4 | 10–3 | 5 | 1 | -0.007 | 0.109 |
| mclaren | NOR | PIA | 22 | 15–7 | 11–5 | 4 | 3 | -0.193 | 0.099 |
| mercedes | ANT | RUS | 22 | 12–10 | 13–5 | 1 | 3 | -0.358 | 0.112 |
| rb | LIN | LAW | 19 | 9–10 | 3–11 | 4 | 1 | 0.091 | 0.131 |
| red_bull | HAD | VER | 19 | 5–13 | 0–14 | 2 | 3 | 0.525 | 0.149 |
| williams | ALB | SAI | 22 | 4–17 | 6–5 | 8 | 3 | 0.028 | 0.081 |

Retirements after lap 1 per season (cause is mostly reported as plain 'Retired' since 2024):

| season_year | retirements | points_in_hand |
|---|---|---|
| 2023 | 51 | 62 |
| 2024 | 36 | 76 |
| 2025 | 39 | 85 |
| 2026 | 82 | 159 |

| team | retirements | points_in_hand |
|---|---|---|
| mercedes | 3 | 58 |
| mclaren | 4 | 32 |
| red_bull | 4 | 25 |
| ferrari | 3 | 23 |
| rb | 4 | 14 |
| alpine | 5 | 6 |
| williams | 9 | 1 |
| audi | 4 | 0 |
| aston_martin | 23 | 0 |
| haas | 7 | 0 |
| cadillac | 16 | 0 |

## 5. Safety-car luck ledger (2026)

Seconds gained from stops made under SC/VSC minus seconds given up by stopping just before one, relative to the season's average team. Pit loss per circuit and the SC/VSC discount come from `strategy_inputs.json`.

| team | free_stops | caught_out | net_seconds | vs_field_seconds |
|---|---|---|---|---|
| cadillac | 25 | 2 | 133.6 | 40.5 |
| ferrari | 21 | 0 | 121.6 | 28.4 |
| mercedes | 25 | 6 | 118.6 | 25.5 |
| haas | 23 | 5 | 104.2 | 11.0 |
| red_bull | 24 | 8 | 91.8 | -1.3 |
| audi | 19 | 5 | 85.6 | -7.5 |
| alpine | 18 | 4 | 83.7 | -9.5 |
| mclaren | 18 | 4 | 79.4 | -13.8 |
| williams | 20 | 6 | 78.0 | -15.1 |
| aston_martin | 18 | 4 | 77.0 | -16.2 |
| rb | 15 | 6 | 51.0 | -42.1 |

Spread between the luckiest and unluckiest team: 83 s over the season; caught-out stops: 50, free stops: 226.

## 6. Saturday vs Sunday: race pace rank minus qualifying rank (2026)

Positive = the car (or driver) races better than it qualifies. Team ranks among ~11 teams, driver ranks among ~22 cars.

| team | races | mean_delta | se |
|---|---|---|---|
| ferrari | 19 | 0.58 | 0.22 |
| williams | 19 | 0.42 | 0.27 |
| audi | 19 | 0.16 | 0.23 |
| haas | 19 | 0.16 | 0.22 |
| aston_martin | 18 | 0.06 | 0.13 |
| cadillac | 18 | 0.06 | 0.10 |
| mclaren | 18 | 0.06 | 0.29 |
| red_bull | 19 | -0.11 | 0.30 |
| mercedes | 19 | -0.21 | 0.16 |
| alpine | 19 | -0.47 | 0.27 |
| rb | 19 | -0.68 | 0.25 |

Drivers with the largest gains and losses (≥ 8 races):

| driver | races | mean_delta | se |
|---|---|---|---|
| ANT | 19 | 0.79 | 0.66 |
| LEC | 18 | 0.67 | 0.46 |
| VER | 17 | 0.65 | 0.74 |
| PIA | 17 | 0.59 | 0.64 |
| NOR | 18 | -0.44 | 0.51 |
| BOT | 15 | -0.67 | 0.25 |
| RUS | 18 | -1.06 | 0.43 |
| LIN | 17 | -1.65 | 0.51 |

## 7. Sprint weekends

Grand Prix on sprint vs normal weekends (dry races). `within_circuit_diff` compares the same circuits with and without a sprint, which removes the choice of sprint venues.

| metric | normal | sprint | within_circuit_diff | within_circuit_circuits | n_sprint | n_normal |
|---|---|---|---|---|---|---|
| grid_finish_rho | 0.779 | 0.767 | -0.045 | 8 | 19 | 60 |
| passes_per_10 | 5.266 | 4.785 | -0.882 | 8 | 19 | 60 |
| mean_stops | 1.833 | 2.000 | 0.130 | 8 | 19 | 60 |
| strategies_per_car | 0.365 | 0.360 | -0.006 | 8 | 19 | 60 |
| dnf_share | 0.125 | 0.130 | 0.006 | 8 | 19 | 60 |

Does the sprint predict the Grand Prix better than the grid? In 19 dry sprint weekends the sprint order correlates with the GP result at rho = 0.69 (mean) vs 0.77 for the GP grid; the sprint is the better predictor in 3 of 19.

## Caveats

- 92 races, 3–4 per circuit; per-team and per-circuit figures carry n and standard errors for that reason.
- Lap-normalised pace keeps tyre-strategy and traffic effects; it is a race-pace measure, not car speed.
- Development steps can be circuit-fit runs rather than upgrades; the circuit is not modelled.
- Points in hand at retirement assume the car would have kept its place.
- Safety-car luck uses the median SC/VSC pit discount for every stop; real savings vary by timing.
