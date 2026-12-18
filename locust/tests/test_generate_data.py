"""Unit tests for locust/scripts/generate_data.py (V1.2)."""

import csv
import json
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "generate_data.py"
TESTTAKERS_XSD = Path(__file__).resolve().parent / "schemas" / "testtakers-18.3.xsd"


def test_generate_testtakers_2_classes_and_167_classes_capped(tmp_path):
    xml_out = tmp_path / "Testtakers.xml"
    csv_out = tmp_path / "accounts.csv"

    subprocess.run(
        [
            sys.executable, str(SCRIPT), "testtakers",
            "--classes", "2", "--pupils-per-class", "30",
            "--booklet", "BOOKLET.SAMPLE-1", "--seed", "7",
            "--out-xml", str(xml_out), "--out-csv", str(csv_out),
        ],
        check=True,
    )

    root = ET.parse(xml_out).getroot()
    assert root.find("Metadata/Description") is not None
    assert root.find("Metadata/Id") is None
    if shutil.which("xmllint"):
        subprocess.run(["xmllint", "--noout", "--schema", str(TESTTAKERS_XSD), str(xml_out)], check=True)
    groups = root.findall("Group")
    assert [g.attrib["id"] for g in groups] == ["c001", "c002", "warmup"]
    assert len(groups[0].findall("Login")) == 31  # 30 pupils + 1 teacher

    with csv_out.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 3 * 31  # 2 classes + 1 warmup

    # Canonical 5,000 pupils + 167 teachers (no warmup)
    xml_5k = tmp_path / "Testtakers_5k.xml"
    csv_5k = tmp_path / "accounts_5k.csv"
    subprocess.run(
        [
            sys.executable, str(SCRIPT), "testtakers",
            "--classes", "167", "--pupils-per-class", "30", "--max-pupils", "5000",
            "--no-warmup", "--out-xml", str(xml_5k), "--out-csv", str(csv_5k),
        ],
        check=True,
    )
    with csv_5k.open(encoding="utf-8") as f:
        rows_5k = list(csv.DictReader(f))
    pupils = [r for r in rows_5k if r["role"] == "pupil"]
    teachers = [r for r in rows_5k if r["role"] == "teacher"]
    assert len(pupils) == 5000
    assert len(teachers) == 167


def test_generate_manifest_extracts_units_and_resource_sizes(tmp_path):
    ws = tmp_path / "workspace"
    ws.mkdir()

    (ws / "verona-player-simple-6.0.html").write_bytes(b"x" * 120)
    (ws / "unit1.voud").write_bytes(b"y" * 45)
    (ws / "audio.mp3").write_bytes(b"z" * 300)

    (ws / "UNIT.1.xml").write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<Unit>
  <Metadata><Id>UNIT.1</Id></Metadata>
  <DefinitionRef player="verona-player-simple-6.0">unit1.voud</DefinitionRef>
  <Dependencies><file>audio.mp3</file></Dependencies>
</Unit>
""",
        encoding="utf-8",
    )

    booklet_xml = ws / "BOOKLET.SAMPLE-1.xml"
    booklet_xml.write_text(
        """<?xml version="1.0" encoding="utf-8"?>
<Booklet>
  <Metadata><Id>BOOKLET.SAMPLE-1</Id></Metadata>
  <Units>
    <Unit id="UNIT.1" alias="u1_alias" />
  </Units>
</Booklet>
""",
        encoding="utf-8",
    )

    out_json = tmp_path / "booklet_manifest.json"
    subprocess.run(
        [
            sys.executable, str(SCRIPT), "manifest",
            "--workspace-dir", str(ws),
            "--booklet-xml", str(booklet_xml),
            "--out", str(out_json),
        ],
        check=True,
    )

    manifest = json.loads(out_json.read_text(encoding="utf-8"))
    assert manifest["booklet_name"] == "BOOKLET.SAMPLE-1"
    assert manifest["spa_assets"] == ["/"]
    assert len(manifest["units"]) == 1
    u1 = manifest["units"][0]
    assert u1["unit_id"] == "UNIT.1"
    assert u1["alias"] == "u1_alias"
    assert u1["resources"] == [
        {"name": "verona-player-simple-6.0.html", "expected_bytes": 120},
        {"name": "unit1.voud", "expected_bytes": 45},
        {"name": "audio.mp3", "expected_bytes": 300},
    ]
