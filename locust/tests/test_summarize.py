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


def _make_probe_run_dir(run_dir: Path, *, failures: int = 0, requests: int = 100) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    (run_dir / "manifest.json").write_text(
        json.dumps({"run_id": "probe_test", "scenario": {"name": "probe", "mode": "probe", "users": 10, "duration_s": 10}}),
        encoding="utf-8",
    )
    with (run_dir / "locust_stats.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["Name", "Request Count", "Failure Count", "Requests/s", "50%", "95%", "99%", "Max Response Time"])
        w.writeheader()
        if requests > 0:
            half = requests // 2
            rem = requests - half
            w.writerow({"Name": "GET /health", "Request Count": str(half), "Failure Count": "0", "Requests/s": "5.0", "50%": "10", "95%": "20", "99%": "25", "Max Response Time": "30"})
            w.writerow({"Name": "GET /api/version", "Request Count": str(rem), "Failure Count": str(failures), "Requests/s": "5.0", "50%": "12", "95%": "22", "99%": "28", "Max Response Time": "35"})
            w.writerow({"Name": "Aggregated", "Request Count": str(requests), "Failure Count": str(failures), "Requests/s": "10.0", "50%": "11", "95%": "21", "99%": "27", "Max Response Time": "35"})
    with (run_dir / "outbound_metrics.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["utc", "cpu_pct"])
        w.writeheader()
        w.writerow({"utc": "2026-12-18T11:00:00Z", "cpu_pct": "12.0"})
    with (run_dir / "target_host.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["utc", "cpu_user_pct", "cpu_sys_pct", "cpu_iowait_pct", "cpu_steal_pct", "mem_used_mb", "mem_total_mb", "swap_used_mb", "pg_total"])
        w.writeheader()
        w.writerow({"utc": "2026-12-18T11:00:00Z", "cpu_user_pct": "2.0", "cpu_sys_pct": "1.0", "cpu_iowait_pct": "0.1", "cpu_steal_pct": "0.0", "mem_used_mb": "1300", "mem_total_mb": "32000", "swap_used_mb": "0", "pg_total": "9"})


def test_summarize_probe_pass_renders_http_and_probe_cards(tmp_path):
    d = tmp_path / "probe_pass"
    _make_probe_run_dir(d, failures=0, requests=100)
    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 0

    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "PASS"
    assert summary["mode"] == "probe"

    md = (d / "summary.md").read_text(encoding="utf-8")
    assert "## HTTP Endpoint Summary" in md
    assert "GET /health" in md
    assert "GET /api/version" in md
    assert "Aggregated" in md

    html_text = (d / "summary.html").read_text(encoding="utf-8")
    assert "HTTP Endpoint Summary" in html_text
    assert "Total Requests" in html_text
    assert "All probe reachability, latency, and stability checks passed." in html_text
    assert "Simulated Pupils" not in html_text
    assert "Answers Saved in DB" not in html_text

    assert (d / "summary.pdf").is_file() and (d / "summary.pdf").stat().st_size > 1000


def test_summarize_probe_http_failures_fail(tmp_path):
    d = tmp_path / "probe_fail_http"
    _make_probe_run_dir(d, failures=3, requests=100)
    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 1

    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "FAIL"
    assert any("HTTP failures" in reason for reason in summary["fail_reasons"])


def test_summarize_probe_zero_requests_fails(tmp_path):
    d = tmp_path / "probe_zero"
    _make_probe_run_dir(d, failures=0, requests=0)
    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 1

    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "FAIL"
    assert any("0 HTTP requests" in reason for reason in summary["fail_reasons"])


def test_summarize_flags_incomplete_health_when_post_missing(tmp_path):
    d = tmp_path / "probe_incomplete_health"
    _make_probe_run_dir(d, failures=0, requests=100)
    (d / "target_health_pre.csv").write_text("testcenter-backend-1,0,false,running\n", encoding="utf-8")

    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 0

    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["target_health"]["incomplete"] is True

    md = (d / "summary.md").read_text(encoding="utf-8")
    assert "incomplete" in md.lower()
    assert "target_health_post.csv" in md


def test_summarize_aborted_empty_exam_run_fails(tmp_path):
    d = tmp_path / "aborted_exam"
    d.mkdir(parents=True, exist_ok=True)
    (d / "manifest.json").write_text(
        json.dumps({"run_id": "aborted_exam", "scenario": {"name": "smoke", "mode": "exam", "classes": 1, "pupils_per_class": 30}}),
        encoding="utf-8",
    )
    with (d / "locust_stats.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["Name", "Request Count", "Failure Count", "Requests/s", "50%", "95%", "99%", "Max Response Time"])
        w.writeheader()

    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 1
    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "FAIL"
    assert any("0 HTTP requests" in reason for reason in summary["fail_reasons"])
    assert any("0 pupils" in reason for reason in summary["fail_reasons"])
    assert (d / "summary.pdf").is_file() and (d / "summary.pdf").stat().st_size > 1000


def test_summarize_incomplete_exam_pupils_fails(tmp_path):
    d = tmp_path / "incomplete_exam"
    _make_clean_run_dir(d)
    (d / "manifest.json").write_text(
        json.dumps({"run_id": "incomplete_exam", "scenario": {"name": "smoke", "mode": "exam", "classes": 1, "pupils_per_class": 30}}),
        encoding="utf-8",
    )
    with (d / "pupils.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "planned_login_s", "actual_login_s", "ready_s", "finish_s", "status", "retries"])
        w.writeheader()
        for i in range(1, 11):
            w.writerow({"account": f"p{i}", "planned_login_s": "1.0", "actual_login_s": "1.1", "ready_s": "5.0", "finish_s": "60.0", "status": "OK", "retries": "0"})

    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 1
    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "FAIL"
    assert any("10/30" in reason for reason in summary["fail_reasons"])


def test_summarize_missing_expected_integrity_fails(tmp_path):
    # 1. integrity_expected=True with missing integrity.json -> FAIL
    d_fail = tmp_path / "missing_integrity_fail"
    _make_clean_run_dir(d_fail)
    (d_fail / "integrity.json").unlink()
    (d_fail / "manifest.json").write_text(
        json.dumps({
            "run_id": "missing_integrity_fail",
            "integrity_expected": True,
            "scenario": {"name": "smoke", "mode": "exam"},
        }),
        encoding="utf-8",
    )
    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d_fail)], check=False)
    assert r.returncode == 1
    summary = json.loads((d_fail / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "FAIL"
    assert any("integrity.json not found" in reason for reason in summary["fail_reasons"])

    # 2. integrity_expected=False with missing integrity.json -> PASS
    d_pass = tmp_path / "missing_integrity_pass"
    _make_clean_run_dir(d_pass)
    (d_pass / "integrity.json").unlink()
    (d_pass / "manifest.json").write_text(
        json.dumps({
            "run_id": "missing_integrity_pass",
            "integrity_expected": False,
            "scenario": {"name": "smoke", "mode": "exam"},
        }),
        encoding="utf-8",
    )
    r2 = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d_pass)], check=False)
    assert r2.returncode == 0
    assert json.loads((d_pass / "summary.json").read_text(encoding="utf-8"))["verdict"] == "PASS"


def test_summarize_zero_checked_integrity_shows_checked_and_error(tmp_path):
    d = tmp_path / "zero_checked"
    _make_clean_run_dir(d)
    (d / "integrity.json").write_text(
        json.dumps({
            "checked": 0, "matched": 0, "missing": 0, "mismatched": 0,
            "pass": False, "errors": ["No completed pupils with saved answers found."],
        }),
        encoding="utf-8",
    )

    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 1
    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "FAIL"
    assert any("checked=0" in reason and "No completed pupils" in reason for reason in summary["fail_reasons"])
    assert "checked=0" in (d / "summary.md").read_text(encoding="utf-8")
    assert "checked=0" in (d / "summary.html").read_text(encoding="utf-8")
    assert (d / "summary.pdf").is_file() and (d / "summary.pdf").stat().st_size > 1000


def test_summarize_uses_schedule_csv_count_for_capped_max_pupils_runs(tmp_path):
    # Scenario nominals: 2 * 30 = 60, but schedule.csv is capped at 50 (like 167*30 capped at 5000).
    d_pass = tmp_path / "capped_pass"
    _make_clean_run_dir(d_pass)
    (d_pass / "manifest.json").write_text(
        json.dumps({"run_id": "capped_pass", "scenario": {"name": "capped", "mode": "exam", "classes": 2, "pupils_per_class": 30}}),
        encoding="utf-8",
    )
    with (d_pass / "schedule.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "password", "role", "class_id", "planned_login_s", "user_seed"])
        w.writeheader()
        for i in range(1, 51):
            w.writerow({"account": f"p{i}", "password": "[REDACTED]", "role": "pupil", "class_id": "c001", "planned_login_s": "1.0", "user_seed": f"42:p{i}"})
    with (d_pass / "pupils.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "planned_login_s", "actual_login_s", "ready_s", "finish_s", "status", "retries"])
        w.writeheader()
        for i in range(1, 51):
            w.writerow({"account": f"p{i}", "planned_login_s": "1.0", "actual_login_s": "1.1", "ready_s": "5.0", "finish_s": "60.0", "status": "OK", "retries": "0"})

    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d_pass)], check=False)
    assert r.returncode == 0
    assert json.loads((d_pass / "summary.json").read_text(encoding="utf-8"))["verdict"] == "PASS"

    # If only 45 of 50 scheduled pupils finish -> FAIL reporting 45/50
    with (d_pass / "pupils.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "planned_login_s", "actual_login_s", "ready_s", "finish_s", "status", "retries"])
        w.writeheader()
        for i in range(1, 46):
            w.writerow({"account": f"p{i}", "planned_login_s": "1.0", "actual_login_s": "1.1", "ready_s": "5.0", "finish_s": "60.0", "status": "OK", "retries": "0"})

    r2 = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d_pass)], check=False)
    assert r2.returncode == 1
    summary2 = json.loads((d_pass / "summary.json").read_text(encoding="utf-8"))
    assert summary2["verdict"] == "FAIL"
    assert any("45/50" in reason for reason in summary2["fail_reasons"])


