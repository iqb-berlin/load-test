# IQB Testcenter Load Tests (`locust/`)

This is the reference for HTTP/HTTPS load test harness for IQB Testcenter (V1: simulated pupils only, no WebSockets or teachers). For tutorial on how to run a test, see [RUNBOOK.md](RUNBOOK.md).

All commands below assume `cd locust` with no other virtualenv active.

<a name="setup" id="setup"></a>
## 1. Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp config/target.env.template config/target.env
```

`requirements.in` holds direct dependencies; `requirements.txt` pins transitive versions. `config/target.env` and `data/` are gitignored.

<a name="generate-test-data" id="generate-test-data"></a>
## 2. Generate Test Data

### Accounts (`Testtakers.xml` + `accounts.csv`)

Options:
- `--prefix <str>` (default `lt`)
- `--password <str>` (fixed/empty instead of seeded random)
- `--no-warmup` (omit the extra warmup class).
 
Quick setup: 30 pupils (1 class) for `smoke`:
```bash
./.venv/bin/python scripts/generate_data.py testtakers \
  --classes 1 --pupils-per-class 30 --booklet BOOKLET.SAMPLE-1 \
  --out-xml data/Testtakers.xml --out-csv data/accounts.csv
```

Realistic size: 5,000 pupils (167 classes capped at 5,000):
```bash
./.venv/bin/python scripts/generate_data.py testtakers \
  --classes 167 --pupils-per-class 30 --max-pupils 5000 \
  --booklet BOOKLET.SAMPLE-1 --seed 42 \
  --out-xml data/Testtakers.xml --out-csv data/accounts.csv
```

Upload `data/Testtakers.xml` to the target workspace via the Testcenter Admin UI.

### Booklet Manifest (`booklet_manifest.json`)

Assessment files are not bundled in this repo. Copy a Testcenter workspace folder (booklet XML, unit XMLs, and resources) onto the load machine and extract its manifest with this command:
```bash
./.venv/bin/python scripts/generate_data.py manifest \
  --workspace-dir /path/to/workspace \
  --booklet-xml /path/to/workspace/Booklet.xml \
  --out data/booklet_manifest.json
```

<a name="running-tests" id="running-tests"></a>
## 3. Running Tests

### End-to-End Runner (`scripts/run.sh`)

Runs preflight checks before creating a results folder (config, allowlist, `ulimit`, manifest/accounts/shortfall, `/health`, `/api/version`, SSH clock drift, target Docker/Postgres), collects host/target telemetry, runs Locust headless until all scheduled pupils finish, checks DB answer integrity, and generates summaries:
```bash
./scripts/run.sh smoke v1-check
./scripts/run.sh smoke local-check --local
./scripts/run.sh probe baseline
./scripts/run.sh scenarios/medium.json run1 --processes 4
```

Options:
- `--local` — Testcenter runs on the same host (no SSH).
- `--processes N` — multi-process Locust workers.
- `--target-env PATH` — alternate `target.env` file.
- `--allow-shortfall` — allow running when `accounts.csv` is short by one or more full classes (partial final-class caps like `167 x 30 -> 5,000` are always allowed and Locust `-u` adjusts automatically).
- `-h, --help` — show usage.

Outputs go to `results/<timestamp>_<scenario>_<label>/` (`run.log`, `manifest.json`, `summary.{md,json,html,pdf}`, `report.html`, CSVs). Exit codes match `summarize.py`: `0 = PASS`, `1 = FAIL`, `2 = INVALID`.

### Individual Commands

#### Probe (`src/probe_mode_entry.py`)
Hits `GET /health` and `GET /api/version` per `scenarios/probe.json`:
```bash
./.venv/bin/locust -f src/probe_mode_entry.py \
  --scenario probe --target-env config/target.env \
  --headless -u 10 -r 10 -t 2m
