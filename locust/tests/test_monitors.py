"""Tests for locust/scripts/monitor_outbound.py and monitor_target.sh (V1.6)."""

import csv
import signal
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"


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


def test_monitor_target_bash_syntax_is_valid():
    subprocess.run(["bash", "-n", str(SCRIPTS_DIR / "monitor_target.sh")], check=True)
    subprocess.run(["bash", "-n", str(SCRIPTS_DIR / "run.sh")], check=True)
