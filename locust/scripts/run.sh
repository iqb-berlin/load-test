#!/usr/bin/env bash
# Single-command V1 load test orchestrator.
# Usage: ./scripts/run.sh <scenario> [label] [--local] [--processes N] [--target-env PATH] [--allow-shortfall]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOCUST_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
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

SCENARIO="${1:?Usage: ./scripts/run.sh <scenario> [label] [--local] [--processes N]}"
shift
LABEL="run"
if [[ $# -gt 0 && "$1" != --* ]]; then
  LABEL="$1"
  shift
fi

LOCAL_TARGET=0
PROCESSES=1
TARGET_ENV="$LOCUST_DIR/config/target.env"
ALLOW_SHORTFALL=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --local) LOCAL_TARGET=1; shift ;;
    --processes) PROCESSES="$2"; shift 2 ;;
    --target-env) TARGET_ENV="$2"; shift 2 ;;
    --allow-shortfall) ALLOW_SHORTFALL=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

if [[ -z "$PYTHON" || -z "$LOCUST" || ! -x "$PYTHON" || ! -x "$LOCUST" ]]; then
  echo "ERROR: Python/Locust not found. Activate your venv (source <venv>/bin/activate) or create locust/.venv." >&2
  exit 2
fi

if [[ ! -f "$TARGET_ENV" ]]; then
  echo "ERROR: $TARGET_ENV not found. Copy config/target.env.template to config/target.env first." >&2
  exit 2
fi

# 1. Validate target.env + scenario via config_loader and extract key fields.
eval "$("$PYTHON" -c "
import shlex, sys
sys.path.insert(0, '$LOCUST_DIR/src')
import config_loader
s = config_loader.load_scenario('$SCENARIO')
t = config_loader.load_env('$TARGET_ENV')
mode = s['mode']
users = s['users'] if mode == 'probe' else s['classes'] * s['pupils_per_class']
run_time_s = s['duration_s'] if mode == 'probe' else int(s['arrival_window_s'] + s['exam_duration_s'] + 120)
vals = {
    'SCENARIO_NAME': s['name'],
    'SCENARIO_MODE': mode,
    'TOTAL_USERS': str(users),
    'RUN_TIME_S': str(run_time_s),
    'TARGET_URL': t['TARGET_URL'],
    'TARGET_TLS_CA': t.get('TARGET_TLS_CA', ''),
    'TARGET_TLS_INSECURE': t.get('TARGET_TLS_INSECURE', 'false'),
    'TARGET_WORKSPACE': t['TARGET_WORKSPACE'],
    'TARGET_ACCOUNTS_CSV': t.get('TARGET_ACCOUNTS_CSV', ''),
    'TARGET_SSH_HOST': t.get('TARGET_SSH_HOST', ''),
    'TARGET_SSH_USER': t.get('TARGET_SSH_USER', ''),
    'TARGET_COMPOSE_DIR': t.get('TARGET_COMPOSE_DIR', '/opt/testcenter'),
    'TARGET_DB_NAME': t.get('TARGET_DB_NAME', 'iqb_tba_testcenter'),
    'TARGET_DB_USER': t.get('TARGET_DB_USER', 'iqb_tba_db_user'),
    'TARGET_ALLOW_LOADTEST': t.get('TARGET_ALLOW_LOADTEST', ''),
    'TARGET_ALLOWED_HOST': t.get('TARGET_ALLOWED_HOST', ''),
}
for k, v in vals.items():
    print(f'{k}={shlex.quote(v)}')
")"

# 2. Preflight safety & health checks.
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

CURL_ARGS=(-sf --max-time 10)
if [[ "${TARGET_TLS_INSECURE,,}" == "true" ]]; then
  CURL_ARGS+=(-k)
elif [[ -n "$TARGET_TLS_CA" ]]; then
  CURL_ARGS+=(--cacert "$TARGET_TLS_CA")
fi
curl "${CURL_ARGS[@]}" "$TARGET_URL/health" >/dev/null || { echo "PREFLIGHT FAILED: $TARGET_URL/health unreachable" >&2; exit 2; }
curl "${CURL_ARGS[@]}" "$TARGET_URL/api/version" >/dev/null || { echo "PREFLIGHT FAILED: $TARGET_URL/api/version unreachable" >&2; exit 2; }

SSH_DEST=""
CLOCK_OFFSET_MS=0
SKIPPED_REMOTE_MONITOR=0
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
      echo "PREFLIGHT FAILED: SSH to $SSH_DEST failed." >&2; exit 2;
    }
    abs_offset="${CLOCK_OFFSET_MS#-}"
    if [[ "$abs_offset" -gt 100 ]]; then
      echo "PREFLIGHT FAILED: Clock offset between load machine and target is ${CLOCK_OFFSET_MS}ms (limit: 100ms)." >&2
      exit 2
    fi
  fi
