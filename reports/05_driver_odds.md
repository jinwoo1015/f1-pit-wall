# 05 — Driver Odds (2025–2026, walk-forward)

CSV: `reports/05_driver_odds.csv` — 963 driver-race rows: 2025 rounds 1–24 (validation season) and 2026 rounds 1–22 (test season; later 2026 rounds have no grid yet).
Each race is predicted by a model trained only on races before it (expanding window from 2023); odds are fair decimal odds `1/p` (p clipped to [0.001, 0.999]). Model: podium `lightgbm/platt+race_norm` {"num_leaves": 4, "n_estimators": 150, "min_child_samples": 40}, points `lightgbm/race_norm` {"num_leaves": 15, "n_estimators": 150, "min_child_samples": 20} (selected on 2025 in `04_model_eval.md`).

## Out-of-sample quality of the published probabilities
| season | target | model | log_loss | brier | ece | mean_p | base_rate | n |
|---|---|---|---|---|---|---|---|---|
| 2025 | podium | lightgbm/platt+race_norm | 0.1975 | 0.0576 | 0.0383 | 0.1503 | 0.1503 | 479 |
| 2025 | podium | grid_only (walk-forward) | 0.2037 | 0.0596 | 0.0287 | 0.1503 | 0.1503 | 479 |
| 2025 | points_finish | lightgbm/race_norm | 0.4997 | 0.1635 | 0.0436 | 0.5011 | 0.5010 | 479 |
| 2025 | points_finish | grid_only (walk-forward) | 0.5005 | 0.1634 | 0.0449 | 0.5010 | 0.5010 | 479 |
| 2026 | podium | lightgbm/platt+race_norm | 0.1980 | 0.0631 | 0.0160 | 0.1364 | 0.1364 | 484 |
| 2026 | podium | grid_only (walk-forward) | 0.2180 | 0.0652 | 0.0320 | 0.1398 | 0.1364 | 484 |
| 2026 | points_finish | lightgbm/race_norm | 0.4662 | 0.1501 | 0.0348 | 0.4547 | 0.4545 | 484 |
| 2026 | points_finish | grid_only (walk-forward) | 0.5118 | 0.1659 | 0.0269 | 0.4702 | 0.4545 | 484 |

- Podium favourite (highest p) finished on the podium in 85% of priced races.
- Per-race probability sums: podium 3.00–3.01 (target 3), points 10.00–10.04 (target 10; can exceed 10 slightly because P(points) is floored at P(podium) for coherence).
- Note: the walk-forward model for 2026 also learns from earlier 2026 races, so it adapts to the new regulations faster than the frozen 2023–2024 model scored in `04_model_eval.md`.
- Wet races are priced like any other. The model uses no wet-weather features (`is_wet_race` and driver wet skill gave no log-loss lift in `04_model_eval.md`), so the odds need no rain forecast and use only information available before lights out.

## Example — 2026 round 22 (Qatar Grand Prix), top 10 by podium probability
| driver_name | constructor_id | grid | quali_position | p_podium | odds_podium | p_points_finish | odds_points_finish | actual_finish_position |
|---|---|---|---|---|---|---|---|---|
| Andrea Kimi Antonelli | mercedes | 2 | 2 | 0.5862 | 1.7100 | 0.9063 | 1.1000 | 1 |
| Lando Norris | mclaren | 3 | 3 | 0.5229 | 1.9100 | 0.8971 | 1.1100 | 5 |
| George Russell | mercedes | 1 | 1 | 0.4242 | 2.3600 | 0.8553 | 1.1700 | 2 |
| Max Verstappen | red_bull | 6 | 6 | 0.4224 | 2.3700 | 0.8949 | 1.1200 | 4 |
| Oscar Piastri | mclaren | 4 | 4 | 0.3795 | 2.6400 | 0.8187 | 1.2200 | 3 |
| Isack Hadjar | red_bull | 5 | 5 | 0.3271 | 3.0600 | 0.7754 | 1.2900 | 8 |
| Charles Leclerc | ferrari | 7 | 7 | 0.1126 | 8.8800 | 0.8669 | 1.1500 | 7 |
| Lewis Hamilton | ferrari | 9 | 9 | 0.0967 | 10.3400 | 0.8509 | 1.1800 | 6 |
| Arvid Lindblad | rb | 8 | 8 | 0.0155 | 64.5200 | 0.6236 | 1.6000 | 22 |
| Liam Lawson | rb | 10 | 10 | 0.0127 | 78.7400 | 0.6361 | 1.5700 | 9 |
