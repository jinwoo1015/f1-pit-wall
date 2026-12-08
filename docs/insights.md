# Insight analytics — methods, demo path and what comes next (2023–2026)

Owner: data modeling (Obaro). UI-independent like `docs/dashboard_features.md`: each module takes gold tables
(`serving.warehouse.tables`, so RDS or CSV) and returns DataFrames. Results and numbers: `reports/10_insights.md`
(rebuilt by `python src/analytics/insights_report.py`, which also writes app-ready CSVs to
`data/processed/insights/`). Tests: `tests/test_insights.py`.

## The shared measure: lap-normalised pace (`src/analytics/pace.py`)
Every clean lap divided by the field's median clean lap *on the same lap of the same race*. Fuel burn, track
evolution and the circuit cancel, so 2023 and 2026, or Monaco and Monza, sit on one scale. Clean = green, no in/out
lap, not lap 1, slicks, dry race, within 107% of the race's fast laps. It still contains tyre-strategy and
traffic effects, so it is race pace, not pure car speed.

## Modules
| Module | Question | Demo hook |
|---|---|---|
| `era.py` | Did the 2026 rules bunch the field? Which teams found pace mid-season, and from which round? | Field-spread bars by season; team pace line with the detected step marked |
| `archetypes.py` | How are races won at each circuit: grid, tyres, overtaking, safety cars? | Circuit map coloured by archetype; "strategy freedom vs position lock" scatter |
| `teammates.py` | Who really beat their teammate once breakdowns are removed? What did retirements cost? | Teammate cards: quali, race (both classified), pace gap on shared laps |
| `sc_luck.py` | Who got cheap stops from safety cars, and who had just pitted? | Season ledger in seconds vs the field |
| `racecraft.py` | Which cars and drivers race better than they qualify? | Diverging bar, Saturday rank minus Sunday rank |
| `sprint.py` | Do sprint weekends change the Grand Prix? Does the sprint predict it better than the grid? | Paired within-circuit comparison table |

Suggested app wiring (app owner's call): one "Insights" page with a season selector; each module's CSV in
`data/processed/insights/` is already shaped for one chart. Show n / standard errors next to every number.

## Data added for these (`src/ingest/fetch_extras.py`, `src/ingest/parse_extras.py`)
- Sprint results (Jolpica `/{season}/{round}/sprint/`), official driver and constructor standings, and OpenF1
  `laps` (sector times, intermediate and speed-trap speeds) for every race 2023–2026.
- Bronze stays append-only: an existing file is never overwritten; the season-level standings snapshot is moved to
  `data/bronze_history/retrieved=<date>/` before a refresh.
- `data/silver_ext/points_check.csv` reconciles official standings with silver race points + sprint points. It
  matched exactly for every driver and constructor in all four seasons, which validates both the results ingestion
  and the sprint parse.

### Promoting the extension tables into the relational model
Kept in `data/silver_ext/` for now so the open pull requests touching `sql/schema.sql` and `f1_ingest.TABLES` do
not conflict. To promote (one small PR once those are merged):
- `sprint_result` (PK `race_id, driver_id`; FKs to `race`, `driver`, `constructor`), same shape as `result`.
- `lap_detail`: add `sector_1_ms … speed_trap_kph` as nullable columns on `lap` rather than a new table (same grain).
- `race.has_sprint` (BOOLEAN) from `race_weekend`; `standings_official` stays a validation artefact, not a table.
- Then add them to `f1_ingest.TABLES` and the live pull (`OPENF1_ENDPOINTS += ("laps",)`, a Jolpica sprint call on
  sprint weekends) so the Lambda path and the batch path stay identical.

## Proposed next (not built in this pass)
Ranked by value for the demo and the graded criteria, lowest risk first.
1. **Promote the extension tables** (above). Touches the relational-model criterion directly.
2. **Energy-limited straights (2026).** The speed-trap / lap-time correlation flipped from negative (2023–2025:
   fast cars were slower on the straights, i.e. downforce won) to positive in 2026. With OpenF1 `car_data` for a few
   2026 races, speed traces along the main straight would show whether cars "clip" (lose speed before the braking
   point). Pull 3–4 races only, behind a `--telemetry` flag in `fetch_extras.py`; full seasons are tens of
   millions of rows.
3. **Circuit-adjusted development steps.** Fit team pace as team×season + circuit-fit terms (team affinity for an
   archetype from section 3), then run the step detector on the residual, so a run of suitable tracks is not read
   as an upgrade.
4. **Weather-transition skill.** For every slick→intermediate (and back) change in `stint`, the lap gained or lost
   vs cars that changed one lap earlier/later. Extends `reports/09_wet_strategy.md` from a crossover rule to a
   per-team decision score. Few events (about 3 wet races a season), so report as cases rather than rankings.
5. **Penalty ledger.** Race-control messages carry time penalties as text ("5 SECOND TIME PENALTY FOR CAR 44");
   a regex parser would give a per-driver penalty count and seconds, a small governance/data-quality story too.

## Caveats to say out loud in the demo
- 92 races, 3–4 per circuit, 19 sprint weekends in dry conditions: every table carries n.
- The development-step test finds 5 of 41 team-seasons at p < 0.05 where about 2 would be expected by chance; the
  ones that match known upgrade timing (McLaren 2023 from round 10, Mercedes 2024 from round 7) are the story,
  not the ranking.
- "Points in hand at retirement" assumes the car would have held its place; most 2024+ retirements are reported
  only as "Retired", so cause is not separated.
