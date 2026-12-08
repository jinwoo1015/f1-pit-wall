# Non-relational store — DynamoDB lap leaderboard

Owner: data modeling. Writer: `src/f1_ingest.py` (`build_leaderboard`, `load_dynamodb`). Reader: `src/serving/leaderboard.py`
(used by the Streamlit app). Tests: `tests/test_f1_ingest.py::test_leaderboard_items`,
`tests/test_f1_ingest.py::test_load_dynamodb_with_moto`, `tests/test_leaderboard.py`.

## Access pattern it serves

**"Show the running order of race R after lap N"**: the app's lap-by-lap leaderboard (race replay slider). For each
car: position, driver, team, gap to the leader, interval to the car ahead, tyre compound, tyre age and whether it
pitted on that lap. The app asks for this once per slider step, so it must be a fast, cheap, single-key read.

| Read | DynamoDB call | Cost |
|---|---|---|
| Running order after lap N | `GetItem(race_id, lap_number)` | 1 item, ~3 KB → 0.5 RCU (eventually consistent) |
| Latest lap of a race | `Query(race_id)` sort descending, `Limit 1` | 1 item |
| Laps N..M (replay) | `Query(race_id, lap_number BETWEEN N AND M)` | one request per ~1 MB page |

## Why not the relational model for this

In MySQL the same screen is a multi-table computation on every request:

```sql
-- running order after lap :n of race :race_id, computed from silver
WITH cum AS (
    SELECT l.result_id, l.lap_number, l.position, l.is_pit_in,
           SUM(l.lap_time_ms) OVER (PARTITION BY l.result_id ORDER BY l.lap_number) AS cum_ms
    FROM lap l JOIN result r ON r.result_id = l.result_id
    WHERE r.race_id = :race_id AND l.lap_number <= :n
)
SELECT c.position, d.driver_code, k.constructor_name,
       c.cum_ms - MIN(c.cum_ms) OVER ()                                AS gap_ms,
       c.cum_ms - LAG(c.cum_ms) OVER (ORDER BY c.position)             AS interval_ms,
       tc.compound_name, s.tyre_age_start + (:n - s.lap_start) + 1     AS tyre_age,
       c.is_pit_in                                                     AS pitted
FROM cum c
JOIN result r        ON r.result_id = c.result_id
JOIN driver d        ON d.driver_id = r.driver_id
JOIN constructor k   ON k.constructor_id = r.constructor_id
LEFT JOIN stint s    ON s.result_id = c.result_id AND :n BETWEEN s.lap_start AND s.lap_end
LEFT JOIN tire_compound tc ON tc.compound_id = s.compound_id
WHERE c.lap_number = :n
ORDER BY c.position;
```

That is five joins plus two window functions, and the running sum re-reads every earlier lap of every driver: lap 60
of a 20-car race scans ~1,200 lap rows to return 20. A replay slider repeats it for every step. The answer for a
finished lap never changes, so recomputing it is wasted work. It is a classic **read-heavy, write-once, key-addressed**
access pattern: precompute the whole answer once at ingest and store it under its key.

Why a key-value store (DynamoDB) rather than the other options:
- **Document store (MongoDB Atlas):** would also work (one document per lap), but adds a second vendor and a network
  path out of AWS. DynamoDB is AWS-native, uses the same IAM roles as the rest of the stack, and needs no cluster.
- **Graph (Neo4j):** the data has no traversal pattern; the leaderboard is a lookup, not a path query.
- **More MySQL (a precomputed leaderboard table):** possible, but it puts the app's highest-frequency reads on the same
  small RDS instance as the analytical queries. DynamoDB scales reads independently and costs nothing when idle
  (on-demand).

## Key and item design

| Attribute | Type | Role |
|---|---|---|
| `race_id` | S | **Partition key**, e.g. `2024_08_monaco` (same business key as silver and `dim_race`) |
| `lap_number` | N | **Sort key**: lap order, so "latest" and lap ranges are key queries |
| `positions` | L of M | Running order: `{pos, driver, team, gap_ms, interval_ms, compound, tyre_age, pitted}` per car |
| `updated_at` | S | ISO-8601 UTC time the item was written |

- **Denormalized on purpose:** driver code and team name are copied into each item so a read needs no joins. They
  change at most once a season and items are rewritten whenever a race is re-pulled.
- **Item size (measured on real races):** median 2.9 KB, max 3.2 KB, against the 400 KB DynamoDB limit and under the
  4 KB read unit. That works out to one strongly consistent read unit per lap view (0.5 eventually consistent).
- **Volume:** 2023–2026 = 88 races, 5,292 items, ~16 MB. Partitions are small (one race ≈ 50–78 items), so no hot
  partition.
- **Idempotent writes:** `batch_writer(overwrite_by_pkeys=["race_id", "lap_number"])`; re-running a race overwrites
  its items.
- **No GSI.** The list of races comes from RDS (`dim_race`), which the app already queries, so DynamoDB never needs a
  scan.
- **Numbers:** written as Python `int`s, never floats (DynamoDB rejects floats). The reader converts DynamoDB's
  `Decimal` back to `int`.

## Operations

- **Capacity mode:** on-demand (pay per request, zero when idle). Tagged `project=race-strategy` for the teardown
  script.
- **Access control:** the ingest role may `BatchWriteItem` / `PutItem` on this table only; the app role may only
  `GetItem` / `Query` it. No scans are granted.
- **Freshness:** written by the same ingest run that loads silver, once per race weekend. Laps are replays of finished
  races, not live timing (OpenF1 live data needs a paid tier).
- **Sensitivity:** driver codes and team names only (public-figure data); no dates of birth.
