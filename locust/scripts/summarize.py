#!/usr/bin/env python3
"""Summarize a V1 load test run folder into summary.json and summary.md (V1.9).

Exit codes:
  0 = PASS
  1 = FAIL (Testcenter failed one or more pass criteria)
  2 = INVALID (load generator or cloud VM steal invalidated the measurement)
"""

import argparse
import csv
import html
import json
import math
from pathlib import Path
import sys

from fpdf import FPDF

SCRIPTS_DIR = str(Path(__file__).resolve().parent)
if SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, SCRIPTS_DIR)

import timeline_chart  # noqa: E402


def percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil((p / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 3)


def _read_csv(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _to_float(val, default: float = 0.0) -> float:
    try:
        return float(str(val).strip().rstrip("%"))
    except (ValueError, TypeError):
        return default


def parse_locust_stats(path: Path) -> dict[str, dict]:
    stats = {}
    for row in _read_csv(path):
        name = row.get("Name", "")
        if not name:
            continue
        stats[name] = {
            "requests": int(_to_float(row.get("Request Count"))),
            "failures": int(_to_float(row.get("Failure Count"))),
            "rps": round(_to_float(row.get("Requests/s")), 2),
            "p50_ms": round(_to_float(row.get("50%")), 1),
            "p95_ms": round(_to_float(row.get("95%")), 1),
            "p99_ms": round(_to_float(row.get("99%")), 1),
            "max_ms": round(_to_float(row.get("Max Response Time")), 1),
        }
    return stats


def parse_pupils(path: Path) -> dict:
    rows = _read_csv(path)
    if not rows:
        return {}
    fatal = sum(1 for r in rows if r.get("status") != "OK")
    retries = sum(int(_to_float(r.get("retries"))) for r in rows)
    lags = []
    ready_times = []
    ready_epochs = []
    finish_epochs = []

    for r in rows:
        planned = _to_float(r.get("planned_login_s"), -1.0)
        actual = _to_float(r.get("actual_login_s"), -1.0)
        ready = _to_float(r.get("ready_s"), -1.0)
        finish = _to_float(r.get("finish_s"), -1.0)
        if planned >= 0 and actual >= 0:
            lags.append(max(0.0, actual - planned))
        if planned >= 0 and ready >= 0:
            ready_times.append(max(0.0, ready - planned))
            ready_epochs.append(ready)
        if finish >= 0 and r.get("status") == "OK":
            finish_epochs.append(finish)

    late_pct = round((sum(1 for x in lags if x > 2.0) / len(lags)) * 100.0, 2) if lags else 0.0
    overlap_s = round(max(0.0, min(finish_epochs) - max(ready_epochs)), 1) if (ready_epochs and finish_epochs) else 0.0

    return {
        "total": len(rows),
        "fatal_failures": fatal,
        "total_retries": retries,
        "login_lag_gt_2s_pct": late_pct,
        "ready_p50_s": percentile(ready_times, 50),
        "ready_p95_s": percentile(ready_times, 95),
        "ready_p99_s": percentile(ready_times, 99),
        "ready_max_s": round(max(ready_times), 3) if ready_times else 0.0,
        "full_group_overlap_s": overlap_s,
    }


def parse_health_diff(pre_path: Path, post_path: Path) -> dict:
    def _load(p: Path) -> dict[str, tuple[int, bool]]:
        out = {}
        if not p.is_file():
            return out
        for line in p.read_text(encoding="utf-8").splitlines():
            parts = line.split(",")
            if len(parts) >= 3:
                out[parts[0]] = (int(_to_float(parts[1])), parts[2].strip().lower() == "true")
        return out

    pre = _load(pre_path)
    post = _load(post_path)
    restarts = 0
    ooms = 0
    for name, (post_r, post_oom) in post.items():
        pre_r, _ = pre.get(name, (0, False))
        if post_r > pre_r:
            restarts += post_r - pre_r
        if post_oom:
            ooms += 1
    return {
        "collected": bool(pre) or bool(post),
        "restarts": restarts,
        "oom_killed": ooms,
        "incomplete": bool(pre) and not bool(post),
    }


def _ordered_locust_stats(locust_stats: dict[str, dict]) -> list[tuple[str, dict]]:
    items = [(k, v) for k, v in sorted(locust_stats.items()) if k != "Aggregated"]
    if "Aggregated" in locust_stats:
        items.append(("Aggregated", locust_stats["Aggregated"]))
    return items


def _locust_totals(locust_stats: dict[str, dict]) -> dict:
    endpoints = {k: v for k, v in locust_stats.items() if k != "Aggregated"}
    if "Aggregated" in locust_stats:
        agg = locust_stats["Aggregated"]
        return {
            "requests": int(agg.get("requests", 0)),
            "failures": int(agg.get("failures", 0)),
            "rps": round(float(agg.get("rps", 0.0)), 2),
            "p50_ms": round(float(agg.get("p50_ms", 0.0)), 1),
            "p95_ms": round(float(agg.get("p95_ms", 0.0)), 1),
            "p99_ms": round(float(agg.get("p99_ms", 0.0)), 1),
            "max_ms": round(float(agg.get("max_ms", 0.0)), 1),
            "endpoints": len(endpoints),
        }
    return {
        "requests": sum(int(v.get("requests", 0)) for v in endpoints.values()),
        "failures": sum(int(v.get("failures", 0)) for v in endpoints.values()),
        "rps": round(sum(float(v.get("rps", 0.0)) for v in endpoints.values()), 2),
        "p50_ms": round(max((float(v.get("p50_ms", 0.0)) for v in endpoints.values()), default=0.0), 1),
        "p95_ms": round(max((float(v.get("p95_ms", 0.0)) for v in endpoints.values()), default=0.0), 1),
        "p99_ms": round(max((float(v.get("p99_ms", 0.0)) for v in endpoints.values()), default=0.0), 1),
        "max_ms": round(max((float(v.get("max_ms", 0.0)) for v in endpoints.values()), default=0.0), 1),
        "endpoints": len(endpoints),
    }


def _detect_mode(manifest: dict, pupils: dict, locust_stats: dict[str, dict]) -> str:
    mode = manifest.get("scenario", {}).get("mode", "")
    if mode:
        return mode
    if pupils:
        return "exam"
    if "GET /health" in locust_stats or "GET /api/version" in locust_stats:
        return "probe"
    return "exam"


def _load_timeline_context(run_dir: Path, manifest: dict | None = None) -> dict:
    if manifest is None:
        manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8")) if (run_dir / "manifest.json").is_file() else {}
    pupil_rows = _read_csv(run_dir / "pupils.csv")
    history_rows = _read_csv(run_dir / "locust_stats_history.csv")
    return timeline_chart.build_timeline_context(manifest, pupil_rows, history_rows)


def _fmt_milestone_s(val: float | None) -> str:
    if val is None:
        return "-"
    return f"{val:.2f}s"


def summarize_run(run_dir: Path) -> tuple[dict, int]:
    manifest = json.loads((run_dir / "manifest.json").read_text(encoding="utf-8")) if (run_dir / "manifest.json").is_file() else {}
    locust_stats = parse_locust_stats(run_dir / "locust_stats.csv")
    pupils = parse_pupils(run_dir / "pupils.csv")
    timeline_ctx = _load_timeline_context(run_dir, manifest)
    schedule_rows = _read_csv(run_dir / "schedule.csv")
    integrity = json.loads((run_dir / "integrity.json").read_text(encoding="utf-8")) if (run_dir / "integrity.json").is_file() else {}
    outbound = _read_csv(run_dir / "outbound_metrics.csv")
    target_host = _read_csv(run_dir / "target_host.csv")
    target_docker = _read_csv(run_dir / "target_docker.csv")
    health = parse_health_diff(run_dir / "target_health_pre.csv", run_dir / "target_health_post.csv")
    mode = _detect_mode(manifest, pupils, locust_stats)
    totals = _locust_totals(locust_stats)

    load_collected = bool(outbound)
    load_peak_cpu = max((_to_float(r.get("cpu_pct")) for r in outbound), default=0.0)
    target_host_collected = bool(target_host)
    target_peak_steal = max((_to_float(r.get("cpu_steal_pct")) for r in target_host), default=0.0)
    target_peak_iowait = max((_to_float(r.get("cpu_iowait_pct")) for r in target_host), default=0.0)
    target_cpu_samples = [
        _to_float(r.get("cpu_user_pct")) + _to_float(r.get("cpu_sys_pct")) + _to_float(r.get("cpu_iowait_pct"))
        for r in target_host
    ]
    target_avg_cpu = round(sum(target_cpu_samples) / len(target_cpu_samples), 1) if target_cpu_samples else 0.0
    target_peak_cpu = round(max(target_cpu_samples), 1) if target_cpu_samples else 0.0
    target_peak_ram_pct = max(
        ((_to_float(r.get("mem_used_mb")) / max(1.0, _to_float(r.get("mem_total_mb"), 1.0))) * 100.0 for r in target_host),
        default=0.0,
    )
    target_max_swap_mb = max((_to_float(r.get("swap_used_mb")) for r in target_host), default=0.0)
    target_max_pg = int(max((_to_float(r.get("pg_total")) for r in target_host), default=0.0))

    containers: dict[str, dict] = {}
    for r in target_docker:
        name = r.get("container", "")
        if not name:
            continue
        cpu = _to_float(r.get("cpu_pct"))
        mem = _to_float(r.get("mem_pct"))
        pids = int(_to_float(r.get("pids")))
        entry = containers.setdefault(name, {"peak_cpu_pct": 0.0, "peak_mem_pct": 0.0, "peak_pids": 0})
        entry["peak_cpu_pct"] = max(entry["peak_cpu_pct"], round(cpu, 1))
        entry["peak_mem_pct"] = max(entry["peak_mem_pct"], round(mem, 1))
        entry["peak_pids"] = max(entry["peak_pids"], pids)

    # Validity rules (load generator or cloud VM broke the measurement)
    invalid_reasons = []
    if load_collected and load_peak_cpu > 75.0:
        invalid_reasons.append(f"Load-machine peak CPU {load_peak_cpu:.1f}% > 75%")
    if pupils.get("login_lag_gt_2s_pct", 0.0) > 1.0:
        invalid_reasons.append(f"Locust login lag >2s on {pupils['login_lag_gt_2s_pct']}% of pupils (>1%)")
    if target_host_collected and target_peak_steal > 5.0:
        invalid_reasons.append(f"Target VM peak CPU steal {target_peak_steal:.1f}% > 5%")

    # Pass/Fail rules (Testcenter server capacity & correctness)
    fail_reasons = []
    if totals["failures"] > 0:
        fail_reasons.append(f"Locust HTTP failures: {totals['failures']} (must be 0)")
    if totals["requests"] == 0:
        fail_reasons.append(f"{mode.capitalize()} run recorded 0 HTTP requests")
    sc = manifest.get("scenario") or {}
    scenario_classes = int(sc["classes"]) if "classes" in sc else 0
    scenario_ppc = int(sc["pupils_per_class"]) if "pupils_per_class" in sc else 0
    scenario_requested = scenario_classes * scenario_ppc if (scenario_classes > 0 and scenario_ppc > 0) else 0
    scheduled_count = len(schedule_rows)
    if pupils:
        if scheduled_count > 0:
            pupils["scheduled_pupils"] = scheduled_count
        if scenario_requested > 0:
            pupils["scenario_requested_pupils"] = scenario_requested

    if mode == "exam":
        if not pupils:
            fail_reasons.append("Exam run recorded 0 pupils in pupils.csv")
        else:
            expected_pupils = scheduled_count if scheduled_count > 0 else scenario_requested
            if expected_pupils > 0 and pupils.get("total", 0) < expected_pupils:
                fail_reasons.append(
                    f"Incomplete exam run: only {pupils.get('total', 0)}/{expected_pupils} pupils recorded"
                )
        if manifest.get("integrity_expected") is True and not integrity:
            fail_reasons.append("Postgres answer integrity report missing (integrity.json not found)")
    if pupils.get("fatal_failures", 0) > 0:
        fail_reasons.append(f"Fatal pupil failures: {pupils['fatal_failures']} (must be 0)")
    if integrity:
        checked = int(integrity.get("checked", 0))
        missing = int(integrity.get("missing", 0))
        mismatched = int(integrity.get("mismatched", 0))
        if missing + mismatched > 0 or checked == 0 or not integrity.get("pass", True):
            detail = f"checked={checked}, missing={missing}, mismatched={mismatched}"
            errs = integrity.get("errors") or []
            if checked == 0 and errs:
                detail += f" - {errs[0]}"
            fail_reasons.append(f"Postgres answer integrity failed ({detail})")
    if health["restarts"] > 0 or health["oom_killed"] > 0:
        fail_reasons.append(f"Container instability: restarts={health['restarts']}, oom_killed={health['oom_killed']}")
    if pupils.get("ready_p95_s", 0.0) > 30.0:
        fail_reasons.append(f"Time-to-Ready p95 {pupils['ready_p95_s']}s > 30s")

    login_stats = locust_stats.get("PUT /api/session/login", {})
    if login_stats.get("p95_ms", 0.0) > 2000.0:
        fail_reasons.append(f"Login p95 {login_stats['p95_ms']}ms > 2000ms")

    save_stats = locust_stats.get("PUT /api/test/:id/unit/:alias/response", {})
    if save_stats.get("p95_ms", 0.0) > 1000.0:
        fail_reasons.append(f"Answer save p95 {save_stats['p95_ms']}ms > 1000ms")
    if save_stats.get("p99_ms", 0.0) > 3000.0:
        fail_reasons.append(f"Answer save p99 {save_stats['p99_ms']}ms > 3000ms")

    if invalid_reasons:
        verdict, exit_code = "INVALID", 2
    elif fail_reasons:
        verdict, exit_code = "FAIL", 1
    else:
        verdict, exit_code = "PASS", 0

    target_mon_disabled = (
        manifest.get("target_monitoring_enabled") is False
        or (mode == "exam" and manifest.get("integrity_expected") is False)
    )
    warnings = []
    if not target_host_collected:
        if target_mon_disabled:
            warnings.append(
                "Target host monitoring was skipped (TARGET_SSH_HOST not set and --local not used) "
                "- server CPU, RAM, VM steal, PG connections, and container metrics were not collected."
            )
        else:
            warnings.append(
                "Target host telemetry missing (target_host.csv not found) "
                "- server CPU, RAM, VM steal, and PG connections could not be verified."
            )
    if health["incomplete"]:
        warnings.append(
            "Incomplete container health telemetry: target_health_post.csv is missing, "
            "so restart/OOM counts could not be verified post-run."
        )
    elif not health["collected"] and target_host_collected:
        warnings.append(
            "Container health telemetry missing (target_health_pre/post.csv not found) "
            "- restart and OOM counts could not be verified."
        )
    if mode == "exam" and not integrity and manifest.get("integrity_expected") is not True:
        warnings.append(
            "Postgres answer integrity check was skipped (no target SSH / --local) "
            "- saved answers in DB were not verified."
        )
    if (
        mode == "exam"
        and scheduled_count > 0
        and scenario_requested > 0
        and (scenario_requested - scheduled_count) >= max(1, scenario_ppc)
    ):
        warnings.append(
            f"Account shortfall: scenario configured for {scenario_requested} pupils "
            f"({scenario_classes} classes x {scenario_ppc}), but only {scheduled_count} were scheduled "
            f"in schedule.csv (accounts.csv had too few accounts)."
        )

    summary = {
        "run_id": manifest.get("run_id", run_dir.name),
        "mode": mode,
        "scope": "V1 HTTP/HTTPS only (no WebSockets / no teachers)",
        "verdict": verdict,
        "invalid_reasons": invalid_reasons,
        "fail_reasons": fail_reasons,
        "warnings": warnings,
        "pupils": pupils,
        "milestones": timeline_ctx["milestones"],
        "timeline": timeline_ctx["timeline"],
        "integrity": integrity,
        "integrity_expected": manifest.get("integrity_expected"),
        "locust_stats": locust_stats,
        "load_machine": {
            "collected": load_collected,
            "peak_cpu_pct": round(load_peak_cpu, 1) if load_collected else None,
        },
        "target_host": {
            "collected": target_host_collected,
            "avg_cpu_pct": target_avg_cpu if target_host_collected else None,
            "peak_cpu_pct": target_peak_cpu if target_host_collected else None,
            "peak_iowait_pct": round(target_peak_iowait, 1) if target_host_collected else None,
            "peak_steal_pct": round(target_peak_steal, 1) if target_host_collected else None,
            "peak_ram_pct": round(target_peak_ram_pct, 1) if target_host_collected else None,
            "max_swap_mb": round(target_max_swap_mb, 1) if target_host_collected else None,
            "max_pg_connections": target_max_pg if target_host_collected else None,
        },
        "target_health": health,
        "containers": containers,
    }
    return summary, exit_code


def render_markdown(s: dict) -> str:
    lines = [
        f"# Load Test Summary: `{s['run_id']}`",
        "",
        f"- **Verdict:** **{s['verdict']}**",
        f"- **Scope:** {s['scope']}",
        "",
    ]
    if s["invalid_reasons"]:
        lines.append("## Invalidity Reasons")
        lines.extend(f"- {r}" for r in s["invalid_reasons"])
        lines.append("")
    if s["fail_reasons"]:
        lines.append("## Failure Reasons")
        lines.extend(f"- {r}" for r in s["fail_reasons"])
        lines.append("")
    if s.get("warnings"):
        lines.append("## Warnings")
        lines.extend(f"- {w}" for w in s["warnings"])
        lines.append("")

    if s["pupils"]:
        p = s["pupils"]
        lines.extend([
            "## Pupil Experience",
            f"- Total pupils: `{p['total']}` | Fatal failures: `{p['fatal_failures']}` | Retries: `{p['total_retries']}`",
            f"- Time to Booklet Ready: p50 `{p['ready_p50_s']}s` / p95 `{p['ready_p95_s']}s` / p99 `{p['ready_p99_s']}s` / max `{p['ready_max_s']}s`",
            f"- Full-group overlap: `{p['full_group_overlap_s']}s` | Login lag >2s: `{p['login_lag_gt_2s_pct']}%`",
            "",
        ])

    milestones = s.get("milestones") or []
    if milestones:
        lines.extend([
            "## Pupil Milestones",
            "| Milestone | Reached | p50 (elapsed) | p95 (elapsed) | p99 (elapsed) | p100 (max) | Wait p95 (from arrival) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        any_proxy = False
        for m in milestones:
            is_proxy = m.get("source") == "locust_history_proxy"
            any_proxy = any_proxy or is_proxy
            label = f"{m['label']}*" if is_proxy else m["label"]
            el = m.get("elapsed_s") or {}
            wt = m.get("from_planned_arrival_s") or {}
            reached = f"{m['reached']}/{m['total_pupils']} ({m['reached_pct']}%)"
            lines.append(
                f"| {label} | {reached} | {_fmt_milestone_s(el.get('p50'))} | "
                f"{_fmt_milestone_s(el.get('p95'))} | {_fmt_milestone_s(el.get('p99'))} | "
                f"{_fmt_milestone_s(el.get('p100'))} | {_fmt_milestone_s(wt.get('p95'))} |"
            )
        if any_proxy:
            lines.append("")
            lines.append("*\\* Estimated from Locust stats history (per-pupil column not recorded in this run).*")
        lines.append("")

    if s["integrity"]:
        ig = s["integrity"]
        lines.extend([
            "## Postgres Answer Integrity",
            f"- Checked: `{ig.get('checked', 0)}` | Matched: `{ig.get('matched', 0)}` | Missing: `{ig.get('missing', 0)}` | Mismatched: `{ig.get('mismatched', 0)}`",
            "",
        ])
    elif s.get("mode", "exam") == "exam":
        reason = "missing `integrity.json`" if s.get("integrity_expected") is True else "skipped (no target SSH / `--local`)"
        lines.extend([
            "## Postgres Answer Integrity",
            f"- Not collected: {reason}",
            "",
        ])

    ordered_http = _ordered_locust_stats(s.get("locust_stats") or {})
    if ordered_http:
        lines.extend([
            "## HTTP Endpoint Summary",
            "| Endpoint | Reqs | Fails | RPS | p50 (ms) | p95 (ms) | p99 (ms) | Max (ms) |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for name, st in ordered_http:
            lines.append(
                f"| `{name}` | {st['requests']} | {st['failures']} | {st['rps']} | "
                f"{st['p50_ms']} | {st['p95_ms']} | {st['p99_ms']} | {st['max_ms']} |"
            )
        lines.append("")

    lm = s["load_machine"]
    lm_collected = lm.get("collected", lm.get("peak_cpu_pct") is not None)
    load_line = (
        f"- Load machine peak CPU: `{lm['peak_cpu_pct']}%`"
        if lm_collected
        else "- Load machine peak CPU: `N/A` *(not collected)*"
    )

    th = s["target_host"]
    th_collected = th.get("collected", th.get("avg_cpu_pct") is not None)
    if th_collected:
        peak_cpu_str = f" / peak `{th['peak_cpu_pct']}%`" if th.get("peak_cpu_pct") is not None else ""
        iowait_str = f" | Peak iowait: `{th['peak_iowait_pct']}%`" if th.get("peak_iowait_pct") is not None else ""
        target_line = (
            f"- Target host CPU: avg `{th['avg_cpu_pct']}%`{peak_cpu_str}{iowait_str} "
            f"| Peak steal: `{th['peak_steal_pct']}%` "
            f"| Peak RAM: `{th['peak_ram_pct']}%` | Max swap: `{th['max_swap_mb']} MB` "
            f"| Max PG conns: `{th['max_pg_connections']}`"
        )
    else:
        target_line = "- Target host telemetry: `N/A` *(not collected — `target_host.csv` missing)*"

    hl = s["target_health"]
    hl_collected = hl.get("collected", True)
    if not hl_collected:
        health_line = "- Container restarts / OOMKills: `N/A` *(not collected)*"
    else:
        health_line = f"- Container restarts: `{hl['restarts']}` | OOMKills: `{hl['oom_killed']}`"
        if hl.get("incomplete"):
            health_line += " *(WARNING: incomplete — `target_health_post.csv` missing)*"

    lines.extend([
        "## Host & Validity Telemetry",
        load_line,
        target_line,
        health_line,
        "",
    ])

    if s["containers"]:
        lines.extend(["## Peak Container Usage", "| Container | Peak CPU% | Peak Mem% | Peak PIDs |", "| --- | ---: | ---: | ---: |"])
        for name, c in sorted(s["containers"].items()):
            lines.append(f"| `{name}` | {c['peak_cpu_pct']}% | {c['peak_mem_pct']}% | {c['peak_pids']} |")
        lines.append("")

    return "\n".join(lines)


def render_html(s: dict, timeline_ctx: dict | None = None) -> str:
    verdict = s["verdict"]
    mode = s.get("mode", "exam")
    p = s.get("pupils") or {}
    is_probe_view = (mode == "probe") and not p
    badge_bg = {"PASS": "#16a34a", "FAIL": "#dc2626", "INVALID": "#d97706"}.get(verdict, "#475569")
    pass_note = (
        "All probe reachability, latency, and stability checks passed."
        if is_probe_view
        else "All speed, stability, and answer-saving checks passed."
    )
    verdict_note = {
        "PASS": pass_note,
        "FAIL": "The Testcenter server did not meet one or more quality thresholds.",
        "INVALID": "The test setup (load generator or cloud VM steal) distorted this run — discard and re-run.",
    }.get(verdict, "")

    reasons_html = ""
    all_reasons = s["invalid_reasons"] + s["fail_reasons"]
    if all_reasons:
        items = "".join(f"<li>{html.escape(r)}</li>" for r in all_reasons)
        reasons_html = f'<div class="box alert"><h3>Issues Detected</h3><ul>{items}</ul></div>'

    ig = s.get("integrity") or {}
    th = s["target_host"]
    hl = s["target_health"]
    lm = s["load_machine"]
    totals = _locust_totals(s.get("locust_stats") or {})

    th_collected = th.get("collected", th.get("avg_cpu_pct") is not None)
    lm_collected = lm.get("collected", lm.get("peak_cpu_pct") is not None)
    hl_collected = hl.get("collected", True)

    warnings = list(s.get("warnings") or [])
    if not warnings and hl.get("incomplete"):
        warnings.append(
            "Incomplete container health telemetry: target_health_post.csv is missing, "
            "so restart/OOM counts could not be verified post-run."
        )
    warnings_html = ""
    if warnings:
        warn_items = "".join(f"<li>{html.escape(w)}</li>" for w in warnings)
        warnings_html = f'<div class="box warn"><h3>Telemetry Warnings</h3><ul>{warn_items}</ul></div>'

    if is_probe_view:
        primary_cards = (
            f"<div class=\"card\"><div class=\"label\">Total Requests</div><div class=\"val\">{totals['requests']}</div>"
            f"<div class=\"muted\">Failures: {totals['failures']} &middot; Endpoints: {totals['endpoints']}</div></div>\n"
            f"    <div class=\"card\"><div class=\"label\">Throughput</div><div class=\"val\">{totals['rps']} req/s</div>"
            f"<div class=\"muted\">Aggregated p50: {totals['p50_ms']} ms</div></div>\n"
            f"    <div class=\"card\"><div class=\"label\">Latency (p95 / p99)</div><div class=\"val\">{totals['p95_ms']} ms</div>"
            f"<div class=\"muted\">p99: {totals['p99_ms']} ms &middot; Max: {totals['max_ms']} ms</div></div>"
        )
    else:
        if ig:
            db_val = f"{ig.get('matched', 0)} / {ig.get('checked', 0)}"
            db_sub = f"Missing: {ig.get('missing', 0)} &middot; Mismatched: {ig.get('mismatched', 0)}"
        else:
            db_val = "N/A"
            db_sub = (
                "Missing integrity.json"
                if s.get("integrity_expected") is True
                else "Skipped (no target SSH)"
            )
        primary_cards = (
            f"<div class=\"card\"><div class=\"label\">Simulated Pupils</div><div class=\"val\">{p.get('total', 0)}</div>"
            f"<div class=\"muted\">Failed: {p.get('fatal_failures', 0)} &middot; Retries: {p.get('total_retries', 0)}</div></div>\n"
            f"    <div class=\"card\"><div class=\"label\">Time to Booklet Ready (95%)</div><div class=\"val\">{p.get('ready_p95_s', 0)} s</div>"
            f"<div class=\"muted\">Limit: &le; 30 s &middot; Max: {p.get('ready_max_s', 0)} s</div></div>\n"
            f"    <div class=\"card\"><div class=\"label\">Answers Saved in DB</div><div class=\"val\">{db_val}</div>"
            f"<div class=\"muted\">{db_sub}</div></div>"
        )

    timeline_section = ""
    if timeline_ctx and timeline_ctx.get("has_chart"):
        svg_markup = timeline_chart.render_timeline_svg(timeline_ctx)
        if svg_markup:
            chart_title = "Run Timeline &amp; Pupil Milestones" if (s.get("milestones") or []) else "Run Timeline"
            timeline_section = f'<h2>{chart_title}</h2><div class="chart-wrap">{svg_markup}</div>'

    milestone_colors = {m["key"]: m["color"] for m in timeline_chart.MILESTONE_DEFS}
    milestones_section = ""
    milestones = s.get("milestones") or []
    if milestones:
        m_rows = ""
        any_proxy = False
        for m in milestones:
            is_proxy = m.get("source") == "locust_history_proxy"
            any_proxy = any_proxy or is_proxy
            label = f"{m['label']}*" if is_proxy else m["label"]
            color = milestone_colors.get(m["key"], "#475569")
            el = m.get("elapsed_s") or {}
            wt = m.get("from_planned_arrival_s") or {}
            m_rows += (
                f"<tr><td><span class='dot' style='background:{color};'></span>{html.escape(label)}</td>"
                f"<td class='num'>{m['reached']}/{m['total_pupils']} ({m['reached_pct']}%)</td>"
                f"<td class='num'>{html.escape(_fmt_milestone_s(el.get('p50')))}</td>"
                f"<td class='num'>{html.escape(_fmt_milestone_s(el.get('p95')))}</td>"
                f"<td class='num'>{html.escape(_fmt_milestone_s(el.get('p99')))}</td>"
                f"<td class='num'>{html.escape(_fmt_milestone_s(el.get('p100')))}</td>"
                f"<td class='num'>{html.escape(_fmt_milestone_s(wt.get('p95')))}</td></tr>"
            )
        proxy_note = (
            "<p class='muted'>* Estimated from Locust stats history (per-pupil column not recorded in this run).</p>"
            if any_proxy else ""
        )
        milestones_section = (
            "<h2>Pupil Milestones</h2>"
            "<table><thead><tr><th>Milestone</th><th class='num'>Reached</th>"
            "<th class='num'>p50 (elapsed)</th><th class='num'>p95 (elapsed)</th>"
            "<th class='num'>p99 (elapsed)</th><th class='num'>p100 (max)</th>"
            "<th class='num'>Wait p95</th></tr></thead>"
            f"<tbody>{m_rows}</tbody></table>{proxy_note}"
        )

    http_rows = ""
    for name, st in _ordered_locust_stats(s.get("locust_stats") or {}):
        http_rows += (
            f"<tr><td><code>{html.escape(name)}</code></td>"
            f"<td class='num'>{st['requests']}</td>"
            f"<td class='num'>{st['failures']}</td>"
            f"<td class='num'>{st['rps']}</td>"
            f"<td class='num'>{st['p50_ms']}</td>"
            f"<td class='num'>{st['p95_ms']}</td>"
            f"<td class='num'>{st['p99_ms']}</td>"
            f"<td class='num'>{st['max_ms']}</td></tr>"
        )
    http_section = (
        f"<h2>HTTP Endpoint Summary</h2>"
        f"<table><thead><tr><th>Endpoint</th><th class='num'>Reqs</th><th class='num'>Fails</th>"
        f"<th class='num'>RPS</th><th class='num'>p50 (ms)</th><th class='num'>p95 (ms)</th>"
        f"<th class='num'>p99 (ms)</th><th class='num'>Max (ms)</th></tr></thead>"
        f"<tbody>{http_rows}</tbody></table>"
        if http_rows else ""
    )

    container_rows = ""
    for name, c in sorted(s["containers"].items()):
        container_rows += (
            f"<tr><td><code>{html.escape(name)}</code></td>"
            f"<td class='num'>{c['peak_cpu_pct']}%</td>"
            f"<td class='num'>{c['peak_mem_pct']}%</td>"
            f"<td class='num'>{c['peak_pids']}</td></tr>"
        )
    container_section = (
        f"<h2>Server Services (Peak Usage)</h2>"
        f"<table><thead><tr><th>Service</th><th class='num'>Peak CPU</th><th class='num'>Peak RAM</th><th class='num'>Peak Processes</th></tr></thead>"
        f"<tbody>{container_rows}</tbody></table>"
        if container_rows else ""
    )

    if not hl_collected:
        restarts_sub = "Validity limit: &le; 75% &middot; Restarts: N/A"
    elif hl.get("incomplete"):
        restarts_sub = f"Validity limit: &le; 75% &middot; Restarts: {hl['restarts']} (incomplete)"
    else:
        restarts_sub = f"Validity limit: &le; 75% &middot; Restarts: {hl['restarts']}"

    if th_collected:
        server_cpu_val = (
            f"{th['avg_cpu_pct']}% / {th['peak_cpu_pct']}%"
            if th.get("peak_cpu_pct") is not None
            else f"{th['avg_cpu_pct']}%"
        )
        iowait_part = (
            f"iowait: {th['peak_iowait_pct']}% &middot; "
            if th.get("peak_iowait_pct") is not None
            else ""
        )
        server_cpu_sub = f"{iowait_part}Steal: {th['peak_steal_pct']}% (limit &le; 5%)"
    else:
        server_cpu_val = "N/A"
        server_cpu_sub = "Target monitoring not collected"
    server_ram_val = f"{th['peak_ram_pct']}%" if th_collected else "N/A"
    server_ram_sub = (
        f"Swap: {th['max_swap_mb']} MB &middot; PG Conns: {th['max_pg_connections']}"
        if th_collected
        else "Swap: N/A &middot; PG Conns: N/A"
    )
    load_cpu_val = f"{lm['peak_cpu_pct']}%" if lm_collected else "N/A"

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Load Test Report — {html.escape(s['run_id'])}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; color: #1e293b; max-width: 900px; margin: 32px auto; padding: 0 20px; line-height: 1.5; }}
  .header {{ display: flex; justify-content: space-between; align-items: center; border-bottom: 2px solid #e2e8f0; padding-bottom: 16px; margin-bottom: 20px; }}
  .badge {{ background: {badge_bg}; color: #fff; font-weight: 700; font-size: 18px; padding: 8px 18px; border-radius: 8px; }}
  .muted {{ color: #64748b; font-size: 13px; margin: 4px 0 0; }}
  .grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 14px; margin: 18px 0; }}
  .card {{ background: #f8fafc; border: 1px solid #e2e8f0; border-radius: 8px; padding: 14px; }}
  .card .label {{ font-size: 12px; color: #64748b; text-transform: uppercase; letter-spacing: 0.04em; }}
  .card .val {{ font-size: 22px; font-weight: 700; margin-top: 4px; }}
  .box {{ border-radius: 8px; padding: 14px 18px; margin: 16px 0; }}
  .box h3 {{ margin: 0 0 6px; font-size: 15px; }}
  .box ul {{ margin: 0; padding-left: 20px; }}
  .alert {{ background: #fef2f2; border: 1px solid #fecaca; color: #991b1b; }}
  .warn {{ background: #fffbeb; border: 1px solid #fde68a; color: #92400e; }}
  .chart-wrap {{ margin: 12px 0 18px; }}
  .dot {{ display: inline-block; width: 9px; height: 9px; border-radius: 50%; margin-right: 7px; vertical-align: middle; }}
  table {{ width: 100%; border-collapse: collapse; margin-top: 10px; font-size: 14px; }}
  th, td {{ text-align: left; padding: 8px 10px; border-bottom: 1px solid #e2e8f0; }}
  th {{ background: #f1f5f9; }}
  .num {{ text-align: right; }}
  h2 {{ margin-top: 26px; font-size: 17px; border-bottom: 1px solid #e2e8f0; padding-bottom: 6px; }}
  @media print {{ body {{ margin: 0; max-width: none; }} .card, .chart-wrap {{ break-inside: avoid; }} }}
</style>
</head>
<body>
  <div class="header">
    <div>
      <h1 style="margin:0;font-size:22px;">IQB Testcenter Load Test Report</h1>
      <p class="muted">Run: <code>{html.escape(s['run_id'])}</code> &middot; {html.escape(s['scope'])}</p>
    </div>
    <div class="badge">{html.escape(verdict)}</div>
  </div>
  <p>{html.escape(verdict_note)}</p>
  {reasons_html}
  {warnings_html}

  <h2>Key Results</h2>
  <div class="grid">
    {primary_cards}
    <div class="card"><div class="label">Server CPU (Avg / Peak)</div><div class="val">{server_cpu_val}</div><div class="muted">{server_cpu_sub}</div></div>
    <div class="card"><div class="label">Server Peak RAM</div><div class="val">{server_ram_val}</div><div class="muted">{server_ram_sub}</div></div>
    <div class="card"><div class="label">Load Machine Peak CPU</div><div class="val">{load_cpu_val}</div><div class="muted">{restarts_sub}</div></div>
  </div>

  {timeline_section}
  {milestones_section}
  {http_section}
  {container_section}
</body>
</html>
"""


def _pdf_safe(text: str) -> str:
    """Normalize text for fpdf2 core Helvetica (latin-1) rendering."""
    cleaned = " ".join(str(text).replace("\u2014", "-").replace("\u2013", "-").splitlines())
    return cleaned.encode("latin-1", "replace").decode("latin-1")


def render_pdf(s: dict, pdf_path: Path, timeline_ctx: dict | None = None) -> None:
    """Generate a clean executive summary.pdf using pure-Python fpdf2."""
    pdf = FPDF()
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()

    verdict = s["verdict"]
    colors = {"PASS": (22, 163, 74), "FAIL": (220, 38, 38), "INVALID": (217, 119, 6)}
    r, g, b = colors.get(verdict, (71, 85, 105))

    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(145, 10, "IQB Testcenter Load Test Report")
    pdf.set_fill_color(r, g, b)
    pdf.set_text_color(255, 255, 255)
    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(45, 10, verdict, align="C", fill=True, new_x="LMARGIN", new_y="NEXT")

    pdf.set_text_color(100, 116, 139)
    pdf.set_font("Helvetica", "", 10)
    pdf.cell(0, 6, _pdf_safe(f"Run: {s['run_id']}  |  {s['scope']}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    pdf.set_text_color(30, 41, 59)
    reasons = s["invalid_reasons"] + s["fail_reasons"]
    if reasons:
        pdf.set_font("Helvetica", "B", 11)
        pdf.set_text_color(185, 28, 28)
        pdf.cell(0, 7, "Issues Detected:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 10)
        for item in reasons:
            pdf.multi_cell(0, 6, _pdf_safe(f"  - {item}"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(30, 41, 59)
        pdf.ln(2)

    warnings = list(s.get("warnings") or [])
    if warnings:
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(146, 64, 14)
        pdf.cell(0, 6, "Telemetry Warnings:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 9)
        for item in warnings:
            pdf.multi_cell(0, 5, _pdf_safe(f"  - {item}"), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(30, 41, 59)
        pdf.ln(2)

    p = s.get("pupils") or {}
    ig = s.get("integrity") or {}
    th = s["target_host"]
    hl = s["target_health"]
    lm = s["load_machine"]
    mode = s.get("mode", "exam")
    is_probe_view = (mode == "probe") and not p
    totals = _locust_totals(s.get("locust_stats") or {})

    th_collected = th.get("collected", th.get("avg_cpu_pct") is not None)
    lm_collected = lm.get("collected", lm.get("peak_cpu_pct") is not None)
    hl_collected = hl.get("collected", True)

    if not hl_collected:
        restarts_pdf = "Restarts/OOMs: N/A (not collected)"
    else:
        health_suffix = " (INCOMPLETE: post-run missing)" if hl.get("incomplete") else ""
        restarts_pdf = f"{hl['restarts']} restarts, {hl['oom_killed']} OOMs{health_suffix}"

    if th_collected:
        peak_part = f" / {th['peak_cpu_pct']}% peak" if th.get("peak_cpu_pct") is not None else ""
        iowait_part = f"  |  {th['peak_iowait_pct']}% peak iowait" if th.get("peak_iowait_pct") is not None else ""
        server_cpu_pdf = f"{th['avg_cpu_pct']}% avg{peak_part}{iowait_part}  |  {th['peak_steal_pct']}% steal (<= 5%)"
    else:
        server_cpu_pdf = "N/A (target monitoring not collected)"
    server_ram_pdf = (
        f"{th['peak_ram_pct']}% RAM  |  {th['max_swap_mb']} MB swap  |  {th['max_pg_connections']} max PG conns"
        if th_collected
        else "N/A (target monitoring not collected)"
    )
    load_cpu_pdf = (
        f"{lm['peak_cpu_pct']}% peak CPU (Limit <= 75%)"
        if lm_collected
        else "N/A (not collected)"
    )
    if ig:
        integrity_pdf = f"{ig.get('matched', 0)} / {ig.get('checked', 0)} matched  (Missing: {ig.get('missing', 0)}, Mismatched: {ig.get('mismatched', 0)})"
    else:
        integrity_pdf = (
            "N/A (missing integrity.json)"
            if s.get("integrity_expected") is True
            else "N/A (skipped - no target SSH)"
        )

    pdf.set_font("Helvetica", "B", 12)
    pdf.cell(0, 8, "Key Results", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("Helvetica", "", 10)
    if is_probe_view:
        summary_rows = [
            ("Total Requests", f"{totals['requests']}  (Failures: {totals['failures']}, Endpoints: {totals['endpoints']})"),
            ("Throughput", f"{totals['rps']} req/s  (Aggregated p50: {totals['p50_ms']} ms)"),
            ("Latency (p95 / p99 / Max)", f"p95: {totals['p95_ms']} ms  |  p99: {totals['p99_ms']} ms  |  Max: {totals['max_ms']} ms"),
            ("Server CPU / iowait / Steal", server_cpu_pdf),
            ("Server Peak RAM / Swap / PG", server_ram_pdf),
            ("Load Machine CPU / Restarts", f"{load_cpu_pdf}  |  {restarts_pdf}"),
        ]
    else:
        summary_rows = [
            ("Simulated Pupils", f"{p.get('total', 0)}  (Failed: {p.get('fatal_failures', 0)}, Retries: {p.get('total_retries', 0)})"),
            ("Time to Booklet Ready (p95)", f"{p.get('ready_p95_s', 0)} s  (Limit <= 30 s, Max: {p.get('ready_max_s', 0)} s)"),
            ("Full-Group Overlap", f"{p.get('full_group_overlap_s', 0)} s  (Login lag >2s: {p.get('login_lag_gt_2s_pct', 0)}%)"),
            ("Postgres Answer Integrity", integrity_pdf),
            ("Server CPU / iowait / Steal", server_cpu_pdf),
            ("Server Peak RAM / Swap / PG", server_ram_pdf),
            ("Load Machine CPU / Restarts", f"{load_cpu_pdf}  |  {restarts_pdf}"),
        ]
    for label, val in summary_rows:
        pdf.set_font("Helvetica", "B", 10)
        pdf.cell(62, 7, label, border="B")
        pdf.set_font("Helvetica", "", 10)
        pdf.cell(0, 7, val, border="B", new_x="LMARGIN", new_y="NEXT")

    if timeline_ctx and timeline_ctx.get("has_chart"):
        layout_preview = timeline_chart.build_chart_layout(timeline_ctx)
        if layout_preview is not None:
            chart_h_mm = (layout_preview["height"] / layout_preview["width"]) * 190.0
            if pdf.get_y() + chart_h_mm + 14.0 > pdf.page_break_trigger:
                pdf.add_page()
            else:
                pdf.ln(3)
            pdf.set_font("Helvetica", "B", 12)
            pdf.set_text_color(30, 41, 59)
            chart_heading = "Run Timeline & Pupil Milestones" if (s.get("milestones") or []) else "Run Timeline"
            pdf.cell(0, 7, chart_heading, new_x="LMARGIN", new_y="NEXT")
            timeline_chart.draw_timeline_pdf(pdf, timeline_ctx, x_mm=10.0, width_mm=190.0)

    milestones = s.get("milestones") or []
    if milestones:
        needed_mm = 16.0 + len(milestones) * 6.0 + 6.0
        if pdf.get_y() + needed_mm > pdf.page_break_trigger:
            pdf.add_page()
        else:
            pdf.ln(2)
        pdf.set_font("Helvetica", "B", 12)
        pdf.set_text_color(30, 41, 59)
        pdf.cell(0, 7, "Pupil Milestones", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_fill_color(241, 245, 249)
        pdf.cell(58, 6, "Milestone", border=1, fill=True)
        pdf.cell(28, 6, "Reached", border=1, align="R", fill=True)
        pdf.cell(20, 6, "p50 (t)", border=1, align="R", fill=True)
        pdf.cell(20, 6, "p95 (t)", border=1, align="R", fill=True)
        pdf.cell(20, 6, "p99 (t)", border=1, align="R", fill=True)
        pdf.cell(20, 6, "p100 (t)", border=1, align="R", fill=True)
        pdf.cell(24, 6, "Wait p95", border=1, align="R", fill=True, new_x="LMARGIN", new_y="NEXT")

        milestone_colors = {m["key"]: m["color"] for m in timeline_chart.MILESTONE_DEFS}
        pdf.set_font("Helvetica", "", 8.5)
        any_proxy = False
        for m in milestones:
            is_proxy = m.get("source") == "locust_history_proxy"
            any_proxy = any_proxy or is_proxy
            label = f"{m['label']}*" if is_proxy else m["label"]
            el = m.get("elapsed_s") or {}
            wt = m.get("from_planned_arrival_s") or {}
            row_x = pdf.get_x()
            row_y = pdf.get_y()
            pdf.cell(58, 5.5, "     " + _pdf_safe(label), border=1)
            # Draw colored swatch dot inside milestone cell
            hex_col = milestone_colors.get(m["key"], "#475569").lstrip("#")
            pdf.set_fill_color(int(hex_col[0:2], 16), int(hex_col[2:4], 16), int(hex_col[4:6], 16))
            pdf.ellipse(row_x + 1.6, row_y + 1.85, 1.8, 1.8, style="F")
            pdf.set_fill_color(241, 245, 249)

            reached = f"{m['reached']}/{m['total_pupils']} ({m['reached_pct']}%)"
            pdf.cell(28, 5.5, reached, border=1, align="R")
            pdf.cell(20, 5.5, _fmt_milestone_s(el.get("p50")), border=1, align="R")
            pdf.cell(20, 5.5, _fmt_milestone_s(el.get("p95")), border=1, align="R")
            pdf.cell(20, 5.5, _fmt_milestone_s(el.get("p99")), border=1, align="R")
            pdf.cell(20, 5.5, _fmt_milestone_s(el.get("p100")), border=1, align="R")
            pdf.cell(24, 5.5, _fmt_milestone_s(wt.get("p95")), border=1, align="R", new_x="LMARGIN", new_y="NEXT")
        if any_proxy:
            pdf.set_text_color(100, 116, 139)
            pdf.set_font("Helvetica", "I", 8)
            pdf.cell(0, 5, "* Estimated from Locust stats history (per-pupil column not recorded in this run).", new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(30, 41, 59)

    ordered_http = _ordered_locust_stats(s.get("locust_stats") or {})
    if ordered_http:
        needed_http_mm = min(110.0, 16.0 + len(ordered_http) * 5.5)
        if pdf.get_y() + needed_http_mm > pdf.page_break_trigger:
            pdf.add_page()
        else:
            pdf.ln(4)
        pdf.set_font("Helvetica", "B", 12)
        pdf.cell(0, 7, "HTTP Endpoint Summary", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_fill_color(241, 245, 249)
        pdf.cell(70, 6, "Endpoint", border=1, fill=True)
        pdf.cell(18, 6, "Reqs", border=1, align="R", fill=True)
        pdf.cell(16, 6, "Fails", border=1, align="R", fill=True)
        pdf.cell(18, 6, "RPS", border=1, align="R", fill=True)
        pdf.cell(17, 6, "p50 ms", border=1, align="R", fill=True)
        pdf.cell(17, 6, "p95 ms", border=1, align="R", fill=True)
        pdf.cell(17, 6, "p99 ms", border=1, align="R", fill=True)
        pdf.cell(17, 6, "Max ms", border=1, align="R", fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 9)
        for name, st in ordered_http:
            disp = name if len(name) <= 38 else name[:35] + "..."
            pdf.cell(70, 5.5, disp, border=1)
            pdf.cell(18, 5.5, str(st["requests"]), border=1, align="R")
            pdf.cell(16, 5.5, str(st["failures"]), border=1, align="R")
            pdf.cell(18, 5.5, str(st["rps"]), border=1, align="R")
            pdf.cell(17, 5.5, str(st["p50_ms"]), border=1, align="R")
            pdf.cell(17, 5.5, str(st["p95_ms"]), border=1, align="R")
            pdf.cell(17, 5.5, str(st["p99_ms"]), border=1, align="R")
            pdf.cell(17, 5.5, str(st["max_ms"]), border=1, align="R", new_x="LMARGIN", new_y="NEXT")

    if s["containers"]:
        needed_ctr_mm = min(80.0, 16.0 + len(s["containers"]) * 5.5)
        if pdf.get_y() + needed_ctr_mm > pdf.page_break_trigger:
            pdf.add_page()
        else:
            pdf.ln(4)
        pdf.set_font("Helvetica", "B", 12)
        pdf.cell(0, 7, "Server Services (Peak Usage)", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "B", 9)
        pdf.set_fill_color(241, 245, 249)
        pdf.cell(75, 6, "Service", border=1, fill=True)
        pdf.cell(38, 6, "Peak CPU", border=1, align="R", fill=True)
        pdf.cell(38, 6, "Peak RAM", border=1, align="R", fill=True)
        pdf.cell(39, 6, "Peak PIDs", border=1, align="R", fill=True, new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("Helvetica", "", 9)
        for name, c in sorted(s["containers"].items()):
            pdf.cell(75, 5.5, name, border=1)
            pdf.cell(38, 5.5, f"{c['peak_cpu_pct']}%", border=1, align="R")
            pdf.cell(38, 5.5, f"{c['peak_mem_pct']}%", border=1, align="R")
            pdf.cell(39, 5.5, str(c["peak_pids"]), border=1, align="R", new_x="LMARGIN", new_y="NEXT")

    pdf.output(str(pdf_path))


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate summary.json, summary.md, summary.html, and summary.pdf.")
    parser.add_argument("--run-dir", required=True, help="Path to a run folder under locust/results/")
    args = parser.parse_args()

    run_dir = Path(args.run_dir)
    summary, exit_code = summarize_run(run_dir)
    timeline_ctx = _load_timeline_context(run_dir)
    (run_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    (run_dir / "summary.md").write_text(render_markdown(summary), encoding="utf-8")
    (run_dir / "summary.html").write_text(render_html(summary, timeline_ctx), encoding="utf-8")
    render_pdf(summary, run_dir / "summary.pdf", timeline_ctx)
    print(f"Summary written to {run_dir} (md/json/html/pdf) — verdict: {summary['verdict']} (exit {exit_code})")
    raise SystemExit(exit_code)


if __name__ == "__main__":
    main()
