#!/usr/bin/env python3
"""Deterministic schedule.csv generator and Master-to-worker account slicer (V1.4)."""

import argparse
from collections import deque
import csv
import logging
import random
import sys
from pathlib import Path

import gevent
import gevent.event
from locust import events
from locust.runners import LocalRunner, MasterRunner, WorkerRunner

SRC_DIR = str(Path(__file__).resolve().parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config_loader  # noqa: E402

logger = logging.getLogger(__name__)

SCHEDULE_FIELDS = ["account", "password", "role", "class_id", "planned_login_s", "user_seed"]


def generate_schedule(
    accounts_csv: Path,
    scenario: dict,
    out_csv: Path,
    include_warmup: bool = False,
    allow_shortfall: bool = False,
) -> list[dict]:
    """Build deterministic schedule.csv from accounts.csv and a scenario dict."""
    rng = random.Random(scenario["seed"])
    classes = int(scenario["classes"])
    pupils_per_class = int(scenario["pupils_per_class"])
    max_pupils = classes * pupils_per_class
    window_s = float(scenario.get("arrival_window_s", 0))

    with accounts_csv.open(encoding="utf-8", newline="") as f:
        all_rows = list(csv.DictReader(f))

    pupils = [
        r for r in all_rows
        if r["role"] == "pupil" and (include_warmup or r["class_id"] != "warmup")
    ][:max_pupils]

    if not pupils:
        raise ValueError(f"No matching pupil accounts found in {accounts_csv}")

    shortfall = max_pupils - len(pupils)
    if shortfall >= pupils_per_class and not allow_shortfall:
        raise ValueError(
            f"Insufficient pupil accounts in {accounts_csv}: scenario '{scenario.get('name', 'exam')}' "
            f"requests {max_pupils} pupils ({classes} classes x {pupils_per_class}), "
            f"but only {len(pupils)} pupil accounts exist (shortfall: {shortfall}). "
            f"Regenerate accounts.csv via scripts/generate_data.py or pass --allow-shortfall."
        )
    if shortfall > 0:
        logger.warning(
            "Scheduled %d/%d pupils from %s (shortfall: %d)",
            len(pupils), max_pupils, accounts_csv, shortfall,
        )

    # Group by class so each class gets a base arrival time plus intra-class spread.
    by_class: dict[str, list[dict]] = {}
    for row in pupils:
        by_class.setdefault(row["class_id"], []).append(row)

    class_ids = sorted(by_class.keys())
    schedule_rows = []
    for idx, cid in enumerate(class_ids):
        if len(class_ids) == 1:
            base_s = 0.0
            spread_s = window_s
        else:
            # Spread class starts across 80% of the window; remaining 20% for intra-class typing.
            base_s = (idx / (len(class_ids) - 1)) * (window_s * 0.8)
            spread_s = min(90.0, window_s * 0.2)

        for row in by_class[cid]:
            offset = round(base_s + rng.uniform(0.0, spread_s), 3)
            schedule_rows.append({
                "account": row["account"],
                "password": row["password"],
                "role": row["role"],
                "class_id": cid,
                "planned_login_s": f"{offset:.3f}",
                "user_seed": f"{scenario['seed']}:{row['account']}",
            })

    schedule_rows.sort(key=lambda r: (float(r["planned_login_s"]), r["account"]))

    out_csv.parent.mkdir(parents=True, exist_ok=True)
    with out_csv.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=SCHEDULE_FIELDS)
        writer.writeheader()
        writer.writerows(schedule_rows)

    return schedule_rows


def load_schedule(schedule_csv: Path) -> list[dict]:
    with schedule_csv.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def redact_schedule_csv(src: Path, dst: Path) -> None:
    """Copy schedule.csv replacing non-empty password values with [REDACTED]."""
    with src.open(encoding="utf-8", newline="") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames or SCHEDULE_FIELDS
        rows = []
        for row in reader:
            if row.get("password"):
                row["password"] = "[REDACTED]"
            rows.append(row)

    dst.parent.mkdir(parents=True, exist_ok=True)
    with dst.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def _quit_if_active(runner) -> None:
    if runner.state not in ("stopping", "stopped", "cleanup"):
        runner.quit()


