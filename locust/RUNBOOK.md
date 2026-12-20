# IQB Testcenter Load Test Runbook (V1)

V1 tests HTTP/HTTPS pupils only (`traefik`, `frontend`, `backend`, `file-server`, `db`, `cache-server`). WebSockets (`broadcaster`) and teacher monitors are V2. Label all V1 reports **"V1 HTTP/HTTPS only (no WebSockets / no teachers)"**.

For [Python setup](README.md#setup), [data generation flags](README.md#generate-test-data), and [manual commands & tests](README.md#running-tests), see [README.md](README.md).

<a name="machine-setup" id="machine-setup"></a>
## 1. Machine Setup

Run Locust and Testcenter on separate **dedicated-vCPU** VMs in the same datacenter, talking over HTTPS through Traefik.

### Load Machine Tuning

1. **Open file descriptors** (need `>= 65535` for 5k pupils + headroom; permanent via `/etc/security/limits.conf`):
   ```bash
   ulimit -n 65535
   ```
2. **Ephemeral ports** (~55k ports for `TIME_WAIT` reuse; permanent via `/etc/sysctl.conf`):
   ```bash
   sudo sysctl -w net.ipv4.ip_local_port_range="10240 65535"
   ```
3. **NTP clock sync on both machines** (`run.sh` fails if clock drift exceeds `100 ms`):
   ```bash
   timedatectl status
   sudo timedatectl set-ntp true   # if not active
   ```

<a name="target-ssh-user-permissions" id="target-ssh-user-permissions"></a>
### Target SSH User Permissions (/config)

When `TARGET_SSH_HOST` is set, `run.sh` runs `monitor_target.sh` and `check_integrity.py` over non-interactive SSH without `sudo` *on the target machine*. The SSH user needs:

1. **Passwordless SSH and `scp` (`BatchMode=yes`):** key auth, host key in `~/.ssh/known_hosts`, `scp` (or `scp -O` if SFTP is off), and write access to `/tmp`.
2. **`docker` group membership:** needed for `docker ps/inspect/stats` and `docker compose exec -T` (`sudo usermod -aG docker <user>`, then re-login; note this is root-equivalent on the target VM).
3. **Read access to `TARGET_COMPOSE_DIR`:** execute (`+x`) on the directory and read (`+r`) on the Compose YAML files plus `.env` or `.env.prod` (needed for Compose variable interpolation and `REDIS_PASSWORD`; if unreadable, Redis metrics fall back to `0` and `docker compose exec` may fail).
4. **Standard Linux tools:** `bash`, `awk`, `date`, `ss`, `pkill`, `pgrep`, `mkfifo`, and `/proc/{stat,meminfo,net/dev}`. No `sudo` is used during runs.

`run.sh` checks SSH, clock drift, Docker access, `TARGET_COMPOSE_DIR`, and Postgres connectivity automatically before starting a run. To verify manually from the load machine:
```bash
ssh -o BatchMode=yes <TARGET_USER>@<TARGET_HOST> \
  'cd <TARGET_COMPOSE_DIR> && docker ps --format "{{.Names}}" && docker compose exec -T db psql -U <TARGET_DB_USER> -d <TARGET_DB_NAME> -tAc "SELECT 1;"'
```

<a name="bandwidth-check" id="bandwidth-check"></a>
### Bandwidth Check

5,000 pupils downloading ~8 MB over 10 min needs ~533 Mbit/s (~67 MB/s). Target at least 1 Gbit/s (2 Gbit/s preferred):
```bash
# On target host:
iperf3 -s -1

# On load machine (-R tests target -> load):
iperf3 -c <TARGET_IP> -t 10 -R
```

If port `5201` is blocked, test over SSH or HTTPS from the load machine:
```bash
# Via SSH (MB/s * 8 = Mbit/s):
ssh <TARGET_USER>@<TARGET_HOST> 'dd if=/dev/zero bs=1M count=20 status=none' | dd of=/dev/null bs=1M status=progress

# Via HTTPS (8 parallel downloads of the frontend bundle):
JS="$(curl -sk https://<TARGET_HOST>/ | grep -oE 'main[^"]+\.js' | head -n 1)"
SIZE="$(curl -skI "https://<TARGET_HOST>/$JS" | awk 'tolower($1)=="content-length:" {gsub(/\r/,"",$2); print $2}')"
T0=$(date +%s%3N); for w in $(seq 1 8); do curl -sk $(yes "https://<TARGET_HOST>/$JS" | head -n 100) >/dev/null & done; wait; T1=$(date +%s%3N)
awk -v b=$((SIZE * 800)) -v ms=$((T1 - T0)) 'BEGIN { mbs=(b/1048576)/(ms/1000); printf "%.1f MB/s (%.0f Mbit/s)\n", mbs, mbs*8 }'
```

<a name="prepare-target" id="prepare-target"></a>
## 2. Prepare Target & Reset Between Runs

1. Copy your Testcenter booklet/unit/resource folder onto the load machine and generate `data/Testtakers.xml`, `data/accounts.csv`, and `data/booklet_manifest.json` ([README.md §2](README.md#generate-test-data)).
2. Upload `data/Testtakers.xml` and the booklet/units/resources into the target workspace via the Testcenter Admin UI.
3. Take one clean baseline snapshot on the target host (dumps Postgres + `backend_vol`; keeps Traefik TLS certs):
   ```bash
   cd <TARGET_COMPOSE_DIR>
   make testcenter-backup
   ```

Restore before every official run (or use `make testcenter-dump-db` / `make testcenter-restore-db` when only DB state changed), wait ~10 s, and confirm `curl -skf https://<TARGET_HOST>/api/version` returns `200`:
```bash
cd <TARGET_COMPOSE_DIR>
make testcenter-restore BACKUP=backup/<UTC-timestamp>
```

<a name="running-benchmarks" id="running-benchmarks"></a>
## 3. Running Benchmarks

From `locust/` on the load machine:

1. Configure `config/target.env` from `config/target.env.template`:
   - Required: `TARGET_URL`, `TARGET_WORKSPACE`, `TARGET_ALLOW_LOADTEST=true`, `TARGET_ALLOWED_HOST` (exact hostname/IP from `TARGET_URL`), plus `TARGET_BOOKLET_MANIFEST` and `TARGET_ACCOUNTS_CSV` for `exam` runs.
   - **Self-signed / lab TLS certs (common on internal Traefik test VMs):** set `TARGET_TLS_INSECURE=true` (or `TARGET_TLS_CA=/path/to/ca.pem` if using a custom internal CA); otherwise `run.sh` preflight fails on SSL verification.
   - **Target monitoring & DB checks:** set `TARGET_SSH_HOST`, `TARGET_SSH_USER`, `TARGET_COMPOSE_DIR`, `TARGET_DB_NAME`, and `TARGET_DB_USER` (or leave `TARGET_SSH_HOST=` empty to skip remote monitoring).
2. Run `probe` (2-minute reachability and DB-connect check):
   ```bash
   ./scripts/run.sh probe v1-check
   ```
3. Run `smoke` (1 class = 30 pupils, full Postgres integrity check):
   ```bash
   ./scripts/run.sh smoke v1-check
   ```
   - Add `--local` if Testcenter runs on the same host.
   - Without SSH access, leave `TARGET_SSH_HOST=` empty to skip remote steps. You can still run `scripts/monitor_target.sh` directly on the target host, copy its CSVs into the run folder, and re-run `scripts/summarize.py`.

4. Scale up (e.g., a copy of `scenarios/smoke.json` with `classes: 17`, `arrival_window_s: 120`): regenerate and re-upload `Testtakers.xml` + `accounts.csv` for at least `classes * pupils_per_class` pupils first, then run with multiple workers:
   ```bash
   ./scripts/run.sh scenarios/medium.json v1-500p --processes 4
   ```

<a name="reading-results" id="reading-results"></a>
## 4. Reading Results

Inspect `locust/results/<timestamp>_<scenario>_<label>/`:
- `summary.{md,html,pdf,json}` — verdict (`PASS` / `FAIL` / `INVALID`), telemetry warnings, 3-panel timeline chart (1 s RPS, `p50`/`p95` latency, cohort milestone progress), Pupil Milestones table (`p50`/`p95`/`p99`/`p100` + `Wait p95`), HTTP endpoint stats, DB integrity, host `Avg/Peak CPU` + `Peak iowait` + `Peak steal`, and per-container peaks. Uncollected metrics display as `N/A`.
- `report.html` — Locust's interactive per-endpoint report.
- `run.log` — full run stdout/stderr (`run.sh` exits `0 = PASS`, `1 = FAIL`, `2 = INVALID`).
- `target_host.csv` — host CPU (`user`, `sys`, `iowait`, `steal`), RAM, swap, Postgres, and NIC counters (`tcp_estab` counts host-namespace sockets only, not NATed connections inside `traefik`).

<a name="bottleneck-reference" id="bottleneck-reference"></a>
### Bottleneck Reference

| Symptom | Likely Cause |
| --- | --- |
| `INVALID`: load CPU > 75% or login lag > 2 s | Load generator saturated; increase `--processes` or VM size. |
| `INVALID`: target `steal` > 5% | Shared hypervisor contention; use dedicated vCPUs. |
| Write endpoints (`PUT /login`, `PATCH /*/state`, `PUT /*/response`) slow (300–2,000 ms) while `GET`s stay fast, CPU < 20%, and `Peak iowait` > 5% (in `LAZY` mode, `All resources loaded` may finish before `Test started`) | Postgres disk/fsync bottleneck or storage throttling; check `iostat -xz 1` on target. |
| `/api/*` slow with host CPU < 50% and `backend` PIDs near `150` | Apache `mpm_prefork` default `MaxRequestWorkers 150`. |
| Max PG connections near `500` | Non-persistent PHP PDO connections exhausting Postgres pool. |
| `file-server` net-out saturates NIC during arrival wave | Host-to-host bandwidth limit (`iperf3` check). |
| `missing > 0` or `mismatched > 0` in DB integrity | Answer loss or timestamp rejection; inspect `integrity.json`. |
| `Telemetry Warnings`: account shortfall or `N/A` metrics | `accounts.csv` has fewer classes than configured, or `TARGET_SSH_HOST` is empty. |
