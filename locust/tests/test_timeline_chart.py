"""Unit tests for locust/scripts/timeline_chart.py."""

import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from fpdf import FPDF

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import timeline_chart as tc  # noqa: E402


def _make_exam_history(start_epoch: int, duration_s: int = 30) -> list[dict]:
    rows = []
    # Pre-start idle seconds
    for dt in (-2, -1, 0):
        rows.append({
            "Timestamp": str(start_epoch + dt),
            "User Count": "20",
            "Name": "Aggregated",
            "Requests/s": "0.0",
            "Failures/s": "0.0",
            "50%": "N/A",
            "95%": "N/A",
            "Total Request Count": "0",
            "Total Failure Count": "0",
        })
    total_reqs = 0
    for dt in range(1, duration_s + 1):
        inc = 40 if dt <= 10 else 10
        total_reqs += inc
        rows.append({
            "Timestamp": str(start_epoch + dt),
            "User Count": "20" if dt < duration_s else "0",
            "Name": "Aggregated",
            "Requests/s": "15.0",
            "Failures/s": "0.0",
            "50%": "45",
            "95%": "160" if dt <= 12 else "75",
            "Total Request Count": str(total_reqs),
            "Total Failure Count": "0",
        })
        # Endpoint counts consistent with _make_exam_pupils (planned = i*0.5, ready = +0.6, finish = +25.0)
        login_cnt = sum(1 for i in range(20) if i * 0.5 + 0.25 <= dt)
        log_cnt = sum(1 for i in range(20) if i * 0.5 + 0.6 <= dt)
        res_cnt = min(120, sum(6 for i in range(20) if i * 0.5 + 1.1 <= dt))
        logout_cnt = sum(1 for i in range(20) if i * 0.5 + 25.0 <= dt)
        rows.append({"Timestamp": str(start_epoch + dt), "Name": "PUT /api/session/login", "Total Request Count": str(login_cnt), "Total Failure Count": "0"})
        rows.append({"Timestamp": str(start_epoch + dt), "Name": "PUT /api/test/:id/log", "Total Request Count": str(log_cnt), "Total Failure Count": "0"})
        rows.append({"Timestamp": str(start_epoch + dt), "Name": "GET /fs/file/Resource", "Total Request Count": str(res_cnt), "Total Failure Count": "0"})
        rows.append({"Timestamp": str(start_epoch + dt), "Name": "DELETE /api/session", "Total Request Count": str(logout_cnt), "Total Failure Count": "0"})
    return rows


def _make_exam_pupils(n: int = 20, *, include_new_cols: bool = True, fail_after: int | None = None) -> list[dict]:
    rows = []
    for i in range(n):
        planned = round(i * 0.5, 3)
        failed = fail_after is not None and i >= fail_after
        row = {
            "account": f"lt_c001_p{i+1:02d}",
            "planned_login_s": f"{planned:.3f}",
            "actual_login_s": f"{planned + 0.01:.3f}",
            "ready_s": "" if failed else f"{planned + 0.6:.3f}",
            "finish_s": f"{planned + 1.0:.3f}" if failed else f"{planned + 25.0:.3f}",
            "status": "FAILED" if failed else "OK",
            "retries": "0",
        }
        if include_new_cols:
            row["logged_in_s"] = "" if failed else f"{planned + 0.25:.3f}"
            row["all_resources_s"] = "" if failed else f"{planned + 1.1:.3f}"
        rows.append(row)
    return rows


