#!/usr/bin/env python3
"""Generate Testcenter Testtakers.xml + accounts.csv, or a booklet_manifest.json from local XMLs."""

import argparse
import csv
import json
import random
import string
import xml.etree.ElementTree as ET
from pathlib import Path

PW_ALPHABET = string.ascii_lowercase + string.digits


def make_password(rng: random.Random, fixed_password: str | None) -> str:
    if fixed_password is not None:
        return fixed_password
    return "".join(rng.choices(PW_ALPHABET, k=8))


def generate_testtakers(args) -> None:
    rng = random.Random(args.seed)
    root = ET.Element(
        "Testtakers",
        {
            "xmlns:xsi": "http://www.w3.org/2001/XMLSchema-instance",
            "xsi:noNamespaceSchemaLocation": "https://w3id.org/iqb/spec/testcenter-testtaker-xml/18.3",
        },
    )

    meta = ET.SubElement(root, "Metadata")
    ET.SubElement(meta, "Description").text = f"Load test accounts ({args.classes} classes)"

    rows = []
    remaining = args.max_pupils if args.max_pupils is not None else args.classes * args.pupils_per_class

    def add_group(group_id: str, label: str, num_pupils: int) -> None:
        group = ET.SubElement(root, "Group", id=group_id, label=label)
        for p in range(1, num_pupils + 1):
            acc = f"{args.prefix}_{group_id}_p{p:02d}"
            pw = make_password(rng, args.password)
            attrs = {"mode": "run-hot-return", "name": acc}
            if pw:
                attrs["pw"] = pw
            login = ET.SubElement(group, "Login", **attrs)
            ET.SubElement(login, "Booklet").text = args.booklet
            rows.append({"account": acc, "password": pw, "role": "pupil", "class_id": group_id})

        teacher_acc = f"{args.prefix}_{group_id}_t01"
        teacher_pw = make_password(rng, args.password)
        t_attrs = {"mode": "monitor-group", "name": teacher_acc}
        if teacher_pw:
            t_attrs["pw"] = teacher_pw
        ET.SubElement(group, "Login", **t_attrs)
        rows.append({"account": teacher_acc, "password": teacher_pw, "role": "teacher", "class_id": group_id})

    for c in range(1, args.classes + 1):
        count = min(args.pupils_per_class, remaining)
        if count <= 0:
            break
        remaining -= count
        add_group(f"c{c:03d}", f"Class {c:03d}", count)

    if not args.no_warmup:
        add_group("warmup", "Warmup Class", args.pupils_per_class)

    out_xml = Path(args.out_xml)
    out_csv = Path(args.out_csv)
    out_xml.parent.mkdir(parents=True, exist_ok=True)
    out_csv.parent.mkdir(parents=True, exist_ok=True)

    ET.indent(root, space="  ")
    ET.ElementTree(root).write(out_xml, encoding="utf-8", xml_declaration=True)

    with out_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["account", "password", "role", "class_id"])
        writer.writeheader()
        writer.writerows(rows)

    print(f"Wrote {out_xml} and {out_csv} ({len(rows)} accounts)")


def index_workspace_files(workspace_dir: Path) -> tuple[dict[str, Path], dict[str, Path]]:
    """Return (files_by_lower_name, unit_xml_by_unit_id) for a local workspace folder."""
    files_by_name: dict[str, Path] = {}
    units_by_id: dict[str, Path] = {}

    for path in sorted(workspace_dir.rglob("*")):
        if not path.is_file():
            continue
        files_by_name[path.name.lower()] = path
        if path.suffix.lower() != ".xml":
            continue
        try:
            root = ET.parse(path).getroot()
        except ET.ParseError:
            continue
        if root.tag == "Unit":
            unit_id = (root.findtext("./Metadata/Id") or "").strip()
            if unit_id:
                units_by_id[unit_id.upper()] = path

    return files_by_name, units_by_id


