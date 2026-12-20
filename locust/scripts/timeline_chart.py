#!/usr/bin/env python3
"""Timeline & pupil-milestone analysis and vector chart rendering (SVG + fpdf2)."""

from __future__ import annotations

from dataclasses import dataclass
import html
import math
from typing import Any


MILESTONE_DEFS = [
    {
        "key": "logged_in",
        "label": "Logged in",
        "short_label": "Logged in",
        "csv_field": "logged_in_s",
        "history_endpoint": "PUT /api/session/login",
        "color": "#2563eb",
        "show_markers": True,
        "dashed_curve": False,
    },
    {
        "key": "test_started",
        "label": "Test started (booklet ready)",
        "short_label": "Started",
        "csv_field": "ready_s",
        "history_endpoint": "PUT /api/test/:id/log",
        "color": "#059669",
        "show_markers": True,
        "dashed_curve": False,
    },
    {
        "key": "all_resources",
        "label": "All resources loaded",
        "short_label": "Resources",
        "csv_field": "all_resources_s",
        "history_endpoint": "GET /fs/file/Resource",
        "color": "#7c3aed",
        "show_markers": True,
        "dashed_curve": False,
    },
    {
        "key": "finished",
        "label": "Finished (logged out)",
        "short_label": "Finished",
        "csv_field": "finish_s",
        "history_endpoint": "DELETE /api/session",
        "color": "#64748b",
        "show_markers": False,
        "dashed_curve": True,
    },
]


def _to_float_opt(val: Any) -> float | None:
    if val is None:
        return None
    s = str(val).strip().rstrip("%")
    if not s or s.upper() == "N/A":
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _hex_to_rgb(hex_color: str) -> tuple[int, int, int]:
    h = hex_color.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def cohort_percentile(values: list[float], total_cohort: int, p: float) -> float | None:
    """Return the p-th percentile across the full cohort (None if fewer than p% reached it)."""
    if total_cohort <= 0 or not values:
        return None
    rank = max(1, math.ceil((p / 100.0) * total_cohort))
    if rank > len(values):
        return None
    ordered = sorted(values)
    return round(ordered[rank - 1], 3)


def _format_sec(val: float | None) -> str:
    if val is None:
        return "-"
    if val >= 100.0:
        return f"{val:.0f}s"
    if val >= 10.0:
        return f"{val:.1f}s"
    return f"{val:.2f}s"


def _nice_ceiling(val: float, min_val: float = 1.0) -> tuple[float, list[float]]:
    """Return a clean axis ceiling and 4-5 tick marks starting at 0."""
    target = max(val, min_val)
    raw_step = target / 4.0
    mag = 10.0 ** math.floor(math.log10(raw_step))
    norm = raw_step / mag
    if norm <= 1.0:
        step = 1.0 * mag
    elif norm <= 2.0:
        step = 2.0 * mag
    elif norm <= 2.5:
        step = 2.5 * mag
    elif norm <= 5.0:
        step = 5.0 * mag
    else:
        step = 10.0 * mag
    top = math.ceil(target / step) * step
    ticks = []
    cur = 0.0
    while cur <= top + step * 1e-6:
        ticks.append(round(cur, 6))
        cur += step
    return top, ticks


def _nice_time_ticks(max_s: float) -> tuple[float, list[float]]:
    """Return a clean time axis ceiling and 5-8 tick marks."""
    target = max(max_s, 1.0)
    candidates = [1, 2, 5, 10, 15, 20, 30, 60, 120, 180, 300, 600, 900, 1200, 1800]
    step = candidates[-1]
    for c in candidates:
        if target / c <= 8.0:
            step = c
            break
    top = math.ceil(target / step) * step
    ticks = []
    cur = 0.0
    while cur <= top + 1e-6:
        ticks.append(cur)
        cur += step
    return float(top), ticks


def resolve_start_epoch(
    manifest: dict,
    pupil_rows: list[dict],
    history_rows: list[dict],
) -> tuple[float | None, str]:
    """Determine the UTC epoch corresponding to t=0s for aligning pupils.csv and locust history."""
    if manifest and _to_float_opt(manifest.get("start_epoch")) is not None:
        val = float(manifest["start_epoch"])
        if val > 0:
            return val, "manifest"

    if not history_rows:
        return None, "none"

    all_ts = sorted({int(float(r["Timestamp"])) for r in history_rows if _to_float_opt(r.get("Timestamp")) is not None})
    if not all_ts:
        return None, "none"

    if not pupil_rows:
        return float(all_ts[0]), "history_start"

    # Legacy exam run without manifest.start_epoch: align pupils.csv CDFs to per-endpoint history counts.
    agg_rows = sorted(
        (r for r in history_rows if r.get("Name") == "Aggregated" and _to_float_opt(r.get("Timestamp")) is not None),
        key=lambda r: int(float(r["Timestamp"])),
    )
    first_active_ts = next(
        (int(float(r["Timestamp"])) for r in agg_rows if (_to_float_opt(r.get("Total Request Count")) or 0) > 0),
        all_ts[0],
    )

    by_ep: dict[str, list[tuple[int, int]]] = {}
    for r in history_rows:
        name = r.get("Name", "")
        ts = _to_float_opt(r.get("Timestamp"))
        cnt = _to_float_opt(r.get("Total Request Count"))
        if name and ts is not None and cnt is not None:
            by_ep.setdefault(name, []).append((int(ts), int(cnt)))

    pupil_series = [
        ("PUT /api/test/:id/log", [_to_float_opt(r.get("ready_s")) for r in pupil_rows]),
        ("DELETE /api/session", [_to_float_opt(r.get("finish_s")) for r in pupil_rows if r.get("status") == "OK"]),
        ("GET /", [_to_float_opt(r.get("actual_login_s")) for r in pupil_rows]),
    ]
    active_pairs = [
        (ep, sorted(v for v in vals if v is not None and v >= 0))
        for ep, vals in pupil_series
        if ep in by_ep and any(v is not None and v >= 0 for v in vals)
    ]

    if active_pairs:
        best_t0 = first_active_ts - 1
        best_err = float("inf")
        for cand in range(first_active_ts - 15, first_active_ts + 1):
            err = 0.0
            for ep, vals in active_pairs:
                for ts, cnt in by_ep[ep]:
                    dt = ts - cand
                    expected_cnt = sum(1 for v in vals if v <= dt)
                    diff = expected_cnt - cnt
                    err += diff * diff
            if err < best_err:
                best_err = err
                best_t0 = cand
        return float(best_t0), "inferred"

    actuals = [v for v in (_to_float_opt(r.get("actual_login_s")) for r in pupil_rows) if v is not None and v >= 0]
    if actuals:
        return round(first_active_ts - min(actuals)), "inferred"
    return float(all_ts[0]), "history_start"


