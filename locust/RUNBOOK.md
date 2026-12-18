# IQB Testcenter Load Test Runbook (V1)

> **Audience:** Engineers executing real benchmark runs on a dedicated load machine + target Testcenter server (OS tuning, bandwidth checks, clean DB resets, and reading verdicts). For local setup, data-generator flags, Web UI, and unit tests, see [README.md](README.md).
>
> **V1 Scope Reminder:** V1 tests the full HTTP/HTTPS path (`traefik`, `frontend`, `backend`, `file-server`, `db`, `cache-server`) with simulated pupils only. WebSockets (`broadcaster`) and teacher monitors are added in V2. Always label V1 results **"V1 HTTP/HTTPS only (no WebSockets / no teachers)"**.

---

## 1. Two-Machine Setup & OS Tuning

Never benchmark Testcenter from the same machine that runs Locust (they compete for CPU, RAM, and sockets). Use two **dedicated-vCPU** VMs in the same datacenter talking over **HTTPS through Traefik**.

### Load Machine Setup

1. **File descriptors (`ulimit -n`):**
   ```bash
   ulimit -n          # check current limit (need >= 65535: 5k pupils + 5k WebSockets + headroom)
   ulimit -n 65535    # raise max open connections for this shell (permanent: /etc/security/limits.conf)
   ```

2. **Ephemeral ports (`ip_local_port_range`):**
   ```bash
   sysctl net.ipv4.ip_local_port_range                       # check current outgoing port range (default ~28k)
   sudo sysctl -w net.ipv4.ip_local_port_range="10240 65535" # ~55k ports above common service ports (<10240) for TIME_WAIT reuse (resets on reboot; permanent: /etc/sysctl.conf)
   ```

3. **NTP clock sync (check on BOTH machines):**
   ```bash
   timedatectl status                 # check: "System clock synchronized: yes" & "NTP service: active" (run.sh requires <=100ms drift to align CSV timelines)
   sudo timedatectl set-ntp true      # enable automatic UTC clock sync if inactive
   ```

### Host-to-Host Bandwidth Check (`iperf3`)
5,000 pupils × ~8 MB startup downloads over 10 min needs **~533 Mbit/s** (~67 MB/s). Run a 10-second check before large runs — you want at least **1 Gbit/s** (ideally ≥ 2 Gbit/s for headroom):
```bash
# Step 1 — start listener on the target host FIRST (exits automatically after 1 test):
iperf3 -s -1

# Step 2 — then run client on the load machine (-R measures target -> load download speed):
iperf3 -c <TARGET_IP> -t 10 -R
```
If port `5201` is blocked by a firewall, use either fallback from the load machine:
```bash
# Option A (with SSH access — multiply MB/s x 8 for Mbit/s):
ssh <TARGET_USER>@<TARGET_HOST> 'dd if=/dev/zero bs=1M count=20 status=none' | dd of=/dev/null bs=1M status=progress

# Option B (no SSH needed — 8 parallel HTTPS downloads of Testcenter's public main JS bundle):
JS="$(curl -sk https://<TARGET_HOST>/ | grep -oE 'main[^"]+\.js' | head -n 1)"
SIZE="$(curl -skI "https://<TARGET_HOST>/$JS" | awk 'tolower($1)=="content-length:" {gsub(/\r/,"",$2); print $2}')"
T0=$(date +%s%3N); for w in $(seq 1 8); do curl -sk $(yes "https://<TARGET_HOST>/$JS" | head -n 100) >/dev/null & done; wait; T1=$(date +%s%3N)
awk -v b=$((SIZE * 800)) -v ms=$((T1 - T0)) 'BEGIN { mbs=(b/1048576)/(ms/1000); printf "%.1f MB/s (%.0f Mbit/s)\n", mbs, mbs*8 }'
```

---

## 2. Prepare Target Testcenter & Golden Snapshot

