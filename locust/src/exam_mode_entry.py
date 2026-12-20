"""Unified Locust entry point for V1 pupil load tests."""

import csv
import json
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
import http_client
import pupil_flow
import scheduler

logger = logging.getLogger(__name__)


@events.init.add_listener
def on_locust_init(environment, **_kwargs):
    opts = environment.parsed_options
    try:
        scenario = config_loader.load_scenario(opts.scenario)
        if scenario["mode"] != "exam":
            raise config_loader.ConfigError(
                f"Scenario '{scenario['name']}' has mode='{scenario['mode']}'; use probe_mode_entry.py instead."
            )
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
    environment.manifest = None
    if not environment.host:
        environment.host = target["TARGET_URL"]

    # Configure TLS on FastHttpUser (strict by default; opt-in insecure for Traefik default cert).
    if target.get("TARGET_TLS_INSECURE", "false").lower() == "true":
        ScheduledUser.insecure = True
        ScheduledUser.ssl_context_factory = None
    else:
        ScheduledUser.insecure = False
        ScheduledUser.ssl_context_factory = http_client.make_ssl_context_factory(target.get("TARGET_TLS_CA", ""))
    ScheduledUser.timeout = float(scenario["timeout_s"])

    manifest_raw = target.get("TARGET_BOOKLET_MANIFEST", "").strip()
    if manifest_raw:
        mpath = Path(manifest_raw)
        if not mpath.is_file():
            mpath = config_loader.LOCUST_ROOT / manifest_raw
        if not mpath.is_file():
            logger.error("Booklet manifest not found: %s", manifest_raw)
            if environment.runner:
                environment.runner.quit()
            raise SystemExit(2)
        environment.manifest = json.loads(mpath.read_text(encoding="utf-8"))

    if opts.schedule:
        schedule_path = Path(opts.schedule)
        if not schedule_path.is_file():
            logger.error("Schedule file not found: %s", schedule_path)
            if environment.runner:
                environment.runner.quit()
            raise SystemExit(2)
        scheduler.setup_dispatcher(environment, schedule_path)

    logger.info("Loaded scenario '%s' targeting %s", scenario["name"], environment.host)


def _write_pupil_row(run_dir: Path | None, result: dict) -> None:
    if run_dir is None:
        return
    run_dir.mkdir(parents=True, exist_ok=True)
    out = run_dir / f"pupils_{os.getpid()}.csv"
    write_header = not out.exists()
    with out.open("a", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=pupil_flow.PUPIL_CSV_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow(result)


class ScheduledUser(FastHttpUser):
    insecure = False
    timeout = 60.0

    @task
    def run_once(self):
        if not hasattr(self.environment, "user_queue"):
            raise StopUser()

        row = scheduler.claim_account(self.environment)
        if row is None:
            raise StopUser()

        try:
            if self.environment.manifest is None:
                # Dry-run mode (used by scheduler unit test without a live server).
                _write_pupil_row(self.environment.run_dir, {
                    "account": row["account"], "role": row.get("role", "pupil"),
                    "class_id": row["class_id"], "planned_login_s": row["planned_login_s"],
                    "actual_login_s": "", "logged_in_s": "", "ready_s": "", "all_resources_s": "",
                    "finish_s": "", "status": "DRY_RUN",
                    "retries": 0, "fatal_error": "", "missed_actions": 0,
                    "last_unit": "", "last_edit_seq": 0, "last_answer_hash": "",
                })
            else:
                result = pupil_flow.run_pupil(
                    self,
                    row,
                    self.environment.scenario,
                    self.environment.target,
                    self.environment.manifest,
                    self.environment.start_epoch,
                )
                _write_pupil_row(self.environment.run_dir, result)
        finally:
            scheduler.mark_user_finished(self.environment)

        raise StopUser()