def parse_history_series(history_rows: list[dict], start_epoch: float | None) -> list[dict]:
    """Extract 1-second throughput, failures, latency percentiles, and user count from locust history."""
    agg = [
        r for r in history_rows
        if r.get("Name") == "Aggregated" and _to_float_opt(r.get("Timestamp")) is not None
    ]
    if not agg:
        return []
    agg.sort(key=lambda r: int(float(r["Timestamp"])))
    base = start_epoch if start_epoch is not None else float(int(float(agg[0]["Timestamp"])))

    raw_points: list[dict] = []
    prev_ts: int | None = None
    prev_reqs: float | None = None
    prev_fails: float | None = None

    for r in agg:
        ts = int(float(r["Timestamp"]))
        reqs = _to_float_opt(r.get("Total Request Count"))
        fails = _to_float_opt(r.get("Total Failure Count"))
        locust_rps = _to_float_opt(r.get("Requests/s")) or 0.0
        locust_fail_rps = _to_float_opt(r.get("Failures/s")) or 0.0

        if prev_ts is not None and ts > prev_ts and reqs is not None and prev_reqs is not None and reqs >= prev_reqs:
            dt = float(ts - prev_ts)
            rps = (reqs - prev_reqs) / dt
            fail_rps = max(0.0, (fails - prev_fails) / dt) if (fails is not None and prev_fails is not None) else locust_fail_rps
        else:
            rps = locust_rps
            fail_rps = locust_fail_rps

        prev_ts = ts
        prev_reqs = reqs
        prev_fails = fails

        raw_points.append({
            "t_s": round(ts - base, 3),
            "rps": round(max(0.0, rps), 2),
            "fail_rps": round(max(0.0, fail_rps), 2),
            "p50_ms": _to_float_opt(r.get("50%")),
            "p95_ms": _to_float_opt(r.get("95%")),
            "users": int(_to_float_opt(r.get("User Count")) or 0),
            "total_requests": int(reqs or 0),
        })

    # Trim leading idle pre-start rows (t < 0 with 0 requests) while preserving a clean t=0 anchor.
    trimmed = [pt for pt in raw_points if pt["t_s"] >= 0.0 or pt["total_requests"] > 0]
    if not trimmed:
        trimmed = raw_points

    if trimmed and trimmed[0]["t_s"] > 0.0:
        trimmed.insert(0, {
            "t_s": 0.0,
            "rps": 0.0,
            "fail_rps": 0.0,
            "p50_ms": None,
            "p95_ms": None,
            "users": trimmed[0]["users"],
            "total_requests": 0,
        })

    for pt in trimmed:
        pt.pop("total_requests", None)
    return trimmed


def _simplify_cdf(values: list[float], total_cohort: int, max_points: int = 180) -> list[tuple[float, float]]:
    """Convert sorted milestone timestamps into a compact (t_s, pct) cumulative curve."""
    if not values or total_cohort <= 0:
        return []
    ordered = sorted(values)
    n = len(ordered)
    if n <= max_points:
        indices = list(range(n))
    else:
        step = (n - 1) / float(max_points - 1)
        idx_set = {int(round(i * step)) for i in range(max_points)}
        # Always retain exact p50, p95, p99, and last-reached indices.
        for p in (50.0, 95.0, 99.0):
            rank = max(1, math.ceil((p / 100.0) * total_cohort))
            if rank <= n:
                idx_set.add(rank - 1)
        idx_set.add(0)
        idx_set.add(n - 1)
        indices = sorted(idx_set)

    pts: list[tuple[float, float]] = [(0.0, 0.0)]
    if ordered[0] > 0.0:
        pts.append((ordered[0], 0.0))
    for i in indices:
        pct = round(((i + 1) / float(total_cohort)) * 100.0, 2)
        pts.append((ordered[i], pct))
    return pts


def _proxy_milestone_from_history(
    history_rows: list[dict],
    endpoint: str,
    start_epoch: float | None,
    total_pupils: int,
    *,
    is_resource_proxy: bool = False,
    ok_pupils: int = 0,
) -> dict | None:
    """Fallback milestone estimate from locust_stats_history.csv for legacy runs."""
    if not history_rows or start_epoch is None or total_pupils <= 0:
        return None
    ep_rows = [
        r for r in history_rows
        if r.get("Name") == endpoint and _to_float_opt(r.get("Timestamp")) is not None
    ]
    if not ep_rows:
        return None
    ep_rows.sort(key=lambda r: int(float(r["Timestamp"])))

    series_counts: list[tuple[float, int]] = []
    for r in ep_rows:
        ts = int(float(r["Timestamp"]))
        reqs = int(_to_float_opt(r.get("Total Request Count")) or 0)
        fails = int(_to_float_opt(r.get("Total Failure Count")) or 0)
        ok_cnt = max(0, reqs - fails)
        t_s = max(0.0, round(ts - start_epoch, 3))
        series_counts.append((t_s, ok_cnt))

    max_cnt = max((c for _, c in series_counts), default=0)
    if max_cnt <= 0:
        return None

    if is_resource_proxy:
        # Scale resource requests proportionally to completed pupils (cohort-wide proxy).
        scale_pupils = ok_pupils if ok_pupils > 0 else total_pupils
        divisor = max_cnt / float(scale_pupils) if scale_pupils > 0 else 1.0
        pupil_counts = [(t_s, min(total_pupils, int(math.floor(cnt / divisor + 1e-9)))) for t_s, cnt in series_counts]
    else:
        pupil_counts = [(t_s, min(total_pupils, cnt)) for t_s, cnt in series_counts]

    reached = max((c for _, c in pupil_counts), default=0)
    elapsed: dict[str, float | None] = {}
    for label, p in (("p50", 50.0), ("p95", 95.0), ("p99", 99.0), ("p100", 100.0)):
        target_cnt = max(1, math.ceil((p / 100.0) * total_pupils))
        hit = next((t_s for t_s, c in pupil_counts if c >= target_cnt), None)
        elapsed[label] = round(hit, 3) if hit is not None else None

    cdf: list[tuple[float, float]] = [(0.0, 0.0)]
    for t_s, c in pupil_counts:
        if t_s > 0.0 or c > 0:
            cdf.append((t_s, round((c / float(total_pupils)) * 100.0, 2)))

    return {
        "source": "locust_history_proxy",
        "total_pupils": total_pupils,
        "reached": reached,
        "reached_pct": round((reached / float(total_pupils)) * 100.0, 1),
        "elapsed_s": elapsed,
        "from_planned_arrival_s": None,
        "_cdf": cdf,
    }