def setup_dispatcher(environment, schedule_path: Path) -> None:
    """Attach account-slicing hooks to LocalRunner, MasterRunner, or WorkerRunner."""
    runner = environment.runner
    environment.user_queue = deque()
    environment.slice_ready = gevent.event.Event()
    environment._slice_requested = False
    environment._scheduled_total = 0
    environment._scheduled_done = 0
    environment._quit_scheduled = False

    if isinstance(runner, LocalRunner):
        def reload_local(environment, **_kwargs):
            rows = load_schedule(schedule_path)
            environment.user_queue.clear()
            environment.user_queue.extend(rows)
            environment._scheduled_total = len(rows)
            environment._scheduled_done = 0
            environment._quit_scheduled = False
            environment.slice_ready.set()
            logger.info("LocalRunner loaded %d scheduled accounts", len(rows))

        environment.events.test_start.add_listener(reload_local)

    elif isinstance(runner, MasterRunner):
        master_queue = deque()
        master_state = {"total": 0, "done": 0, "quit_scheduled": False}

        def reload_master(environment, **_kwargs):
            master_queue.clear()
            master_queue.extend(load_schedule(schedule_path))
            master_state["total"] = len(master_queue)
            master_state["done"] = 0
            master_state["quit_scheduled"] = False
            logger.info("MasterRunner loaded %d scheduled accounts", len(master_queue))

        environment.events.test_start.add_listener(reload_master)

        def on_request_slice(environment, msg, **_kwargs):
            count = int(msg.data["count"])
            chunk = [master_queue.popleft() for _ in range(min(count, len(master_queue)))]
            runner.send_message("assign_slice", {"rows": chunk}, client_id=msg.node_id)
            logger.info("Master assigned %d accounts to worker %s (%d left)", len(chunk), msg.node_id, len(master_queue))

        def on_pupil_done(environment, msg, **_kwargs):
            master_state["done"] += int(msg.data.get("count", 1))
            if (
                master_state["total"] > 0
                and master_state["done"] >= master_state["total"]
                and not master_state["quit_scheduled"]
                and runner.state not in ("stopping", "stopped", "cleanup")
            ):
                master_state["quit_scheduled"] = True
                logger.info("All %d scheduled users finished; stopping runner", master_state["total"])
                gevent.spawn_later(1.0, _quit_if_active, runner)

        runner.register_message("request_slice", on_request_slice)
        runner.register_message("pupil_done", on_pupil_done)

    elif isinstance(runner, WorkerRunner):
        def reset_worker(environment, **_kwargs):
            environment.user_queue.clear()
            environment.slice_ready.clear()
            environment._slice_requested = False

        environment.events.test_start.add_listener(reset_worker)

        def on_assign_slice(environment, msg, **_kwargs):
            rows = msg.data["rows"]
            environment.user_queue.extend(rows)
            environment.slice_ready.set()
            logger.info("Worker received %d accounts", len(rows))

        runner.register_message("assign_slice", on_assign_slice)


def mark_user_finished(environment) -> None:
    """Record completion of one scheduled user and stop runner once all finish."""
    runner = environment.runner
    if isinstance(runner, LocalRunner):
        environment._scheduled_done = getattr(environment, "_scheduled_done", 0) + 1
        total = getattr(environment, "_scheduled_total", 0)
        if (
            total > 0
            and environment._scheduled_done >= total
            and not getattr(environment, "_quit_scheduled", False)
            and runner.state not in ("stopping", "stopped", "cleanup")
        ):
            environment._quit_scheduled = True
            logger.info("All %d scheduled users finished; stopping runner", total)
            gevent.spawn_later(0.5, _quit_if_active, runner)
    elif isinstance(runner, WorkerRunner):
        if runner.state not in ("stopping", "stopped", "cleanup"):
            try:
                runner.send_message("pupil_done", {"count": 1})
            except Exception as exc:
                logger.debug("Ignoring pupil_done send error during shutdown: %s", exc)


def claim_account(environment, timeout_s: float = 15.0) -> dict | None:
    """Claim the next unique scheduled account for a virtual user."""
    runner = environment.runner
    if isinstance(runner, WorkerRunner) and not environment._slice_requested:
        environment._slice_requested = True
        count = max(1, int(getattr(runner, "target_user_count", 0) or 1))
        runner.send_message("request_slice", {"count": count})

    if not environment.slice_ready.wait(timeout=timeout_s):
        logger.error("Timed out waiting for Master account slice")
        return None

    if not environment.user_queue:
        return None
    return environment.user_queue.popleft()


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate schedule.csv from accounts.csv and a scenario.")
    parser.add_argument("--accounts", required=True, help="Path to accounts.csv")
    parser.add_argument("--scenario", required=True, help="Scenario name or JSON path")
    parser.add_argument("--out", required=True, help="Output schedule.csv path")
    parser.add_argument("--redacted-out", default="", help="Optional path for password-redacted schedule.csv copy")
    parser.add_argument("--include-warmup", action="store_true", help="Include warmup class accounts")
    parser.add_argument(
        "--allow-shortfall",
        action="store_true",
        help="Allow running with fewer pupil accounts than classes * pupils_per_class",
    )
    args = parser.parse_args()

    scenario = config_loader.load_scenario(args.scenario)
    try:
        rows = generate_schedule(
            Path(args.accounts),
            scenario,
            Path(args.out),
            include_warmup=args.include_warmup,
            allow_shortfall=args.allow_shortfall,
        )
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc

    requested = int(scenario["classes"]) * int(scenario["pupils_per_class"])
    if len(rows) < requested:
        print(
            f"WARNING: Scheduled {len(rows)}/{requested} pupils "
            f"(shortfall: {requested - len(rows)}; partial final class or --allow-shortfall)."
        )
    if args.redacted_out:
        redacted_path = Path(args.redacted_out)
        redact_schedule_csv(Path(args.out), redacted_path)
        print(f"Wrote {redacted_path} ({len(rows)} scheduled users, passwords redacted)")
    else:
        print(f"Wrote {args.out} ({len(rows)} scheduled users)")


if __name__ == "__main__":
    main()