def test_summarize_renders_timeline_graph_and_milestones_across_all_outputs(tmp_path):
    d = tmp_path / "exam_with_timeline"
    _make_clean_run_dir(d)
    start_epoch = 1797600000
    (d / "manifest.json").write_text(
        json.dumps({
            "run_id": "exam_with_timeline",
            "start_epoch": start_epoch,
            "scenario": {"name": "smoke", "mode": "exam", "classes": 1, "pupils_per_class": 10},
        }),
        encoding="utf-8",
    )
    with (d / "pupils.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["account", "planned_login_s", "actual_login_s", "logged_in_s", "ready_s", "all_resources_s", "finish_s", "status", "retries"],
        )
        w.writeheader()
        for i in range(10):
            planned = i * 1.0
            w.writerow({
                "account": f"p{i+1}",
                "planned_login_s": f"{planned:.3f}",
                "actual_login_s": f"{planned + 0.02:.3f}",
                "logged_in_s": f"{planned + 0.25:.3f}",
                "ready_s": f"{planned + 0.60:.3f}",
                "all_resources_s": f"{planned + 1.05:.3f}",
                "finish_s": f"{planned + 20.0:.3f}",
                "status": "OK",
                "retries": "0",
            })

    with (d / "locust_stats_history.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["Timestamp", "User Count", "Type", "Name", "Requests/s", "Failures/s", "50%", "95%", "Total Request Count", "Total Failure Count"],
        )
        w.writeheader()
        reqs = 0
        for dt in range(0, 31):
            reqs += 25 if 1 <= dt <= 10 else (8 if dt > 10 else 0)
            w.writerow({
                "Timestamp": str(start_epoch + dt),
                "User Count": "10" if dt < 30 else "0",
                "Type": "",
                "Name": "Aggregated",
                "Requests/s": "10.0",
                "Failures/s": "0.0",
                "50%": "N/A" if dt == 0 else "45",
                "95%": "N/A" if dt == 0 else ("160" if dt <= 11 else "70"),
                "Total Request Count": str(reqs),
                "Total Failure Count": "0",
            })

    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 0

    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "PASS"
    assert summary["timeline"]["start_epoch"] == start_epoch
    assert summary["timeline"]["peak_rps"] == 25.0
    assert len(summary["timeline"]["series"]) >= 30
    ms_by_key = {m["key"]: m for m in summary["milestones"]}
    assert set(ms_by_key.keys()) == {"logged_in", "test_started", "all_resources", "finished"}
    assert ms_by_key["logged_in"]["source"] == "pupils.csv"
    assert ms_by_key["all_resources"]["source"] == "pupils.csv"
    assert ms_by_key["logged_in"]["elapsed_s"]["p50"] < ms_by_key["test_started"]["elapsed_s"]["p50"]
    assert ms_by_key["test_started"]["elapsed_s"]["p50"] < ms_by_key["all_resources"]["elapsed_s"]["p50"]

    md = (d / "summary.md").read_text(encoding="utf-8")
    assert "## Pupil Milestones" in md
    assert "| Logged in |" in md
    assert "| Test started (booklet ready) |" in md
    assert "| All resources loaded |" in md
    assert "| Finished (logged out) |" in md

    html_text = (d / "summary.html").read_text(encoding="utf-8")
    assert "<svg" in html_text
    assert "Run Timeline &amp; Pupil Milestones" in html_text
    assert "Pupil Milestone Progress" in html_text
    assert "All resources loaded" in html_text

    pdf_bytes = (d / "summary.pdf").read_bytes()
    assert pdf_bytes.startswith(b"%PDF-") and len(pdf_bytes) > 4000