def compute_milestones(
    pupil_rows: list[dict],
    history_rows: list[dict],
    start_epoch: float | None,
) -> list[dict]:
    """Compute per-milestone cohort percentiles and CDF curves from pupils.csv (with history fallback)."""
    if not pupil_rows:
        return []

    total = len(pupil_rows)
    ok_pupils = sum(1 for r in pupil_rows if r.get("status") == "OK")
    present_columns = set(pupil_rows[0].keys())
    out: list[dict] = []

    for mdef in MILESTONE_DEFS:
        field = mdef["csv_field"]
        key = mdef["key"]
        entry: dict[str, Any] = {
            "key": key,
            "label": mdef["label"],
            "short_label": mdef["short_label"],
            "color": mdef["color"],
            "show_markers": mdef["show_markers"],
            "dashed_curve": mdef["dashed_curve"],
        }

        if field in present_columns:
            elapsed_vals: list[float] = []
            wait_vals: list[float] = []
            for r in pupil_rows:
                if key == "finished" and r.get("status") != "OK":
                    continue
                val = _to_float_opt(r.get(field))
                if val is not None and val >= 0.0:
                    elapsed_vals.append(val)
                    planned = _to_float_opt(r.get("planned_login_s"))
                    if planned is not None and planned >= 0.0:
                        wait_vals.append(max(0.0, val - planned))

            reached = len(elapsed_vals)
            entry.update({
                "source": "pupils.csv",
                "total_pupils": total,
                "reached": reached,
                "reached_pct": round((reached / float(total)) * 100.0, 1),
                "elapsed_s": {
                    "p50": cohort_percentile(elapsed_vals, total, 50.0),
                    "p95": cohort_percentile(elapsed_vals, total, 95.0),
                    "p99": cohort_percentile(elapsed_vals, total, 99.0),
                    "p100": cohort_percentile(elapsed_vals, total, 100.0),
                },
                "from_planned_arrival_s": {
                    "p50": cohort_percentile(wait_vals, total, 50.0),
                    "p95": cohort_percentile(wait_vals, total, 95.0),
                    "p99": cohort_percentile(wait_vals, total, 99.0),
                    "p100": cohort_percentile(wait_vals, total, 100.0),
                },
                "_cdf": _simplify_cdf(elapsed_vals, total),
            })
            out.append(entry)
        else:
            proxy = _proxy_milestone_from_history(
                history_rows,
                mdef["history_endpoint"],
                start_epoch,
                total,
                is_resource_proxy=(key == "all_resources"),
                ok_pupils=ok_pupils,
            )
            if proxy is not None:
                entry.update(proxy)
                out.append(entry)

    return out


def _downsample_series(series: list[dict], max_points: int = 300) -> list[dict]:
    """Downsample long history series for compact summary.json while preserving peaks."""
    if len(series) <= max_points:
        return series
    bucket_size = len(series) / float(max_points)
    reduced: list[dict] = []
    for i in range(max_points):
        lo = int(i * bucket_size)
        hi = max(lo + 1, int((i + 1) * bucket_size))
        chunk = series[lo:hi]
        if not chunk:
            continue
        p50s = [c["p50_ms"] for c in chunk if c["p50_ms"] is not None]
        p95s = [c["p95_ms"] for c in chunk if c["p95_ms"] is not None]
        reduced.append({
            "t_s": chunk[-1]["t_s"],
            "rps": round(max(c["rps"] for c in chunk), 2),
            "fail_rps": round(max(c["fail_rps"] for c in chunk), 2),
            "p50_ms": round(max(p50s), 1) if p50s else None,
            "p95_ms": round(max(p95s), 1) if p95s else None,
            "users": max(c["users"] for c in chunk),
        })
    return reduced


def build_timeline_context(
    manifest: dict,
    pupil_rows: list[dict],
    history_rows: list[dict],
) -> dict:
    """Build complete timeline + milestone dataset for JSON, Markdown, HTML SVG, and PDF."""
    start_epoch, start_epoch_source = resolve_start_epoch(manifest, pupil_rows, history_rows)
    series = parse_history_series(history_rows, start_epoch)
    milestones = compute_milestones(pupil_rows, history_rows, start_epoch)

    max_t = 0.0
    if series:
        max_t = max(max_t, series[-1]["t_s"])
    for m in milestones:
        for t in (m["elapsed_s"].get("p100"), m["elapsed_s"].get("p95"), m["elapsed_s"].get("p50")):
            if t is not None:
                max_t = max(max_t, t)
        for t, _ in m.get("_cdf", []):
            max_t = max(max_t, t)

    peak_rps = round(max((pt["rps"] for pt in series), default=0.0), 2)
    peak_fail_rps = round(max((pt["fail_rps"] for pt in series), default=0.0), 2)
    p95_vals = [pt["p95_ms"] for pt in series if pt["p95_ms"] is not None]
    peak_p95_ms = round(max(p95_vals), 1) if p95_vals else 0.0

    # Public JSON-safe milestone list (strips internal plotting fields)
    public_milestones = [
        {
            "key": m["key"],
            "label": m["label"],
            "source": m["source"],
            "total_pupils": m["total_pupils"],
            "reached": m["reached"],
            "reached_pct": m["reached_pct"],
            "elapsed_s": m["elapsed_s"],
            "from_planned_arrival_s": m["from_planned_arrival_s"],
        }
        for m in milestones
    ]

    public_timeline = {
        "start_epoch": int(round(start_epoch)) if start_epoch is not None else None,
        "start_epoch_source": start_epoch_source,
        "duration_s": round(max_t, 2),
        "peak_rps": peak_rps,
        "peak_fail_rps": peak_fail_rps,
        "peak_p95_ms": peak_p95_ms,
        "samples": len(series),
        "series": _downsample_series(series),
    } if series else {}

    return {
        "has_chart": bool(series),
        "series": series,
        "milestones_internal": milestones,
        "milestones": public_milestones,
        "timeline": public_timeline,
        "max_t": max_t,
        "uses_proxy": any(m["source"] == "locust_history_proxy" for m in milestones),
    }


# ---------------------------------------------------------------------------
# Shared Chart Layout Engine (consumed identically by SVG and fpdf2 backends)
# ---------------------------------------------------------------------------

