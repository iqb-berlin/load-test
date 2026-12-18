"""Unit tests for locust/scripts/check_integrity.py (V1.7)."""

import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
SCRIPT = SCRIPTS_DIR / "check_integrity.py"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import check_integrity  # noqa: E402


def _write_pupils(path: Path, accounts: list[str]) -> None:
    fields = ["account", "status", "last_unit", "last_edit_seq", "last_answer_hash"]
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        for acc in accounts:
            val = f"{acc}|u2|seq=3"
            h = hashlib.sha256(val.encode("utf-8")).hexdigest()[:16]
            w.writerow({"account": acc, "status": "OK", "last_unit": "u2", "last_edit_seq": "3", "last_answer_hash": h})


def test_integrity_passes_when_all_rows_match_and_fails_when_one_is_deleted(tmp_path):
    pupils_csv = tmp_path / "pupils.csv"
    accounts = ["lt_c001_p01", "lt_c001_p02", "lt_c001_p03"]
    _write_pupils(pupils_csv, accounts)

    # 1. Clean DB dump: all 3 match -> exit 0
    tsv_good = tmp_path / "db_good.tsv"
    tsv_good.write_text(
        "\n".join(f'{a}\tu2\t[{{"value":"{a}|u2|seq=3"}}]\t1700000001000' for a in accounts) + "\n",
        encoding="utf-8",
    )
    out_good = tmp_path / "integrity_good.json"
    res = subprocess.run(
        [sys.executable, str(SCRIPT), "--pupils", str(pupils_csv), "--db-tsv", str(tsv_good), "--out", str(out_good)],
        check=False,
    )
    assert res.returncode == 0
    data = json.loads(out_good.read_text(encoding="utf-8"))
    assert data["pass"] is True
    assert data["matched"] == 3
    assert data["missing"] == 0

    # 2. Delete 1 row and alter 1 row -> exit 1, missing=1, mismatched=1
    tsv_bad = tmp_path / "db_bad.tsv"
    tsv_bad.write_text(
        'lt_c001_p01\tu2\t[{"value":"lt_c001_p01|u2|seq=3"}]\t1700000001000\n'
        'lt_c001_p02\tu2\t[{"value":"lt_c001_p02|u2|seq=2"}]\t1700000001000\n',
        encoding="utf-8",
    )
    out_bad = tmp_path / "integrity_bad.json"
    res2 = subprocess.run(
        [sys.executable, str(SCRIPT), "--pupils", str(pupils_csv), "--db-tsv", str(tsv_bad), "--out", str(out_bad)],
        check=False,
    )
    assert res2.returncode == 1
    data2 = json.loads(out_bad.read_text(encoding="utf-8"))
    assert data2["pass"] is False
    assert data2["matched"] == 1
    assert data2["missing"] == 1
    assert data2["mismatched"] == 1


def test_build_sql_matches_testcenter_postgres_schema():
    sql = check_integrity.build_sql(["lt_c001_p01"])
    assert "ud.unit_name" in sql
    assert "t.id = ud.test_id" in sql
    assert "l.id = ps.login_sessions_id" in sql
    assert "ud.unit_id" not in sql
    assert "u.booklet_id" not in sql
    assert "ps.login_id" not in sql


def test_fetch_db_rows_via_psql_uses_posix_env_prod_fallback_and_ssh_loglevel(monkeypatch):
    captured = {}

    def fake_run(cmd, capture_output, text, check):
        captured["cmd"] = cmd
        return SimpleNamespace(stdout="lt_c001_p01\tu2\t[{\"value\":\"lt_c001_p01|u2|seq=3\"}]\t1700000001000\n")

    monkeypatch.setattr(check_integrity.subprocess, "run", fake_run)
    target = {
        "TARGET_SSH_HOST": "tc.example.invalid",
        "TARGET_SSH_USER": "ubuntu",
        "TARGET_COMPOSE_DIR": "/opt/testcenter",
        "TARGET_DB_USER": "dbuser",
        "TARGET_DB_NAME": "dbname",
    }
    rows = check_integrity.fetch_db_rows_via_psql(target, "SELECT 1;", local=False)
    assert len(rows) == 1
    cmd = captured["cmd"]
    assert cmd[:6] == ["ssh", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", "ubuntu@tc.example.invalid"]
    remote_cmd = cmd[6]
    assert "if [ ! -r .env ] && [ -r .env.prod ]; then" in remote_cmd
    assert "docker compose --env-file .env.prod exec -T db psql" in remote_cmd


def test_integrity_writes_failed_json_when_db_query_errors(tmp_path, monkeypatch):
    pupils_csv = tmp_path / "pupils.csv"
    _write_pupils(pupils_csv, ["lt_c001_p01", "lt_c001_p02"])

    target_env = tmp_path / "target.env"
    target_env.write_text(
        "TARGET_URL=https://tc.example.invalid\nTARGET_WORKSPACE=ws_1\nTARGET_SSH_HOST=tc.example.invalid\n",
        encoding="utf-8",
    )
    out_json = tmp_path / "integrity.json"

    def fail_psql(*_args, **_kwargs):
        raise subprocess.CalledProcessError(1, ["psql"], stderr="FATAL: connection refused\n")

    monkeypatch.setattr(check_integrity, "fetch_db_rows_via_psql", fail_psql)

    with pytest.raises(SystemExit) as exc_info:
        check_integrity.main([
            "--pupils", str(pupils_csv),
            "--target-env", str(target_env),
            "--out", str(out_json),
        ])

    assert exc_info.value.code == 1
    assert out_json.is_file()
    report = json.loads(out_json.read_text(encoding="utf-8"))
    assert report["pass"] is False
    assert report["checked"] == 0
    assert report["total_pupils"] == 2
    assert report["total_ok_with_answers"] == 2
    assert "connection refused" in report["errors"][0]