def test_summarize_missing_target_monitoring_shows_na_and_warnings(tmp_path):
    d = tmp_path / "no_target_mon"
    _make_clean_run_dir(d)
    (d / "target_host.csv").unlink()
    (d / "integrity.json").unlink()
    (d / "manifest.json").write_text(
        json.dumps({
            "run_id": "no_target_mon",
            "target_monitoring_enabled": False,
            "integrity_expected": False,
            "scenario": {"name": "smoke", "mode": "exam"},
        }),
        encoding="utf-8",
    )

    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 0

    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["verdict"] == "PASS"
    assert summary["target_host"]["collected"] is False
    assert summary["target_host"]["avg_cpu_pct"] is None
    assert summary["target_health"]["collected"] is False
    assert any("TARGET_SSH_HOST" in w for w in summary["warnings"])
    assert any("Postgres answer integrity check was skipped" in w for w in summary["warnings"])

    md = (d / "summary.md").read_text(encoding="utf-8")
    assert "## Warnings" in md
    assert "Target host telemetry: `N/A`" in md
    assert "Not collected: skipped (no target SSH / `--local`)" in md
    assert "Target host avg CPU: `0.0%`" not in md

    html_text = (d / "summary.html").read_text(encoding="utf-8")
    assert "Telemetry Warnings" in html_text
    assert "Target monitoring not collected" in html_text
    assert "Skipped (no target SSH)" in html_text
    assert "0 / 0" not in html_text

    assert (d / "summary.pdf").is_file() and (d / "summary.pdf").stat().st_size > 1000