@dataclass
class ChartBox:
    x: float
    y: float
    w: float
    h: float


def _place_track_labels(
    items: list[tuple[float, str, str]],
    x_min: float,
    x_max: float,
    char_w: float = 5.5,
    pad: float = 18.0,
) -> list[dict]:
    """Place up to 2 milestone badges on a horizontal track without overlapping each other or margins."""
    placed = []
    for raw_x, tag, text in sorted(items, key=lambda it: it[0]):
        width = len(text) * char_w + pad
        cx = max(x_min + width / 2.0, min(x_max - width / 2.0, raw_x))
        placed.append({
            "raw_x": raw_x,
            "cx": cx,
            "w": width,
            "tag": tag,
            "text": text,
        })

    if len(placed) == 2:
        a, b = placed
        min_dist = (a["w"] + b["w"]) / 2.0 + 8.0
        gap = b["cx"] - a["cx"]
        if gap < min_dist:
            mid = (a["raw_x"] + b["raw_x"]) / 2.0
            a_cx = mid - min_dist / 2.0
            b_cx = mid + min_dist / 2.0
            if a_cx - a["w"] / 2.0 < x_min:
                shift = x_min - (a_cx - a["w"] / 2.0)
                a_cx += shift
                b_cx += shift
            if b_cx + b["w"] / 2.0 > x_max:
                shift = (b_cx + b["w"] / 2.0) - x_max
                a_cx -= shift
                b_cx -= shift
            a["cx"] = max(x_min + a["w"] / 2.0, a_cx)
            b["cx"] = min(x_max - b["w"] / 2.0, b_cx)

    return placed


def build_chart_layout(ctx: dict) -> dict | None:
    """Compute a backend-agnostic vector layout for the 3-panel timeline chart."""
    series = ctx.get("series") or []
    if not series:
        return None

    milestones = ctx.get("milestones_internal") or []
    marker_milestones = [m for m in milestones if m.get("show_markers")]
    has_milestones = bool(milestones)

    width = 820.0
    plot_left = 76.0
    plot_right = 786.0
    plot_w = plot_right - plot_left

    x_top, x_ticks = _nice_time_ticks(ctx.get("max_t", 1.0))

    def map_x(t_s: float) -> float:
        return plot_left + (max(0.0, min(x_top, t_s)) / x_top) * plot_w

    cursor_y = 22.0  # Header bar (legend key)

    # Milestone ruler tracks above Panel 1 (exam mode only)
    ruler_tracks: list[dict] = []
    vlines: list[dict] = []
    if marker_milestones:
        cursor_y += 6.0
        track_h = 18.0
        for m in marker_milestones:
            track_y = cursor_y + track_h / 2.0
            items: list[tuple[float, str, str]] = []
            for pkey in ("p50", "p95"):
                t_val = m["elapsed_s"].get(pkey)
                if t_val is not None:
                    rx = map_x(t_val)
                    suffix = "*" if m["source"] == "locust_history_proxy" else ""
                    items.append((rx, pkey, f"{pkey} {_format_sec(t_val)}{suffix}"))
                    vlines.append({
                        "x": rx,
                        "color": m["color"],
                        "pkey": pkey,
                        "track_y": track_y,
                        "t_s": t_val,
                        "key": m["key"],
                    })
            labels = _place_track_labels(items, plot_left + 2.0, plot_right - 2.0)
            ruler_tracks.append({
                "key": m["key"],
                "label": m["short_label"],
                "color": m["color"],
                "y": track_y,
                "labels": labels,
            })
            cursor_y += track_h
        cursor_y += 6.0

    # Define 3 stacked chart panels
    panel_h = 90.0
    title_h = 16.0
    panel_gap = 15.0

    panels: list[dict] = []

    # Panel 1: Throughput (1s req/s & fail/s)
    p1_y = cursor_y + title_h
    p1_box = ChartBox(plot_left, p1_y, plot_w, panel_h)
    max_rps = max((max(pt["rps"], pt["fail_rps"]) for pt in series), default=1.0)
    rps_top, rps_ticks = _nice_ceiling(max_rps, min_val=4.0)

    def map_y(box: ChartBox, val: float, y_top: float) -> float:
        return box.y + box.h - (max(0.0, min(y_top, val)) / y_top) * box.h

    p1_lines = [
        {
            "label": "Requests/s",
            "color": "#0d9488",
            "width": 1.8,
            "dashed": False,
            "area_fill": "#ccfbf1",
            "points": [(map_x(pt["t_s"]), map_y(p1_box, pt["rps"], rps_top)) for pt in series],
        },
        {
            "label": "Failures/s",
            "color": "#dc2626",
            "width": 1.4,
            "dashed": False,
            "area_fill": None,
            "points": [(map_x(pt["t_s"]), map_y(p1_box, pt["fail_rps"], rps_top)) for pt in series],
        },
    ]
    panels.append({
        "title": "Throughput (1s req/s)",
        "box": p1_box,
        "y_ticks": [(map_y(p1_box, tk, rps_top), f"{int(tk)}" if tk == int(tk) else f"{tk:.1f}") for tk in rps_ticks],
        "hguides": [],
        "lines": p1_lines,
        "dots": [],
        "legend": [("Requests/s", "#0d9488", False), ("Failures/s", "#dc2626", False)],
    })
    cursor_y = p1_y + panel_h + panel_gap

    # Panel 2: Response Times (ms) — p50 & p95
    p2_y = cursor_y + title_h
    p2_box = ChartBox(plot_left, p2_y, plot_w, panel_h)
    lat_vals = [v for pt in series for v in (pt["p50_ms"], pt["p95_ms"]) if v is not None]
    lat_top, lat_ticks = _nice_ceiling(max(lat_vals, default=50.0), min_val=20.0)
    p50_pts = [(map_x(pt["t_s"]), map_y(p2_box, pt["p50_ms"], lat_top)) for pt in series if pt["p50_ms"] is not None]
    p95_pts = [(map_x(pt["t_s"]), map_y(p2_box, pt["p95_ms"], lat_top)) for pt in series if pt["p95_ms"] is not None]
    p2_lines = []
    if p95_pts:
        p2_lines.append({"label": "p95", "color": "#ea580c", "width": 1.8, "dashed": False, "area_fill": None, "points": p95_pts})
    if p50_pts:
        p2_lines.append({"label": "p50", "color": "#0284c7", "width": 1.8, "dashed": False, "area_fill": None, "points": p50_pts})
    panels.append({
        "title": "Response Times (ms)",
        "box": p2_box,
        "y_ticks": [(map_y(p2_box, tk, lat_top), f"{int(tk)}" if tk == int(tk) else f"{tk:.1f}") for tk in lat_ticks],
        "hguides": [],
        "lines": p2_lines,
        "dots": [],
        "legend": [("p50 (ms)", "#0284c7", False), ("p95 (ms)", "#ea580c", False)],
    })
    cursor_y = p2_y + panel_h + panel_gap

    # Panel 3: Pupil Milestone Progress (%) in exam mode, or Active Users in probe mode
    p3_y = cursor_y + title_h
    p3_box = ChartBox(plot_left, p3_y, plot_w, panel_h)
    if has_milestones:
        p3_lines = []
        p3_dots = []
        p3_legend = []
        for m in milestones:
            cdf = list(m.get("_cdf") or [])
            if not cdf:
                continue
            # Extend flat tail to x_top so completion plateau is clear
            if cdf[-1][0] < x_top:
                cdf.append((x_top, cdf[-1][1]))
            pts = [(map_x(t_s), map_y(p3_box, pct, 100.0)) for t_s, pct in cdf]
            p3_lines.append({
                "label": m["short_label"],
                "color": m["color"],
                "width": 1.4 if m["dashed_curve"] else 1.8,
                "dashed": m["dashed_curve"],
                "area_fill": None,
                "points": pts,
            })
            p3_legend.append((m["short_label"], m["color"], m["dashed_curve"]))
            if m["show_markers"]:
                for pkey, pct_val in (("p50", 50.0), ("p95", 95.0)):
                    t_val = m["elapsed_s"].get(pkey)
                    if t_val is not None:
                        p3_dots.append({
                            "x": map_x(t_val),
                            "y": map_y(p3_box, pct_val, 100.0),
                            "color": m["color"],
                            "shape": "circle" if pkey == "p50" else "diamond",
                        })

        panels.append({
            "title": "Pupil Milestone Progress (% of cohort)",
            "box": p3_box,
            "y_ticks": [(map_y(p3_box, tk, 100.0), f"{int(tk)}%") for tk in (0.0, 25.0, 50.0, 75.0, 100.0)],
            "hguides": [
                (map_y(p3_box, 50.0, 100.0), "50%"),
                (map_y(p3_box, 95.0, 100.0), "95%"),
            ],
            "lines": p3_lines,
            "dots": p3_dots,
            "legend": p3_legend,
        })
    else:
        max_users = max((pt["users"] for pt in series), default=1)
        u_top, u_ticks = _nice_ceiling(float(max_users), min_val=4.0)
        u_pts = [(map_x(pt["t_s"]), map_y(p3_box, float(pt["users"]), u_top)) for pt in series]
        panels.append({
            "title": "Active Users",
            "box": p3_box,
            "y_ticks": [(map_y(p3_box, tk, u_top), f"{int(tk)}") for tk in u_ticks],
            "hguides": [],
            "lines": [{"label": "Users", "color": "#4f46e5", "width": 1.8, "dashed": False, "area_fill": "#e0e7ff", "points": u_pts}],
            "dots": [],
            "legend": [("Users", "#4f46e5", False)],
        })

    total_height = p3_y + panel_h + 30.0
    x_tick_coords = [(map_x(tk), f"{int(tk)}s") for tk in x_ticks]

    return {
        "width": width,
        "height": total_height,
        "plot_left": plot_left,
        "plot_right": plot_right,
        "has_milestones": has_milestones,
        "uses_proxy": bool(ctx.get("uses_proxy")),
        "ruler_tracks": ruler_tracks,
        "vlines": vlines,
        "panels": panels,
        "x_ticks": x_tick_coords,
        "vlines_bottom": p3_y + panel_h,
    }