1. Copy a Testcenter workspace folder (e.g., `sampledata/` from `iqb-berlin/testcenter`, or your own booklet XML + unit XMLs + resource files) onto the **load machine** — this repo intentionally does not bundle assessment files, and `booklet_manifest.json` is required for all `exam` runs.
2. Generate accounts (`Testtakers.xml` + `accounts.csv`) and `data/booklet_manifest.json` on the load machine (see [README.md §2 — Generate Test Data](README.md#2-generate-test-data-scriptsgenerate_datapy)).
3. Upload `data/Testtakers.xml` and your booklet/units/resources into the target workspace via the Testcenter Admin UI.
4. Take a **one-time clean snapshot** on the target host *before* running any load tests (dumps Postgres + `backend_vol` with SHA-256 checksums; leaves Traefik TLS certs untouched):
```bash
cd /opt/testcenter
make testcenter-backup
# Note the printed backup path, e.g.: backup/2026-12-17T00-50-00Z
```

### Clean Reset (Before Every Official Run)
```bash
cd /opt/testcenter
make testcenter-restore BACKUP=backup/<UTC-timestamp>
```
*(For a faster DB-only reset between runs when workspace files haven't changed, you can also use `make testcenter-dump-db` / `make testcenter-restore-db`.)*
Wait ~10 seconds and confirm `curl -skf https://<TARGET_HOST>/api/version` returns HTTP 200.

---

## 3. Running Your First Verification (`probe` → `smoke`)

From the load machine inside `locust/`:

1. **Configure `config/target.env`:**
   ```bash
   cp config/target.env.template config/target.env
   # Edit TARGET_URL, TARGET_WORKSPACE, TARGET_SSH_HOST, TARGET_SSH_USER,
   # TARGET_ALLOW_LOADTEST=true, TARGET_ALLOWED_HOST=<hostname>
   ```

2. **Run `probe` (2 min reachability & DB-connect baseline):**
   ```bash
   ./scripts/run.sh probe v1-check
   ```

3. **Run `smoke` (1 class = 30 pupils, ~3 min exam, full Postgres answer check):**
   ```bash
   ./scripts/run.sh smoke v1-check
   ```
   - Pass `--local` if Testcenter runs on the same machine.
   - **No SSH access from the load machine?** Leave `TARGET_SSH_HOST=` empty in `config/target.env` so `run.sh` skips SSH steps automatically. You can still copy `scripts/monitor_target.sh` onto the target host and run it standalone during the test (`./monitor_target.sh /tmp/tc_mon /opt/testcenter 5`), then copy its CSVs into your run folder and re-run `./.venv/bin/python scripts/summarize.py --run-dir <run_folder>`.

4. **Scale up to a medium test** (e.g., edit a copy of `scenarios/smoke.json` with `classes: 17` for ~510 pupils, `arrival_window_s: 120`, and run with `--processes 4`):
   ```bash
   ./scripts/run.sh scenarios/medium.json v1-500p --processes 4
   ```

---

## 4. Reading the Results

Open `locust/results/<timestamp>_<scenario>_<label>/`:
- **`summary.md` / `summary.html` / `summary.pdf`** — start here for the **`PASS` / `FAIL` / `INVALID`** verdict, HTTP endpoint latency/RPS table, DB answer integrity (in `exam` runs), and peak CPU/RAM/PIDs per container.
- **`report.html`** — Locust's interactive endpoint latency & RPS charts.
- **`run.log`** — full terminal and Locust output captured during the run (`run.sh` also exits with `0 = PASS`, `1 = FAIL`, `2 = INVALID`).
- **`target_host.csv`** — host-level CPU, RAM, swap, Postgres, and network telemetry. Note that `tcp_estab` is collected via `ss -s` in the host network namespace (e.g., SSH sessions) and does **not** count NATed HTTPS connections terminated inside the `traefik` Docker container network namespace.

### Quick Bottleneck Guide
| What You See in `summary.md` | Likely Cause |
| --- | --- |
| `INVALID`: Load machine CPU > 75% or login lag > 2s | Load generator saturated — increase `--processes` or use a larger load VM. |
| `INVALID`: Target VM `steal` > 5% | Shared cloud hypervisor noisy neighbor — switch to dedicated vCPU VM. |
| `/api/*` slow while host CPU < 50% and `backend` PIDs near `150` | Apache `mpm_prefork` default `MaxRequestWorkers 150`. |
| Max PG connections near `500` | Every PHP request opens a non-persistent PDO connection. |
| `file-server` net-out saturates NIC during login wave | Network link bottleneck from startup downloads (`iperf3` check). |
| `missing > 0` or `mismatched > 0` in Postgres Integrity | Silent answer loss or stale-timestamp rejection — inspect `integrity.json`. |
