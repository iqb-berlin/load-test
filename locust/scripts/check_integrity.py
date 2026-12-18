#!/usr/bin/env python3
"""Post-run read-only Postgres answer integrity check (V1.7)."""

import argparse
import csv
import hashlib
import json
import shlex
import subprocess
import sys
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parent.parent / "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config_loader  # noqa: E402


def load_pupils(pupils_path: Path) -> list[dict]:
    """Load merged pupils.csv or all pupils_*.csv files inside a directory."""
    if not pupils_path.exists():
        return []
    if pupils_path.is_dir():
        files = sorted(pupils_path.glob("pupils_*.csv"))
        if not files and (pupils_path / "pupils.csv").is_file():
            files = [pupils_path / "pupils.csv"]
    else:
        files = [pupils_path]

    rows = []
    for fpath in files:
        with fpath.open(encoding="utf-8", newline="") as f:
            rows.extend(csv.DictReader(f))
    return rows


def select_sample(ok_rows: list[dict], sample_size: int) -> list[dict]:
    """Check 100% of pupils up to sample_size, or a deterministic even stride above it."""
    ordered = sorted(ok_rows, key=lambda r: r["account"])
    if len(ordered) <= sample_size:
        return ordered
    step = len(ordered) / sample_size
    return [ordered[int(i * step)] for i in range(sample_size)]


def build_sql(accounts: list[str]) -> str:
    quoted = ",".join("'" + a.replace("'", "''") + "'" for a in accounts)
    return (
        "SELECT l.name, ud.unit_name, ud.content, ud.ts "
        "FROM unit_data ud "
        "JOIN tests t ON t.id = ud.test_id "
        "JOIN person_sessions ps ON ps.id = t.person_id "
        "JOIN login_sessions l ON l.id = ps.login_sessions_id "
        f"WHERE ud.part_id = 'answers' AND l.name IN ({quoted});"
    )


def fetch_db_rows_via_psql(target: dict, sql: str, local: bool = False) -> list[tuple[str, str, str, str]]:
    db_user = target.get("TARGET_DB_USER", "iqb_tba_db_user")
    db_name = target.get("TARGET_DB_NAME", "iqb_tba_testcenter")
    compose_dir = target.get("TARGET_COMPOSE_DIR", "/opt/testcenter")

    remote_cmd = (
        f"cd {shlex.quote(compose_dir)} && "
        f"if [ ! -r .env ] && [ -r .env.prod ]; then "
        f"docker compose --env-file .env.prod exec -T db psql "
        f"-U {shlex.quote(db_user)} -d {shlex.quote(db_name)} "
        f"-t -A -F {shlex.quote(chr(9))} -c {shlex.quote(sql)}; "
        f"else "
        f"docker compose exec -T db psql "
        f"-U {shlex.quote(db_user)} -d {shlex.quote(db_name)} "
        f"-t -A -F {shlex.quote(chr(9))} -c {shlex.quote(sql)}; "
        f"fi"
    )

    if local:
        cmd = ["bash", "-lc", remote_cmd]
    else:
        ssh_host = target.get("TARGET_SSH_HOST", "")
        ssh_user = target.get("TARGET_SSH_USER", "")
        if not ssh_host:
            raise ValueError("TARGET_SSH_HOST is required unless --local or --db-tsv is used.")
        dest = f"{ssh_user}@{ssh_host}" if ssh_user else ssh_host
        cmd = ["ssh", "-o", "BatchMode=yes", "-o", "LogLevel=ERROR", dest, remote_cmd]

    proc = subprocess.run(cmd, capture_output=True, text=True, check=True)
    return parse_tsv_lines(proc.stdout.splitlines())


def parse_tsv_lines(lines: list[str]) -> list[tuple[str, str, str, str]]:
    rows = []
    for line in lines:
        if not line.strip():
            continue
        parts = line.split("\t")
        if len(parts) >= 4:
            rows.append((parts[0], parts[1], parts[2], parts[3]))
    return rows


