"""Unit and multi-worker tests for locust/src/scheduler.py (V1.4)."""

import csv
import json
import subprocess
import sys
import time
from pathlib import Path

LOCUST_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = LOCUST_ROOT / "src"
sys.path.insert(0, str(SRC_DIR))

import scheduler  # noqa: E402


def test_generate_schedule_is_deterministic_and_excludes_warmup(tmp_path):
    accounts_csv = tmp_path / "accounts.csv"
    with accounts_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "password", "role", "class_id"])
        w.writeheader()
        for i in range(1, 32):
            w.writerow({"account": f"lt_c001_p{i:02d}", "password": "pw", "role": "pupil", "class_id": "c001"})
        w.writerow({"account": "lt_c001_t01", "password": "pw", "role": "teacher", "class_id": "c001"})
        w.writerow({"account": "lt_warmup_p01", "password": "pw", "role": "pupil", "class_id": "warmup"})

    scenario = {"name": "test", "mode": "exam", "seed": 42, "classes": 1, "pupils_per_class": 31, "arrival_window_s": 10}
    out1 = tmp_path / "s1.csv"
    out2 = tmp_path / "s2.csv"
    r1 = scheduler.generate_schedule(accounts_csv, scenario, out1)
    r2 = scheduler.generate_schedule(accounts_csv, scenario, out2)

    assert len(r1) == 31
    assert r1 == r2
    assert all(r["class_id"] == "c001" for r in r1)


def test_generate_schedule_rejects_full_class_shortfall_unless_allowed(tmp_path):
    accounts_csv = tmp_path / "accounts.csv"
    with accounts_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "password", "role", "class_id"])
        w.writeheader()
        for i in range(1, 31):
            w.writerow({"account": f"lt_c001_p{i:02d}", "password": "pw", "role": "pupil", "class_id": "c001"})

    # Scenario requests 10 x 30 = 300 pupils, but only 30 exist -> fails fast by default
    scenario_300 = {"name": "big", "mode": "exam", "seed": 42, "classes": 10, "pupils_per_class": 30, "arrival_window_s": 30}
    out = tmp_path / "sched.csv"
    try:
        scheduler.generate_schedule(accounts_csv, scenario_300, out)
        assert False, "Expected ValueError on full-class shortfall"
    except ValueError as exc:
        assert "300 pupils" in str(exc) and "only 30" in str(exc)

    # Explicit opt-in via allow_shortfall succeeds with the available 30 accounts
    rows = scheduler.generate_schedule(accounts_csv, scenario_300, out, allow_shortfall=True)
    assert len(rows) == 30

    # Partial final-class cap (shortfall < pupils_per_class, e.g. 2x20=40 capped to 30) is allowed
    scenario_cap = {"name": "capped", "mode": "exam", "seed": 42, "classes": 2, "pupils_per_class": 20, "arrival_window_s": 10}
    rows_cap = scheduler.generate_schedule(accounts_csv, scenario_cap, out)
    assert len(rows_cap) == 30


