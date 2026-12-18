#!/usr/bin/env bash
# Target-server 5-second telemetry collector (streaming docker stats + /proc + Postgres + Redis).
# Usage: monitor_target.sh <out_dir> [compose_dir] [interval_s] [db_user] [db_name]
set -euo pipefail

OUT_DIR="${1:?Usage: monitor_target.sh <out_dir> [compose_dir] [interval_s] [db_user] [db_name]}"
COMPOSE_DIR="${2:-}"
INTERVAL="${3:-5}"
DB_USER="${4:-iqb_tba_db_user}"
DB_NAME="${5:-iqb_tba_testcenter}"

mkdir -p "$OUT_DIR"
HOST_CSV="$OUT_DIR/target_host.csv"
DOCKER_CSV="$OUT_DIR/target_docker.csv"
DOCKER_PID=""
AWK_PID=""
SLEEP_PID=""
DOCKER_FIFO=""

dump_container_health() {
  local dest="$1"
  if command -v docker >/dev/null 2>&1; then
    docker ps -aq | xargs -r docker inspect --format '{{.Name}},{{.RestartCount}},{{.State.OOMKilled}},{{.State.Status}}' \
      | sed 's|^/||' > "$dest" 2>/dev/null || true
  fi
}

cleanup() {
  trap - EXIT INT TERM
  if [[ -n "$SLEEP_PID" ]]; then
    kill "$SLEEP_PID" 2>/dev/null || true
    wait "$SLEEP_PID" 2>/dev/null || true
  fi
  if [[ -n "$DOCKER_PID" ]]; then
    kill "$DOCKER_PID" 2>/dev/null || true
    wait "$DOCKER_PID" 2>/dev/null || true
  fi
  if [[ -n "$AWK_PID" ]]; then
    kill "$AWK_PID" 2>/dev/null || true
    wait "$AWK_PID" 2>/dev/null || true
  fi
  if [[ -n "$DOCKER_FIFO" ]]; then
    rm -f "$DOCKER_FIFO"
  fi
  dump_container_health "$OUT_DIR/target_health_post.csv"
  touch "$OUT_DIR/.done"
  exit 0
}
trap cleanup EXIT INT TERM

dump_container_health "$OUT_DIR/target_health_pre.csv"