fi

# 3. Create immutable run folder + manifest.json.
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

GIT_SHA="$(git -C "$LOCUST_DIR" rev-parse --short HEAD 2>/dev/null || echo unknown)"
"$PYTHON" -c "
import json, os, platform, sys
from datetime import datetime, timezone
sys.path.insert(0, '$LOCUST_DIR/src')
import config_loader
manifest = {
    'run_id': '$RUN_ID',
    'utc_start': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
    'git_sha': '$GIT_SHA',
    'target_url': '$TARGET_URL',
    'workspace': '$TARGET_WORKSPACE',
    'clock_offset_ms': int('$CLOCK_OFFSET_MS'),
    'target_monitoring_enabled': ('$LOCAL_TARGET' == '1') or bool('$SSH_DEST'),
    'integrity_expected': ('$SCENARIO_MODE' == 'exam') and ('$LOCAL_TARGET' == '1' or bool('$SSH_DEST')),
    'load_host': {'hostname': platform.node(), 'cpus': os.cpu_count()},
    'scenario': config_loader.load_scenario('$SCENARIO'),
}
with open('$RUN_DIR/manifest.json', 'w', encoding='utf-8') as f:
    json.dump(manifest, f, indent=2)
"

# 4. Generate schedule.csv for exam scenarios (live file in /tmp, redacted copy in results).
WORK_SCHEDULE_CSV=""
if [[ "$SCENARIO_MODE" == "exam" ]]; then
  ACCOUNTS_PATH="$TARGET_ACCOUNTS_CSV"
  [[ "$ACCOUNTS_PATH" != /* ]] && ACCOUNTS_PATH="$LOCUST_DIR/$ACCOUNTS_PATH"
  WORK_SCHEDULE_CSV="$(mktemp "${TMPDIR:-/tmp}/tc_schedule_XXXXXX")"
  chmod 600 "$WORK_SCHEDULE_CSV"
  trap 'rm -f "${WORK_SCHEDULE_CSV:-}"' EXIT INT TERM
  SCHEDULER_ARGS=(
    --accounts "$ACCOUNTS_PATH"
    --scenario "$SCENARIO"
    --out "$WORK_SCHEDULE_CSV"
    --redacted-out "$RUN_DIR/schedule.csv"
  )
  [[ "$ALLOW_SHORTFALL" -eq 1 ]] && SCHEDULER_ARGS+=(--allow-shortfall)
  "$PYTHON" "$LOCUST_DIR/src/scheduler.py" "${SCHEDULER_ARGS[@]}"
  SCHEDULED_USERS=$(( $(wc -l < "$WORK_SCHEDULE_CSV") - 1 ))
  if (( SCHEDULED_USERS > 0 && SCHEDULED_USERS < TOTAL_USERS )); then
    TOTAL_USERS="$SCHEDULED_USERS"
  fi
fi

# 5. Start outbound & target monitors with guaranteed trap cleanup.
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
  if [[ -n "${WORK_SCHEDULE_CSV:-}" ]]; then
    rm -f "$WORK_SCHEDULE_CSV"
    WORK_SCHEDULE_CSV=""
  fi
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
  scp_copy "$SCRIPT_DIR/monitor_target.sh" "$SSH_DEST:$REMOTE_MON_SCRIPT"
  ssh -o BatchMode=yes -o LogLevel=ERROR "$SSH_DEST" \
    "chmod +x '$REMOTE_MON_SCRIPT' && '$REMOTE_MON_SCRIPT' '$REMOTE_MON_DIR' '$TARGET_COMPOSE_DIR' 5 '$TARGET_DB_USER' '$TARGET_DB_NAME'" &
  TARGET_MON_PID=$!
fi

# 6. Run Locust headless.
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

# 7. Stop monitors, merge pupils_*.csv, run integrity check + summary.
cleanup

if [[ "$SCENARIO_MODE" == "exam" ]]; then
  "$PYTHON" -c "
import csv, pathlib
run_dir = pathlib.Path('$RUN_DIR')
files = sorted(run_dir.glob('pupils_*.csv'))
if files:
    rows = []
    fieldnames = None
    for f in files:
        with f.open(encoding='utf-8', newline='') as fh:
            r = csv.DictReader(fh)
            fieldnames = fieldnames or r.fieldnames
            rows.extend(r)
    with (run_dir / 'pupils.csv').open('w', encoding='utf-8', newline='') as out:
        w = csv.DictWriter(out, fieldnames=fieldnames)
        w.writeheader()
        w.writerows(rows)
"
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
