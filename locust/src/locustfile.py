"""Unified Locust entry point (V1.4 scheduler wired; full pupil flow added in V1.5)."""

import csv
import logging
import os
import sys
from pathlib import Path

# Make locust/src importable regardless of working directory.
SRC_DIR = str(Path(__file__).resolve().parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from locust import FastHttpUser, events, task
from locust.exception import StopUser
import config_loader
import scheduler

logger = logging.getLogger(__name__)


@events.init.add_listener
def on_locust_init(environment, **_kwargs):
    opts = environment.parsed_options
    try:
        scenario = config_loader.load_scenario(opts.scenario)
        target = config_loader.load_env(opts.target_env)
    except config_loader.ConfigError as exc:
        logger.error("Config error: %s", exc)
        if environment.runner:
            environment.runner.quit()
        raise SystemExit(2) from exc

    environment.scenario = scenario
    environment.target = target
    environment.run_dir = Path(opts.run_dir) if opts.run_dir else None
    environment.start_epoch = float(opts.start_epoch or 0.0)
    if not environment.host:
        environment.host = target["TARGET_URL"]

    if opts.schedule:
        schedule_path = Path(opts.schedule)
        if not schedule_path.is_file():
            logger.error("Schedule file not found: %s", schedule_path)
            if environment.runner:
                environment.runner.quit()
            raise SystemExit(2)
        scheduler.setup_dispatcher(environment, schedule_path)

    logger.info("Loaded scenario '%s' targeting %s", scenario["name"], environment.host)


def _record_claimed(run_dir: Path | None, row: dict) -> None:
    if run_dir is None:
        return
    run_dir.mkdir(parents=True, exist_ok=True)
    out = run_dir / f"pupils_{os.getpid()}.csv"
    write_header = not out.exists()
    with out.open("a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=["account", "class_id", "planned_login_s"])
        if write_header:
            writer.writeheader()
        writer.writerow({
            "account": row["account"],
            "class_id": row["class_id"],
            "planned_login_s": row["planned_login_s"],
        })


class ScheduledUser(FastHttpUser):
    @task
    def run_once(self):
        if hasattr(self.environment, "user_queue"):
            row = scheduler.claim_account(self.environment)
            if row is not None:
                _record_claimed(self.environment.run_dir, row)
        raise StopUser()
