"""Tests for locust/scripts/monitor_outbound.py and monitor_target.sh (V1.6)."""

import csv
import importlib.util
import os
import re
import signal
import stat
import subprocess
import sys
import time
from pathlib import Path

import psutil

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
SRC_DIR = Path(__file__).resolve().parent.parent / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

import scheduler  # noqa: E402


def _load_monitor_outbound():
    spec = importlib.util.spec_from_file_location("monitor_outbound", SCRIPTS_DIR / "monitor_outbound.py")
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_monitor_outbound_writes_csv_and_stops_cleanly_on_sigterm(tmp_path):
    out_csv = tmp_path / "outbound_metrics.csv"
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPTS_DIR / "monitor_outbound.py"), "--out", str(out_csv), "--interval", "0.5"]
    )
    time.sleep(1.3)
    proc.send_signal(signal.SIGTERM)
    ret = proc.wait(timeout=5)
    assert ret == 0

    with out_csv.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) >= 1
    assert rows[0]["utc"].endswith("Z")
    assert int(rows[0]["fd_limit"]) > 0
    assert int(rows[0]["open_fds"]) == 0


def test_is_locust_process_matches_only_locust_processes():
    mod = _load_monitor_outbound()
    other_pid = os.getpid() + 100000

    # Positive cases
    assert mod._is_locust_process(other_pid, "locust", ["/usr/local/bin/locust", "--headless"])
    assert mod._is_locust_process(
        other_pid,
        "python3.12",
        ["/home/oem/proj/locust/.venv/bin/python", "/home/oem/proj/locust/.venv/bin/locust", "-f", "probe.py"],
    )
    assert mod._is_locust_process(
        other_pid,
        "python3",
        ["python3", "-m", "locust", "--processes", "4"],
    )

    # Negative cases
    assert not mod._is_locust_process(os.getpid(), "locust", ["/usr/local/bin/locust"])
    assert not mod._is_locust_process(
        other_pid,
        "python3.12",
        ["/home/oem/proj/locust/.venv/bin/python", "/home/oem/proj/locust/scripts/monitor_outbound.py", "--out", "x.csv"],
    )
    assert not mod._is_locust_process(
        other_pid,
        "chatgpt",
        ["/usr/lib/chatgpt/chatgpt", "/home/oem/IdeaProjects/load-test2/locust/results/r1/report.html"],
    )
    assert not mod._is_locust_process(
        other_pid,
        "bash",
        ["bash", "./scripts/run.sh", "probe"],
    )
    assert not mod._is_locust_process(other_pid, "python3", [])


def test_monitor_target_bash_syntax_is_valid():
    subprocess.run(["bash", "-n", str(SCRIPTS_DIR / "monitor_target.sh")], check=True)
    subprocess.run(["bash", "-n", str(SCRIPTS_DIR / "run.sh")], check=True)


def test_monitor_target_proc_net_dev_awk_64bit_and_virtual_nic_exclusion():
    script = (SCRIPTS_DIR / "monitor_target.sh").read_text(encoding="utf-8")
    match = re.search(r"net_vals=\"\$\(awk '([\s\S]*?)' /proc/net/dev\)\"", script)
    assert match is not None, "Could not locate net_vals awk snippet in monitor_target.sh"
    awk_prog = match.group(1)

    rx_ens3 = 12_345_678_901  # > 10 GB (> 2^31)
    tx_ens3 = 456_789_012_345  # > 400 GB (> 2^31)
    fixture = (
        "Inter-|   Receive                                                |  Transmit\n"
        " face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed\n"
        "    lo: 999999999   1000    0    0    0     0          0         0 999999999   1000    0    0    0     0       0          0\n"
        f"  ens3:{rx_ens3} 5000000    0    0    0     0          0         0 {tx_ens3} 8000000    0    0    0     0       0          0\n"
        "docker0: 555555555    500    0    0    0     0          0         0 666666666    600    0    0    0     0       0          0\n"
        "br-a1b2c3d4e5f6: 777777777    700    0    0    0     0          0         0 888888888    800    0    0    0     0       0          0\n"
        "veth1234567: 111111111    100    0    0    0     0          0         0 222222222    200    0    0    0     0       0          0\n"
    )

    res = subprocess.run(["awk", awk_prog], input=fixture, text=True, capture_output=True, check=True)
    assert res.stdout.strip() == f"{rx_ens3},{tx_ens3}"


def test_monitor_target_ss_tcp_estab_awk():
    script = (SCRIPTS_DIR / "monitor_target.sh").read_text(encoding="utf-8")
    match = re.search(r"tcp_estab=\"\$\(ss -s 2>/dev/null \| awk '([^']+)'", script)
    assert match is not None, "Could not locate tcp_estab awk snippet in monitor_target.sh"
    awk_prog = match.group(1)

    fixture = (
        "Total: 150\n"
        "TCP:   48 (estab 17, closed 34, orphaned 0, timewait 1)\n"
        "\n"
        "Transport Total     IP        IPv6\n"
        "RAW       0         0         0\n"
    )

    res = subprocess.run(["awk", awk_prog], input=fixture, text=True, capture_output=True, check=True)
    assert res.stdout.strip() == "17"