def render_timeline_svg(ctx: dict) -> str:
    """Render the timeline chart as a self-contained inline SVG string for summary.html."""
    layout = build_chart_layout(ctx)
    if layout is None:
        return ""

    w = layout["width"]
    h = layout["height"]
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" '
        f'style="width:100%;height:auto;display:block;background:#ffffff;border:1px solid #e2e8f0;border-radius:8px;">',
        '<style>'
        'text{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,Helvetica,Arial,sans-serif;}'
        '.hdr{font-size:11px;font-weight:700;fill:#1e293b;}'
        '.sub{font-size:10px;fill:#64748b;}'
        '.tick{font-size:9.5px;fill:#64748b;}'
        '.trk{font-size:9.5px;font-weight:600;}'
        '.pill{font-size:9px;font-weight:600;}'
        '</style>',
        f'<rect x="0" y="0" width="{w:.0f}" height="{h:.0f}" fill="#ffffff" rx="8"/>',
    ]

    # Top header & marker key
    parts.append('<text x="14" y="16" class="hdr">Run Timeline</text>')
    if layout["has_milestones"]:
        key_x = 104.0
        parts.append(f'<circle cx="{key_x:.1f}" cy="12.5" r="3" fill="#475569"/>')
        parts.append(f'<line x1="{key_x+6:.1f}" y1="12.5" x2="{key_x+20:.1f}" y2="12.5" stroke="#475569" stroke-width="1.2" stroke-dasharray="4,3"/>')
        parts.append(f'<text x="{key_x+24:.1f}" y="15.5" class="sub">p50 of pupils</text>')
        k2 = key_x + 102.0
        parts.append(f'<polygon points="{k2:.1f},9.3 {k2+3.2:.1f},12.5 {k2:.1f},15.7 {k2-3.2:.1f},12.5" fill="#475569"/>')
        parts.append(f'<line x1="{k2+6:.1f}" y1="12.5" x2="{k2+20:.1f}" y2="12.5" stroke="#475569" stroke-width="1.2" stroke-dasharray="1.5,2.5"/>')
        parts.append(f'<text x="{k2+24:.1f}" y="15.5" class="sub">p95 of pupils</text>')
        if layout["uses_proxy"]:
            parts.append(f'<text x="{layout["plot_right"]:.1f}" y="15.5" text-anchor="end" class="sub">* estimated from Locust history</text>')

    # Panel backgrounds & gridlines first (so vertical milestone lines stay crisp on top)
    for panel in layout["panels"]:
        box: ChartBox = panel["box"]
        parts.append(f'<rect x="{box.x:.1f}" y="{box.y:.1f}" width="{box.w:.1f}" height="{box.h:.1f}" fill="#f8fafc" stroke="#cbd5e1" stroke-width="0.8"/>')
        for gy, gtext in panel["y_ticks"]:
            parts.append(f'<line x1="{box.x:.1f}" y1="{gy:.1f}" x2="{box.x+box.w:.1f}" y2="{gy:.1f}" stroke="#e2e8f0" stroke-width="0.7"/>')
            parts.append(f'<text x="{box.x-6:.1f}" y="{gy+3.2:.1f}" text-anchor="end" class="tick">{html.escape(gtext)}</text>')
        for hy, hlabel in panel["hguides"]:
            parts.append(f'<line x1="{box.x:.1f}" y1="{hy:.1f}" x2="{box.x+box.w:.1f}" y2="{hy:.1f}" stroke="#94a3b8" stroke-width="0.8" stroke-dasharray="3,3"/>')
            parts.append(f'<text x="{box.x+box.w+4:.1f}" y="{hy+3.0:.1f}" class="tick">{html.escape(hlabel)}</text>')
        for gx, _ in layout["x_ticks"]:
            parts.append(f'<line x1="{gx:.1f}" y1="{box.y:.1f}" x2="{gx:.1f}" y2="{box.y+box.h:.1f}" stroke="#e2e8f0" stroke-width="0.6"/>')

    # Vertical milestone lines inside each plot panel (so panel titles stay unobstructed)
    for panel in layout["panels"]:
        box = panel["box"]
        for vl in layout["vlines"]:
            dash = "4,3" if vl["pkey"] == "p50" else "1.5,2.5"
            parts.append(
                f'<line x1="{vl["x"]:.1f}" y1="{box.y:.1f}" x2="{vl["x"]:.1f}" y2="{box.y+box.h:.1f}" '
                f'stroke="{vl["color"]}" stroke-opacity="0.48" stroke-width="1.15" stroke-dasharray="{dash}"/>'
            )

    # Subtle connector ticks from each milestone track down to the bottom of the ruler band
    if layout["ruler_tracks"]:
        ruler_bottom = layout["ruler_tracks"][-1]["y"] + 9.0
        for vl in layout["vlines"]:
            dash = "4,3" if vl["pkey"] == "p50" else "1.5,2.5"
            parts.append(
                f'<line x1="{vl["x"]:.1f}" y1="{vl["track_y"]:.1f}" x2="{vl["x"]:.1f}" y2="{ruler_bottom:.1f}" '
                f'stroke="{vl["color"]}" stroke-opacity="0.48" stroke-width="1.1" stroke-dasharray="{dash}"/>'
            )

    # Milestone ruler tracks & badges (with inner circle/diamond marker icon)
    for trk in layout["ruler_tracks"]:
        ty = trk["y"]
        c = trk["color"]
        parts.append(f'<line x1="{layout["plot_left"]:.1f}" y1="{ty:.1f}" x2="{layout["plot_right"]:.1f}" y2="{ty:.1f}" stroke="#e2e8f0" stroke-width="1"/>')
        parts.append(f'<text x="{layout["plot_left"]-8:.1f}" y="{ty+3.2:.1f}" text-anchor="end" class="trk" fill="{c}">{html.escape(trk["label"])}</text>')
        for lb in trk["labels"]:
            rx = lb["raw_x"]
            cx = lb["cx"]
            bw = lb["w"]
            px = cx - bw / 2.0
            py = ty - 6.8
            if abs(cx - rx) > bw / 2.0:
                edge_x = px if rx < cx else px + bw
                parts.append(f'<line x1="{rx:.1f}" y1="{ty:.1f}" x2="{edge_x:.1f}" y2="{ty:.1f}" stroke="{c}" stroke-width="1.0"/>')
                parts.append(f'<circle cx="{rx:.1f}" cy="{ty:.1f}" r="2.2" fill="{c}"/>')
            parts.append(f'<rect x="{px:.1f}" y="{py:.1f}" width="{bw:.1f}" height="13.6" rx="3" fill="#ffffff" stroke="{c}" stroke-width="0.9"/>')
            icon_x = px + 6.5
            if lb["tag"] == "p50":
                parts.append(f'<circle cx="{icon_x:.1f}" cy="{ty:.1f}" r="2.6" fill="{c}"/>')
            else:
                parts.append(
                    f'<polygon points="{icon_x:.1f},{ty-3.0:.1f} {icon_x+3.0:.1f},{ty:.1f} {icon_x:.1f},{ty+3.0:.1f} {icon_x-3.0:.1f},{ty:.1f}" fill="{c}"/>'
                )
            parts.append(f'<text x="{px+12.0:.1f}" y="{ty+3.0:.1f}" class="pill" fill="{c}">{html.escape(lb["text"])}</text>')

    # Panel titles, legends, data lines, crossing dots, and X-axis
    for idx, panel in enumerate(layout["panels"]):
        box: ChartBox = panel["box"]
        parts.append(f'<text x="{box.x:.1f}" y="{box.y-4.5:.1f}" class="hdr">{html.escape(panel["title"])}</text>')
        lx = layout["plot_right"]
        for lbl, col, is_dashed in reversed(panel["legend"]):
            est_w = len(lbl) * 5.8 + 18.0
            lx -= est_w
            dash_attr = ' stroke-dasharray="4,2"' if is_dashed else ""
            parts.append(f'<line x1="{lx:.1f}" y1="{box.y-8:.1f}" x2="{lx+12:.1f}" y2="{box.y-8:.1f}" stroke="{col}" stroke-width="2"{dash_attr}/>')
            parts.append(f'<text x="{lx+15:.1f}" y="{box.y-4.8:.1f}" class="sub">{html.escape(lbl)}</text>')
            lx -= 8.0

        # Data polylines (optional light area fill first)
        for line in panel["lines"]:
            pts = line["points"]
            if len(pts) < 2:
                continue
            pts_str = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
            if line.get("area_fill"):
                base_y = box.y + box.h
                poly_str = f"{pts[0][0]:.1f},{base_y:.1f} {pts_str} {pts[-1][0]:.1f},{base_y:.1f}"
                parts.append(f'<polygon points="{poly_str}" fill="{line["area_fill"]}" fill-opacity="0.45"/>')
            dash_attr = ' stroke-dasharray="5,3"' if line["dashed"] else ""
            parts.append(
                f'<polyline points="{pts_str}" fill="none" stroke="{line["color"]}" '
                f'stroke-width="{line["width"]}" stroke-linejoin="round" stroke-linecap="round"{dash_attr}/>'
            )

        # Crossing dots on Panel 3
        for dot in panel["dots"]:
            dx, dy, dc = dot["x"], dot["y"], dot["color"]
            if dot["shape"] == "circle":
                parts.append(f'<circle cx="{dx:.1f}" cy="{dy:.1f}" r="3.0" fill="{dc}" stroke="#ffffff" stroke-width="0.9"/>')
            else:
                parts.append(
                    f'<polygon points="{dx:.1f},{dy-3.3:.1f} {dx+3.3:.1f},{dy:.1f} {dx:.1f},{dy+3.3:.1f} {dx-3.3:.1f},{dy:.1f}" '
                    f'fill="{dc}" stroke="#ffffff" stroke-width="0.9"/>'
                )

        # Crisp border over area fill edges
        parts.append(f'<rect x="{box.x:.1f}" y="{box.y:.1f}" width="{box.w:.1f}" height="{box.h:.1f}" fill="none" stroke="#cbd5e1" stroke-width="0.8"/>')

        # Bottom X-axis labels on last panel only
        if idx == len(layout["panels"]) - 1:
            axis_y = box.y + box.h
            for gx, glabel in layout["x_ticks"]:
                parts.append(f'<line x1="{gx:.1f}" y1="{axis_y:.1f}" x2="{gx:.1f}" y2="{axis_y+4:.1f}" stroke="#94a3b8" stroke-width="0.8"/>')
                parts.append(f'<text x="{gx:.1f}" y="{axis_y+14:.1f}" text-anchor="middle" class="tick">{html.escape(glabel)}</text>')
            mid_x = box.x + box.w / 2.0
            parts.append(f'<text x="{mid_x:.1f}" y="{axis_y+26:.1f}" text-anchor="middle" class="sub">Elapsed time from start (seconds)</text>')

    parts.append("</svg>")
    return "\n".join(parts)


