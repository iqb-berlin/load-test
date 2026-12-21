#!/usr/bin/env bash
# Single-command V1 load test orchestrator.
# Usage: ./scripts/run.sh <scenario> [label] [--local] [--processes N] [--target-env PATH] [--allow-shortfall]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCUST_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

usage() {
  cat <<'EOF'
Usage: ./scripts/run.sh <scenario> [label] [options]

Arguments:
  scenario            Scenario name under scenarios/ (e.g. probe, smoke) or path to a JSON file
  label               Optional label for the results folder (default: run)

Options:
  --local             Target Testcenter runs on this machine (skip SSH)
  --processes N       Number of Locust worker processes (positive integer or -1; default: 1)
  --target-env PATH   Path to target.env (default: locust/config/target.env)
  --allow-shortfall   Allow running when accounts.csv is short by a full class or more
  -h, --help          Show this help message
EOF
}

if [[ $# -eq 0 ]]; then
  usage >&2
  exit 2
fi
if [[ "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi

# Detect active virtualenv ($VIRTUAL_ENV), else .venv / venv in locust/, else PATH.
if [[ -n "${VIRTUAL_ENV:-}" && -x "$VIRTUAL_ENV/bin/locust" ]]; then
  PYTHON="$VIRTUAL_ENV/bin/python"
  LOCUST="$VIRTUAL_ENV/bin/locust"
elif [[ -x "$LOCUST_DIR/.venv/bin/locust" ]]; then
  PYTHON="$LOCUST_DIR/.venv/bin/python"
  LOCUST="$LOCUST_DIR/.venv/bin/locust"
elif [[ -x "$LOCUST_DIR/venv/bin/locust" ]]; then
  PYTHON="$LOCUST_DIR/venv/bin/python"
  LOCUST="$LOCUST_DIR/venv/bin/locust"
else
  PYTHON="$(command -v python3 || true)"
  LOCUST="$(command -v locust || true)"
fi

SCENARIO="$1"
shift
LABEL="run"
if [[ $# -gt 0 && "$1" != --* && "$1" != "-h" ]]; then
  LABEL="$1"
  shift
fi

LOCAL_TARGET=0
PROCESSES=1
TARGET_ENV="$LOCUST_DIR/config/target.env"
ALLOW_SHORTFALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    -h|--help) usage; exit 0 ;;
    --local) LOCAL_TARGET=1; shift ;;
    --processes)
      [[ $# -ge 2 ]] || { echo "ERROR: --processes requires a value." >&2; exit 2; }
      PROCESSES="$2"; shift 2
      ;;
    --target-env)
      [[ $# -ge 2 ]] || { echo "ERROR: --target-env requires a path." >&2; exit 2; }
      TARGET_ENV="$2"; shift 2
      ;;
    --allow-shortfall) ALLOW_SHORTFALL=1; shift ;;
    *) echo "ERROR: Unknown option: $1 (run with --help for usage)." >&2; exit 2 ;;
  esac
done

if [[ ! "$PROCESSES" =~ ^(-1|[1-9][0-9]*)$ ]]; then
  echo "ERROR: --processes must be a positive integer or -1 (got '$PROCESSES')." >&2
  exit 2
fi

if [[ -z "$PYTHON" || -z "$LOCUST" || ! -x "$PYTHON" || ! -x "$LOCUST" ]]; then
  echo "ERROR: Python/Locust not found. Create locust/.venv (see README.md) or activate your virtualenv." >&2
  exit 2
fi

if [[ ! -f "$TARGET_ENV" ]]; then
  echo "ERROR: $TARGET_ENV not found. Copy config/target.env.template to config/target.env first." >&2
  exit 2
fi

# 1. Validate target.env + scenario via config_loader and extract key fields.
CFG_EXPORTS="$("$PYTHON" - "$LOCUST_DIR/src" "$SCENARIO" "$TARGET_ENV" <<'PY'
import shlex, sys
sys.path.insert(0, sys.argv[1])
import config_loader

try:
    s = config_loader.load_scenario(sys.argv[2])
    t = config_loader.load_env(sys.argv[3])
except config_loader.ConfigError as exc:
    print(f"ERROR: {exc}", file=sys.stderr)
    raise SystemExit(2)

mode = s["mode"]
users = s["users"] if mode == "probe" else s["classes"] * s["pupils_per_class"]
run_time_s = s["duration_s"] if mode == "probe" else int(s["arrival_window_s"] + s["exam_duration_s"] + 120)
vals = {
    "SCENARIO_NAME": s["name"],
    "SCENARIO_MODE": mode,
    "SCENARIO_BOOKLET_NAME": s.get("booklet_name", ""),
    "TOTAL_USERS": str(users),
    "RUN_TIME_S": str(run_time_s),
    "TARGET_URL": t["TARGET_URL"],
    "TARGET_TLS_CA": t.get("TARGET_TLS_CA", ""),
    "TARGET_TLS_INSECURE": t.get("TARGET_TLS_INSECURE", "false"),
    "TARGET_WORKSPACE": t["TARGET_WORKSPACE"],
    "TARGET_BOOKLET_MANIFEST": t.get("TARGET_BOOKLET_MANIFEST", ""),
    "TARGET_ACCOUNTS_CSV": t.get("TARGET_ACCOUNTS_CSV", ""),
    "TARGET_SSH_HOST": t.get("TARGET_SSH_HOST", ""),
    "TARGET_SSH_USER": t.get("TARGET_SSH_USER", ""),
    "TARGET_COMPOSE_DIR": t.get("TARGET_COMPOSE_DIR", "/opt/testcenter"),
    "TARGET_DB_NAME": t.get("TARGET_DB_NAME", "iqb_tba_testcenter"),
    "TARGET_DB_USER": t.get("TARGET_DB_USER", "iqb_tba_db_user"),
    "TARGET_ALLOW_LOADTEST": t.get("TARGET_ALLOW_LOADTEST", ""),
    "TARGET_ALLOWED_HOST": t.get("TARGET_ALLOWED_HOST", ""),
}
for k, v in vals.items():
    print(f"{k}={shlex.quote(v)}")
PY
)"
eval "$CFG_EXPORTS"

# 2. Preflight checks (all run before creating results/<run_id>/).
URL_HOST="$(echo "$TARGET_URL" | sed -E 's|^https?://([^/:]+).*|\1|')"
if [[ "${TARGET_ALLOW_LOADTEST,,}" != "true" || "$TARGET_ALLOWED_HOST" != "$URL_HOST" ]]; then
  echo "REFUSED: Set TARGET_ALLOW_LOADTEST=true and TARGET_ALLOWED_HOST=$URL_HOST in $TARGET_ENV." >&2
  exit 2
fi

FD_LIMIT="$(ulimit -n)"
if [[ "$FD_LIMIT" -lt 16384 ]]; then
  echo "PREFLIGHT FAILED: ulimit -n is $FD_LIMIT (need >= 16384). Run: ulimit -n 65535" >&2
  exit 2
fi

WORK_SCHEDULE_CSV=""
SCHEDULER_LOG=""
cleanup_temp_schedule() {
  if [[ -n "${WORK_SCHEDULE_CSV:-}" ]]; then
    rm -f "$WORK_SCHEDULE_CSV"
    WORK_SCHEDULE_CSV=""
  fi
}
trap cleanup_temp_schedule EXIT INT TERM

if [[ "$SCENARIO_MODE" == "exam" ]]; then
  if [[ -z "$TARGET_BOOKLET_MANIFEST" ]]; then
    echo "PREFLIGHT FAILED: TARGET_BOOKLET_MANIFEST is not set in $TARGET_ENV (required for exam scenarios). Generate it via scripts/generate_data.py manifest." >&2
    exit 2
  fi
  MANIFEST_PATH="$TARGET_BOOKLET_MANIFEST"
  [[ "$MANIFEST_PATH" != /* ]] && MANIFEST_PATH="$LOCUST_DIR/$MANIFEST_PATH"
  if [[ ! -f "$MANIFEST_PATH" ]]; then
    echo "PREFLIGHT FAILED: Booklet manifest not found: $MANIFEST_PATH. Generate it via scripts/generate_data.py manifest." >&2
    exit 2
  fi
  "$PYTHON" - "$MANIFEST_PATH" "$SCENARIO_BOOKLET_NAME" <<'PY'
import json, pathlib, sys

path = pathlib.Path(sys.argv[1])
expected_booklet = sys.argv[2]
try:
    data = json.loads(path.read_text(encoding="utf-8"))
except (OSError, json.JSONDecodeError) as exc:
    print(f"PREFLIGHT FAILED: Invalid JSON in booklet manifest {path}: {exc}", file=sys.stderr)
    raise SystemExit(2)

if not isinstance(data, dict) or not data.get("units"):
    print(f"PREFLIGHT FAILED: Booklet manifest {path} has no units.", file=sys.stderr)
    raise SystemExit(2)

manifest_booklet = str(data.get("booklet_name") or "").strip()
if expected_booklet and manifest_booklet and manifest_booklet != expected_booklet:
    print(
        f"PREFLIGHT FAILED: Booklet mismatch — scenario requests '{expected_booklet}' "
        f"but {path} is for '{manifest_booklet}'. Update scenario or regenerate booklet_manifest.json.",
        file=sys.stderr,
    )
    raise SystemExit(2)
PY

  if [[ -z "$TARGET_ACCOUNTS_CSV" ]]; then
    echo "PREFLIGHT FAILED: TARGET_ACCOUNTS_CSV is not set in $TARGET_ENV (required for exam scenarios). Generate it via scripts/generate_data.py testtakers." >&2
    exit 2
  fi
  ACCOUNTS_PATH="$TARGET_ACCOUNTS_CSV"
  [[ "$ACCOUNTS_PATH" != /* ]] && ACCOUNTS_PATH="$LOCUST_DIR/$ACCOUNTS_PATH"
  if [[ ! -f "$ACCOUNTS_PATH" ]]; then
    echo "PREFLIGHT FAILED: Accounts CSV not found: $ACCOUNTS_PATH. Generate it via scripts/generate_data.py testtakers." >&2
    exit 2
  fi

  WORK_SCHEDULE_CSV="$(mktemp "${TMPDIR:-/tmp}/tc_schedule_XXXXXX")"
  chmod 600 "$WORK_SCHEDULE_CSV"
  SCHEDULER_ARGS=(
    --accounts "$ACCOUNTS_PATH"
    --scenario "$SCENARIO"
    --out "$WORK_SCHEDULE_CSV"
  )
  [[ "$ALLOW_SHORTFALL" -eq 1 ]] && SCHEDULER_ARGS+=(--allow-shortfall)
  SCHEDULER_LOG="$("$PYTHON" "$LOCUST_DIR/src/scheduler.py" "${SCHEDULER_ARGS[@]}")"
  SCHEDULED_USERS=$(( $(wc -l < "$WORK_SCHEDULE_CSV") - 1 ))
  if (( SCHEDULED_USERS > 0 && SCHEDULED_USERS < TOTAL_USERS )); then
    TOTAL_USERS="$SCHEDULED_USERS"
  fi
fi

CURL_ARGS=(-sSf --max-time 10)
if [[ "${TARGET_TLS_INSECURE,,}" == "true" ]]; then
  CURL_ARGS+=(-k)
elif [[ -n "$TARGET_TLS_CA" ]]; then
  CURL_ARGS+=(--cacert "$TARGET_TLS_CA")
fi

check_http_endpoint() {
  local url="$1"
  local err="" rc=0
  err="$(curl "${CURL_ARGS[@]}" "$url" 2>&1 >/dev/null)" || rc=$?
  if [[ "$rc" -ne 0 ]]; then
    echo "PREFLIGHT FAILED: $url failed (curl exit $rc): ${err:-unreachable}" >&2
    if [[ "$rc" -eq 60 || "$rc" -eq 51 || "$rc" -eq 77 || "$rc" -eq 35 || "${err,,}" == *certificate* || "${err,,}" == *ssl* ]]; then
      echo "HINT: For internal/lab servers using self-signed certificates, set TARGET_TLS_INSECURE=true (or TARGET_TLS_CA=/path/to/ca.pem) in $TARGET_ENV." >&2
    fi
    exit 2
  fi
}

check_http_endpoint "$TARGET_URL/health"
check_http_endpoint "$TARGET_URL/api/version"

SSH_DEST=""
CLOCK_OFFSET_MS=0
SKIPPED_REMOTE_MONITOR=0
TARGET_PREFLIGHT_WARNINGS=()

run_target_preflight() {
  local probe_script='
set -u
compose_dir="$1"
db_user="$2"
db_name="$3"

if ! command -v docker >/dev/null 2>&1; then
  echo "ERR:docker CLI not found on target host."
  exit 1
fi
if ! docker_err="$(docker ps -q </dev/null 2>&1 >/dev/null)"; then
  docker_err="$(printf "%s" "$docker_err" | tr "\n" " " | cut -c1-200)"
  echo "ERR:Cannot access Docker daemon on target host (${docker_err:-permission denied}). Add the target SSH user to the docker group (sudo usermod -aG docker <user>) and re-login."
  exit 1
fi
if [[ ! -d "$compose_dir" || ! -x "$compose_dir" ]]; then
  echo "ERR:TARGET_COMPOSE_DIR ($compose_dir) does not exist or is not accessible on target host."
  exit 1
fi
if ! touch "/tmp/.tc_preflight_$$" 2>/dev/null; then
  echo "ERR:/tmp is not writable on target host."
  exit 1
fi
rm -f "/tmp/.tc_preflight_$$"

cd "$compose_dir" || { echo "ERR:Cannot enter TARGET_COMPOSE_DIR ($compose_dir)."; exit 1; }
env_args=()
if [[ -r .env ]]; then
  :
elif [[ -r .env.prod ]]; then
  env_args=(--env-file .env.prod)
else
  echo "WARN:Neither .env nor .env.prod is readable in $compose_dir (Redis metrics may fall back to 0)."
fi

if ! pg_err="$(docker compose "${env_args[@]}" exec -T db psql -U "$db_user" -d "$db_name" -tAc "SELECT 1;" </dev/null 2>&1 >/dev/null)"; then
  pg_err="$(printf "%s" "$pg_err" | tr "\n" " " | cut -c1-240)"
  echo "ERR:Cannot query Postgres ($db_name as $db_user) via docker compose in $compose_dir: ${pg_err:-unknown error}. Check TARGET_COMPOSE_DIR, TARGET_DB_USER, TARGET_DB_NAME, and read permissions on .env/.env.prod."
  exit 1
fi
echo "OK"
'
  local out="" rc=0
  if [[ "$LOCAL_TARGET" -eq 1 ]]; then
    out="$(bash -c "$probe_script" _ "$TARGET_COMPOSE_DIR" "$TARGET_DB_USER" "$TARGET_DB_NAME" 2>&1)" || rc=$?
  else
    local remote_args
    remote_args="$(printf '%q ' "$TARGET_COMPOSE_DIR" "$TARGET_DB_USER" "$TARGET_DB_NAME")"
    out="$(ssh -o BatchMode=yes -o LogLevel=ERROR -o ConnectTimeout=5 "$SSH_DEST" \
      "bash -s -- $remote_args" <<<"$probe_script" 2>&1)" || rc=$?
  fi
  local line
  while IFS= read -r line; do
    case "$line" in
      WARN:*) TARGET_PREFLIGHT_WARNINGS+=("${line#WARN:}") ;;
      ERR:*)
        echo "PREFLIGHT FAILED: ${line#ERR:}" >&2
        exit 2
        ;;
    esac
  done <<< "$out"
  if [[ "$rc" -ne 0 ]]; then
    echo "PREFLIGHT FAILED: Target Docker/Postgres check failed: ${out:-exit $rc}" >&2
    exit 2
  fi
}

if [[ "$LOCAL_TARGET" -eq 0 ]]; then
  if [[ -z "$TARGET_SSH_HOST" ]]; then
    SKIPPED_REMOTE_MONITOR=1
  else
    SSH_DEST="${TARGET_SSH_USER:+${TARGET_SSH_USER}@}${TARGET_SSH_HOST}"
    CLOCK_OFFSET_MS="$("$PYTHON" - "$SSH_DEST" <<'PY'
import subprocess, sys, time

p = subprocess.Popen(
    [
        "ssh", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "-o", "ConnectTimeout=5", sys.argv[1],
        "echo __READY__; while IFS= read -r _; do date -u +%s%3N; done",
    ],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    text=True,
)
try:
    for line in p.stdout:
        if line.strip() == "__READY__":
            break
    else:
        sys.exit(1)

    best_rtt = None
    best_offset = 0
    for _ in range(3):
        t1 = time.time_ns() // 1_000_000
        p.stdin.write("\n")
        p.stdin.flush()
        resp = p.stdout.readline().strip()
        t2 = time.time_ns() // 1_000_000
        if not resp:
            sys.exit(1)
        rtt = t2 - t1
        offset = int(resp) - (t1 + t2) // 2
        if best_rtt is None or rtt < best_rtt:
            best_rtt = rtt
            best_offset = offset
finally:
    if p.stdin:
        p.stdin.close()
    p.wait()

if p.returncode != 0:
    sys.exit(p.returncode)
print(best_offset)
PY
)" || {
      echo "PREFLIGHT FAILED: Passwordless SSH to $SSH_DEST failed. Check SSH keys, known_hosts, and TARGET_SSH_HOST/TARGET_SSH_USER in $TARGET_ENV (or leave TARGET_SSH_HOST empty to skip remote monitoring)." >&2
      exit 2
    }
    abs_offset="${CLOCK_OFFSET_MS#-}"
    if [[ "$abs_offset" -gt 100 ]]; then
      echo "PREFLIGHT FAILED: Clock offset between load machine and target is ${CLOCK_OFFSET_MS}ms (limit: 100ms). Enable NTP sync on both hosts (timedatectl set-ntp true)." >&2
      exit 2
    fi
    run_target_preflight
  fi
else
  run_target_preflight
fi

# 3. Create immutable run folder + manifest.json + redacted schedule copy.
RUN_ID="$(date -u +%Y%m%d_%H%M%S)_${SCENARIO_NAME}_${LABEL}"
RUN_DIR="$LOCUST_DIR/results/$RUN_ID"
mkdir -p "$RUN_DIR"

TEE_PID=""
exec 3>&1 4>&2
exec > >(tee -a "$RUN_DIR/run.log") 2>&1
TEE_PID=$!

if [[ "$SKIPPED_REMOTE_MONITOR" -eq 1 ]]; then
  echo "NOTE: TARGET_SSH_HOST is empty — skipping remote target monitor and remote DB integrity check."
fi
for warn_msg in "${TARGET_PREFLIGHT_WARNINGS[@]}"; do
  echo "WARNING: $warn_msg"
done
if [[ -n "$SCHEDULER_LOG" ]]; then
  echo "$SCHEDULER_LOG"
fi

GIT_SHA="$(git -C "$LOCUST_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
"$PYTHON" - "$LOCUST_DIR/src" "$SCENARIO" "$RUN_DIR/manifest.json" \
  "$RUN_ID" "$GIT_SHA" "$TARGET_URL" "$TARGET_WORKSPACE" "$CLOCK_OFFSET_MS" \
  "$SCENARIO_MODE" "$LOCAL_TARGET" "$SSH_DEST" <<'PY'
import json, os, platform, sys
from datetime import datetime, timezone
sys.path.insert(0, sys.argv[1])
import config_loader

_, _, scenario_arg, out_path, run_id, git_sha, target_url, workspace, clock_offset_ms, mode, local_target, ssh_dest = sys.argv
monitoring_enabled = (local_target == "1") or bool(ssh_dest)
manifest = {
    "run_id": run_id,
    "utc_start": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    "git_sha": git_sha,
    "target_url": target_url,
    "workspace": workspace,
    "clock_offset_ms": int(clock_offset_ms),
    "target_monitoring_enabled": monitoring_enabled,
    "integrity_expected": (mode == "exam") and monitoring_enabled,
    "load_host": {"hostname": platform.node(), "cpus": os.cpu_count()},
    "scenario": config_loader.load_scenario(scenario_arg),
}
with open(out_path, "w", encoding="utf-8") as f:
    json.dump(manifest, f, indent=2)
PY

if [[ "$SCENARIO_MODE" == "exam" && -n "$WORK_SCHEDULE_CSV" ]]; then
  "$PYTHON" - "$LOCUST_DIR/src" "$WORK_SCHEDULE_CSV" "$RUN_DIR/schedule.csv" <<'PY'
import pathlib, sys
sys.path.insert(0, sys.argv[1])
import scheduler
scheduler.redact_schedule_csv(pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3]))
PY
  echo "Saved password-redacted schedule to $RUN_DIR/schedule.csv ($TOTAL_USERS scheduled users)"
fi

# 4. Start outbound & target monitors with guaranteed trap cleanup.
OUTBOUND_MON_PID=""
TARGET_MON_PID=""
REMOTE_MON_DIR="/tmp/tc_mon_${RUN_ID}"
REMOTE_MON_SCRIPT="/tmp/monitor_target_${RUN_ID}.sh"
REMOTE_MON_PATTERN="[${REMOTE_MON_SCRIPT:0:1}]${REMOTE_MON_SCRIPT:1}"

scp_copy() {
  scp -q -o BatchMode=yes -o LogLevel=ERROR "$@" 2>/dev/null || scp -O -q -o BatchMode=yes -o LogLevel=ERROR "$@"
}

cleanup() {
  trap - EXIT INT TERM
  cleanup_temp_schedule
  if [[ -n "$OUTBOUND_MON_PID" ]]; then
    kill "$OUTBOUND_MON_PID" 2>/dev/null || true
    wait "$OUTBOUND_MON_PID" 2>/dev/null || true
    OUTBOUND_MON_PID=""
  fi
  if [[ "$LOCAL_TARGET" -eq 0 && -n "$SSH_DEST" ]]; then
    ssh -o BatchMode=yes -o LogLevel=ERROR "$SSH_DEST" "
      pkill -u \"\$USER\" -TERM -f '$REMOTE_MON_PATTERN' 2>/dev/null || true
      for _ in \$(seq 1 50); do
        [[ -f '$REMOTE_MON_DIR/.done' ]] && break
        pgrep -u \"\$USER\" -f '$REMOTE_MON_PATTERN' >/dev/null 2>&1 || break
        sleep 0.2
      done
    " 2>/dev/null || true
    if [[ -n "$TARGET_MON_PID" ]]; then
      kill "$TARGET_MON_PID" 2>/dev/null || true
      wait "$TARGET_MON_PID" 2>/dev/null || true
      TARGET_MON_PID=""
    fi
    scp_copy "$SSH_DEST:$REMOTE_MON_DIR/*" "$RUN_DIR/" 2>/dev/null || true
    ssh -o BatchMode=yes -o LogLevel=ERROR "$SSH_DEST" "rm -rf '$REMOTE_MON_DIR' '$REMOTE_MON_SCRIPT'" 2>/dev/null || true
  else
    if [[ -n "$TARGET_MON_PID" ]]; then
      kill "$TARGET_MON_PID" 2>/dev/null || true
      wait "$TARGET_MON_PID" 2>/dev/null || true
      TARGET_MON_PID=""
    fi
    if [[ "$LOCAL_TARGET" -eq 1 ]]; then
      rm -f "$RUN_DIR/.done" "$RUN_DIR/.docker_fifo"
    fi
  fi
}
trap cleanup EXIT INT TERM

"$PYTHON" "$SCRIPT_DIR/monitor_outbound.py" --out "$RUN_DIR/outbound_metrics.csv" --interval 5 &
OUTBOUND_MON_PID=$!

if [[ "$LOCAL_TARGET" -eq 1 ]]; then
  "$SCRIPT_DIR/monitor_target.sh" "$RUN_DIR" "$TARGET_COMPOSE_DIR" 5 "$TARGET_DB_USER" "$TARGET_DB_NAME" &
  TARGET_MON_PID=$!
elif [[ -n "$SSH_DEST" ]]; then
  scp_copy "$SCRIPT_DIR/monitor_target.sh" "$SSH_DEST:$REMOTE_MON_SCRIPT" || {
    echo "ERROR: Failed to copy monitor_target.sh to $SSH_DEST via scp (and scp -O fallback)." >&2
    exit 2
  }
  ssh -o BatchMode=yes -o LogLevel=ERROR "$SSH_DEST" \
    "chmod +x '$REMOTE_MON_SCRIPT' && '$REMOTE_MON_SCRIPT' '$REMOTE_MON_DIR' '$TARGET_COMPOSE_DIR' 5 '$TARGET_DB_USER' '$TARGET_DB_NAME'" &
  TARGET_MON_PID=$!
fi

# 5. Run Locust headless.
SPAWN_RATE=$(( TOTAL_USERS < 500 ? TOTAL_USERS : 500 ))
(( SPAWN_RATE < 1 )) && SPAWN_RATE=1
LOCUST_ARGS=(
  --scenario "$SCENARIO"
  --target-env "$TARGET_ENV"
  --headless
  --csv "$RUN_DIR/locust"
  --csv-full-history
  --html "$RUN_DIR/report.html"
  -u "$TOTAL_USERS"
  -r "$SPAWN_RATE"
  -t "${RUN_TIME_S}s"
)
if [[ "$PROCESSES" -ne 1 ]]; then
  LOCUST_ARGS+=(--processes "$PROCESSES")
fi

if [[ "$SCENARIO_MODE" == "probe" ]]; then
  "$LOCUST" -f "$LOCUST_DIR/src/probe_mode_entry.py" "${LOCUST_ARGS[@]}" || true
else
  START_DELAY=15
  if [[ "$PROCESSES" -eq 1 && "$TOTAL_USERS" -le 100 ]]; then
    START_DELAY=5
  fi
  START_EPOCH=$(( $(date +%s) + START_DELAY ))
  "$PYTHON" - "$RUN_DIR/manifest.json" "$START_EPOCH" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
data = json.loads(p.read_text(encoding="utf-8"))
data["start_epoch"] = int(sys.argv[2])
p.write_text(json.dumps(data, indent=2), encoding="utf-8")
PY
  "$LOCUST" -f "$LOCUST_DIR/src/exam_mode_entry.py" \
    --schedule "$WORK_SCHEDULE_CSV" \
    --start-epoch "$START_EPOCH" \
    --run-dir "$RUN_DIR" \
    "${LOCUST_ARGS[@]}" || true
fi

# 6. Stop monitors, merge pupils_*.csv, run integrity check + summary.
cleanup

if [[ "$SCENARIO_MODE" == "exam" ]]; then
  "$PYTHON" - "$RUN_DIR" <<'PY'
import csv, pathlib, sys
run_dir = pathlib.Path(sys.argv[1])
files = sorted(run_dir.glob("pupils_*.csv"))
if files:
    rows = []
    fieldnames = None
    for f in files:
        with f.open(encoding="utf-8", newline="") as fh:
            r = csv.DictReader(fh)
            fieldnames = fieldnames or r.fieldnames
            rows.extend(r)
    with (run_dir / "pupils.csv").open("w", encoding="utf-8", newline="") as out:
        w = csv.DictWriter(out, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
PY
  if [[ "$LOCAL_TARGET" -eq 1 || -n "$SSH_DEST" ]]; then
    INTEGRITY_ARGS=(--pupils "$RUN_DIR/pupils.csv" --target-env "$TARGET_ENV" --out "$RUN_DIR/integrity.json")
    [[ "$LOCAL_TARGET" -eq 1 ]] && INTEGRITY_ARGS+=(--local)
    "$PYTHON" "$SCRIPT_DIR/check_integrity.py" "${INTEGRITY_ARGS[@]}" || true
  fi
fi

SUMMARY_EXIT=0
if [[ -x "$SCRIPT_DIR/summarize.py" ]]; then
  "$PYTHON" "$SCRIPT_DIR/summarize.py" --run-dir "$RUN_DIR" || SUMMARY_EXIT=$?
fi

echo "Run complete: $RUN_DIR"
exec 1>&3 2>&4 3>&- 4>&-
if [[ -n "$TEE_PID" ]]; then
  wait "$TEE_PID" 2>/dev/null || true
fi
exit "$SUMMARY_EXIT"
