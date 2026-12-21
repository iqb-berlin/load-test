"""Preflight and CLI error-handling tests for locust/scripts/run.sh."""

import csv
import json
import os
import socket
import stat
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

LOCUST_DIR = Path(__file__).resolve().parent.parent
RUN_SH = LOCUST_DIR / "scripts" / "run.sh"
RESULTS_DIR = LOCUST_DIR / "results"


def _snapshot_results() -> set[str]:
    if not RESULTS_DIR.is_dir():
        return set()
    return {p.name for p in RESULTS_DIR.iterdir()}


def _write_exam_scenario(path: Path, *, classes: int = 1, pupils_per_class: int = 5, booklet_name: str = "BOOKLET.TEST") -> Path:
    path.write_text(
        json.dumps({
            "name": "test_exam",
            "mode": "exam",
            "seed": 42,
            "booklet_name": booklet_name,
            "loading_mode": "LAZY",
            "lock_test_on_termination": False,
            "timeout_s": 10,
            "retries": 0,
            "classes": classes,
            "pupils_per_class": pupils_per_class,
            "arrival_window_s": 0,
            "exam_duration_s": 5,
            "response_interval_s": 5,
            "unit_state_interval_s": 6,
            "test_state_interval_s": 1,
        }),
        encoding="utf-8",
    )
    return path


def _write_accounts(path: Path, count: int) -> Path:
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "password", "role", "class_id"])
        w.writeheader()
        for i in range(1, count + 1):
            w.writerow({"account": f"lt_c001_p{i:02d}", "password": "pw", "role": "pupil", "class_id": "c001"})
    return path


def _write_manifest(path: Path, *, booklet_name: str = "BOOKLET.TEST", units: list | None = None) -> Path:
    if units is None:
        units = [{"unit_id": "U1", "alias": "U1", "resources": []}]
    path.write_text(json.dumps({"booklet_name": booklet_name, "spa_assets": ["/"], "units": units}), encoding="utf-8")
    return path


def _write_env(path: Path, **overrides) -> Path:
    vals = {
        "TARGET_URL": "http://127.0.0.1:9",
        "TARGET_TLS_INSECURE": "false",
        "TARGET_WORKSPACE": "ws_1",
        "TARGET_BOOKLET_MANIFEST": "",
        "TARGET_ACCOUNTS_CSV": "",
        "TARGET_SSH_HOST": "",
        "TARGET_COMPOSE_DIR": "/tmp",
        "TARGET_DB_NAME": "iqb_tba_testcenter",
        "TARGET_DB_USER": "iqb_tba_db_user",
        "TARGET_ALLOW_LOADTEST": "true",
        "TARGET_ALLOWED_HOST": "127.0.0.1",
    }
    vals.update(overrides)
    path.write_text("\n".join(f"{k}={v}" for k, v in vals.items()) + "\n", encoding="utf-8")
    return path