def test_build_timeline_exact_milestones_and_valid_svg_pdf():
    start_epoch = 1797600000
    manifest = {"run_id": "unit_exam", "start_epoch": start_epoch}
    pupils = _make_exam_pupils(20, include_new_cols=True)
    history = _make_exam_history(start_epoch, duration_s=35)

    ctx = tc.build_timeline_context(manifest, pupils, history)
    assert ctx["has_chart"] is True
    assert ctx["uses_proxy"] is False
    assert ctx["timeline"]["start_epoch"] == start_epoch
    assert ctx["timeline"]["start_epoch_source"] == "manifest"
    # 1s delta RPS reflects the 40 req/s burst directly instead of lagging Locust rolling RPS (15.0)
    assert ctx["timeline"]["peak_rps"] == 40.0

    by_key = {m["key"]: m for m in ctx["milestones"]}
    assert set(by_key.keys()) == {"logged_in", "test_started", "all_resources", "finished"}
    for key in ("logged_in", "test_started", "all_resources", "finished"):
        assert by_key[key]["source"] == "pupils.csv"
        assert by_key[key]["reached"] == 20
        assert by_key[key]["reached_pct"] == 100.0
    assert by_key["logged_in"]["elapsed_s"]["p50"] < by_key["test_started"]["elapsed_s"]["p50"]
    assert by_key["test_started"]["elapsed_s"]["p50"] < by_key["all_resources"]["elapsed_s"]["p50"]
    assert by_key["all_resources"]["elapsed_s"]["p95"] < by_key["finished"]["elapsed_s"]["p50"]
    assert by_key["logged_in"]["from_planned_arrival_s"]["p95"] == 0.25

    svg = tc.render_timeline_svg(ctx)
    assert svg.startswith("<svg")
    root = ET.fromstring(svg)
    assert root.tag.endswith("svg")
    assert "Throughput (1s req/s)" in svg
    assert "Response Times (ms)" in svg
    assert "Pupil Milestone Progress" in svg
    assert "p50 " in svg and "p95 " in svg

    pdf = FPDF()
    pdf.add_page()
    consumed = tc.draw_timeline_pdf(pdf, ctx)
    assert consumed > 80.0
    out = bytes(pdf.output())
    assert out.startswith(b"%PDF-") and len(out) > 2000


def test_partial_failure_leaves_unreached_percentiles_none():
    start_epoch = 1797600000
    # Only 12 of 20 pupils (60%) succeed -> p50 reached, p95/p99/p100 NOT reached.
    pupils = _make_exam_pupils(20, include_new_cols=True, fail_after=12)
    history = _make_exam_history(start_epoch, duration_s=35)
    ctx = tc.build_timeline_context({"start_epoch": start_epoch}, pupils, history)

    by_key = {m["key"]: m for m in ctx["milestones"]}
    for key in ("logged_in", "test_started", "all_resources", "finished"):
        assert by_key[key]["reached"] == 12
        assert by_key[key]["reached_pct"] == 60.0
        assert by_key[key]["elapsed_s"]["p50"] is not None
        assert by_key[key]["elapsed_s"]["p95"] is None
        assert by_key[key]["elapsed_s"]["p100"] is None


def test_legacy_run_infers_start_epoch_and_falls_back_to_history_proxies():
    start_epoch = 1797600000
    pupils = _make_exam_pupils(20, include_new_cols=False)
    history = _make_exam_history(start_epoch, duration_s=35)
    ctx = tc.build_timeline_context({"run_id": "legacy"}, pupils, history)

    assert ctx["timeline"]["start_epoch_source"] == "inferred"
    assert abs(ctx["timeline"]["start_epoch"] - start_epoch) <= 1
    assert ctx["uses_proxy"] is True

    by_key = {m["key"]: m for m in ctx["milestones"]}
    assert by_key["logged_in"]["source"] == "locust_history_proxy"
    assert by_key["all_resources"]["source"] == "locust_history_proxy"
    assert by_key["test_started"]["source"] == "pupils.csv"
    assert by_key["finished"]["source"] == "pupils.csv"
    assert by_key["logged_in"]["elapsed_s"]["p50"] is not None
    assert by_key["all_resources"]["elapsed_s"]["p95"] is not None

    svg = tc.render_timeline_svg(ctx)
    assert "estimated from Locust history" in svg


def test_probe_mode_renders_active_users_panel_without_milestone_ruler():
    start_epoch = 1797600000
    history = _make_exam_history(start_epoch, duration_s=20)
    ctx = tc.build_timeline_context({"run_id": "probe"}, [], history)
    assert ctx["has_chart"] is True
    assert ctx["milestones"] == []

    layout = tc.build_chart_layout(ctx)
    assert layout is not None
    assert layout["ruler_tracks"] == []
    assert [p["title"] for p in layout["panels"]] == [
        "Throughput (1s req/s)",
        "Response Times (ms)",
        "Active Users",
    ]
    svg = tc.render_timeline_svg(ctx)
    assert "Active Users" in svg
    assert "Pupil Milestone Progress" not in svg


def test_track_label_deconfliction_prevents_overlap_when_p50_and_p95_are_identical():
    placed = tc._place_track_labels(
        [(120.0, "p50", "p50 1.20s"), (121.0, "p95", "p95 1.25s")],
        x_min=78.0,
        x_max=784.0,
    )
    assert len(placed) == 2
    left, right = placed
    left_end = left["cx"] + left["w"] / 2.0
    right_start = right["cx"] - right["w"] / 2.0
    assert right_start >= left_end + 6.0
    assert left["cx"] - left["w"] / 2.0 >= 78.0
    assert right["cx"] + right["w"] / 2.0 <= 784.0