def draw_timeline_pdf(pdf: Any, ctx: dict, *, x_mm: float = 10.0, width_mm: float = 190.0) -> float:
    """Draw the exact same timeline chart as crisp native vector graphics in fpdf2.

    Returns the height consumed in mm (0.0 if no chart data).
    """
    layout = build_chart_layout(ctx)
    if layout is None:
        return 0.0

    scale = width_mm / layout["width"]
    height_mm = layout["height"] * scale

    # Ensure the entire chart stays intact on one page.
    if pdf.get_y() + height_mm + 4.0 > pdf.page_break_trigger:
        pdf.add_page()

    y0 = pdf.get_y()

    def sx(px: float) -> float:
        return x_mm + px * scale

    def sy(py: float) -> float:
        return y0 + py * scale

    def draw_text(px: float, py: float, text: str, *, size_pt: float, style: str = "", color: str = "#1e293b", align: str = "L") -> None:
        r, g, b = _hex_to_rgb(color)
        pdf.set_text_color(r, g, b)
        pdf.set_font("Helvetica", style, size_pt)
        tx = sx(px)
        if align == "R":
            tx -= pdf.get_string_width(text)
        elif align == "C":
            tx -= pdf.get_string_width(text) / 2.0
        pdf.text(tx, sy(py), text)

    def draw_diamond(cx: float, cy: float, r_px: float, color: str) -> None:
        rc, gc, bc = _hex_to_rgb(color)
        pdf.set_fill_color(rc, gc, bc)
        pdf.set_draw_color(255, 255, 255)
        pdf.set_line_width(0.2)
        pts = [
            (sx(cx), sy(cy - r_px)),
            (sx(cx + r_px), sy(cy)),
            (sx(cx), sy(cy + r_px)),
            (sx(cx - r_px), sy(cy)),
        ]
        pdf.polygon(pts, style="FD")

    def draw_circle(cx: float, cy: float, r_px: float, color: str) -> None:
        rc, gc, bc = _hex_to_rgb(color)
        pdf.set_fill_color(rc, gc, bc)
        pdf.set_draw_color(255, 255, 255)
        pdf.set_line_width(0.2)
        r_mm = r_px * scale
        pdf.ellipse(sx(cx) - r_mm, sy(cy) - r_mm, r_mm * 2.0, r_mm * 2.0, style="FD")

    # Outer border
    pdf.set_fill_color(255, 255, 255)
    pdf.set_draw_color(226, 232, 240)
    pdf.set_line_width(0.25)
    pdf.rect(x_mm, y0, width_mm, height_mm, style="DF")

    # Header + marker legend
    draw_text(14.0, 16.0, "Run Timeline", size_pt=7.8, style="B", color="#1e293b")
    if layout["has_milestones"]:
        key_x = 104.0
        draw_circle(key_x, 12.5, 2.8, "#475569")
        pdf.set_draw_color(71, 85, 105)
        pdf.set_line_width(0.28)
        pdf.set_dash_pattern(dash=1.1, gap=0.8)
        pdf.line(sx(key_x + 6.0), sy(12.5), sx(key_x + 20.0), sy(12.5))
        pdf.set_dash_pattern()
        draw_text(key_x + 24.0, 15.2, "p50 of pupils", size_pt=6.5, color="#64748b")

        k2 = key_x + 102.0
        draw_diamond(k2, 12.5, 3.0, "#475569")
        pdf.set_draw_color(71, 85, 105)
        pdf.set_line_width(0.28)
        pdf.set_dash_pattern(dash=0.45, gap=0.7)
        pdf.line(sx(k2 + 6.0), sy(12.5), sx(k2 + 20.0), sy(12.5))
        pdf.set_dash_pattern()
        draw_text(k2 + 24.0, 15.2, "p95 of pupils", size_pt=6.5, color="#64748b")
        if layout["uses_proxy"]:
            draw_text(layout["plot_right"], 15.2, "* estimated from Locust history", size_pt=6.2, color="#64748b", align="R")

    # Panel backgrounds & gridlines first
    for panel in layout["panels"]:
        box: ChartBox = panel["box"]
        pdf.set_fill_color(248, 250, 252)
        pdf.set_draw_color(203, 213, 225)
        pdf.set_line_width(0.2)
        pdf.rect(sx(box.x), sy(box.y), box.w * scale, box.h * scale, style="DF")

        for gy, gtext in panel["y_ticks"]:
            pdf.set_draw_color(226, 232, 240)
            pdf.set_line_width(0.16)
            pdf.line(sx(box.x), sy(gy), sx(box.x + box.w), sy(gy))
            draw_text(box.x - 6.0, gy + 3.0, gtext, size_pt=6.2, color="#64748b", align="R")

        for hy, hlabel in panel["hguides"]:
            pdf.set_draw_color(148, 163, 184)
            pdf.set_line_width(0.2)
            pdf.set_dash_pattern(dash=0.8, gap=0.8)
            pdf.line(sx(box.x), sy(hy), sx(box.x + box.w), sy(hy))
            pdf.set_dash_pattern()
            draw_text(box.x + box.w + 4.0, hy + 2.8, hlabel, size_pt=6.0, color="#64748b")

        pdf.set_draw_color(226, 232, 240)
        pdf.set_line_width(0.14)
        for gx, _ in layout["x_ticks"]:
            pdf.line(sx(gx), sy(box.y), sx(gx), sy(box.y + box.h))

    # Vertical milestone guide lines inside each plot panel (keeping panel titles unobstructed)
    for panel in layout["panels"]:
        box = panel["box"]
        for vl in layout["vlines"]:
            rc, gc, bc = _hex_to_rgb(vl["color"])
            pdf.set_draw_color(int(rc * 0.48 + 255 * 0.52), int(gc * 0.48 + 255 * 0.52), int(bc * 0.48 + 255 * 0.52))
            pdf.set_line_width(0.26)
            if vl["pkey"] == "p50":
                pdf.set_dash_pattern(dash=1.1, gap=0.8)
            else:
                pdf.set_dash_pattern(dash=0.45, gap=0.7)
            pdf.line(sx(vl["x"]), sy(box.y), sx(vl["x"]), sy(box.y + box.h))

    if layout["ruler_tracks"]:
        ruler_bottom = layout["ruler_tracks"][-1]["y"] + 9.0
        for vl in layout["vlines"]:
            rc, gc, bc = _hex_to_rgb(vl["color"])
            pdf.set_draw_color(int(rc * 0.48 + 255 * 0.52), int(gc * 0.48 + 255 * 0.52), int(bc * 0.48 + 255 * 0.52))
            pdf.set_line_width(0.24)
            if vl["pkey"] == "p50":
                pdf.set_dash_pattern(dash=1.1, gap=0.8)
            else:
                pdf.set_dash_pattern(dash=0.45, gap=0.7)
            pdf.line(sx(vl["x"]), sy(vl["track_y"]), sx(vl["x"]), sy(ruler_bottom))
    pdf.set_dash_pattern()

    # Milestone ruler tracks & pill badges (with inner circle/diamond marker icon)
    for trk in layout["ruler_tracks"]:
        ty = trk["y"]
        c = trk["color"]
        rc, gc, bc = _hex_to_rgb(c)
        pdf.set_draw_color(226, 232, 240)
        pdf.set_line_width(0.2)
        pdf.line(sx(layout["plot_left"]), sy(ty), sx(layout["plot_right"]), sy(ty))
        draw_text(layout["plot_left"] - 8.0, ty + 3.0, trk["label"], size_pt=6.5, style="B", color=c, align="R")

        for lb in trk["labels"]:
            rx = lb["raw_x"]
            cx = lb["cx"]
            bw = lb["w"]
            px = cx - bw / 2.0
            if abs(cx - rx) > bw / 2.0:
                edge_x = px if rx < cx else px + bw
                pdf.set_draw_color(rc, gc, bc)
                pdf.set_line_width(0.22)
                pdf.line(sx(rx), sy(ty), sx(edge_x), sy(ty))
                draw_circle(rx, ty, 2.1, c)
            pdf.set_fill_color(255, 255, 255)
            pdf.set_draw_color(rc, gc, bc)
            pdf.set_line_width(0.22)
            pdf.rect(sx(px), sy(ty - 6.6), bw * scale, 13.2 * scale, style="DF")
            icon_x = px + 6.5
            if lb["tag"] == "p50":
                draw_circle(icon_x, ty, 2.4, c)
            else:
                draw_diamond(icon_x, ty, 2.8, c)
            draw_text(px + 12.0, ty + 2.8, lb["text"], size_pt=5.9, style="B", color=c, align="L")

    # Panel titles, legends, polylines, dots, and bottom X-axis
    for idx, panel in enumerate(layout["panels"]):
        box: ChartBox = panel["box"]
        draw_text(box.x, box.y - 4.2, panel["title"], size_pt=7.5, style="B", color="#1e293b")

        lx = layout["plot_right"]
        for lbl, col, is_dashed in reversed(panel["legend"]):
            pdf.set_font("Helvetica", "", 6.3)
            lbl_px = pdf.get_string_width(lbl) / scale
            est_w = lbl_px + 16.0
            lx -= est_w
            rc, gc, bc = _hex_to_rgb(col)
            pdf.set_draw_color(rc, gc, bc)
            pdf.set_line_width(0.45)
            if is_dashed:
                pdf.set_dash_pattern(dash=1.0, gap=0.6)
            pdf.line(sx(lx), sy(box.y - 7.5), sx(lx + 12.0), sy(box.y - 7.5))
            pdf.set_dash_pattern()
            draw_text(lx + 15.0, box.y - 4.5, lbl, size_pt=6.3, color="#64748b")
            lx -= 8.0

        for line in panel["lines"]:
            pts = line["points"]
            if len(pts) < 2:
                continue
            rc, gc, bc = _hex_to_rgb(line["color"])
            pdf.set_draw_color(rc, gc, bc)
            pdf.set_line_width(line["width"] * 0.24)
            if line["dashed"]:
                pdf.set_dash_pattern(dash=1.2, gap=0.8)
            scaled_pts = [(sx(x), sy(y)) for x, y in pts]
            pdf.polyline(scaled_pts)
            pdf.set_dash_pattern()

        for dot in panel["dots"]:
            if dot["shape"] == "circle":
                draw_circle(dot["x"], dot["y"], 2.8, dot["color"])
            else:
                draw_diamond(dot["x"], dot["y"], 3.0, dot["color"])

        if idx == len(layout["panels"]) - 1:
            axis_y = box.y + box.h
            pdf.set_draw_color(148, 163, 184)
            pdf.set_line_width(0.2)
            for gx, glabel in layout["x_ticks"]:
                pdf.line(sx(gx), sy(axis_y), sx(gx), sy(axis_y + 4.0))
                draw_text(gx, axis_y + 13.5, glabel, size_pt=6.2, color="#64748b", align="C")
            draw_text(box.x + box.w / 2.0, axis_y + 25.0, "Elapsed time from start (seconds)", size_pt=6.5, color="#64748b", align="C")

    # Reset drawing state & move PDF cursor below chart
    pdf.set_dash_pattern()
    pdf.set_draw_color(0, 0, 0)
    pdf.set_text_color(30, 41, 59)
    pdf.set_line_width(0.2)
    pdf.set_y(y0 + height_mm + 3.0)
    return height_mm
