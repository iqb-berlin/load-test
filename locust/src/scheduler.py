#!/usr/bin/env python3
"""Deterministic schedule.csv generator and Master-to-worker account slicer (V1.4)."""

import argparse
from collections import deque
import csv
import logging
import random
import sys
from pathlib import Path

import gevent.event
from locust import events
from locust.runners import LocalRunner, MasterRunner, WorkerRunner

SRC_DIR = str(Path(__file__).resolve().parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import config_loader  # noqa: E402

logger = logging.getLogger(__name__)

SCHEDULE_FIELDS = ["account", "password", "role", "class_id", "planned_login_s", "user_seed"]


def generate_schedule(accounts_csv: Path, scenario: dict, out_csv: Path, include_warmup: bool = False) -> list[dict]:
    """Build deterministic schedule.csv from accounts.csv and a scenario dict."""
    rng = random.Random(scenario["seed"])
    max_pupils = scenario["classes"] * scenario["pupils_per_class"]
    window_s = float(scenario.get("arrival_window_s", 0))

    with accounts_csv.open(encoding="utf-8", newline="") as f:
        all_rows = list(csv.DictReader(f))

    pupils = [
        r for r in all_rows
        if r["role"] == "pupil" and (include_warmup or r["class_id"] != "warmup")
    ][:max_pupils]

    if not pupils:
        raise ValueError(f"No matching pupil accounts found in {accounts_csv}")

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


def setup_dispatcher(environment, schedule_path: Path) -> None:
    """Attach account-slicing hooks to LocalRunner, MasterRunner, or WorkerRunner."""
    runner = environment.runner
    environment.user_queue = deque()
    environment.slice_ready = gevent.event.Event()
    environment._slice_requested = False

    if isinstance(runner, LocalRunner):
        def reload_local(environment, **_kwargs):
            rows = load_schedule(schedule_path)
            environment.user_queue.clear()
            environment.user_queue.extend(rows)
            environment.slice_ready.set()
            logger.info("LocalRunner loaded %d scheduled accounts", len(rows))

        reload_local(environment)
        environment.events.test_start.add_listener(reload_local)

    elif isinstance(runner, MasterRunner):
        master_queue = deque(load_schedule(schedule_path))

        def reload_master(environment, **_kwargs):
            master_queue.clear()
            master_queue.extend(load_schedule(schedule_path))
            logger.info("MasterRunner loaded %d scheduled accounts", len(master_queue))

        environment.events.test_start.add_listener(reload_master)

        def on_request_slice(environment, msg, **_kwargs):
            count = int(msg.data["count"])
            chunk = [master_queue.popleft() for _ in range(min(count, len(master_queue)))]
            runner.send_message("assign_slice", {"rows": chunk}, client_id=msg.node_id)
            logger.info("Master assigned %d accounts to worker %s (%d left)", len(chunk), msg.node_id, len(master_queue))

        runner.register_message("request_slice", on_request_slice)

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
    parser.add_argument("--include-warmup", action="store_true", help="Include warmup class accounts")
    args = parser.parse_args()

    scenario = config_loader.load_scenario(args.scenario)
    rows = generate_schedule(Path(args.accounts), scenario, Path(args.out), include_warmup=args.include_warmup)
    print(f"Wrote {args.out} ({len(rows)} scheduled users)")


if __name__ == "__main__":
    main()