def test_monitor_target_sigterm_stops_immediately_and_reaps_children(tmp_path):
    mock_bin = tmp_path / "bin"
    mock_bin.mkdir()
    mock_docker = mock_bin / "docker"
    mock_docker.write_text(
        "#!/usr/bin/env bash\n"
        "spid=''\n"
        "trap '[[ -n \"$spid\" ]] && kill \"$spid\" 2>/dev/null || true; exit 0' TERM INT\n"
        "case \"$1\" in\n"
        "  ps)\n"
        "    echo 'abc123'\n"
        "    ;;\n"
        "  inspect)\n"
        "    echo '/mock-app,0,false,running'\n"
        "    ;;\n"
        "  stats)\n"
        "    while true; do\n"
        "      echo 'mock-app,0.50%,10MiB / 1GiB,1.00%,1kB / 1kB,0B / 0B,4 '\n"
        "      sleep 0.2 &\n"
        "      spid=$!\n"
        "      wait \"$spid\" 2>/dev/null || exit 0\n"
        "      spid=''\n"
        "    done\n"
        "    ;;\n"
        "  *)\n"
        "    exit 0\n"
        "    ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    mock_docker.chmod(mock_docker.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    out_dir = tmp_path / "mon_out"
    env = os.environ.copy()
    env["PATH"] = f"{mock_bin}:{env.get('PATH', '')}"

    proc = subprocess.Popen(
        ["bash", str(SCRIPTS_DIR / "monitor_target.sh"), str(out_dir), "", "30"],
        env=env,
    )
    try:
        time.sleep(1.0)
        parent = psutil.Process(proc.pid)
        children = parent.children(recursive=True)
        child_pids = [c.pid for c in children]
        assert len(child_pids) >= 2, f"Expected mock docker + awk children, got {child_pids}"

        t0 = time.monotonic()
        proc.send_signal(signal.SIGTERM)
        ret = proc.wait(timeout=5)
        elapsed = time.monotonic() - t0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    assert ret == 0
    assert elapsed < 3.0, f"SIGTERM shutdown took {elapsed:.2f}s (expected < 3s with interval=30)"

    assert (out_dir / "target_health_pre.csv").read_text(encoding="utf-8").strip() == "mock-app,0,false,running"
    assert (out_dir / "target_health_post.csv").read_text(encoding="utf-8").strip() == "mock-app,0,false,running"
    assert (out_dir / ".done").exists()
    assert not (out_dir / ".docker_fifo").exists()

    # Verify target_docker.csv captured at least one trimmed line from mock docker
    docker_lines = (out_dir / "target_docker.csv").read_text(encoding="utf-8").splitlines()
    assert len(docker_lines) >= 2
    assert all(not line.endswith(" ") for line in docker_lines)

    # Verify zero child processes survived
    for pid in child_pids:
        assert not psutil.pid_exists(pid), f"Child process {pid} survived SIGTERM"
    for p in psutil.process_iter(["cmdline"]):
        cmd = " ".join(p.info.get("cmdline") or [])
        assert str(mock_bin) not in cmd, f"Surviving mock docker process: {p.pid} {cmd}"


def test_redact_schedule_csv_preserves_rows_and_scrubs_non_empty_passwords(tmp_path):
    src = tmp_path / "work_schedule.csv"
    dst = tmp_path / "results_schedule.csv"
    with src.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=scheduler.SCHEDULE_FIELDS)
        w.writeheader()
        w.writerow({
            "account": "lt_c001_p01", "password": "secret-pw-1", "role": "pupil",
            "class_id": "c001", "planned_login_s": "1.234", "user_seed": "42:lt_c001_p01",
        })
        w.writerow({
            "account": "lt_c001_p02", "password": "", "role": "pupil",
            "class_id": "c001", "planned_login_s": "2.500", "user_seed": "42:lt_c001_p02",
        })

    scheduler.redact_schedule_csv(src, dst)

    raw_dst = dst.read_text(encoding="utf-8")
    assert "secret-pw-1" not in raw_dst

    with dst.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 2
    assert list(rows[0].keys()) == scheduler.SCHEDULE_FIELDS
    assert rows[0] == {
        "account": "lt_c001_p01", "password": "[REDACTED]", "role": "pupil",
        "class_id": "c001", "planned_login_s": "1.234", "user_seed": "42:lt_c001_p01",
    }
    assert rows[1] == {
        "account": "lt_c001_p02", "password": "", "role": "pupil",
        "class_id": "c001", "planned_login_s": "2.500", "user_seed": "42:lt_c001_p02",
    }
