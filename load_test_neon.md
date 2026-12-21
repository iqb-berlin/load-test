# IQB Testcenter Load Test Plan (`load_test_neon.md`)

**Audience:** Two strong mid-level engineers who know Python, Docker, Linux, Postgres, HTTP, and WebSockets well, have run the existing scripts in `locust/`, and are building their first professional, statistically trustworthy load-test suite.

**Target Testcenter Baseline:** Verified directly against [`iqb-berlin/testcenter`](https://github.com/iqb-berlin/testcenter) at commit `cc91748` (December 2026: PostgreSQL 18.4, Redis 8.0, Traefik 3.6, PHP 8.3/Apache, NestJS/Node 24 broadcaster, nginx frontend + Lua file-server, `STORAGE_DRIVER=filesystem`, `BRUTE_FORCE_PROTECTION` disabled, `lock_test_on_termination=OFF` by default).

**Execution Strategy:**
- **Version 1 (MVP):** Built inside `locust/` by **1 engineer + LLM in 2 working days (~16 hours)**. Produces an honest, multi-worker, instrumented, data-verified pupil load test and first real capacity signal with zero throwaway code.
- **Version 2 (Final Form):** Built on top of V1 by **2 engineers in parallel (~5–8 engineering days + ~2–3 days of baseline execution)**. Adds real-browser calibration, all 5,167 WebSockets (pupils + teachers), fast safety-gated resets, multi-run A/B statistical comparison, synchronized timeline charts, and the official single-server 5,000-pupil sizing baseline.

> [!NOTE]
> This plan supersedes three earlier drafts ([`LOAD_TEST_PLAN (copy).md`](LOAD_TEST_PLAN%20%28copy%29.md), [`LOAD_TEST_PLAN.md`](LOAD_TEST_PLAN.md), and [`LOAD_TEST_SUITE_PLAN.md`](LOAD_TEST_SUITE_PLAN.md)) after a claim-by-claim adversarial verification against both this repository and Testcenter `cc91748`. See **[Appendix A](#appendix-a-adversarial-review--verified-claim-ledger)** for every verified fact, corrected falsehood, and resolved design conflict.

---

## Table of Contents

1. [Part 1: Goal, System Topology & Load-Testing Fundamentals](#part-1-goal-system-topology--load-testing-fundamentals)
2. [Part 2: Scenarios, Telemetry, Validity & Pass/Fail Criteria](#part-2-scenarios-telemetry-validity--passfail-criteria)
3. [Part 3: Version 1 — 2-Day MVP (1 Engineer + LLM)](#part-3-version-1--2-day-mvp-1-engineer--llm)
4. [Part 4: Version 2 — Final Production Suite (2-Man Team)](#part-4-version-2--final-production-suite-2-man-team)
5. [Appendix A: Adversarial Review & Verified Claim Ledger](#appendix-a-adversarial-review--verified-claim-ledger)

---

## Part 1: Goal, System Topology & Load-Testing Fundamentals

### 1.1 What We Are Answering

German federal states run large digital assessments (e.g., VERA, PISA) on a **single IQB Testcenter server without Kubernetes**. Two distinct stress patterns hit that server:

1. **The 08:00 startup wave:** Classes of ~30 pupils + 1 teacher log in over a tight morning window, download the Angular app, start their booklet, and pull several megabytes of item players and media files while opening live WebSocket channels.
2. **The 30–60 minute sustained exam:** All ~5,000 pupils move through units, save responses, and send state updates while ~167 teachers keep group monitors open receiving real-time updates.

**Canonical target load:** **5,000 pupils + 167 teachers = 5,167 concurrent users** (166 classes of 30 pupils + 1 class of 20 pupils, each paired with 1 `monitor-group` teacher).

We currently have **no baseline**. This suite exists to answer exactly two engineering questions:

1. **Single-server hardware sizing:** What CPU, RAM, disk, and network specification does one Testcenter host need to run 5,000 pupils + 167 teachers cleanly with safe headroom—and which default Testcenter container limits hit a wall before hardware even saturates?
2. **Before/after regression testing:** When we change Testcenter code or server/container config, did performance genuinely improve or regress beyond normal run-to-run noise?

### 1.2 Real System Architecture (Two Machines, Exact `cc91748` Stack)

Never run Locust on the same machine as Testcenter—they fight over CPU, RAM, file descriptors, and loopback buffers, making sizing numbers meaningless. Keep **both machines in the same datacenter** (dedicated vCPU VMs, not burstable/shared cores) talking over **HTTPS through Traefik** (just like production, because 5,167 simultaneous TLS handshakes are real CPU work), without routing 40 GB of traffic across the noisy public internet.

```mermaid
flowchart LR
    subgraph LM["Load Machine (Dedicated vCPU, same DC)"]
        RUN["locust/scripts/run.sh"]
        LOC["Locust: 1 master + N workers (FastHttpUser + WS)"]
        LMON["Local Monitor (CPU, RAM, FDs, sockets)"]
        RES[("locust/results/run_id/")]
    end

    subgraph TG["Target Testcenter Host (Official Docker Compose TLS)"]
        TRA["traefik (v3.6: TLS :443)"]
        FE["frontend (nginx: SPA + proxy /api, /fs, /bs)"]
        BE["backend (PHP 8.3 + Apache mpm_prefork)"]
        FS["file-server (nginx + Lua)"]
        BC["broadcaster (Node 24 / NestJS ws)"]
        DB[("db (Postgres 18.4, max_connections=500)")]
        RD[("cache-server (Redis 8.0, 1 GB)")]
        TMON["Target Monitor (streaming docker stats + /proc + pg)"]
    end

    LOC -- "HTTPS :443 + WSS /bs/public/ws" --> TRA
    TRA --> FE
    FE -- "/health (200 direct)" --> FE
    FE -- "/api/*" --> BE
    FE -- "/fs/*" --> FS
    FE -- "/bs/public/ws" --> BC
    BE -- "non-persistent PDO / req" --> DB
    BE --> RD
    BE -- "HTTP push" --> BC
    FS -- "group-token lookup" --> RD
    RUN -- "SSH: preflight, reset, monitor, SQL check" --> TMON
    RUN --> LOC
    LMON --> RES
    TMON -. "rsync/scp after run" .-> RES
```

**Exact Docker Compose service names in `iqb-berlin/testcenter@cc91748`:**
`traefik`, `frontend`, `backend`, `file-server`, `broadcaster`, `db`, `cache-server`. *(Note: Do **not** script against `file-service`, `broadcasting-service`, or `cache`—those container names do not exist in Testcenter's `docker-compose.yml`.)*

### 1.3 Six Load-Testing Traps That Trip Up Strong Engineers

If you have never built a professional load test before, these six concepts are the entire difference between trustworthy engineering numbers and wildly misleading graphs.

#### Trap 1: Averages hide classroom freezes; `max` creates false alarms
- **Average latency** smooths out disasters: if 95% of saves take 50 ms and 5% hang for 15 seconds, the average is only 800 ms while 250 pupils are staring at frozen screens.
- **`max` (100th percentile)** is too noisy as a hard pass/fail gate: across 300,000+ saves in an hour, a single TCP retransmit or GC pause can create one 3.2 s outlier and falsely fail an otherwise rock-solid server.
- **What we do:** Gate on **`p95`** (95% of requests finished at or below this time) and **`p99`** (99% finished at or below this time), require **zero fatal user/save failures after retries**, and still log `max` for investigation.

#### Trap 2: Coordinated Omission & why standard Locust `wait_time` + `LoadTestShape` breaks
- In standard Locust (`unit_navigation.py`), each user runs a **closed loop**: send request → wait for response → `sleep(wait_time)` → send next request.
- When Testcenter slows down (say responses jump from 0.1 s to 5 s), every simulated pupil automatically slows down its sending rate! Load drops right when the server struggles, masking collapse and making a slow build look artificially calm. This famous failure mode is called **Coordinated Omission**.
- **Bonus Locust trap (`LoadTestShape` + `StopUser`):** We inspected Locust's `shape_worker` source code. Every time a `LoadTestShape` transitions to a new tick/stage, Locust calls `start(user_count=...)` against the count of *currently running* users. If 40 pupils failed login and exited via `StopUser()`, Locust **silently spawns 40 replacement users** on the next wave—destroying deterministic account pools and hiding dropouts!
- **What we do:** Skip `LoadTestShape` completely. Generate a deterministic **`schedule.csv`** upfront (account, role, class, `planned_login_offset_s`, `rng_seed`). Spawn all `N` users once (`-u N -r 500`), pass a `common_start_epoch` a few seconds in the future, and let each greenlet sleep until its scheduled login time. During the exam, schedule actions against fixed clock offsets:
  - **Explicit overdue-action rule (no catch-up bursts!):** Suppose save #1 is due at `t=30s`, save #2 at `t=60s`, save #3 at `t=90s`. If save #1 finishes late at `t=72s`, save #2 is already overdue by 12 s. We send **one** current update immediately (recording `lateness = 12s`), never fire multiple missed saves back-to-back in a burst, and if multiple slots were skipped (e.g., finished at `t=105s`), we record the skipped slots as `missed_actions` and emit the latest unit state/answer cleanly at `t=105s` so expected final state stays 100% deterministic.

#### Trap 3: Never let the load generator lie to you (4 Locust-specific landmines)
If the load machine runs out of CPU, sockets, or memory, **Locust reports high latencies that look identical to a slow Testcenter server**. Watch out for four concrete landmines in this codebase:
1. **`HttpUser` vs. `FastHttpUser` + the TLS trap:** `unit_navigation.py` and `start_and_navigate.py` inherit from `HttpUser` (`requests`), which burns heavy CPU at 5,000 users. We standardize on `FastHttpUser` (`geventhttpclient`). **Critical gotcha:** `start_and_navigate.py` sets `self.client.verify = ca_path`, which **silently does nothing** on `FastHttpUser`, AND `FastHttpUser` defaults to `insecure = True` (skipping TLS validation!). You must set `insecure = False` and pass a custom `ssl_context_factory` returning a `gevent.ssl.SSLContext` loaded with `cafile` when testing against a private/self-signed CA.
2. **Broken worker sharding:** Naive modulo sharding (`worker_index + k * worker_count`) breaks whenever `total_users % workers != 0` (Locust's `UsersDispatcher` does not guarantee remainder workers match `worker_index`) or when mixing multiple `User` classes (`PupilUser` + `TeacherUser`). **Fix:** Use a **single `ScheduledUser` class** and have the Locust Master send each worker its exact non-overlapping slice of `schedule.csv` via `runner.send_message(...)` at startup!
3. **`StopUser` inside `on_start()` spams tracebacks:** In Locust's `User.run()`, raising `StopUser()` inside `on_start()` triggers `except Exception: logger.error(traceback)` before catching `StopUser`—flooding logs at scale. Put the user lifecycle inside a single `@task` method that finishes by raising `StopUser()`, and leave `on_start()` lightweight.
4. **Shared `random.seed()` is NOT deterministic under gevent:** Network jitter changes which greenlet calls `random` next. Give every user its own isolated `rng = random.Random(f"{scenario_seed}:{account_id}")`.
5. **OS socket limits on the load machine:** 5,167 HTTP keep-alive connections + 5,167 WebSockets require **>10,500 open file descriptors** (plus pipes/logs) and plenty of ephemeral ports. Set `ulimit -n 65535` and `net.ipv4.ip_local_port_range = 10240 65535` on the load machine before every large run.

#### Trap 4: Testcenter's real physics & hidden default container walls (verified in `cc91748`)
Before touching hardware sizing, know these verified facts about Testcenter `cc91748`—three of them can cap capacity *long before* CPU hits 100%:

| Verified Fact in `iqb-berlin/testcenter@cc91748` | Concrete Impact on Load Testing & Sizing |
| --- | --- |
| **Bandwidth math:** A real pupil downloads ~5–8 MB at start (Angular SPA ~2–3 MB + item player—e.g., `iqb-player-aspect` in `locust/output/start_test/100_stats.csv` was **3.15 MB** alone—plus units/media). | 5,000 pupils × 8 MB = **40 GB**. Over 10 min = **67 MB/s (533 Mbit/s)**—fits on a 1 Gbit/s link. Over 10 seconds = **32 Gbit/s** (physically impossible on standard links!). Always measure host-to-host bandwidth with `iperf3` first. |
| **`GET /api/version` hits Postgres on EVERY request** (`backend/index.php:52` runs `DB::connect()` before Slim routing; `DB.class.php:44` uses non-persistent PDO). | `/api/version` is **NOT** a DB-free HTTP ceiling test (that's why `locust/output/minimal/minimal1000_stats.csv` showed 650 ms median at only 390 RPS!). Use **`GET /health`** (`frontend/nginx.conf:54`) to fingerprint pure Traefik+nginx+network health, and `/api/version` to probe PHP+Postgres connectivity. |
| **`frontend` nginx default `worker_connections 1024`** (`nginxinc/nginx-unprivileged:stable`, `worker_processes auto`). | Each proxied WebSocket holds **2 nginx connections** (downstream + upstream to `broadcaster`). On an 8-core box (`8 × 1024 = 8,192` max conns), **`frontend` nginx hits a hard wall at ~3,500–4,000 WebSocket users** even with idle CPU! Watch `frontend` error logs for `worker_connections are not enough`. |
| **`backend` Apache `mpm_prefork` default (`MaxRequestWorkers 150`)** + PHP `memory_limit = 2G` vs. Postgres `max_connections = 500`. | Default Apache only processes ~150 concurrent PHP requests at once before queuing—well below Postgres's 500-connection limit. Keep defaults unchanged for the **v1 baseline**, then document it as a prime tuning lever! |
| **`broadcaster` WS rules** (`broadcaster/src/common/websocket.gateway.ts` & `test-session.service.ts`): `MAX_CONNECTIONS = 10000`, `TOKEN_CONNECT_TIMEOUT = 30s`, `HEARTBEAT_INTERVAL = 30s`, token in **`SubscribeToken` HTTP header**. | Clients must connect within 30 s and **reply `pong` to server `ping` every 30 s** or broadcaster kills the socket. Every pupil `testState`/`unitState` patch (not `putUnitResponse`) pushes the **entire 30-pupil class array** to every teacher watching that group! |
| **Booklet defaults & `TestDAO` persistence:** `loading_mode=LAZY`, `unit_responses_buffer_time=5000`, `unit_state_buffer_time=6000`, `test_state_buffer_time=1000`, `lock_test_on_termination=OFF`. | (1) `LAZY` starts the test after unit 1, then immediately downloads remaining units/resources **sequentially (`concatMap`) in the background**. (2) `unit_data` only overwrites when `unit_data.ts < excluded.ts` (`TestDAO.class.php:537`), so timestamps must strictly increase. (3) Default booklets do **not** call `PATCH /api/test/{id}/lock` on finish; logout is `DELETE /api/session` (HTTP `205`). |

#### Trap 5: "Invalid" is NOT the same as "Failed"
- **Failed** = Testcenter could not handle the load (slow responses, dropped pupils, lost answers, container OOM/restart). Keep and analyze!
- **Invalid** = the *test apparatus* broke (load generator CPU > 75%, target cloud VM CPU steal > 5%, clocks > 100 ms apart, monitoring gaps, or > 1% of logins delayed > 2 s by Locust itself). Discard from sizing/A-B comparisons and fix the harness!

#### Trap 6: One run proves nothing (Noise Floor & Clean State)
- A database accumulating rows from Run 1 slows down Run 2. Every official run starts from the **exact same clean DB + workspace + restarted containers** (clearing Redis & broadcaster memory), followed by one **discarded warmup class** (filling PHP OPcache and Postgres buffers identically every time).
- Cloud VMs still vary slightly run-to-run. Measure your **noise floor** once (3 identical repeats on an unchanged build). For code-change A/B tests, run **3 alternating pairs** (`Base → Cand → Base → Cand → Base → Cand`) to cancel out time-of-day datacenter drift, and only call a change real if the median shifts clearly outside the noise floor (e.g., > spread and > 10%).

### 1.4 Verified User Journeys (Pupil & Teacher)

These request sequences come directly from Testcenter `cc91748` frontend/backend code (and are verified against a real browser HAR in V2 Step A1):

**Pupil (`run-hot-return`, code-less login):**
1. **App shell:** `GET /`, `GET /index.html`, main Angular JS/CSS bundles (from `frontend` nginx) + `GET /api/system/config`, `GET /api/sys-check-mode`.
2. **Login:** `PUT /api/session/login` (`{"name": ..., "password": ...}`) → validate JSON contains `token` and `groupToken` (no retries on login, matching `retry.interceptor.ts`).
3. **Start test:** `PUT /api/test` (`{"bookletName": ...}`) → validate numeric `testId` (no retries). Then `GET /api/test/{id}` (retries enabled: 4× at `50 ms, 500 ms, 1 s, 2 s`, never retrying `401`/`403`).
4. **Load Unit 1 & assets (marks "Time to Ready"):**
   - `GET /api/test/{id}/unit/{unitId}/alias/{alias}` (must use the `/alias/{alias}` path like `backend.service.ts:75`).
   - `GET /fs/file/{groupToken}/{workspace}/Resource/{file}` for unit 1's player + resources (verify HTTP 200 AND non-empty expected size; fail user if any required download fails after retries!).
   - Initial state: `PATCH /api/test/{id}/state` (`CONTROLLER=RUNNING`), `PUT /api/test/{id}/log`.
   - Record **Time to Booklet Ready** = `now - planned_login_time` (and also `now - actual_login_send_time` to separate Locust lag from server lag).
5. **Background loading (`LAZY` default) / Eager loading (`EAGER`):**
   - In `LAZY` mode, sequentially fetch remaining units & resources in a background greenlet (matching `concatMap` in `test-loader.service.ts`) while the pupil works. In `EAGER` mode, finish all units/resources *before* marking ready.
6. **Live command channel *(V2)*:** `GET /api/test/{id}/commands` → read `SubscribeToken` HTTP header → connect `wss://<host>/bs/public/ws?token=<SubscribeToken>` within 30 s, answer `ping` with `pong` every 30 s (if header absent, poll every 5 s).
7. **Work through booklet (full unit sequence):**
   - Walk sequentially through every unit in the booklet manifest using per-user seeded think times (e.g., 1–3 min per unit, configurable).
   - Respect Testcenter's real frontend batching ceilings: save changing responses (`PUT /api/test/{id}/unit/{alias}/response`) at most once per 5 s (`unit_responses_buffer_time`), unit state (`PATCH /api/test/{id}/unit/{alias}/state`) at most once per 6 s, test state (`PATCH /api/test/{id}/state`) on unit moves / focus changes at most once per 1 s.
   - Always send **strictly increasing millisecond timestamps** and **distinct, deterministic answer payloads** (e.g., embedding `account`, `unit_alias`, and `edit_seq`) so post-run Postgres verification can prove the exact final edit landed!
8. **Finish:** Send final pending answer/state updates, optionally call `PATCH /api/test/{id}/lock` **only if** the test profile sets `lock_test_on_termination=true` (default `false`!), close WS cleanly, and log out via `DELETE /api/session` (expect HTTP `205`).

**Teacher (`monitor-group`, 1 per class of 30 pupils — *added in V2*):**
1. Load app shell and `PUT /api/session/login` (scheduled 30–60 s *before* their class's first pupil).
2. `GET /api/monitor/group/{group}/test-sessions` → read `SubscribeToken` header → open `wss://<host>/bs/public/ws?token=<SubscribeToken>` (or poll every 5 s if header absent).
3. `GET /api/booklet/{bookletName}` (loading booklet structure once).
4. Stay connected answering 30 s `ping/pong` until the last pupil of their class finishes, counting received `test-sessions` broadcast frames, disconnects, and logging `(recv_ts, group, testId, unitName, state_summary)` for offline pupil→teacher propagation delay calculation. Log out via `DELETE /api/session`.

---

## Part 2: Scenarios, Telemetry, Validity & Pass/Fail Criteria

### 2.1 Modular Scenario Suite

Every scenario is a small config file under `locust/scenarios/` and can be executed standalone via one command (`locust/scripts/run.sh <scenario>`).

| Scenario          | V1 / V2                                 | Purpose                                                | Shape & Scale                                                                                                                                                                                                                                                          | Duration      |
| ----------------- | --------------------------------------- | ------------------------------------------------------ | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------- |
| `probe`           | **V1**                                  | Fast reachability & environment fingerprint            | Fixed low rate (e.g., 50 RPS) split across `GET /health` (nginx/network) and `GET /api/version` (PHP+Postgres connect)                                                                                                                                                 | ~2 min        |
| `smoke`           | **V1**                                  | End-to-end sanity check after any change               | 1 class: 30 pupils *(+ 1 teacher in V2)*, shortened exam (~3 min), verifies 0 errors + 100% DB answer integrity                                                                                                                                                        | ~5 min        |
| `morning-rush`    | **V1** (pupils) / **V2** (+WS/teachers) | Test the 08:00 login & download wave                   | All target classes (up to 167 = 5,000 pupils + 167 teachers) arrive over a configurable **5–10 min window** (default **10 min**, with 1–2 min intra-class typing spread; optional harsh **2 min** variant). Pupils work briefly (2 min) after unit 1 ready, then stop. | ~15 min       |
| `sustained-exam`  | **V2**                                  | Isolate steady-state capacity without login flood      | Admit 1 class/sec (~2.8 min ramp), 30 s settle, then **30–60 min** of guaranteed full-group overlap, then finish.                                                                                                                                                      | ~40–70 min    |
| `exam-day`        | **V1** (small/med) / **V2** (full 5k)   | Full realistic exam: rush + sustained + finish         | `morning-rush` arrival followed by full 30–60 min booklet work + natural finish. Measures exact **full-group overlap** (`first_finish - last_ready`).                                                                                                                  | ~50–75 min    |
| `capacity-ladder` | **V1** (pupils) / **V2** (+WS/teachers) | Find exact breaking point & first saturating container | Stepped plateaus via `schedule.csv` (e.g., **500 → 1,000 → 2,000 → 3,500 → 5,000** pupils, adding batches every 5–8 min) with an automatic **abort circuit breaker** if fatal error rate exceeds 10% for 30 s.                                                         | Up to ~40 min |

### 2.2 Three-Pillar Telemetry + Answer Integrity

Every run saves raw outputs into an immutable folder `locust/results/<YYYYMMDD_HHMMSS>_<scenario>_<label>/` containing a `manifest.json` (git commit, Testcenter version, Docker image IDs, host CPU/RAM specs, non-secret Testcenter `.env`, scenario config, dataset checksum, random seed).

1. **Pillar 1 — Client / User Experience (Locust + custom CSVs):**
   - Standard Locust CSVs (`*_stats.csv`, `*_stats_history.csv`, `*_failures.csv`, `*_exceptions.csv`) with stable endpoint names.
   - Custom **`pupils.csv`** (one row per planned user): `account, role, class_id, planned_login_s, actual_login_s, ready_s, finish_s, status, retries, fatal_error, missed_actions, last_unit, last_edit_seq, last_answer_hash`.
   - Custom **`ws_events.csv`** *(V2)*: connect time, disconnects, fallback-to-polling count, teacher broadcast counts & timestamps.
   - **Retry vs. fatal separation:** Raw HTTP retries are recorded under a separate metric/counter so a transient `503` that succeeds on retry #1 does **not** masquerade as a dropped pupil, while retry storms remain immediately visible.

2. **Pillar 2 — Target Server & Containers (SSH collector, sampled every 5 seconds):**
   - **Host OS (`/proc/stat`, `/proc/meminfo`, `/proc/diskstats`, `/proc/net/dev`, `ss -s`):** CPU split into `user`, `system`, `iowait`, **`steal`**; RAM & swap; disk throughput/busy time; NIC Mbit/s in/out; TCP socket states.
   - **Per-container stats (streaming `docker stats --format`, NOT `docker stats --no-stream` in a 1s loop!):** CPU%, Mem usage/limit, Net I/O, Block I/O, PIDs for all 7 Testcenter containers (`traefik`, `frontend`, `backend`, `file-server`, `broadcaster`, `db`, `cache-server`).
   - **DB & Cache snapshots:** Postgres active/total connections (`pg_stat_activity`), DB size before/after; Redis `used_memory` and `connected_clients`.
   - **Post-run health & logs:** Container restart counts + OOMKilled flags (`docker inspect`), plus error-filtered container logs (HTTP 5xx, PHP fatal/warnings, nginx `worker_connections` errors, Postgres errors, broadcaster disconnects).

3. **Pillar 3 — Load Generator Self-Monitoring (local Python `psutil`, every 5 seconds):**
   - Load-machine CPU per core + Locust worker process CPU, RAM usage, open file descriptors vs. `ulimit -n`, ephemeral TCP sockets, and Locust login scheduling lag (`actual_login_s - planned_login_s`).

4. **Post-Run Answer Integrity Check (`integrity.json`):**
   - Run direct read-only SQL against the `db` container (`docker exec ... psql`) after the timed phase ends—fast even at 5,000 pupils × 20 units (never OOMs PHP like `/workspace/{ws}/report/response` can at 5k scale; optionally also cross-check `/report/response` on the 1-class `smoke` run to validate the API export).
   - Verify: (a) count of `tests` started matches ready pupils, (b) total `unit_data` rows match expected units touched, (c) for 100% of pupils in `smoke` and a stratified sample of ≥200 pupils at 5,000 scale, the **exact final answer string & timestamp** stored in `unit_data` matches `pupils.csv`!

### 2.3 Validity Rules vs. Pass/Fail Criteria

| Check Type          | Metric                                                        | Threshold                                                 | Meaning if Violated                                                           |
| ------------------- | ------------------------------------------------------------- | --------------------------------------------------------- | ----------------------------------------------------------------------------- |
| **Validity**        | Load-machine CPU                                              | ≤ 75% (no >10 s spike above 75%)                          | **INVALID** — Load machine bottlenecked; add cores/workers or tune client.    |
| **Validity**        | Locust login scheduling lag                                   | ≤ 1% of logins sent > 2 s late due to Locust              | **INVALID** — Load generator fell behind timetable.                           |
| **Validity**        | Target VM CPU `steal`                                         | ≤ 5%                                                      | **INVALID** — Noisy neighbor on shared cloud hypervisor; use dedicated vCPU.  |
| **Validity**        | Clock offset (load vs. target)                                | ≤ 100 ms                                                  | **INVALID** — Fix NTP/chrony so timelines align.                              |
| **Validity**        | Telemetry completeness                                        | Zero >15 s gaps in local or target CSVs                   | **INVALID** — Collector crashed or stalled.                                   |
| **Pass / Fail**     | Fatal pupil failures (failed login/start/abort after retries) | **0** (0%)                                                | **FAIL** — Pupils were blocked or kicked out of the exam.                     |
| **Pass / Fail**     | Failed answer saves after retries                             | **0**                                                     | **FAIL** — Pupil work failed to save.                                         |
| **Pass / Fail**     | Lost, stale, or mismatched answers in Postgres                | **0**                                                     | **FAIL** — Silent data loss (worse than slowness!).                           |
| **Pass / Fail**     | Non-fatal HTTP errors (other endpoints, after retries)        | < 0.1%                                                    | **FAIL** — Unacceptable background error rate.                                |
| **Pass / Fail**     | Time to Booklet Ready (login → unit 1 ready)                  | **p95 ≤ 30 s** (report p99 & max; flag any >60 s)         | **FAIL** — Classroom startup stall at 08:00.                                  |
| **Pass / Fail**     | Login latency (`PUT /api/session/login`)                      | **p95 ≤ 2 s**                                             | **FAIL** — Login queue backing up.                                            |
| **Pass / Fail**     | Answer save latency (`PUT .../response`)                      | **p95 ≤ 1 s, p99 ≤ 3 s**, no upward drift over exam       | **FAIL** — Sluggish interactive experience or growing DB lock/queue backlog.  |
| **Pass / Fail**     | WebSocket stability *(V2)*                                    | 0 unexpected teacher disconnects; < 0.5% pupil reconnects | **FAIL** — Live supervision or command channel unstable.                      |
| **Pass / Fail**     | Container restarts / OOMKills                                 | **0**                                                     | **FAIL** — Hard crash under load.                                             |
| **Sizing Headroom** | Sustained exam average CPU & peak RAM                         | Exam avg CPU **< 70%**, peak RAM **< 80%**, zero swap     | **FAIL for recommended server size** — Insufficient real-world safety margin. |

### 2.4 Bottleneck Diagnostic Cheat Sheet (How to Read Your Results)

| What You See in Telemetry | Likely Root Cause in Testcenter `cc91748` | First Action to Verify / Fix |
| --- | --- | --- |
| Latency spikes at ~3.5k–4k WS users while CPU < 30%; `frontend` logs `worker_connections are not enough` | `frontend` nginx default `worker_connections 1024` × cores (2 conns per WS) | Test raising nginx `worker_connections` (e.g., 4096+) in a candidate build—don't buy bigger CPU for a config cap! |
| `/api/*` queues up while host CPU < 50% and Postgres conns hover around ~150 | `backend` Apache `mpm_prefork` default `MaxRequestWorkers 150` | Check Apache active worker count (`backend` PIDs in `docker stats`); evaluate tuning Apache MPM vs. adding RAM/CPU. |
| `db` container hits ~500 connections or throws `too many clients` | Every PHP request opens a new non-persistent PDO connection (`DB::connect()`) | Check `pg_stat_activity` peak; evaluate PgBouncer or persistent connections as a future optimization candidate. |
| High `file-server` net-out + flat 900+ Mbit/s on NIC during `morning-rush`; CPU idle | 1 Gbit/s network link saturated by 40 GB startup downloads | Confirm with `iperf3`; test wider arrival window, smaller assets, `STORAGE_DRIVER=s3`, or higher NIC tier. |
| `broadcaster` CPU hits 100% (1 core!) while host CPU is low | Single-threaded Node.js event loop saturated by full-class 30-pupil JSON broadcasts on every state update | Confirm with `--disable-ws` comparison run; candidate optimization in `broadcaster` (delta updates or batching). |
| `db` CPU or host `iowait` spikes during `sustained-exam`, save p95 drifts up over 60 min | Disk write IOPS / Postgres WAL / lock contention on `unit_data` & `units` | Check SSD/NVMe IOPS, Postgres checkpoints/indexes, and `shared_buffers`. |
| Any container RAM climbs steadily for 60 min without plateauing | Memory leak (e.g., `broadcaster` stale tokens/sessions or PHP worker RSS bloat) | Inspect `docker stats` memory slope over the 60 min soak; check `broadcaster` active client count. |

---

## Part 3: Version 1 — 2-Day MVP (1 Engineer + LLM)

**Goal of V1:** Within **2 working days (~16 hours)**, one engineer working with an LLM upgrades `locust/` from ad-hoc broken scripts into an **honest, multi-worker, instrumented, answer-verified pupil load-test harness** capable of running `probe`, `smoke`, `morning-rush`, `capacity-ladder`, and `exam-day` (pupils only) and producing an automated pass/fail/validity report.

> [!IMPORTANT]
> **Honest V1 Scope Boundaries (What V1 Intentionally Defers to V2):**
> - **No WebSockets & no teacher monitors yet.** V1 tests the entire HTTP/HTTPS path (`traefik`, `frontend`, `backend`, `file-server`, `db`, `cache-server`), which already reveals Apache worker, Postgres write, and bandwidth limits—but V1 **cannot** certify `broadcaster` or `frontend` nginx WebSocket connection limits! Label every V1 result clearly as **"V1 HTTP-only (no WS/teachers)"**.
> - **Manual workspace upload & 3-command manual DB restore** (instead of building remote Docker/API automation in V1).
> - **Text/Markdown summaries + Locust's built-in `--html` report** (instead of custom matplotlib timeline charts or multi-run statistical `compare.py`).
> - **Zero throwaway code:** Every file created in V1 stays in place and is extended cleanly in V2.

### 3.1 Repository Layout Inside `locust/` (V1 + V2 Growth Path)

We evolve cleanly **inside `locust/`** and leave `go/` and `bash/` untouched.

```text
locust/
  README.md                     [V1] Updated quickstart
  RUNBOOK.md                    [V1 -> expanded in V2] Human + LLM-agent operational runbook
  requirements.txt              [V1] Pinned locust==2.48.0, jsonschema, psutil (+ V2: websocket-client, matplotlib)
  config/
    target.env.template         [V1] Target URL, SSH host/user, compose dir, non-prod allowlist marker (real target.env gitignored)
  scenarios/
    probe.json                  [V1] /health + /api/version fingerprint
    smoke.json                  [V1] 1 class (30 pupils [+ 1 teacher in V2]), ~5 min
    morning-rush.json           [V1] 10 min arrival wave (configurable scale)
    capacity-ladder.json        [V1] Stepped plateaus (500 -> 5,000)
    exam-day.json               [V1] Arrival + 30–60 min exam
    sustained-exam.json         [V2] 1 class/s ramp + 60 min full overlap
  src/
    config_loader.py            [V1] Validated CLI + JSON/env loader (Python 3.10+ compatible, zero import side effects)
    http_client.py              [V1] Hardened send_request (payload checks, retry vs fatal, secret scrubbing, FastHttpUser TLS factory)
    scheduler.py                [V1] schedule.csv generator + Master-to-worker slice dispatcher
    pupil_flow.py               [V1 -> V2 adds command WS] Realistic full-booklet pupil lifecycle (LAZY/EAGER, seeded RNG, live timestamps)
    teacher_flow.py             [V2] monitor-group teacher lifecycle + WS broadcast listener
    ws_client.py                [V2] gevent websocket-client wrapper (SubscribeToken header, 30s ping/pong, 5s polling fallback)
    locustfile.py               [V1] Unified ScheduledUser entry point (+ standalone probe/start/navigate tags)
    minimal.py                  [V1] Updated to use config_loader and hit /health + /api/version
    web_auth.py                 [Keep] Unchanged optional web UI auth
  scripts/
    generate_data.py            [V1] Generates Testtakers.xml (N classes + warmup) & extracts booklet manifest JSON from any booklet XML
    monitor_local.py            [V1] Load-machine 5s telemetry (psutil + FDs + sockets)
    monitor_target.sh           [V1] Target SSH 5s telemetry (streaming docker stats + /proc + pg_stat_activity + trap cleanup)
    check_integrity.py          [V1] Post-run read-only Postgres answer & test count verification
    summarize.py                [V1] Merges CSVs + integrity -> summary.md & summary.json (validity + pass/fail)
    run.sh                      [V1] Single-command preflight + manifest + monitors + Locust + log pull + summary
    reset_target.sh             [V2] Safety-gated fast golden-snapshot restore + clean restart
    compare.py                  [V2] Multi-run median A/B comparison with manifest enforcement & noise-floor check
    charts.py                   [V2] Synchronized timeline PNG + report.md generator
  docs/
    user-journey.md             [V2] Verified browser HAR request trace & timing breakdown
  reports/                      [V2] Checked-in baseline & repeatability reports
  results/                      [V1, gitignored] Timestamped immutable run bundles
```

*(Note on JSON vs. TOML for scenarios: Using JSON works natively on Python 3.10—the system Python on this host—without adding `tomli` or breaking on Ubuntu 22.04 machines, and validates cleanly with the already-pinned `jsonschema==4.26.0`!)*

### 3.2 V1 Step-by-Step Build Checklist (4 Half-Days = 16 Hours)

#### Day 1 Morning (~4 hours): Clean Foundation, Data Generator & Hardened HTTP Client

- [ ] **V1.1 — Fix Python environment & unified `config_loader.py` (~1 h)**
  - Recreate a clean `locust/.venv` (Python 3.10+ or 3.11+) from updated `locust/requirements.txt` (`locust==2.48.0`, `jsonschema==4.26.0`, `psutil==...`).
  - Build `src/config_loader.py` registering custom Locust CLI flags (`--scenario`, `--target-env`, `--schedule`, `--start-epoch`, `--run-dir`) via `@events.init_command_line_parser`. Validate all required fields up front with clear error messages; zero module-import file reads; zero per-user `print()` statements.
  - **Done when:** Running `locust -f src/locustfile.py --help` shows the flags cleanly from any working directory, and missing/invalid settings fail fast before spawning any user.

- [ ] **V1.2 — `scripts/generate_data.py` (Accounts + Pluggable Booklet Manifest) (~1.5 h)**
  - Command 1 (`testtakers`): Generates a valid `Testtakers.xml` for `C` classes (30 numbered `run-hot-return` pupils with passwords + 1 `monitor-group` teacher per class, plus 1 dedicated `warmup` class) and writes a non-committed credentials CSV to the target data dir. Uses seeded deterministic passwords.
  - Command 2 (`manifest`): Parses any Testcenter booklet XML + workspace unit XMLs (local folder—no hardcoded IP/credentials like old `url-list-gen.py`!) and outputs `booklet_manifest.json` listing exact ordered `[{unit_id, alias, unit_file, resources: [{name, expected_bytes}]}]` plus SPA asset list (`index.html` + bundle filenames). Works out-of-the-box with Testcenter's `sampledata/` or any private VERA/PISA booklet!
  - **Done when:** Generated 2-class and 167-class `Testtakers.xml` upload cleanly in Testcenter Admin UI with zero XML schema warnings, and `booklet_manifest.json` matches the workspace files.

- [ ] **V1.3 — `src/http_client.py` (FastHttpUser TLS + Honest Retries + Payload Validation) (~1.5 h)**
  - Implement a reusable `make_ssl_context_factory(ca_path)` for `FastHttpUser` (`insecure = False`, `load_verify_locations(cafile=...)` when a custom CA is configured) so custom HTTPS certs actually work under `FastHttpUser`.
  - Port `send_request` from `login_util.py` keeping Testcenter's exact retry curve (`[0.05, 0.5, 1.0, 2.0]` s, no retry on `401`/`403`, 0 retries on login & `PUT /api/test`).
  - Add response **validator callbacks** (e.g., login JSON must contain `token` + `groupToken`; `PUT /api/test` must return numeric `testId`; file downloads must be HTTP 200, non-HTML, and match expected non-zero byte size—rejecting HTTP 200 login-page redirects!).
  - Track **attempt retries** separately from **fatal step failures** (only fire a fatal failure event after retries are exhausted; log retry count per user/endpoint). Strip auth tokens and passwords from every error message.
  - **Done when:** Unit tests with mocked responses pass for: (a) HTTP 200 login-page masquerading as a file → fails, (b) transient 503 followed by 200 → 1 retry, 0 fatal failures, (c) HTTP 401 → 0 retries, immediate fatal failure.

#### Day 1 Afternoon (~4 hours): Timetable Dispatcher, Realistic Pupil Flow & 1-Class Smoke

- [ ] **V1.4 — `src/scheduler.py` (Deterministic Timetable + Master-to-Worker Slicing) (~1.5 h)**
  - Generate `schedule.csv` from scenario JSON + `seed`: columns `account, password, role, class_id, planned_login_s, user_seed`. Supports uniform class windows (`morning-rush`, `exam-day`), steady admission (`sustained-exam`), and stepped plateaus (`capacity-ladder`).
  - Implement **Master-to-worker slice dispatch** using Locust's `runner.register_message('assign_slice', ...)` / `send_message`: Master partitions `schedule.csv` across connected workers evenly before spawn begins, so **zero accounts are ever duplicated or dropped** regardless of `--processes N` remainder math! (Falls back cleanly to full list in single-process local mode.)
  - **Done when:** Running 4 workers (`--processes 4`) with 31 accounts (not divisible by 4!) executes every account **exactly once**, verified in `pupils.csv`.

- [ ] **V1.5 — `src/pupil_flow.py` + `src/locustfile.py` + updated `src/minimal.py` (~2.5 h)**
  - Build a single `ScheduledUser(FastHttpUser)` whose single `@task` claims one schedule row, sleeps until `start_epoch + planned_login_s`, executes the full V1 pupil HTTP journey (steps 1–5, 7–8 from Section 1.4—including `/alias/{alias}`, `/fs/file/...`, `LAZY` background sequential `concatMap`-style fetch vs. `EAGER`, per-user `random.Random(user_seed)`, 5 s/6 s/1 s realistic save/state cadence with live strictly-increasing timestamps and distinct traceable answer payloads, overdue-action non-bursting rule, and `DELETE /api/session` + optional `/lock`), writes its row to worker-local `pupils_<worker>.csv`, and raises `StopUser()` inside `@task` (avoiding `on_start` traceback spam!).
  - Update `src/minimal.py` (and `probe.json`) to run a clean bounded 2-minute paced probe hitting both `GET /health` and `GET /api/version` with body validation.
  - **Done when:** A 1-class `smoke` run (30 pupils) against a test Testcenter finishes with **0% fatal failures**, realistic RPS (no 3,500-RPS spam), and valid multi-unit answers visible in Testcenter/Postgres.

#### Day 2 Morning (~4 hours): Telemetry Collectors, Single-Command Runner & Integrity Check

- [ ] **V1.6 — `scripts/monitor_local.py` & `scripts/monitor_target.sh` (~1.5 h)**
  - `monitor_local.py`: Writes UTC-timestamped CSV every 5 s with total/per-core CPU, Locust worker CPU, RAM, open FDs vs. `ulimit -n`, and TCP socket count. Flushes each line; clean `SIGTERM`/`SIGINT` exit.
  - `monitor_target.sh`: Copied/executed over SSH on the target host. Uses **streaming** `docker stats --format` (not `--no-stream` in a tight loop!) + `/proc/stat` (including `iowait` & `steal`), `/proc/meminfo`, `/proc/diskstats`, `/proc/net/dev`, `ss -s`, Postgres `pg_stat_activity` count, and Redis `INFO memory/clients` every 5 s. Records pre/post container restart counts, OOMKilled flags, and DB size. Uses `trap` to kill all child processes cleanly on disconnect/Ctrl-C so zero orphan processes ever remain on the target!
  - **Done when:** A 2-minute run + mid-run `Ctrl-C` test produces aligned UTC CSVs with all 7 Testcenter containers and leaves zero lingering processes on the target (`ps aux` check).

- [ ] **V1.7 — `scripts/check_integrity.py` (~1 h)**
  - Runs over SSH (`docker exec <db_container> psql -t -A -F ',' ...`) after Locust finishes.
  - Compares merged `pupils.csv` against Postgres `tests`, `units`, and `unit_data`: verifies test count, touched-unit count, and checks the exact final answer payload + timestamp for all pupils in `smoke` (and a deterministic sample of ≥200 pupils at scale). Writes `integrity.json`.
  - **Done when:** Passes with 0 mismatches on a clean `smoke` run, and detects `missing = 1` when you manually delete or alter one row in `unit_data` and rerun the script.

- [ ] **V1.8 — `scripts/run.sh` (Single-Command V1 Orchestrator) (~1.5 h)**
  - Usage: `./scripts/run.sh <scenario> [label]`.
  - **Preflight checks (fail fast with fix instructions):** valid `target.env` + explicit non-prod allowlist check (`TARGET_ALLOW_LOADTEST=yes` + hostname match), `ulimit -n >= 16384`, SSH works, clock offset `<= 100 ms` (compare `date -u +%s%3N` over SSH), `/health` & `/api/version` reachable, no existing Locust/monitor running.
  - Writes `manifest.json` (git SHA, Testcenter image IDs, host specs, scenario, seed, dataset hash), generates `schedule.csv`, launches local + remote monitors, computes `start_epoch = now + 15`, runs headless `locust --processes -1 --html report.html --csv locust ...`, cleanly stops monitors via `trap` even on `Ctrl-C`, pulls target CSVs + error-filtered container logs, merges worker `pupils_*.csv`, runs `check_integrity.py` and `summarize.py`.
  - **Done when:** `./scripts/run.sh smoke v1-check` completes end-to-end with one command and leaves a complete timestamped folder in `locust/results/`.

#### Day 2 Afternoon (~4 hours): Automated Summary, V1 Runbook & First Real Run

- [ ] **V1.9 — `scripts/summarize.py` (~2 h)**
  - Reads Locust CSVs, merged `pupils.csv`, `integrity.json`, `local_metrics.csv`, `target_host.csv`, `target_docker.csv`, and `manifest.json`.
  - Computes every key metric (RPS, p50/p95/p99 per endpoint, Time-to-Ready p50/p95/p99/max, retries vs. fatal failures, full-group overlap seconds, peak/avg CPU & RAM per container, target steal, load-gen CPU & scheduling lag) and outputs **`summary.json`** and a clean human-readable **`summary.md`** with explicit **`VALID / INVALID`** and **`PASS / FAIL`** verdicts (distinct exit codes: `0 = PASS`, `1 = FAIL`, `2 = INVALID`).
  - **Done when:** Offline unit tests reproduce a `PASS`, a server `FAIL` (e.g., 1 lost answer or p95 > 1 s), and an `INVALID` run (e.g., load CPU > 75% or steal > 5%) with the exact exit codes.

- [ ] **V1.10 — Concise V1 `RUNBOOK.md` & First End-to-End Verification (~2 h)**
  - Write the essential V1 Runbook: two-machine setup, OS tuning (`limits.conf`, `ip_local_port_range`), `iperf3` bandwidth check, manual 3-command Testcenter DB restore (`pg_restore` + `docker compose restart backend broadcaster cache-server`), and running `probe` → `smoke` → first medium `capacity-ladder` (e.g., up to 500–1,000 pupils).
  - Execute `probe`, `smoke`, and one medium run; inspect `summary.md` and `report.html` together as a team.
  - **Done when:** Both engineers can run `smoke` and read `summary.md` to identify which container used the most CPU/RAM.

---

## Part 4: Version 2 — Final Production Suite (2-Man Team)

**Goal of V2:** Close every V1 blind spot so the suite fully answers both business goals—**official single-server sizing for 5,000 pupils + 167 teachers** and **statistically sound before/after code-change comparisons**—within a realistic scope for two high-tier mid-level engineers (**~5–8 working days of engineering in parallel + ~2–3 days of baseline execution**).

### 4.1 Parallel Engineering Plan (2 Tracks)

#### Track A — Engineer 1: Real-Browser Fidelity & Full Real-Time WebSocket Layer (~5–7 days)

- [ ] **V2.A1 — Real-Browser Journey Verification (`docs/user-journey.md`) (~1 day)**
  - Pick a representative real assessment booklet (e.g., VERA/PISA structure: unit count, player version/size, media sizes, typical duration). Save counts & sizes only (zero confidential item text!) in a `booklet-profile.json`, and generate a realistic synthetic equivalent if testing on a public/non-confidential VM.
  - Record 1 pupil + 1 teacher in Chrome DevTools on a test Testcenter (keep HAR files **outside git**—they contain tokens!).
  - Document the exact request sequence, payload sizes, and save intervals in `locust/docs/user-journey.md`, and reconcile any minor differences in `pupil_flow.py` (including whether the real assessment uses `LAZY` or `EAGER` and `lock_test_on_termination=OFF` or `ON`).
  - **Done when:** A 1-class `smoke` run's request counts per endpoint match the recorded browser journey × 30 pupils within ±5%.

- [ ] **V2.A2 — `src/ws_client.py` + Pupil Command WebSocket (~1.5–2 days)**
  - Build a clean `gevent`-compatible WebSocket wrapper using `websocket-client` (with `gevent.monkey.patch_all()`—already done by Locust—and matching `ssl_context` for custom CAs!).
  - After test start, call `GET /api/test/{id}/commands`, extract the **`SubscribeToken` HTTP header** (never body!), connect to `wss://<host>/bs/public/ws?token=<SubscribeToken>` within 30 s, and spawn a lightweight receiver greenlet that reads frames and answers server **`ping` frames with `pong`** every 30 s!
  - If `SubscribeToken` is absent (or WS drops unexpectedly), automatically fall back to HTTP polling every 5 s (matching `websocket-backend.service.ts`) and log the fallback/disconnect in `ws_events.csv`.
  - Add a scenario toggle `enable_websockets: true|false` so the team can run A/B comparisons isolating WebSocket cost (`broadcaster` + `frontend` nginx).
  - **Done when:** In a 1-class run lasting >2 minutes (passing 4+ heartbeat cycles!), `broadcaster` logs show 30 steady open connections that stay alive with 0 heartbeat timeouts and close cleanly on finish.

- [ ] **V2.A3 — `src/teacher_flow.py` (`monitor-group` Teacher Role) (~1.5 days)**
  - Integrate teacher rows from `schedule.csv` into `ScheduledUser`: teachers log in 30–60 s before their class, call `GET /api/monitor/group/{group}/test-sessions`, open their WS via `SubscribeToken`, fetch `GET /api/booklet/{bookletName}`, and stay connected until their class finishes.
  - Record received `test-sessions` broadcast counts, payload bytes, disconnects, and timestamped state-change receipts into worker-local `teacher_events_<worker>.csv`.
  - Compute **pupil→teacher propagation delay offline** inside `summarize.py` by joining pupil `PATCH` send timestamps with teacher WS receipt timestamps on `(testId, unitName, state_key)` (both timestamps come from the same load-machine clock, avoiding the distributed-Locust shared-memory trap!).
  - **Done when:** In a 2-class run (60 pupils + 2 teachers), each teacher sees updates only for its own 30 pupils, receives start/unit-move/finish updates with measured propagation delay, and logs out cleanly.

- [ ] **V2.A4 — Load-Generator Scale Proof (5,167 Users + 5,167 TLS WebSockets) (~1 day)**
  - Rehearse the full 5,167-user schedule (including 5,167 `wss://` sockets and ~40 GB download volume) against a trivial local/staging nginx+ws echo stub (or fast responder) on the load machine to measure actual load-generator CPU, RAM (expect ~1.5–3 GB across workers for 5k TLS sockets), FDs, and login scheduling lag before blaming Testcenter.
  - Tune `--processes` count and confirm the load VM size (start with 8 dedicated vCPUs / 16 GB RAM; step up to 16 vCPUs / 32 GB RAM only if CPU > 65% or scheduling lag > 1 s).
  - **Done when:** Load generator drives 5,167 virtual users + 5,167 WS at < 60% CPU, < 1% logins > 2 s late, and zero local socket/FD errors.

#### Track B — Engineer 2: Safe Fast Resets, Full Scenarios, Comparison & Charts (~5–7 days)

- [ ] **V2.B1 — `scripts/reset_target.sh` (Safety-Gated Fast Golden-Snapshot Reset) + Warmup (~1.5–2 days)**
  - **Safety guardrails (mandatory):** Refuse to run unless (a) target hostname matches an explicit allowlist in `target.env`, (b) a sentinel file `/etc/testcenter-loadtest-target` exists on the target VM, and (c) `TARGET_ALLOW_RESET=yes` is set. Never risk wiping a live school instance!
  - **Two-tier reset design (fast & ACME-safe):**
    - *One-time provisioning:* Upload workspace & 5,167-account `Testtakers.xml` once (via Admin UI or optional helper script), verify 1 pupil + 1 teacher login, and capture a **golden snapshot** (`pg_dump -Fc` + `backend_vol` checksum—leaving `./secrets/traefik/certs/` completely untouched so Let's Encrypt certs are never wiped or rate-limited!).
    - *Per-run fast reset (~15–30 s):* Stop `backend`, `broadcaster`, `file-server`, `cache-server`; restore golden Postgres dump cleanly into `db`; restart all app containers (wiping Redis & broadcaster in-memory state cleanly); wait until `backend` healthcheck + `/api/version` are green.
  - Add an automatic **discarded warmup class** (1 dedicated class of 30 pupils + 1 teacher running for ~60 s right after reset, excluded from timed metrics) so PHP OPcache and Postgres buffers start identically on every run.
  - **Done when:** Running `reset_target.sh` twice produces identical clean DB state in < 45 s while preserving TLS certificates, and running against a host without the sentinel file aborts immediately.

- [ ] **V2.B2 — Full Scenario Suite (`sustained-exam`, `exam-day`, `capacity-ladder` Circuit Breaker) (~1 day)**
  - Add `sustained-exam.json` (1 class/s ramp, 30 s settle, 30–60 min shared overlap) and finalize full-scale `morning-rush.json` (10 min realistic window + `morning-rush-harsh.json` 2 min variant) and `exam-day.json` (5,000 pupils + 167 teachers).
  - Add a simple **circuit breaker** in `run.sh` / Locust master listener for `capacity-ladder`: if rolling 30 s fatal failure rate exceeds 10% (or target container restarts), cleanly stop Locust early, preserve all partial evidence, and tag the exact user plateau where the system broke!
  - **Done when:** Scaled-down dry runs of all 6 scenarios complete cleanly, `summarize.py` reports exact full-group overlap seconds, and injecting a simulated outage triggers the circuit breaker cleanly.

- [ ] **V2.B3 — `scripts/compare.py` (Manifest-Checked Multi-Run A/B Comparison) (~1.5 days)**
  - Takes two groups of run folders (`--baseline run1 run2 run3 --candidate run4 run5 run6`).
  - **Compatibility gate:** Compares `manifest.json` across runs and refuses (unless `--force`) to compare runs whose hardware specs, scenario, dataset checksum, or seed differ—ensuring only the intended Testcenter build/config changed.
  - Computes group **medians and ranges** for all key metrics (p95/p99 latency per operation, Time-to-Ready p95, fatal errors, retries, peak per-container CPU/RAM), compares deltas against the recorded **noise floor**, and prints a Markdown verdict table (`IMPROVED`, `REGRESSED`, or `INCONCLUSIVE / WITHIN NOISE`).
  - **Done when:** Comparing a run set against itself reports `INCONCLUSIVE / 0%`, comparing mismatched hardware refuses with a clear warning, and synthetic +25% latency shift flags `REGRESSED`.

- [ ] **V2.B4 — `scripts/charts.py` (Lightweight Synchronized Timeline Report) (~1 day)**
  - ~150-line `matplotlib` script generating one clean multi-panel PNG (or 2–3 focused PNGs) embedded in `report.md` on a **shared UTC time axis** with shaded phase bands (warmup, arrival, exam overlap, finish):
    1. Active users (pupils + teachers) & RPS (plus errors/retries)
    2. Latency (p50 & p95 for login, unit load, answer save)
    3. Per-container CPU% & RAM (top Testcenter containers + Postgres connections)
    4. Target NIC Mbit/s & Load-Machine CPU% (visual validity proof!)
  - **Done when:** Someone who did not execute the run can glance at `report.md` and see within 30 seconds whether it passed, whether it was valid, and which container saturated first.

- [ ] **V2.B5 — Complete Human & LLM-Agent `RUNBOOK.md` (~1 day)**
  - Expand V1's Runbook into a complete numbered operational guide (exact commands + expected outputs, runnable by either engineer or an LLM agent): VM provisioning (dedicated vCPU, same DC, provider notice for single-IP traffic), OS sysctl/limits setup, `iperf3` + `ping` check, creating/restoring the golden snapshot, inspecting invalid runs, and the Bottleneck Diagnostic Playbook (Section 2.4).
  - **Done when:** Engineer 1 executes a full reset + `smoke` run on a staging target following *only* `README.md` and `RUNBOOK.md`, fixing any missing detail found.

### 4.2 Official Baseline & Sizing Execution Campaign (~2–3 Days)

Once V2 passes 1-class and 10-class dry runs, execute these four stages in order:

1. **Stage 1 — Repeatability Calibration (Noise Floor):**
   - On your starting medium dedicated-CPU target (e.g., **8 vCPU / 32 GB RAM**), run `probe` and a mid-scale `exam-day` (e.g., **1,000 pupils + 34 teachers**, 15 min exam) **3 times back-to-back** with full fast resets between runs.
   - Run `compare.py` across the 3 runs and record the observed run-to-run spread in `locust/reports/repeatability.md`. If spread exceeds ~10% on main latencies, investigate (usually CPU steal, background cron/backups, or missing warmup) before continuing.

2. **Stage 2 — Capacity Ladder on Starting Server (Find the First Wall!):**
   - Run `capacity-ladder` (500 → 1,000 → 2,000 → 3,500 → 5,000 pupils + teachers) **twice** on the medium target.
   - Inspect `report.md` and container error logs to find the exact user count where pass criteria break and **which container/limit broke first**.
   - **Crucial check before renting bigger VMs:** Check whether you hit a **hardware limit** (CPU/RAM/disk/NIC) or a **default config ceiling** (`frontend` nginx `worker_connections 1024`, `backend` Apache `MaxRequestWorkers 150`, Postgres `max_connections 500`, `broadcaster` single-core event loop)! Record the unmodified default baseline first—and if a default config limit blocks 5,000 users regardless of hardware, document that finding clearly before deciding whether to test a config-tuned candidate build!

3. **Stage 3 — Candidate Server Sizing Confirmation (5,000 Pupils + 167 Teachers):**
   - Pick **2 to 3 dedicated-CPU VM tiers** bracketing the expected requirement (e.g., 16 vCPU / 32 GB, 16 vCPU / 64 GB, 32 vCPU / 64 GB—same VM family & datacenter, fast NVMe disk, ≥ 2 Gbit/s private link verified by `iperf3`).
   - On each candidate tier, run:
     - 1× `morning-rush` (10 min window) to confirm startup passes before spending 3 hours on full exams.
     - **3× full `exam-day`** (10 min morning rush + 45–60 min sustained exam + finish) with clean resets between runs.
   - The smallest VM size with **3/3 valid PASSes** (including < 70% exam avg CPU and < 80% peak RAM headroom) is your **recommended single-server specification**.
   - Check in the baseline summary & bottleneck analysis at `locust/reports/<YYYY-MM-DD>-baseline.md` (keeping raw multi-GB CSVs archived outside git).

4. **Stage 4 — Ongoing Code & Config Optimization Loop (A/B Testing):**
   - Whenever you test a Testcenter performance change (e.g., raising nginx `worker_connections`, tuning Apache MPM, adding PgBouncer, enabling `REDIS_CACHE_FILES=true`, optimizing `broadcaster` broadcasts):
     - Run **3 alternating pairs** (`Baseline → Candidate → Baseline → Candidate → Baseline → Candidate`) on the exact same machines using the exact same scenario, seed, and golden snapshot.
     - Run `compare.py --baseline ... --candidate ...`. A faster build that drops a single answer or increases fatal errors **fails**.

---

## Appendix A: Adversarial Review & Verified Claim Ledger

Every concrete claim across all three earlier drafts was checked against the local repository (`/home/oem/IdeaProjects/load-test2`) and upstream `iqb-berlin/testcenter` at commits `c1cae07e5cda90d3ef5bbf5b33badaa4eeb14332` and `cc91748f9fda19966fa04154b37ff16d1d60b942` (current `master`).

### A.1 Key Conflict Resolutions Across the Three Drafts

| Topic | `LOAD_TEST_PLAN (copy).md` | `LOAD_TEST_PLAN.md` | `LOAD_TEST_SUITE_PLAN.md` | Decision in `load_test_neon.md` |
| --- | --- | --- | --- | --- |
| **5,000 User Count** | 4,838 pupils + 162 teachers = 5,000 total | 5,000 pupils + ~167 teachers | 5,000 pupils + 167 teachers | **5,000 pupils + 167 teachers = 5,167 total** (canonical). |
| **08:00 Arrival Window** | **10 seconds** (500 logins/s) + 1s variant *(32 Gbit/s—physically impossible!)* | 2–10 minutes | 10 minutes (normal) + 1 minute (harsh), 2 min intra-class spread | **10 min realistic default** + configurable **2 min harsh variant**, with intra-class typing spread. |
| **Scheduling Engine** | Fixed clock timetable | Locust `LoadTestShape` + `wait_time` *(coordinated omission + `StopUser` respawn bug!)* | Fixed `schedule.csv` + common start *(modulo sharding bug!)* | **Fixed `schedule.csv` + single `ScheduledUser` + Master `send_message` slicing** + explicit non-bursting overdue policy. |
| **WebSockets** | Pupil + Teacher WS + polling fallback | Teacher WS only *(misses 5,000 pupil WS = 97% of WS load!)* | Pupil + Teacher WS *(misses 30s `ping/pong` & `SubscribeToken` header)* | **V1:** HTTP-only (explicit caveat). **V2:** Full pupil + teacher WS with `SubscribeToken` header, 30 s `ping/pong`, 5 s polling fallback, `--disable-ws` toggle. |
| **`/api/version` Probe** | 1 request reachability | "Raw HTTP ceiling of proxy/backend" *(false—hits Postgres!)* | "Does not touch the database" *(false—`index.php:52` calls `DB::connect()`!)* | Split `probe` into **`GET /health`** (pure nginx/network) and **`GET /api/version`** (PHP + Postgres connect). |
| **Finish / Lock** | "Before any required lock or logout" | Omitted | Always `PATCH /lock` + D3 checks locked count *(false—`lock_test_on_termination` defaults to `OFF`!)* | **`DELETE /api/session` (HTTP 205)** by default; `PATCH /lock` only when booklet config enables it. |
| **Answer Integrity** | `/workspace/{ws}/report/response` *(OOM/timeout risk at 5k scale!)* | DB row counts only *(insufficient!)* | Direct Postgres SQL check | **Direct read-only Postgres SQL** at all scales (+ optional `/report/response` cross-check on 1-class `smoke`). |
| **Container Telemetry** | 1s `docker stats` *(high `dockerd` overhead!)* | 2–5s `docker stats` *(wrong service names!)* | 5s `docker stats` *(exact service names)* | **5s streaming `docker stats`** using exact names (`traefik`, `frontend`, `backend`, `file-server`, `broadcaster`, `db`, `cache-server`). |
| **Repo Layout & Scope** | In `locust/`, no V1/V2 split, 9 runs/VM | In `locust/`, 13 steps, no V1/V2 split | Brand-new `suite/`, 27 steps, deletes `go/`/`bash/`/`locust/` | **In-place inside `locust/`** (keep `go/` & `bash/`), split cleanly into **2-day V1** and **2-man V2**. |

---

### A.2 Claim-by-Claim Audit: [`LOAD_TEST_PLAN (copy).md`](LOAD_TEST_PLAN%20%28copy%29.md)

| Line(s) | Claim | Verdict | Primary-Source Evidence |
| --- | --- | --- | --- |
| L5 | Single Testcenter server without K8s; no baseline yet | **Verified** | Matches project goal and repo state. |
| L7 | 161 classes × (30+1) + (8+1) = 4,838 pupils + 162 teachers = 5,000; 5,000 pupils + teachers = 5,167 | **Math Exact / Diverges** | Arithmetic exact; unified on 5,000 pupils + 167 teachers = 5,167. |
| L11 | Separate machine + "same HTTPS route that schools use" | **Partially Flawed** | Keep separate machine + Traefik TLS, but stay in the same datacenter—public WAN routing ruins A/B repeatability. |
| L15 | Single `/api/version` reachability probe | **Verified (Incomplete)** | Valid probe; note `/api/version` also tests `DB::connect()` in PHP (`backend/index.php:52`). |
| L17, L21 | 10s morning release (62 ms/class, 500 logins/s) + 1s variant | **Math Exact / Unrealistic** | `5,000 × 8 MB / 10 s = 32 Gbit/s`, and 30 kids don't hit Enter in 0 ms. Replaced with 10 min default + 2 min harsh variant. |
| L18, L23 | 1 class/s sustained ramp + full-group overlap (`first_finish - last_ready`) | **Verified / Strong** | Adopted directly into `sustained-exam` and `summarize.py`. |
| L27, L33 | `run-hot-return`, `monitor-group`, links to `c1cae07` `Testtakers.xml` & `websocket-backend.service.ts` | **Verified** | Commit `c1cae07` (2026-12-15) and files exist. Misses 30 s WS `ping/pong` heartbeat and `frontend` nginx connection limits. |
| L29 | Record browser "parallel downloads" | **Nuanced** | SPA static assets load in parallel, but `test-loader.service.ts` loads units & resources **sequentially (`concatMap`)**. |
| L35 | 1 save/pupil/30s × 10 min = 600 saves/class = 1/s | **Verified** | Exact counter sanity-check math. |
| L45 | `locust.conf_template` stops at 5m; `login_util.py` retry policy | **Verified** | `locust.conf_template:5` has `run-time=5m`; `login_util.py` matches `retry.interceptor.ts`. |
| L46 | Check `/workspace/{ws}/report/response` for last edit + unit state | **Verified Contract / Scale Trap** | `workspace.spec.yml:1526` includes both `responses` and `laststate`, but PHP export at 5k scale risks OOM/timeout → use Postgres SQL at scale. |
| L62, L71 | 1s `docker stats` sampling; omits `frontend` container | **Flawed** | 1s `docker stats` distorts target CPU; use 5s streaming `docker stats` across all 7 containers including `frontend`. |
| L77–79 | Hard `max` gates: 100% ready ≤ 30s, 100% saves ≤ 3s | **Overly Brittle** | 1 outlier in 500,000 saves fails a 1-hour run → use `p95 ≤ 1s, p99 ≤ 3s` + `0` fatal save errors. |
| L85–91 | Independent CPU/RAM sweeps + 9 full runs per candidate VM + alternating A/B pairs | **Mixed** | Alternating A/B pairs is great science (adopted!); 9 full runs per VM + independent CPU/RAM sweeps is unrealistic for cloud VMs & a 2-man team. |
| L99–110 | Relative links (`requirements.txt`, `src/login_util.py`, `resource/test-no-pw/`) | **Broken Links** | All 5 relative links are dead from repo root. |
| L108 | "Reuse login and booklet sequence in `start_and_navigate.py`" | **Missed Perf Bug** | `start_and_navigate.py` inherits from `HttpUser` (not `FastHttpUser`), bottlenecking Locust at 5k users. |
| L109–110 | `start_test.py` ignores failed downloads; `unit_navigation.py` random single-unit loop | **Verified** | Confirmed in `start_test.py:27-40` and `unit_navigation.py:50-183`. |
| L122 | Rehearse load generator against controlled responder | **Strong Idea** | Adopted in V2 Step A4 (lightweight nginx/ws stub). |

---

### A.3 Claim-by-Claim Audit: [`LOAD_TEST_PLAN.md`](LOAD_TEST_PLAN.md)

| Line(s) | Claim | Verdict | Primary-Source Evidence |
| --- | --- | --- | --- |
| L16 | 5,000 pupils + ~167 teachers on single server without K8s | **Verified / Clear** | Adopted as canonical load. |
| L25 | `locust==2.48.0` pinned in `locust/requirements.txt` | **Verified** | Confirmed (`locust/requirements.txt:2`). Local `.venv` had `2.37.5` and `locust/venv` was broken. |
| L29 | `minimal.py` measures raw HTTP ceiling of proxy/backend entry point | **Misleading / Partially False** | `/api/version` calls `DB::connect()` on every request (`backend/index.php:52`). Use `/health` for proxy-only ceiling. |
| L30, L177 | `minimal`/`start_test` use `FastHttpUser`; `unit_navigation`/`start_and_navigate` use `HttpUser`; preserve TLS certs | **Verified (Hidden Trap)** | File inheritance verified. **Trap:** `self.client.verify` in `start_and_navigate.py:29` silently fails on `FastHttpUser` (which defaults to `insecure=True`); requires `ssl_context_factory`. |
| L31 | `unit_navigation.py` reuses frozen timestamp; 0.5–3s wait = "nearly 3,000 write RPS" | **Partially False / Slight Math Off** | `move_unit` freezes `1744900611009` (10× duplicated), **but** `put_response:178` already uses live `time.time_ns() // 1_000_000`. True RPS at 0 latency = `5000 / 1.75 × 1.25 = ~3,571 write RPS`. |
| L32 | `start_test.py` & `unit_navigation.py` collide across workers and print per user | **Partially False** | `start_test.py:63` has its `print` commented out; `start_and_navigate.py:22-27` already fixes `--processes N` worker IDs. Also misses `start_test.py`'s ignored download errors and missing `/alias/{alias}`. |
| L33 | `login_util.py` retries 4× and Locust counts every retry as failure | **Verified** | Confirmed (`login_util.py:48-57`). Fixed in V1 Step 1.3. |
| L34 | `url-list-gen.py` has hardcoded server & credentials | **Verified** | Confirmed (`172.28.33.165`, `super`, `user123`, plus append-mode bug). |
| L43, L100 | Container names: `file-service`, `broadcasting-service`, `cache` | **FALSE** | Actual Compose service names are **`file-server`**, **`broadcaster`**, **`cache-server`**. |
| L51–59, L194 | Omits Angular SPA load and **5,000 pupil WebSockets** (teacher WS only) | **Critical Omission** | Misses 97% of WebSocket connections, hiding the `frontend` nginx `worker_connections` wall and broadcaster scale. |
| L63–68, L199 | `LoadTestShape` + closed-loop `wait_time` | **Major Architectural Flaw** | Causes coordinated omission AND Locust's `shape_worker` respawns replacement users whenever a stage changes after `StopUser()`. |
| L77 | "Lazy loading fetches assets unit by unit during the exam" | **FALSE (for Testcenter)** | `test-loader.service.ts:304-314` starts after unit 1 and immediately downloads remaining units/resources sequentially in the background. |
| L103 | DB verification = row counts before and after | **Insufficient** | Cannot detect dropped overwrites or stale-timestamp rejections; must verify actual final `unit_data` values. |
| L119–124 | Fatal failure rate `< 0.1%`; omits CPU steal & bandwidth check | **Weak Gate / Gaps** | 0.1% = 5 failed pupils in an exam! Tightened to `0` fatal failures, plus CPU steal (`≤ 5%`) and `iperf3` checks. |
| L132 | Single fixed random seed for all think times/jitter | **Subtle Bug** | Global `random.seed()` is non-deterministic across concurrent greenlets → must use per-user `random.Random(...)`. |

---

### A.4 Claim-by-Claim Audit: [`LOAD_TEST_SUITE_PLAN.md`](LOAD_TEST_SUITE_PLAN.md)

| Line(s) | Claim | Verdict | Primary-Source Evidence |
| --- | --- | --- | --- |
| L8, L25 | Testcenter commit `cc91748` (Dec 2026); 5,000 pupils + 167 teachers | **Verified** | Confirmed (`cc91748f9fda19966fa04154b37ff16d1d60b942`, 2026-12-16). |
| L41–92, L176 | 7 container names, routes (`/api`, `/fs`, `/bs/public/ws`), Postgres `max_connections=500`, non-persistent conn/req | **Verified (Minor Nuances)** | All 7 names & routes verified. Nuance: Redis caches **`group-token`s** (`auth.lua:31`), not login tokens. Misses `frontend` nginx `worker_connections 1024` and Apache `MaxRequestWorkers 150`. |
| L97–105 | Pupil API endpoints + `loading_mode=LAZY` + buffer defaults `5s / 6s / 1s` | **Verified (Incomplete WS)** | Endpoints & defaults (`5000/6000/1000` ms) verified in `booklet-config.json`. Omits `SubscribeToken` HTTP header (30 s expiry), 30 s `ping/pong` heartbeat, and 5 s polling fallback. |
| L106, L183, L423, L483 | Pupil finish always calls `PATCH /api/test/{id}/lock`; D3 counts locked tests | **FALSE (for defaults)** | `booklet-config.json` sets **`lock_test_on_termination = OFF`** by default! Logout is `DELETE /api/session` (HTTP `205`). |
| L108–115 | Teacher endpoints + every pupil action pushes to teacher WS | **Verified (Nuance)** | Endpoints verified. `PUT .../response` does **not** push to broadcaster; state updates do, and broadcaster pushes the **full 30-pupil array** every time. |
| L117, L237 | Write math (330–1,000 saves/s); bandwidth math (8 MB × 5,000 / 10m = 67 MB/s = 530 Mbit/s) | **Verified** | Arithmetic exact (`333–1,000/s`; `66.7 MB/s = 533 Mbit/s`). |
| L130 | `stairs` adds 500 pupils/5m "until pass criteria break, up to 6,000" | **Design Gap** | Static `schedule.csv` has no live pass-criteria evaluator to stop early → added an explicit error-rate circuit breaker in V2. |
| L134 | "`/api/version` ... does not touch the database" | **FALSE** | `backend/index.php:52` unconditionally calls `DB::connect()` before routing! Use `GET /health` for DB-free calibration. |
| L142, L422 | Fixed action times + "never burst missed actions" | **Underspecified Edge Case** | Multi-slot overruns were undefined → resolved with explicit skip-and-record rule in Section 1.3. |
| L183, L239 | Strict answer timestamp overwrite; `BRUTE_FORCE_PROTECTION` off by default | **Verified** | Confirmed (`TestDAO.class.php:537` and `.env.prod-template:36`). |
| L290 | "Today answers and states are fixed values with an old timestamp" | **Partially False** | Only `move_unit` has frozen timestamp `1744900611009`; `put_response:178` already uses live millisecond timestamps. |
| L349 | Require Python 3.11+ | **Env Friction** | Host system `python3` is `3.10.12`. Using JSON scenarios keeps compatibility with both 3.10 and 3.11+. |
| L384, L392 | `B5`/`B6` wipe volumes & re-upload entire 5k workspace on every run | **Operational Friction / TLS Risk** | Slow with XML schema validation on 5,167 accounts and risks wiping/rate-limiting Traefik ACME certs → replaced with fast golden-snapshot restore in V2. |
| L438 | Live teacher WS delay calculation ("both clocks on load machine") | **Distributed-Locust Bug** | Pupils & teachers run in separate worker processes with no shared memory → must compute delay **offline** in `summarize.py` by joining worker logs. |
| L445 | Modulo sharding (`every Nth line`) across workers | **Subtle Locust Bug** | Breaks when `total_users % workers != 0` or with multiple user classes → replaced with Master-to-worker `send_message` slice dispatch. |
| L258, L311–588 | 27 steps, greenfield `suite/`, delete `go/`/`bash/`/`locust/`, ~7.5h suite runs | **Severe Scope Bloat** | Replaced with in-place `locust/` evolution split into a 2-day V1 and a realistic 2-man V2. |