def test_four_workers_31_accounts_executes_every_account_exactly_once(tmp_path):
    """V1.4 Done-when: --processes 4 with 31 accounts (not divisible by 4) -> 0 dupes, 0 drops."""
    accounts_csv = tmp_path / "accounts.csv"
    with accounts_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "password", "role", "class_id"])
        w.writeheader()
        for i in range(1, 32):
            w.writerow({"account": f"lt_c001_p{i:02d}", "password": "pw", "role": "pupil", "class_id": "c001"})

    scenario_file = tmp_path / "s31.json"
    scenario_data = {
        "name": "s31", "mode": "exam", "seed": 42, "booklet_name": "BOOKLET.1",
        "loading_mode": "LAZY", "lock_test_on_termination": False,
        "timeout_s": 10, "retries": 0, "classes": 1, "pupils_per_class": 31,
        "arrival_window_s": 0, "exam_duration_s": 10,
        "response_interval_s": 15, "unit_state_interval_s": 15, "test_state_interval_s": 1,
    }
    scenario_file.write_text(json.dumps(scenario_data), encoding="utf-8")

    schedule_csv = tmp_path / "schedule.csv"
    scheduler.generate_schedule(accounts_csv, scenario_data, schedule_csv)

    target_env = tmp_path / "target.env"
    target_env.write_text("TARGET_URL=https://tc.example.invalid\nTARGET_WORKSPACE=ws_1\n", encoding="utf-8")

    run_dir = tmp_path / "run_out"
    locust_bin = Path(sys.executable).parent / "locust"
    t0 = time.monotonic()
    subprocess.run(
        [
            str(locust_bin),
            "-f", str(SRC_DIR / "exam_mode_entry.py"),
            "--scenario", str(scenario_file),
            "--target-env", str(target_env),
            "--schedule", str(schedule_csv),
            "--run-dir", str(run_dir),
            "--processes", "4",
            "--headless", "-u", "31", "-r", "31", "-t", "30s",
        ],
        check=True,
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 10.0, f"MasterRunner took {elapsed:.2f}s instead of auto-stopping early"

    claimed = []
    for p in sorted(run_dir.glob("pupils_*.csv")):
        with p.open(encoding="utf-8", newline="") as f:
            claimed.extend(row["account"] for row in csv.DictReader(f))

    expected = [f"lt_c001_p{i:02d}" for i in range(1, 32)]
    assert len(claimed) == 31
    assert sorted(claimed) == expected


def test_local_runner_10_accounts_auto_stops_before_timeout(tmp_path):
    """Single-process LocalRunner auto-stops cleanly once all 10 scheduled users finish."""
    accounts_csv = tmp_path / "accounts.csv"
    with accounts_csv.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "password", "role", "class_id"])
        w.writeheader()
        for i in range(1, 11):
            w.writerow({"account": f"lt_c001_p{i:02d}", "password": "pw", "role": "pupil", "class_id": "c001"})

    scenario_file = tmp_path / "s10.json"
    scenario_data = {
        "name": "s10", "mode": "exam", "seed": 42, "booklet_name": "BOOKLET.1",
        "loading_mode": "LAZY", "lock_test_on_termination": False,
        "timeout_s": 10, "retries": 0, "classes": 1, "pupils_per_class": 10,
        "arrival_window_s": 0, "exam_duration_s": 10,
        "response_interval_s": 15, "unit_state_interval_s": 15, "test_state_interval_s": 1,
    }
    scenario_file.write_text(json.dumps(scenario_data), encoding="utf-8")

    schedule_csv = tmp_path / "schedule.csv"
    scheduler.generate_schedule(accounts_csv, scenario_data, schedule_csv)

    target_env = tmp_path / "target.env"
    target_env.write_text("TARGET_URL=https://tc.example.invalid\nTARGET_WORKSPACE=ws_1\n", encoding="utf-8")

    run_dir = tmp_path / "run_local"
    locust_bin = Path(sys.executable).parent / "locust"
    t0 = time.monotonic()
    proc = subprocess.run(
        [
            str(locust_bin),
            "-f", str(SRC_DIR / "exam_mode_entry.py"),
            "--scenario", str(scenario_file),
            "--target-env", str(target_env),
            "--schedule", str(schedule_csv),
            "--run-dir", str(run_dir),
            "--headless", "-u", "10", "-r", "10", "-t", "30s",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    elapsed = time.monotonic() - t0
    assert elapsed < 8.0, f"LocalRunner took {elapsed:.2f}s instead of auto-stopping early"

    combined_output = proc.stdout + proc.stderr
    assert combined_output.count("LocalRunner loaded 10 scheduled accounts") == 1

    claimed = []
    for p in sorted(run_dir.glob("pupils_*.csv")):
        with p.open(encoding="utf-8", newline="") as f:
            claimed.extend(row["account"] for row in csv.DictReader(f))

    expected = [f"lt_c001_p{i:02d}" for i in range(1, 11)]
    assert len(claimed) == 10
    assert sorted(claimed) == expected