# 1. Streaming docker stats in background (avoids expensive --no-stream polling).
echo "utc,container,cpu_pct,mem_usage,mem_pct,net_io,block_io,pids" > "$DOCKER_CSV"
if command -v docker >/dev/null 2>&1; then
  DOCKER_FIFO="$OUT_DIR/.docker_fifo"
  rm -f "$DOCKER_FIFO"
  mkfifo "$DOCKER_FIFO"
  awk -v interval="$INTERVAL" '
    {
      gsub(/\r|\033\[[0-9;]*[a-zA-Z]/, "", $0)
      sub(/[ \t]+$/, "", $0)
      if ($0 == "" || index($0, ",") == 0) next
      split($0, f, ",")
      name = f[1]
      now = systime()
      if (now - last[name] >= interval) {
        last[name] = now
        ts = strftime("%Y-%m-%dT%H:%M:%SZ", now, 1)
        print ts "," $0
        fflush()
      }
    }
  ' < "$DOCKER_FIFO" >> "$DOCKER_CSV" &
  AWK_PID=$!
  docker stats --format '{{.Name}},{{.CPUPerc}},{{.MemUsage}},{{.MemPerc}},{{.NetIO}},{{.BlockIO}},{{.PIDs}}' > "$DOCKER_FIFO" 2>/dev/null &
  DOCKER_PID=$!
fi

# 2. Host OS + Postgres + Redis loop every INTERVAL seconds.
echo "utc,cpu_user_pct,cpu_sys_pct,cpu_iowait_pct,cpu_steal_pct,mem_used_mb,mem_total_mb,swap_used_mb,net_rx_bytes,net_tx_bytes,tcp_estab,pg_active,pg_total,redis_mem_bytes,redis_clients" > "$HOST_CSV"

read_cpu() {
  awk '/^cpu / {print $2, $3, $4, $5, $6, $7, $8, $9}' /proc/stat
}

prev_cpu=($(read_cpu))

COMPOSE_ENV_ARGS=()
REDIS_PW=""
if [[ -n "$COMPOSE_DIR" && -d "$COMPOSE_DIR" ]]; then
  env_file=""
  if [[ -r "$COMPOSE_DIR/.env" ]]; then
    env_file="$COMPOSE_DIR/.env"
  elif [[ -r "$COMPOSE_DIR/.env.prod" ]]; then
    env_file="$COMPOSE_DIR/.env.prod"
    COMPOSE_ENV_ARGS=(--env-file "$env_file")
  fi
  if [[ -n "$env_file" ]]; then
    raw_pw="$(grep -m1 '^REDIS_PASSWORD=' "$env_file" 2>/dev/null || true)"
    if [[ -n "$raw_pw" ]]; then
      raw_pw="${raw_pw#REDIS_PASSWORD=}"
      raw_pw="${raw_pw%$'\r'}"
      if [[ ${#raw_pw} -ge 2 && ( "$raw_pw" == \"*\" || "$raw_pw" == \'*\' ) ]]; then
        raw_pw="${raw_pw:1:${#raw_pw}-2}"
      fi
      REDIS_PW="$raw_pw"
    fi
  fi
fi

while true; do
  sleep "$INTERVAL" &
  SLEEP_PID=$!
  wait "$SLEEP_PID" 2>/dev/null || true
  SLEEP_PID=""

  now_utc="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  curr_cpu=($(read_cpu))

  cpu_pcts="$(awk -v u1="${prev_cpu[0]}" -v n1="${prev_cpu[1]}" -v s1="${prev_cpu[2]}" -v i1="${prev_cpu[3]}" \
                  -v w1="${prev_cpu[4]}" -v q1="${prev_cpu[5]}" -v sq1="${prev_cpu[6]}" -v st1="${prev_cpu[7]}" \
                  -v u2="${curr_cpu[0]}" -v n2="${curr_cpu[1]}" -v s2="${curr_cpu[2]}" -v i2="${curr_cpu[3]}" \
                  -v w2="${curr_cpu[4]}" -v q2="${curr_cpu[5]}" -v sq2="${curr_cpu[6]}" -v st2="${curr_cpu[7]}" '
    BEGIN {
      du = (u2 - u1) + (n2 - n1); ds = (s2 - s1) + (q2 - q1) + (sq2 - sq1);
      di = (i2 - i1); dw = (w2 - w1); dst = (st2 - st1);
      tot = du + ds + di + dw + dst;
      if (tot <= 0) { printf "0.0,0.0,0.0,0.0"; exit }
      printf "%.1f,%.1f,%.1f,%.1f", (du*100)/tot, (ds*100)/tot, (dw*100)/tot, (dst*100)/tot
    }')"
  prev_cpu=("${curr_cpu[@]}")

  mem_vals="$(awk '
    /^MemTotal:/ {mt=$2} /^MemAvailable:/ {ma=$2}
    /^SwapTotal:/ {st=$2} /^SwapFree:/ {sf=$2}
    END { printf "%d,%d,%d", (mt-ma)/1024, mt/1024, (st-sf)/1024 }
  ' /proc/meminfo)"

  net_vals="$(awk '
    NR > 2 {
      line = $0
      sub(/^[ \t]+/, "", line)
      colon = index(line, ":")
      if (colon == 0) next
      iface = substr(line, 1, colon - 1)
      if (iface == "lo" || iface ~ /^(docker|br-|veth)/) next
      rest = substr(line, colon + 1)
      sub(/^[ \t]+/, "", rest)
      n = split(rest, f, /[ \t]+/)
      if (n >= 9) {
        rx += f[1]
        tx += f[9]
      }
    }
    END { printf "%.0f,%.0f", rx + 0, tx + 0 }
  ' /proc/net/dev)"

  tcp_estab="$(ss -s 2>/dev/null | awk '/estab/ { gsub(/[(),]/, " "); for (i=1; i<=NF; i++) if ($i=="estab") { print $(i+1); exit } }' || echo 0)"
  tcp_estab="${tcp_estab:-0}"

  pg_active=0; pg_total=0; redis_mem=0; redis_clients=0
  if [[ -n "$COMPOSE_DIR" && -d "$COMPOSE_DIR" ]] && command -v docker >/dev/null 2>&1; then
    pg_out="$(cd "$COMPOSE_DIR" && docker compose "${COMPOSE_ENV_ARGS[@]}" exec -T db psql -U "$DB_USER" -d "$DB_NAME" -t -A -F ',' \
      -c "SELECT count(*) FILTER (WHERE state='active'), count(*) FROM pg_stat_activity;" 2>/dev/null | tr -d '[:space:]' || true)"
    if [[ "$pg_out" == *,* ]]; then
      pg_active="${pg_out%%,*}"
      pg_total="${pg_out##*,}"
    fi

    if [[ -n "$REDIS_PW" ]]; then
      redis_info="$(cd "$COMPOSE_DIR" && REDISCLI_AUTH="$REDIS_PW" docker compose "${COMPOSE_ENV_ARGS[@]}" exec -T -e REDISCLI_AUTH cache-server redis-cli INFO 2>/dev/null | tr -d '\r' || true)"
    else
      redis_info="$(cd "$COMPOSE_DIR" && docker compose "${COMPOSE_ENV_ARGS[@]}" exec -T cache-server redis-cli INFO 2>/dev/null | tr -d '\r' || true)"
    fi
    if [[ -n "$redis_info" ]]; then
      redis_mem="$(awk -F: '/^used_memory:/ {print $2; exit}' <<< "$redis_info")"
      redis_clients="$(awk -F: '/^connected_clients:/ {print $2; exit}' <<< "$redis_info")"
      redis_mem="${redis_mem:-0}"
      redis_clients="${redis_clients:-0}"
    fi
  fi

  echo "$now_utc,$cpu_pcts,$mem_vals,$net_vals,$tcp_estab,$pg_active,$pg_total,$redis_mem,$redis_clients" >> "$HOST_CSV"
done
