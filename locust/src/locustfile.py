"""Unified Locust entry point (V1.1 scaffold; full pupil flow added in V1.5)."""

import logging
import sys
from pathlib import Path

# Make locust/src importable regardless of working directory.
SRC_DIR = str(Path(__file__).resolve().parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from locust import FastHttpUser, events, task
from locust.exception import StopUser
import config_loader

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
    if not environment.host:
        environment.host = target["TARGET_URL"]
    logger.info("Loaded scenario '%s' targeting %s", scenario["name"], environment.host)


class ScheduledUser(FastHttpUser):
    @task
    def run_once(self):
        logger.info("ScheduledUser scaffold ready (full pupil flow added in V1.5).")
        raise StopUser()
