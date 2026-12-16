"""Unit tests for locust/scripts/check_integrity.py (V1.7)."""

import csv
import hashlib
import json
import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_integrity.py"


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
