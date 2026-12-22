#!/usr/bin/env bash
# Prints the load of a Testcenter server every 5 seconds as CSV. Runs on the server and needs access to Docker.
# Usage: monitor.sh <seconds>
set -euo pipefail
export LC_ALL=C

INTERVAL=5

if [[ ! "${1:-}" =~ ^[1-9][0-9]{0,5}$ ]]; then
  echo "Usage: $0 <seconds>" >&2
  exit 1
fi
duration=$1

# Prints the total, busy, waiting for disk (iowait) and taken by other VMs (steal) CPU time since boot
read_cpu() {
  awk '/^cpu / { print $2+$3+$4+$5+$6+$7+$8+$9, $2+$3+$4+$7+$8, $6, $9 }' /proc/stat
}

# Prints the bytes received and sent since boot, without the internal networks of Docker
read_network() {
  sed 's/:/ /' /proc/net/dev |
    awk 'NR > 2 && $1 !~ /^(lo|docker|br-|veth)/ { rx += $2; tx += $10 } END { printf "%.0f %.0f\n", rx, tx }'
}

read_memory() {
  awk '/^MemTotal:/ { total = $2 } /^MemAvailable:/ { free = $2 } END { printf "%.0f", (total - free) / 1024 }' /proc/meminfo
}

# Prints all and the active database connections, without the one of this query. The active ones run a query right now.
read_connections() {
  [[ -n "$db" ]] || { echo ,; return; }
  timeout 4 docker exec "$db" sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tA -F , -c "
    select count(*), count(*) filter (where state = '"'active'"') from pg_stat_activity
    where backend_type = '"'client backend'"' and pid <> pg_backend_pid()"' 2>/dev/null || echo ,
}

# Prints a line per container with the CPU time used since its start in microseconds and the memory in MiB, or
# "- -" if it is not running. "docker stats" would only show the CPU of the last second and miss short peaks.
# Memory is counted like in "docker stats", without files that are only cached.
read_containers() {
  local group values
  for group in "${groups[@]}"; do
    values=$(awk '
      FILENAME ~ /cpu.stat$/ && $1 == "usage_usec" { cpu = $2 }
      FILENAME ~ /memory.current$/ { memory = $1 }
      FILENAME ~ /memory.stat$/ && $1 == "inactive_file" { cached = $2 }
      END { printf "%.0f %.0f\n", cpu, (memory - cached) / 1048576 }
    ' "$group/cpu.stat" "$group/memory.current" "$group/memory.stat" 2>/dev/null) || values='- -'
    echo "$values"
  done
}

read_start_times() {
  docker inspect --format '{{.Name}} {{.State.Status}} {{.State.StartedAt}}' "${containers[@]}" 2>/dev/null || true
}

mapfile -t containers < <(docker ps --format '{{.Names}}' | sort)
if (( ${#containers[@]} == 0 )); then
  echo 'No running containers found' >&2
  exit 1
fi
groups=()
for name in "${containers[@]}"; do
  group=/sys/fs/cgroup$(sed -n 's/^0:://p' "/proc/$(docker inspect --format '{{.State.Pid}}' "$name")/cgroup")
  if [[ ! -r "$group/cpu.stat" || ! -r "$group/memory.current" ]]; then
    echo "Cannot read the CPU and memory of $name. The server needs cgroup v2." >&2
    exit 1
  fi
  groups+=("$group")
done
db=$(docker ps --filter label=com.docker.compose.service=db --format '{{.Names}}' | head -n 1)
start_times=$(read_start_times)

echo "Server: $(nproc) CPU cores, $(awk '/^MemTotal:/ { printf "%.0f", $2 / 1024 }' /proc/meminfo) MiB memory" >&2
header='timestamp,time,cpu %,cpu iowait %,cpu steal %,memory MiB,network in Mbit/s,network out Mbit/s'
header+=',db connections,db connections active'
for name in "${containers[@]}"; do
  header+=",$name cpu %,$name memory MiB"
done
echo "$header"

cpu=$(read_cpu)
network=$(read_network)
container_values=$(read_containers)
last=$EPOCHREALTIME
for (( next = INTERVAL; next <= duration; next += INTERVAL )); do
  # Skips a sample if the last one took too long, instead of falling behind
  (( next > SECONDS )) || continue
  sleep $(( next - SECONDS ))

  now=$EPOCHREALTIME
  new_cpu=$(read_cpu)
  new_network=$(read_network)
  new_container_values=$(read_containers)
  server=$(awk -v cpu="$cpu $new_cpu" -v network="$network $new_network" -v seconds="$last $now" 'BEGIN {
    split(cpu, c, " "); split(network, n, " "); split(seconds, s, " ")
    total = c[5] - c[1]; if (total <= 0) total = 1
    mbit = 8 / 1000000 / (s[2] - s[1])
    printf "%.1f,%.1f,%.1f", 100 * (c[6] - c[2]) / total, 100 * (c[7] - c[3]) / total, 100 * (c[8] - c[4]) / total
    printf " %.1f,%.1f", (n[3] - n[1]) * mbit, (n[4] - n[2]) * mbit
  }')
  # As in "docker stats", 100 % is one CPU core. Containers that are not running get empty values.
  container_columns=$(paste -d ' ' <(echo "$container_values") <(echo "$new_container_values") |
    awk -v seconds="$last $now" '
      BEGIN { split(seconds, s, " ") }
      $3 == "-" { printf ",,"; next }
      $1 == "-" || $3 < $1 { printf ",,%s", $4; next }
      { printf ",%.1f,%s", ($3 - $1) / 10000 / (s[2] - s[1]), $4 }')
  printf '%(%s,%Y-%m-%d %H:%M:%S)T' "${now%.*}"
  echo ",${server% *},$(read_memory),${server#* },$(read_connections)$container_columns"
  cpu=$new_cpu
  network=$new_network
  container_values=$new_container_values
  last=$now
done

if [[ "$(read_start_times)" == "$start_times" ]]; then
  echo 'No container stopped or restarted.' >&2
else
  echo 'Containers stopped or restarted during the measurement. Before and after:' >&2
  diff <(echo "$start_times") <(read_start_times) >&2 || true
fi
