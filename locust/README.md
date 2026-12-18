# IQB Testcenter Load Tests (`locust/`)

> **Which doc should I read?**
> - **This file (`README.md`) — Reference & CLI Guide:** setting up the Python environment, generating `Testtakers.xml` / `booklet_manifest.json`, running individual Locust scripts or Web UI, and running `pytest`.
> - **[RUNBOOK.md](RUNBOOK.md) — Operator's Benchmark Playbook:** preparing two machines, OS tuning, bandwidth checks, resetting Testcenter between runs, executing official tests, and diagnosing bottlenecks from `summary.md`.

## 1. Setup

Create a Python 3.10+ (tested on 3.12) virtual environment and install the locked dependencies:
```bash
cd locust
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```
> Direct dependencies live in `requirements.in`; `requirements.txt` pins all transitive versions for reproducible runs. Make sure no other virtualenv is active when creating `.venv`.

Copy the target config template and fill in your non-production Testcenter server details:
```bash
cp config/target.env.template config/target.env
```
`config/target.env` and `data/` are gitignored.

---

## 2. Generate Test Data (`scripts/generate_data.py`)

### Generate `Testtakers.xml` and `accounts.csv`

1 class (30 pupils + 1 teacher, plus 1 warmup class) for a `smoke` run:
```bash
cd locust
./.venv/bin/python scripts/generate_data.py testtakers \
  --classes 1 \
  --pupils-per-class 30 \
  --booklet BOOKLET.SAMPLE-1 \
  --out-xml data/Testtakers.xml \
  --out-csv data/accounts.csv
```

Full 5,000-pupil scale (167 classes capped at 5,000 pupils + 167 teachers + 1 warmup class):
```bash
./.venv/bin/python scripts/generate_data.py testtakers \
  --classes 167 \
  --pupils-per-class 30 \
  --max-pupils 5000 \
  --booklet BOOKLET.SAMPLE-1 \
  --seed 42 \
  --out-xml data/Testtakers.xml \
  --out-csv data/accounts.csv
```

Optional flags:
- `--prefix lt` — username prefix (produces e.g. `lt_c001_p01` and `lt_c001_t01`).
- `--password ""` (or a fixed string) — fixed/empty password instead of seeded random passwords.
- `--no-warmup` — skip the extra `warmup` class.

Upload `data/Testtakers.xml` into your Testcenter workspace via the Admin UI.

### Generate `booklet_manifest.json`

> **Prerequisite:** This repository does **not** include Testcenter booklet/unit/resource files. Before running any `exam` scenario, copy a local folder containing your booklet XML, unit XMLs, and resource files onto the load machine (for example, `sampledata/` from `iqb-berlin/testcenter`).

Extract ordered units and expected resource byte sizes from that local folder:
```bash
cd locust
./.venv/bin/python scripts/generate_data.py manifest \
  --workspace-dir /path/to/testcenter/sampledata \
  --booklet-xml /path/to/testcenter/sampledata/Booklet.xml \
  --out data/booklet_manifest.json
```

---

## 3. Running V1 Load Tests

### One-Command Runner (`scripts/run.sh`)

Runs preflight checks (safety allowlist, `ulimit`, clock offset, `/health` + `/api/version`), generates `schedule.csv`, starts outbound + target monitors, runs Locust headless, merges `pupils.csv`, and runs `check_integrity.py` + `summarize.py`:
```bash
cd locust
./scripts/run.sh smoke v1-check                 # remote target via SSH
./scripts/run.sh smoke local-check --local      # Testcenter running locally
./scripts/run.sh probe baseline                 # 2-minute /health + /api/version probe
```
Results (including full terminal output in `run.log`) are saved to `locust/results/<timestamp>_<scenario>_<label>/`. `run.sh` exits with `summarize.py`'s verdict code (`0 = PASS`, `1 = FAIL`, `2 = INVALID`).

### Manual / Individual Commands

#### A. Reachability & Health Probe (`src/probe_mode_entry.py`)

Hits `GET /health` (nginx/network) and `GET /api/version` (PHP + Postgres connect) at the rate defined in `scenarios/probe.json`:
```bash
cd locust
./.venv/bin/locust -f src/probe_mode_entry.py \
  --scenario probe \
  --target-env config/target.env \
  --headless -u 10 -r 10 -t 2m
```