```

#### Exam (`src/exam_mode_entry.py`)
1. Build the login schedule (exits `2` on a full-class account shortfall unless `--allow-shortfall` is set; `--redacted-out PATH` writes a password-redacted copy):
```bash
./.venv/bin/python src/scheduler.py \
  --accounts data/accounts.csv --scenario smoke --out data/schedule_smoke.csv
```

2. Run Locust (add `--processes 4` or `--processes -1` for multi-core):
```bash
START_EPOCH=$(($(date +%s) + 10))
./.venv/bin/locust -f src/exam_mode_entry.py \
  --scenario smoke --target-env config/target.env \
  --schedule data/schedule_smoke.csv --start-epoch "$START_EPOCH" \
  --run-dir results/smoke_manual --headless -u 30 -r 30 -t 5m
```
Workers write per-pupil rows (`planned_login_s`, `actual_login_s`, `logged_in_s`, `ready_s`, `all_resources_s`, `finish_s`, `retries`, `last_answer_hash`) to `pupils_<pid>.csv`. In `LAZY` mode, `ready_s` is when Unit 1 loads and the test starts (`CONTROLLER=RUNNING` + `LOADCOMPLETE`); `all_resources_s` is when background downloads of remaining units finish.

#### Telemetry Monitors
Load machine (stops on `Ctrl-C` / `SIGTERM`):
```bash
./.venv/bin/python scripts/monitor_outbound.py --out results/smoke_manual/outbound_metrics.csv --interval 5
```

Target host:
```bash
./scripts/monitor_target.sh /tmp/tc_mon <compose_dir> 5 <db_user> <db_name>
```
Writes `target_host.csv`, `target_docker.csv`, and `target_health_{pre,post}.csv`. Required target SSH permissions are listed in [RUNBOOK.md](RUNBOOK.md#target-ssh-user-permissions); if `.env`/`.env.prod` is unreadable, Redis metrics default to `0`.

#### Postgres Answer Integrity (`scripts/check_integrity.py`)
Checks that pupils' final saved answers exist and match in Testcenter's `unit_data` table (`0 = pass`, `1 = fail`; add `--local` when running on the target host):
```bash
./.venv/bin/python scripts/check_integrity.py \
  --pupils results/smoke_manual --target-env config/target.env \
  --out results/smoke_manual/integrity.json
```

#### Summary Reports (`scripts/summarize.py`)
Generates `summary.md`, `summary.json`, `summary.html`, and `summary.pdf` for any run directory (`0 = PASS`, `1 = FAIL`, `2 = INVALID`):
```bash
./.venv/bin/python scripts/summarize.py --run-dir results/<run_folder>
```
Reports include a 3-panel timeline chart (1 s throughput, `p50`/`p95` response times, and pupil milestone progress with `p50`/`p95` markers via `scripts/timeline_chart.py`), a Pupil Milestones table, endpoint stats, and host/container peaks (`Avg/Peak CPU`, `Peak iowait`, `Peak steal`, RAM, PG connections). Skipped target or DB checks appear as `N/A` (`null` in JSON) with a warning rather than `0`.

#### Unit Tests
```bash
./.venv/bin/pytest -v tests/
```

<a name="web-ui" id="web-ui"></a>
## 4. Web UI (`src/web_auth.py`)

Omit `--headless` to serve the Locust UI on port `8089`. To require a login, copy `locust-ui.conf_template` to `locust-ui.conf`, set `web-login-password`, run `chmod 600 locust-ui.conf`, and pass `--config locust-ui.conf -f src/exam_mode_entry.py,src/web_auth.py`.

<a name="legacy-scripts" id="legacy-scripts"></a>
## 5. Legacy Scripts (`src/legacy/`)

Pre-V1 scripts (`start_test.py`, `unit_navigation.py`, `start_and_navigate.py`, `login_util.py`) are deprecated and kept for reference only. Use `src/probe_mode_entry.py` and `src/exam_mode_entry.py` for new runs.