def verify_answers(sample: list[dict], db_rows: list[tuple[str, str, str, str]]) -> dict:
    # Keep the latest (highest ts) content per (account, unit_alias).
    db_map: dict[tuple[str, str], tuple[int, str]] = {}
    for acc, unit_alias, content, ts_raw in db_rows:
        ts = int(ts_raw) if ts_raw.isdigit() else 0
        key = (acc, unit_alias)
        if key not in db_map or ts >= db_map[key][0]:
            db_map[key] = (ts, content)

    matched = 0
    missing = 0
    mismatched = 0
    errors = []

    for row in sample:
        acc = row["account"]
        alias = row["last_unit"]
        seq = row["last_edit_seq"]
        expected_val = f"{acc}|{alias}|seq={seq}"
        expected_hash = hashlib.sha256(expected_val.encode("utf-8")).hexdigest()[:16]

        entry = db_map.get((acc, alias))
        if entry is None:
            missing += 1
            if len(errors) < 20:
                errors.append(f"MISSING: {acc} unit={alias} seq={seq}")
            continue

        _ts, content = entry
        if expected_val in content and expected_hash == row["last_answer_hash"]:
            matched += 1
        else:
            mismatched += 1
            if len(errors) < 20:
                errors.append(f"MISMATCH: {acc} unit={alias} expected={expected_val}")

    return {
        "checked": len(sample),
        "matched": matched,
        "missing": missing,
        "mismatched": mismatched,
        "pass": (missing == 0 and mismatched == 0 and len(sample) > 0),
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Verify final pupil answers landed in Postgres.")
    parser.add_argument("--pupils", required=True, help="Path to merged pupils.csv or run dir with pupils_*.csv")
    parser.add_argument("--target-env", default="", help="Path to target.env (for SSH/DB settings)")
    parser.add_argument("--out", required=True, help="Output integrity.json path")
    parser.add_argument("--sample-size", type=int, default=200, help="Max pupils to verify (default: 200)")
    parser.add_argument("--local", action="store_true", help="Run docker compose exec locally instead of via SSH")
    parser.add_argument("--db-tsv", default="", help="Optional offline TSV file (for testing without Postgres)")
    args = parser.parse_args(argv)

    all_pupils = load_pupils(Path(args.pupils))
    ok_with_answers = [
        r for r in all_pupils
        if r.get("status") == "OK" and int(r.get("last_edit_seq") or 0) > 0
    ]
    sample = select_sample(ok_with_answers, args.sample_size)

    if not sample:
        report = {
            "total_pupils": len(all_pupils), "total_ok_with_answers": 0,
            "checked": 0, "matched": 0, "missing": 0, "mismatched": 0,
            "pass": False, "errors": ["No completed pupils with saved answers found."],
        }
    else:
        try:
            if args.db_tsv:
                db_rows = parse_tsv_lines(Path(args.db_tsv).read_text(encoding="utf-8").splitlines())
            else:
                target = config_loader.load_env(args.target_env)
                sql = build_sql([r["account"] for r in sample])
                db_rows = fetch_db_rows_via_psql(target, sql, local=args.local)

            report = verify_answers(sample, db_rows)
            report["total_pupils"] = len(all_pupils)
            report["total_ok_with_answers"] = len(ok_with_answers)
        except Exception as exc:
            if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
                err_msg = exc.stderr.strip()[:300]
            else:
                err_msg = str(exc).strip()[:300]
            report = {
                "total_pupils": len(all_pupils),
                "total_ok_with_answers": len(ok_with_answers),
                "checked": 0, "matched": 0, "missing": 0, "mismatched": 0,
                "pass": False,
                "errors": [f"Integrity DB query failed: {err_msg}"],
            }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"Integrity check: checked={report['checked']} matched={report['matched']} missing={report['missing']} mismatched={report['mismatched']} pass={report['pass']}")
    raise SystemExit(0 if report["pass"] else 1)


if __name__ == "__main__":
    main()