def resolve_resource(name: str, files_by_name: dict[str, Path]) -> dict | None:
    key = name.strip().lower()
    if not key:
        return None
    for candidate in (key, f"{key}.html"):
        if candidate in files_by_name:
            path = files_by_name[candidate]
            return {"name": path.name, "expected_bytes": path.stat().st_size}
    return None


def extract_unit_resources(unit_xml: Path, files_by_name: dict[str, Path]) -> list[dict]:
    root = ET.parse(unit_xml).getroot()
    seen: set[str] = set()
    resources: list[dict] = []

    def add(ref_name: str | None) -> None:
        if not ref_name:
            return
        res = resolve_resource(ref_name, files_by_name)
        if res and res["name"] not in seen:
            seen.add(res["name"])
            resources.append(res)

    def_ref = root.find("./DefinitionRef")
    if def_ref is not None:
        add(def_ref.attrib.get("player"))
        add(def_ref.text)

    for dep in root.findall("./Dependencies/*"):
        if dep.tag.lower() == "file":
            add(dep.text)

    return resources


def generate_manifest(args) -> None:
    workspace_dir = Path(args.workspace_dir)
    booklet_xml = Path(args.booklet_xml)
    if not workspace_dir.is_dir():
        raise SystemExit(f"Workspace directory not found: {workspace_dir}")
    if not booklet_xml.is_file():
        raise SystemExit(f"Booklet XML not found: {booklet_xml}")

    files_by_name, units_by_id = index_workspace_files(workspace_dir)
    booklet_root = ET.parse(booklet_xml).getroot()
    booklet_name = (booklet_root.findtext("./Metadata/Id") or booklet_xml.stem).strip()

    units = []
    for unit_el in booklet_root.findall(".//Units//Unit"):
        unit_id = unit_el.attrib.get("id", "").strip()
        if not unit_id:
            continue
        alias = unit_el.attrib.get("alias", "").strip() or unit_id
        unit_xml = units_by_id.get(unit_id.upper())
        resources = extract_unit_resources(unit_xml, files_by_name) if unit_xml else []
        units.append({"unit_id": unit_id, "alias": alias, "resources": resources})

    manifest = {
        "booklet_name": booklet_name,
        "spa_assets": ["/", "/index.html"],
        "units": units,
    }

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {out_path} ({booklet_name}, {len(units)} units)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate Testcenter load test data.")
    sub = parser.add_subparsers(dest="command", required=True)

    p_tt = sub.add_parser("testtakers", help="Generate Testtakers.xml and accounts.csv")
    p_tt.add_argument("--classes", type=int, default=1, help="Number of classes (default: 1)")
    p_tt.add_argument("--pupils-per-class", type=int, default=30, help="Pupils per class (default: 30)")
    p_tt.add_argument("--max-pupils", type=int, default=None, help="Optional total pupil cap (e.g. 5000)")
    p_tt.add_argument("--booklet", type=str, default="BOOKLET.SAMPLE-1", help="Booklet ID for pupils")
    p_tt.add_argument("--prefix", type=str, default="lt", help="Username prefix (default: lt)")
    p_tt.add_argument("--password", type=str, default=None, help="Fixed password (omit for seeded random)")
    p_tt.add_argument("--seed", type=int, default=42, help="Seed for deterministic passwords (default: 42)")
    p_tt.add_argument("--no-warmup", action="store_true", help="Do not include an extra warmup class")
    p_tt.add_argument("--out-xml", type=str, default="data/Testtakers.xml")
    p_tt.add_argument("--out-csv", type=str, default="data/accounts.csv")
    p_tt.set_defaults(func=generate_testtakers)

    p_mf = sub.add_parser("manifest", help="Build booklet_manifest.json from a local workspace folder")
    p_mf.add_argument("--workspace-dir", type=str, required=True, help="Folder with booklet, unit XMLs, and resources")
    p_mf.add_argument("--booklet-xml", type=str, required=True, help="Path to the booklet XML file")
    p_mf.add_argument("--out", type=str, default="data/booklet_manifest.json")
    p_mf.set_defaults(func=generate_manifest)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
