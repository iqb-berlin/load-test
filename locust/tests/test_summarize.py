"""Unit tests for locust/scripts/summarize.py (V1.9): PASS (0), FAIL (1), INVALID (2)."""

import csv
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "summarize.py"


def _make_clean_run_dir(run_dir: Path) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(json.dumps({"run_id": "test_run"}), encoding="utf-8")
    (run_dir / "integrity.json").write_text(
        json.dumps({"checked": 30, "matched": 30, "missing": 0, "mismatched": 0, "pass": True}),
        encoding="utf-8",
    )
    with (run_dir / "pupils.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "planned_login_s", "actual_login_s", "ready_s", "finish_s", "status", "retries"])
        w.writeheader()
        w.writerow({"account": "p1", "planned_login_s": "1.0", "actual_login_s": "1.1", "ready_s": "5.0", "finish_s": "60.0", "status": "OK", "retries": "0"})

    with (run_dir / "locust_stats.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["Name", "Request Count", "Failure Count", "Requests/s", "50%", "95%", "99%", "Max Response Time"])
        w.writeheader()
        w.writerow({"Name": "PUT /api/session/login", "Request Count": "30", "Failure Count": "0", "Requests/s": "1.0", "50%": "100", "95%": "250", "99%": "300", "Max Response Time": "350"})
        w.writerow({"Name": "PUT /api/test/:id/unit/:alias/response", "Request Count": "300", "Failure Count": "0", "Requests/s": "5.0", "50%": "40", "95%": "120", "99%": "200", "Max Response Time": "300"})

    with (run_dir / "outbound_metrics.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["utc", "cpu_pct"])
        w.writeheader()
        w.writerow({"utc": "2026-12-16T20:00:00Z", "cpu_pct": "25.0"})

    with (run_dir / "target_host.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["utc", "cpu_user_pct", "cpu_sys_pct", "cpu_iowait_pct", "cpu_steal_pct", "mem_used_mb", "mem_total_mb", "swap_used_mb", "pg_total"])
        w.writeheader()
        w.writerow({"utc": "2026-12-16T20:00:00Z", "cpu_user_pct": "30.0", "cpu_sys_pct": "5.0", "cpu_iowait_pct": "1.0", "cpu_steal_pct": "0.5", "mem_used_mb": "4000", "mem_total_mb": "16000", "swap_used_mb": "0", "pg_total": "40"})


def test_summarize_pass_fail_and_invalid_exit_codes(tmp_path):
    # 1. Clean run -> PASS (exit 0)
    d_pass = tmp_path / "run_pass"
    _make_clean_run_dir(d_pass)
    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d_pass)], check=False)
    assert r.returncode == 0
    assert (d_pass / "summary.md").is_file()
    assert (d_pass / "summary.html").is_file()
    assert "PASS" in (d_pass / "summary.html").read_text(encoding="utf-8")
    assert (d_pass / "summary.pdf").is_file() and (d_pass / "summary.pdf").stat().st_size > 1000
    assert json.loads((d_pass / "summary.json").read_text(encoding="utf-8"))["verdict"] == "PASS"

    # 2. Lost answer in integrity.json -> FAIL (exit 1)
    d_fail = tmp_path / "run_fail"
    _make_clean_run_dir(d_fail)
    (d_fail / "integrity.json").write_text(
        json.dumps({"checked": 30, "matched": 29, "missing": 1, "mismatched": 0, "pass": False}),
        encoding="utf-8",
    )
    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d_fail)], check=False)
    assert r.returncode == 1
    assert json.loads((d_fail / "summary.json").read_text(encoding="utf-8"))["verdict"] == "FAIL"

    # 3. Load machine CPU > 75% -> INVALID (exit 2)
    d_inv = tmp_path / "run_invalid"
    _make_clean_run_dir(d_inv)
    with (d_inv / "outbound_metrics.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["utc", "cpu_pct"])
        w.writeheader()
        w.writerow({"utc": "2026-12-16T20:00:00Z", "cpu_pct": "88.5"})
    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d_inv)], check=False)
    assert r.returncode == 2
    assert json.loads((d_inv / "summary.json").read_text(encoding="utf-8"))["verdict"] == "INVALID"
