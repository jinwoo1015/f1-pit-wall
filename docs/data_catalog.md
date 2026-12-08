# Data catalog and classification — Race Strategy Analyzer

Owner, source, licence, sensitivity, retention and personal-data handling for every dataset and store, plus the
refresh policy and access controls. Column-level detail is in the [data model](data_model.md) (section 4, data
dictionary); the non-relational design is in [dynamodb_design.md](dynamodb_design.md). State as of 2026-12-03,
AWS account 123456789012, region us-east-1.

**Data owner:** Obaro Erigha (data modeling) for the sources, bronze, silver, gold, the DynamoDB leaderboard and the
ingest pipeline. **Application owner** (Streamlit app and its ECS service): to be assigned. AWS account administration
is shared by the team.

## 1. Sources

| | Jolpica F1 API | OpenF1 API |
|---|---|---|
| What we take | Calendar, results, qualifying, laps, pit stops, sprints, standings, status list | Sessions, drivers, stints, pit lane times, weather, race control, lap detail (sectors, speed traps) |
| Endpoint | `https://api.jolpi.ca/ergast/f1` | `https://api.openf1.org/v1` (historical, no authentication) |
| Data licence | CC BY-NC-SA 4.0 ([TERMS.md](https://github.com/jolpica/jolpica-f1/blob/main/TERMS.md)) | Site licensed CC BY-NC-SA 4.0; data "intended solely for non-commercial analysis and fan engagement" ([openf1.org](https://openf1.org/)) |
| Permitted use | Free for non-commercial use; commercial use needs the maintainers' agreement | Educational, research, personal learning and non-commercial fan projects; other uses need the maintainers' agreement |
| Rate limits (we enforce below them in `f1_ingest.RateLimiter`) | 4 requests/s burst, 500/hour sustained; a custom User-Agent is required | Free tier: 3 requests/s, 30/minute |
| Coverage held | 2023–2026, 22 of 23 rounds of 2026 | 2023–2026 (OpenF1 starts in 2023) |
| Access date | Recorded per file in `_meta.accessed_at`; summary in [DATA_FRESHNESS.md](../reports/DATA_FRESHNESS.md) | Same |
| Reliability | Volunteer-run, no uptime or correctness guarantee | Community-run, unofficial |

**Our use complies:** this is a non-commercial project. We credit both sources in the app and in this repository
(CC BY-NC-SA requires attribution), and any data we pass on, such as the demo snapshot in `web/demo/`, stays
under CC BY-NC-SA 4.0 (ShareAlike). Neither project, nor ours, is affiliated with Formula 1, the FIA or Formula One
Management; F1 and FORMULA ONE are trademarks of Formula One Licensing B.V.

## 2. Datasets and stores

Sensitivity scale (as in the data model): **Public** · **Personal — public figure** · **Personal — minimise** ·
**Internal** · **Secret**.

| Dataset | Store | Produced by | Sensitivity | Retention | Encryption at rest |
|---|---|---|---|---|---|
| Bronze: raw API responses, unchanged, with `_meta` (source URL, licence, access time) | S3 `your-f1-bucket/bronze/` (2,050 files, 75 MB) | `f1_ingest.py`, `fetch_extras.py`, `weekly.py` | Personal — public figure (driver names, birth dates as published) | Append-only for the life of the project; deleted by `infra/teardown.py` when the project is retired | S3 default encryption (SSE-S3) |
| Bronze history: season-level snapshots replaced by a newer pull | S3 `…/bronze_history/retrieved=<date>/` | `weekly.py` (archives before each pull) | As bronze | As bronze | SSE-S3 |
| Silver: 3NF, 16 tables | RDS MySQL 8.4 `final-project-rds`, database `f1` | `backfill_rds.py` (from bronze) | Public / Personal — public figure; `driver.date_of_birth` Personal — minimise | Rebuilt weekly from bronze; deleted at teardown | RDS storage encrypted (KMS) |
| Gold: star schema, 8 dimensions + 4 facts | RDS, database `f1` | `backfill_rds.py` via `build_gold.py` | Public / Personal — public figure; **no date of birth** | Rebuilt weekly; deleted at teardown | RDS storage encrypted |
| Derived data the app reads: extension tables (sprints, official standings), insight tables, simulator inputs, walk-forward podium odds, Fan Hub payload (`fan_hub.json`), run manifest (`_run.json`) | S3 `…/derived/` (paths mirror the repo: `data/processed/…`, `data/silver_ext/…`, `reports/05_driver_odds.csv`) | `derived.py`, run by `weekly.py` after the RDS rebuild | Public / Personal — public figure (driver codes and names); no date of birth | Overwritten each refresh; rebuildable from bronze; deleted at teardown | SSE-S3 |
| Data-quality log: rejected rows with rule and run id | RDS table `dq_rejection` | Every load (parse and loader rules) | Internal (copies of raw rows) | Kept per run for the life of the project | RDS storage encrypted |
| Lap leaderboard: running order per race lap | DynamoDB `f1-lap-leaderboard` (5,541 items) | `load_leaderboard.py`, `weekly.py` | Personal — public figure (driver codes); no date of birth | Overwritten per race lap; rebuildable from silver, so no point-in-time recovery; deleted at teardown | DynamoDB default encryption |
| Database backups | RDS automated backups | AWS | As silver | 1 day | Encrypted with the instance |
| Pipeline and app logs | CloudWatch `/ecs/race-strategy-pipeline`, `/ecs/race-strategy-app` | ECS tasks | Internal (no credentials or row data logged) | 14 days (pipeline), 7 days (app) | CloudWatch default |
| Container images | ECR `race-strategy-pipeline` (immutable tags), `race-strategy-app` | Docker builds | Internal (code only, no data or secrets) | Until teardown | AES-256; scanned on push |
| Database credentials | Secrets Manager, RDS-managed secret `rds!db-0b47…` | RDS | **Secret** | Rotated by RDS | KMS key |
| Local working copies | `data/` on team laptops (git-ignored, never committed) | Local runs | As the stores above | Deleted when the project is retired | Device encryption |

## 3. Refresh policy

- **Weekly, automatic.** EventBridge rule `race-strategy-weekly-refresh` starts the pipeline task every Monday at
  14:00 UTC (`src/ingest/weekly.py`). It checks the Jolpica calendar for completed rounds whose results are not yet
  in bronze; with none it stops. Otherwise it archives the season-level files it is about to replace, pulls the new
  rounds into S3, loads their leaderboard into DynamoDB, and rebuilds silver and gold in RDS from the full bronze
  archive. It then refreshes the derived data (`src/ingest/derived.py`): it pulls sprint results, official
  standings and lap detail for the season, rebuilds the podium odds and insight tables, and publishes them with the
  Fan Hub payload under `derived/`. A race whose results are not published by Monday is picked up the following week.
- **Bronze is append-only.** A round already in bronze is never pulled again by the schedule; replaced season-level
  files are kept under `bronze_history/`.
- **Failures are visible.** Errors and tracebacks feed the `RaceStrategy/PipelineErrors` metric and the
  `race-strategy-pipeline-errors` CloudWatch alarm; EventBridge retries a failed start twice within an hour.
- **Manual runs** use the same task (see `infra/ecs/pipeline-task.json`): the default command is the weekly
  refresh; `src/ingest/backfill_rds.py` as the command rebuilds RDS only, and `src/ingest/derived.py` the derived
  data only. `weekly.py --skip-derived` stops after the RDS rebuild.
- **Season end:** the 2026 season ends with R23 Abu Dhabi on 2026-12-06, pulled by the run on 2026-12-07. After that
  the schedule finds nothing new until the 2027 season starts.

## 4. Personal data handling

- **Whose data:** only Formula 1 drivers, acting as public figures in their professional role (names, codes,
  nationality, car number, results, incidents in race-control messages). No data about app users, team members or
  the public is collected; the app has no sign-in and stores nothing about its visitors.
- **Minimisation:** `date_of_birth` is kept in silver only, because it comes with the source record. It is excluded
  from gold, the app and DynamoDB, so nothing downstream of silver can expose it.
- **No special-category data** (health, beliefs and so on) is stored.
- **Corrections and removal:** bronze keeps what the source published; a correction at the source arrives with the
  next pull of that round and replaces the row in silver and gold. Teardown removes every copy.

## 5. Access control

| Who or what | Can do | Cannot do |
|---|---|---|
| Pipeline task (`race-strategy-ingest` role) | Write and read `bronze/` and `bronze_history/` in the bucket; write (not read) `derived/`; write items to `f1-lap-leaderboard`; read the one RDS secret, decrypting it only through Secrets Manager | Delete bronze objects, write any other prefix, touch any other table, read any other secret (checked with IAM policy simulation) |
| App task (`race-strategy-app-task` role) | Read secrets whose name contains `rds`; read and query `f1-lap-leaderboard` | Write to DynamoDB, S3 or IAM |
| Weekly schedule (`race-strategy-events` role) | Start the `race-strategy-pipeline` task in the `race-strategy` cluster, passing only the pipeline's two roles | Start any other task definition |
| GitHub Actions (`race-strategy-github-deploy` role, OIDC, no stored keys) | Push images to `race-strategy*` repositories, register task definitions, update ECS services, pass only the app's two roles | Anything outside ECR pushes and ECS deploys |
| RDS network access (`mysql-class-sg`) | Port 3306 from the pipeline's security group and from seven allowlisted IP addresses | Anyone else; the database endpoint is public but filtered |
| RDS connections | The pipeline connects over TLS and verifies the server certificate against the Amazon RDS CA bundle | |
| Team members | IAM users in the team account | |

Credentials are never stored in code, images, task definitions or logs: tasks receive only the secret's ARN and read
the value at run time through their IAM role.

## 6. Data quality

Checked on every load and logged with the run id in `dq_rejection`: null and duplicate primary keys, value ranges
(lap number, lap time, position, grid, points, pit lane time, tyre age, stint laps), allowed track-status values,
and orphan foreign keys. Dimension rows that arrive once per race are de-duplicated. Gold is checked against silver
(every fact row joins to every dimension, no duplicate keys, each fact has exactly as many rows as its silver
table), and the load compares the row count of every table in RDS with what it
loaded. Known source gaps are listed in [BLOCKERS.md](../reports/BLOCKERS.md) (B3–B5).