### B. Pupil Exam Test (`src/exam_mode_entry.py`)

1. Generate the deterministic login timetable (`schedule.csv`) for your scenario:
```bash
cd locust
./.venv/bin/python src/scheduler.py \
  --accounts data/accounts.csv \
  --scenario smoke \
  --out data/schedule_smoke.csv
```

2. Run Locust (single-process for small `smoke`, or `--processes 4` / `--processes -1` for multi-core):
```bash
START_EPOCH=$(($(date +%s) + 10))
./.venv/bin/locust -f src/exam_mode_entry.py \
  --scenario smoke \
  --target-env config/target.env \
  --schedule data/schedule_smoke.csv \
  --start-epoch "$START_EPOCH" \
  --run-dir results/smoke_manual \
  --headless -u 30 -r 30 -t 5m
```

Each worker writes per-pupil results (`actual_login_s`, `ready_s`, `finish_s`, `retries`, `last_answer_hash`, etc.) to `results/smoke_manual/pupils_<pid>.csv`.

### C. Telemetry Monitors (`scripts/monitor_outbound.py` & `scripts/monitor_target.sh`)

Run on the load machine during a test (stops cleanly on `Ctrl-C` / `SIGTERM`):
```bash
cd locust
./.venv/bin/python scripts/monitor_outbound.py --out results/smoke_manual/outbound_metrics.csv --interval 5
```

Run on the target Testcenter host (or via SSH) during a test:
```bash
./scripts/monitor_target.sh /tmp/tc_mon /opt/testcenter 5 iqb_tba_db_user iqb_tba_testcenter
```
Writes `target_host.csv`, `target_docker.csv`, and `target_health_{pre,post}.csv`. If Redis requires authentication, `monitor_target.sh` automatically reads `REDIS_PASSWORD` from `<compose_dir>/.env` or `.env.prod` when readable by the SSH user (otherwise Redis metrics fall back to `0`).

### D. Post-Run Answer Integrity Check (`scripts/check_integrity.py`)

Verifies that pupils' final saved answers actually landed in Testcenter's Postgres `unit_data` table (exits `0` if 100% match, `1` if any missing or mismatched):
```bash
cd locust
./.venv/bin/python scripts/check_integrity.py \
  --pupils results/smoke_manual \
  --target-env config/target.env \
  --out results/smoke_manual/integrity.json
```
Add `--local` if Testcenter Docker Compose is running on the same host (no SSH).

### E. Run Summary Report (`scripts/summarize.py`)

Called automatically at the end of `run.sh`, or run manually on any result folder to generate `summary.md`, `summary.json`, `summary.html`, and `summary.pdf` (exit codes: `0 = PASS`, `1 = FAIL`, `2 = INVALID`):
```bash
cd locust
./.venv/bin/python scripts/summarize.py --run-dir results/<run_folder>
```

### F. Unit Tests (`pytest`)

Run the harness unit tests (no live Testcenter required):
```bash
cd locust
./.venv/bin/pytest -v tests/
```

---

## 4. Web UI with Login (`src/web_auth.py`)

Without `--headless`, Locust serves a web UI on port 8089. To require a login:
- Copy `locust-ui.conf_template` to `locust-ui.conf`, set `web-login-password`, and run `chmod 600 locust-ui.conf`.
- Start with `locust --config locust-ui.conf -f src/exam_mode_entry.py,src/web_auth.py ...`.

---

## 5. Deprecated Legacy Scripts (`src/legacy/`)

The original pre-V1 scripts (`start_test.py`, `unit_navigation.py`, `start_and_navigate.py`, `login_util.py`) are **deprecated** and moved to `src/legacy/`. They are kept temporarily for reference only—use `src/probe_mode_entry.py` and `src/exam_mode_entry.py` for all new runs.

---

## 6. Troubleshooting (`ulimit`)

For large user counts, raise the open file descriptor limit before running Locust:
```bash
ulimit -n 65535
```
For permanent limits, update `/etc/security/limits.conf`.