def test_summarize_warns_on_full_class_account_shortfall(tmp_path):
    d = tmp_path / "shortfall_run"
    _make_clean_run_dir(d)
    # Scenario configured for 10 x 30 = 300 pupils, but only 30 scheduled & executed (like smoke2015)
    (d / "manifest.json").write_text(
        json.dumps({"run_id": "shortfall_run", "scenario": {"name": "smoke", "mode": "exam", "classes": 10, "pupils_per_class": 30}}),
        encoding="utf-8",
    )
    with (d / "schedule.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "password", "role", "class_id", "planned_login_s", "user_seed"])
        w.writeheader()
        for i in range(1, 31):
            w.writerow({"account": f"p{i}", "password": "[REDACTED]", "role": "pupil", "class_id": "c001", "planned_login_s": "1.0", "user_seed": f"42:p{i}"})
    with (d / "pupils.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["account", "planned_login_s", "actual_login_s", "ready_s", "finish_s", "status", "retries"])
        w.writeheader()
        for i in range(1, 31):
            w.writerow({"account": f"p{i}", "planned_login_s": "1.0", "actual_login_s": "1.1", "ready_s": "5.0", "finish_s": "60.0", "status": "OK", "retries": "0"})

    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 0
    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["pupils"]["scheduled_pupils"] == 30
    assert summary["pupils"]["scenario_requested_pupils"] == 300
    assert any("Account shortfall" in w and "300" in w and "30" in w for w in summary["warnings"])
    assert "Account shortfall" in (d / "summary.md").read_text(encoding="utf-8")
    assert "Account shortfall" in (d / "summary.html").read_text(encoding="utf-8")


def test_summarize_reports_target_peak_cpu_and_peak_iowait(tmp_path):
    d = tmp_path / "iowait_spike"
    _make_clean_run_dir(d)
    with (d / "target_host.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(
            f,
            fieldnames=["utc", "cpu_user_pct", "cpu_sys_pct", "cpu_iowait_pct", "cpu_steal_pct", "mem_used_mb", "mem_total_mb", "swap_used_mb", "pg_total"],
        )
        w.writeheader()
        w.writerow({"utc": "2026-12-20T22:18:30Z", "cpu_user_pct": "2.0", "cpu_sys_pct": "1.5", "cpu_iowait_pct": "0.3", "cpu_steal_pct": "0.0", "mem_used_mb": "1340", "mem_total_mb": "32000", "swap_used_mb": "0", "pg_total": "9"})
        w.writerow({"utc": "2026-12-20T22:18:42Z", "cpu_user_pct": "1.9", "cpu_sys_pct": "1.6", "cpu_iowait_pct": "9.6", "cpu_steal_pct": "0.0", "mem_used_mb": "1350", "mem_total_mb": "32000", "swap_used_mb": "0", "pg_total": "13"})

    r = subprocess.run([sys.executable, str(SCRIPT), "--run-dir", str(d)], check=False)
    assert r.returncode == 0
    summary = json.loads((d / "summary.json").read_text(encoding="utf-8"))
    assert summary["target_host"]["avg_cpu_pct"] == 8.4
    assert summary["target_host"]["peak_cpu_pct"] == 13.1
    assert summary["target_host"]["peak_iowait_pct"] == 9.6

    md = (d / "summary.md").read_text(encoding="utf-8")
    assert "peak `13.1%`" in md
    assert "Peak iowait: `9.6%`" in md

    html_text = (d / "summary.html").read_text(encoding="utf-8")
    assert "8.4% / 13.1%" in html_text
    assert "iowait: 9.6%" in html_text
    assert (d / "summary.pdf").is_file() and (d / "summary.pdf").stat().st_size > 1000


