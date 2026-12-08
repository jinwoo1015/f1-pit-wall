# Pit Wall: F1 race strategy on a cloud data pipeline

Pit Wall is a Formula 1 dashboard built on an AWS data pipeline, using 93 races from 2023 to 2026. It:
- predicts each driver's chance of a podium before the race
- finds the best pit-stop plan for each circuit, allowing for safety cars
- replays every race lap by lap

[![Pit Wall in 20 seconds: click to play the video](docs/media/pit-wall-launch.jpg)](docs/media/pit-wall-launch.mp4)

*A 20-second tour of the dashboard (click the image to play the video).*

**Live demo:** [jinwoo1015.github.io/f1-pit-wall](https://jinwoo1015.github.io/f1-pit-wall/)

> **About the demo.** The live demo is a static snapshot of the dashboard. Every answer the API gave on
> 2026-12-08 is saved as a JSON file and served by GitHub Pages, so it needs no server and no cloud account, and it
> keeps working after the course's AWS resources are shut down. The project itself was built and run on the full
> AWS architecture below. The demo shows the same four pages, with the data frozen at that date.

## The data pipeline, end to end

Every Monday an EventBridge rule starts the pipeline as an ECS Fargate task. It pulls the new race from the APIs,
lands it in S3, rebuilds the warehouse in RDS, retrains the odds, and publishes what the app reads.

```mermaid
flowchart TB
  subgraph SRC["Sources"]
    J["Jolpica F1 API<br/>results, laps, pit stops, qualifying"]
    O["OpenF1 API<br/>tyre stints, weather, race control"]
  end

  subgraph RUN["Orchestration: every Monday, 14:00 UTC"]
    EB["EventBridge rule"] --> ECS["ECS Fargate task<br/>weekly.py, container image in ECR"]
  end

  subgraph L1["1. Ingest"]
    PULL["Incremental pull<br/>only completed rounds not yet in bronze"]
  end

  subgraph L2["2. Bronze: S3"]
    B1[("bronze/<br/>raw API JSON, append-only,<br/>source URL, licence, access time")]
    B2[("bronze_history/<br/>snapshots a pull replaced")]
  end

  subgraph L3["3. Silver: RDS MySQL"]
    S1[("16 tables in 3NF")]
    DQ[("dq_rejection<br/>rows that fail checks, by run id")]
  end

  subgraph L4["4. Gold: RDS MySQL"]
    G1[("Star schema<br/>8 dimensions, 4 facts")]
  end

  subgraph L5["5. Features and models"]
    F["Driver and team form features"]
    M1["LightGBM podium odds<br/>walk-forward, priced pre-race"]
    M2["Tyre degradation and<br/>safety-car pit-stop simulator"]
  end

  subgraph L6["6. Serving"]
    D1[("DynamoDB<br/>one item per race per lap")]
    D2[("S3 derived/<br/>odds, insights, Fan Hub JSON,<br/>run manifest")]
  end

  subgraph L7["7. App"]
    API["FastAPI"] --> WEB["React dashboard"]
    DEMO["Static demo<br/>GitHub Pages"]
  end

  J --> PULL
  O --> PULL
  ECS --> PULL
  PULL --> B1
  B1 -.->|"archive before overwrite"| B2
  PULL -->|"laps"| D1
  B1 -->|"parse"| S1
  S1 -.->|"rejected rows"| DQ
  S1 -->|"model"| G1
  G1 --> F --> M1
  G1 --> M2
  M1 --> D2
  M2 --> D2
  G1 --> API
  D1 --> API
  D2 --> API
  API -.->|"export_demo.py snapshot"| DEMO

  classDef s3 stroke:#e8a317,stroke-width:2px
  classDef rds stroke:#3b82f6,stroke-width:2px
  classDef ddb stroke:#a855f7,stroke-width:2px
  classDef aws stroke:#d50a0a,stroke-width:2px
  class B1,B2,D2 s3
  class S1,DQ,G1 rds
  class D1 ddb
  class EB,ECS aws
```

Outlines: amber is S3, blue is RDS MySQL, purple is DynamoDB, red is the AWS scheduling and compute.

What makes it more than a script:

- **Incremental.** Each run pulls only the completed rounds that are not yet in bronze. A week without a race
  exits cleanly, and a result Jolpica hasn't published yet is picked up the next week
  ([src/ingest/weekly.py](src/ingest/weekly.py)).
- **Replayable.** Bronze is append-only: a season file that a pull replaces is first archived under
  `bronze_history/`, so silver and gold can always be rebuilt from the raw archive.
- **Checked.** Rows that fail parsing or loading go to a `dq_rejection` table tagged with the run id instead of
  being dropped, and the official standings are checked against the points computed from results.
- **Observable.** Each run writes a `_run.json` manifest with step timings and row counts. A failed step stops the
  run with exit code 1, and the manifest names the step ([src/ingest/derived.py](src/ingest/derived.py)).
- **Least privilege.** The EventBridge role can only start the pipeline task, the database password comes from
  Secrets Manager, and the app's read policy covers only `derived/` ([infra/iam/](infra/iam/)).
- **No look-ahead.** The podium odds are walk-forward: each race is priced only with data from before it
  ([tests/test_no_leakage.py](tests/test_no_leakage.py)).
- **Reproducible and disposable.** The same container code runs on a laptop (`derived.py --local`), and
  [infra/teardown.py](infra/teardown.py) removes the project's AWS resources. 211 Python tests run without AWS.

On the 2026 races, which were held out for testing, the podium model scores a log loss of 0.1895. Predicting from
the starting grid alone scores 0.2269, so the model is 16.5% better ([reports/04_model_eval.md](reports/04_model_eval.md)).
Data model: [docs/data_model.md](docs/data_model.md) and [docs/dynamodb_design.md](docs/dynamodb_design.md).

### The demo compared with the full system

| | Full system | Live demo |
|---|---|---|
| Data | Refreshed every Monday by the pipeline | Snapshot from 2026-12-08 |
| Backend | FastAPI reading RDS, DynamoDB and S3 | None: saved JSON files |
| Hosting | AWS, with the app run locally | GitHub Pages |
| Pages | Race weekend, Season, Strategy, Race replay | The same four pages. The podium what-if slider only appears before an upcoming race, so the demo doesn't show it |

To rebuild the demo (needs the API running against the live data):

```bash
.venv/bin/python scripts/export_demo.py      # saves every API answer to web/demo/ (about 2,300 files, 17 MB)
npm --prefix web run build:demo              # static site in web/dist-demo/
npm --prefix web run preview -- --mode demo  # check it at http://localhost:5181
```

## Team and credits

Built by Jinwoo Choi, Eddie Huang, Obaro Erigha and Shichen Li as a team project for a cloud-native data engineering course
at the University of Chicago (fall 2026). This public copy is a cleaned snapshot of the team's private repository:
AWS account, network and secret identifiers are replaced with placeholders such as `123456789012` and
`your-f1-bucket`.

- **Data:** [Jolpica F1 API](https://github.com/jolpica/jolpica-f1) (the successor to Ergast) and
  [OpenF1](https://openf1.org/), both CC BY-NC-SA 4.0. See [docs/data_catalog.md](docs/data_catalog.md).
- **License:** code under [MIT](LICENSE); the race data in `web/demo/` and `reports/` follows the sources' CC BY-NC-SA 4.0
  terms.

## File structure

```
.
├── README.md
├── requirements.txt        # runtime + test dependencies (Python 3.12)
├── pytest.ini              # adds src/ to the import path, points pytest at tests/
├── src/
│   └── f1_ingest.py        # ingestion: Jolpica / OpenF1 -> bronze, silver (3NF), DQ log,
│                           #   DynamoDB leaderboard; optional RDS MySQL + DynamoDB load; Lambda handler
├── sql/
│   └── schema.sql          # silver-layer MySQL 8.0 schema (races-only 3NF model)
└── tests/
    └── test_f1_ingest.py   # offline tests with fixtures; optional MySQL / moto DynamoDB integration tests
```

## Usage

```
pip install -r requirements.txt
python src/f1_ingest.py --season 2024 --rounds 8 --out ./scratch   # --out defaults to ./data: that would replace
                                                                  # the multi-season silver CSVs with one race
pytest -q
```

## Multi-season modelling pipeline (2023–2026)

Bronze (`data/bronze/source=jolpica|openf1/`) is append-only: existing files are never edited. To add new races,
pull them into a scratch folder and copy the new `round=RR` folders in (`reports/DATA_FRESHNESS.md` lists what is
missing). Run in order:

```
python src/f1_ingest.py --season 2026 --rounds 19-22 --out ./scratch   # then copy scratch/bronze/.../round=RR in
python src/ingest/fetch_extras.py        # sprints, official standings, OpenF1 lap detail -> bronze (append-only)
python src/ingest/parse_bronze.py        # bronze -> data/silver/*.csv (+ data/dq/parse_bronze_*.csv)
python src/ingest/parse_extras.py        # -> data/silver_ext/*.csv; checks official standings against silver points
python src/ingest/freshness.py           # reports/DATA_FRESHNESS.md
python src/gold/build_gold.py            # data/gold/*.csv
python src/features/audit_silver.py      # reports/01_silver_audit.md
python src/features/build_features.py    # data/processed/race_driver_features.parquet
python src/models/train.py               # reports/04_model_eval.md  (train 2023-24, validate 2025, test 2026)
python src/models/predict_odds.py        # reports/05_driver_odds.csv (+ .md), walk-forward 2025-2026
python src/strategy/degradation.py       # reports/06_degradation.md
python src/strategy/pit_sim.py americas  # reports/07_strategy.md
python src/strategy/sc_sim.py            # data/processed/strategy_inputs.json
python src/strategy/wet_strategy.py      # reports/09_wet_strategy.md
python src/analytics/insights_report.py  # reports/10_insights.md + data/processed/insights/*.csv
pytest -q
```

Known gaps: `reports/BLOCKERS.md`. The 2025-only build is archived in `archive/2025_only/`.

## Pit Wall dashboard (app)

Four pages. Each section gives the plain answer first; "See the detail" opens the technical view underneath.

- **Race weekend** (default): the next race (podium chances, best plan, the track's history) or any past round
  (result, how the prediction did, what the day looked like, a link to its replay).
- **Season**: standings and title math (sprint points included), nine quick facts, teammate head-to-heads.
- **Strategy**: the best stop plan for a circuit, pit-first vs stay-out, rain risk; weather, tyres by lap, plan
  table and podium odds behind the detail.
- **Race replay**: lap-by-lap order from DynamoDB; `#replay/<race_id>` opens a given race.

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
npm --prefix web install
.venv/bin/python -m uvicorn api.main:app --app-dir src --env-file .env --port 8000   # API, reads RDS / DynamoDB / S3
npm --prefix web run dev                                                              # http://localhost:5180
```

`.env` (never committed) needs MYSQL_HOST, MYSQL_PORT, MYSQL_USER, MYSQL_PASSWORD, MYSQL_DATABASE=f1,
DYNAMO_TABLE=f1-lap-leaderboard, AWS_PROFILE, AWS_REGION, S3_BUCKET. Without the MySQL settings the API reads
`data/gold/*.csv` instead.

The race-weekend page, quick facts and plain-answer sentences come from the weekly Fan Hub file
(built by `src/serving/fan_hub.py` in the weekly pipeline). The API reads it from `FAN_HUB_URI` (an `s3://` URI or a path) if set, else
`s3://$S3_BUCKET/derived/data/processed/fan_hub.json`, else the local `data/processed/fan_hub.json`, so the app
also works offline. Podium odds fall back the same way: RDS, then `derived/reports/05_driver_odds.csv` in S3, then
the local CSV. The app role needs read access to `derived/`: `infra/iam/app-read-derived.json` (written, not yet
applied). Without `DYNAMO_TABLE` the replay page says it isn't available offline.

Endpoints: `/api/race-weekend?round=`, `/api/season/{year}`, `/api/h2h/{year}?a=&b=`, `/api/strategy/{circuit}`,
`/api/odds/{circuit}`, `/api/replay/{race_id}`, `/api/races`, `/api/circuits`. `GET /health` reports RDS, DynamoDB, S3 and the Fan Hub file separately.
Tests: `.venv/bin/pytest tests/api` (no AWS needed) and `npm --prefix web test`. Before a demo:
`.venv/bin/python scripts/check_live.py`.