def _run_sh(*args: str, env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    if env_extra:
        env.update(env_extra)
    return subprocess.run(
        ["bash", str(RUN_SH), *args],
        cwd=str(LOCUST_DIR),
        env=env,
        capture_output=True,
        text=True,
    )


def test_run_sh_help_and_cli_validation():
    before = _snapshot_results()

    r_help = _run_sh("--help")
    assert r_help.returncode == 0
    assert "Usage:" in r_help.stdout
    assert "--allow-shortfall" in r_help.stdout

    r_missing_proc = _run_sh("probe", "--processes")
    assert r_missing_proc.returncode == 2
    assert "--processes requires a value" in r_missing_proc.stderr

    r_bad_proc = _run_sh("probe", "--processes", "abc")
    assert r_bad_proc.returncode == 2
    assert "positive integer or -1" in r_bad_proc.stderr

    assert _snapshot_results() == before


def test_run_sh_config_error_exits_cleanly_without_traceback_or_orphan_dir(tmp_path):
    before = _snapshot_results()
    bad_env = tmp_path / "bad.env"
    bad_env.write_text("UNKNOWN_KEY=123\n", encoding="utf-8")

    r = _run_sh("probe", "--target-env", str(bad_env))
    assert r.returncode == 2
    assert "ERROR:" in r.stderr
    assert "unknown key" in r.stderr
    assert "Traceback" not in r.stderr
    assert "unbound variable" not in r.stderr
    assert _snapshot_results() == before


def test_run_sh_exam_preflight_catches_manifest_accounts_and_shortfall_before_creating_results(tmp_path):
    before = _snapshot_results()
    scenario = _write_exam_scenario(tmp_path / "exam.json", classes=2, pupils_per_class=5, booklet_name="BOOKLET.TEST")
    accounts_full = _write_accounts(tmp_path / "accounts_10.csv", 10)
    accounts_short = _write_accounts(tmp_path / "accounts_5.csv", 5)

    # 1. Empty TARGET_BOOKLET_MANIFEST -> fails preflight (never enters DRY_RUN)
    env_no_manifest = _write_env(tmp_path / "e1.env", TARGET_BOOKLET_MANIFEST="", TARGET_ACCOUNTS_CSV=str(accounts_full))
    r1 = _run_sh(str(scenario), "--target-env", str(env_no_manifest))
    assert r1.returncode == 2
    assert "TARGET_BOOKLET_MANIFEST is not set" in r1.stderr

    # 2. Booklet name mismatch -> fails preflight
    wrong_manifest = _write_manifest(tmp_path / "wrong_manifest.json", booklet_name="BOOKLET.OTHER")
    env_mismatch = _write_env(tmp_path / "e2.env", TARGET_BOOKLET_MANIFEST=str(wrong_manifest), TARGET_ACCOUNTS_CSV=str(accounts_full))
    r2 = _run_sh(str(scenario), "--target-env", str(env_mismatch))
    assert r2.returncode == 2
    assert "Booklet mismatch" in r2.stderr

    # 3. Missing accounts CSV -> fails preflight cleanly
    good_manifest = _write_manifest(tmp_path / "good_manifest.json", booklet_name="BOOKLET.TEST")
    env_no_acc = _write_env(tmp_path / "e3.env", TARGET_BOOKLET_MANIFEST=str(good_manifest), TARGET_ACCOUNTS_CSV=str(tmp_path / "missing.csv"))
    r3 = _run_sh(str(scenario), "--target-env", str(env_no_acc))
    assert r3.returncode == 2
    assert "Accounts CSV not found" in r3.stderr

    # 4. Full-class account shortfall (5 vs 10) -> fails preflight before results dir creation
    env_short = _write_env(tmp_path / "e4.env", TARGET_BOOKLET_MANIFEST=str(good_manifest), TARGET_ACCOUNTS_CSV=str(accounts_short))
    r4 = _run_sh(str(scenario), "--target-env", str(env_short))
    assert r4.returncode == 2
    assert "Insufficient pupil accounts" in r4.stderr

    assert _snapshot_results() == before


def test_run_sh_curl_preflight_prints_reason_and_tls_hint(tmp_path):
    before = _snapshot_results()

    # Bind an ephemeral unused port so connection is refused immediately (no timeout wait)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        unused_port = s.getsockname()[1]

    env_refused = _write_env(tmp_path / "refused.env", TARGET_URL=f"http://127.0.0.1:{unused_port}")
    r1 = _run_sh("probe", "--target-env", str(env_refused))
    assert r1.returncode == 2
    assert "curl exit" in r1.stderr
    assert "PREFLIGHT FAILED:" in r1.stderr

    # Plain HTTP listener probed via https:// triggers an SSL error -> TLS hint shown
    class QuietHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), QuietHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        env_tls = _write_env(tmp_path / "tls.env", TARGET_URL=f"https://127.0.0.1:{srv.server_address[1]}")
        r2 = _run_sh("probe", "--target-env", str(env_tls))
        assert r2.returncode == 2
        assert "TARGET_TLS_INSECURE=true" in r2.stderr
    finally:
        srv.shutdown()

    assert _snapshot_results() == before


def test_run_sh_local_target_preflight_checks_docker_compose_and_postgres(tmp_path):
    before = _snapshot_results()

    class HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *_args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), HealthHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    port = srv.server_address[1]

    try:
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        docker_shim = fake_bin / "docker"
        compose_dir = tmp_path / "compose"
        compose_dir.mkdir()
        (compose_dir / ".env").write_text("POSTGRES_DB=test\n", encoding="utf-8")

        env_file = _write_env(
            tmp_path / "local.env",
            TARGET_URL=f"http://127.0.0.1:{port}",
            TARGET_COMPOSE_DIR=str(compose_dir),
        )
        shim_path = f"{fake_bin}:{os.environ.get('PATH', '')}"

        # 1. docker ps fails (permission denied) -> actionable docker group error
        docker_shim.write_text("#!/usr/bin/env bash\necho 'permission denied while trying to connect to the Docker daemon socket' >&2\nexit 1\n", encoding="utf-8")
        docker_shim.chmod(docker_shim.stat().st_mode | stat.S_IEXEC)
        r1 = _run_sh("probe", "--local", "--target-env", str(env_file), env_extra={"PATH": shim_path})
        assert r1.returncode == 2
        assert "docker group" in r1.stderr

        # 2. docker ps succeeds, TARGET_COMPOSE_DIR missing -> clear dir error
        docker_shim.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
        env_bad_dir = _write_env(
            tmp_path / "bad_dir.env",
            TARGET_URL=f"http://127.0.0.1:{port}",
            TARGET_COMPOSE_DIR=str(tmp_path / "no_such_compose"),
        )
        r2 = _run_sh("probe", "--local", "--target-env", str(env_bad_dir), env_extra={"PATH": shim_path})
        assert r2.returncode == 2
        assert "TARGET_COMPOSE_DIR" in r2.stderr

        # 3. docker ps succeeds, compose exec db psql fails -> clear Postgres error
        docker_shim.write_text(
            "#!/usr/bin/env bash\n"
            "if [[ \"$1\" == \"ps\" ]]; then exit 0; fi\n"
            "echo 'psql: error: FATAL: role \"iqb_tba_db_user\" does not exist' >&2\n"
            "exit 1\n",
            encoding="utf-8",
        )
        r3 = _run_sh("probe", "--local", "--target-env", str(env_file), env_extra={"PATH": shim_path})
        assert r3.returncode == 2
        assert "Cannot query Postgres" in r3.stderr
        assert "role" in r3.stderr
    finally:
        srv.shutdown()

    assert _snapshot_results() == before
