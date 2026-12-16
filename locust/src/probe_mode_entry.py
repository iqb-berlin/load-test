"""Paced reachability probe hitting GET /health (nginx) and GET /api/version (PHP + Postgres)."""

import logging
import sys
from pathlib import Path

SRC_DIR = str(Path(__file__).resolve().parent)
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

from locust import FastHttpUser, constant_throughput, events, task
import config_loader
import http_client

logger = logging.getLogger(__name__)


@events.init.add_listener
def on_probe_init(environment, **_kwargs):
    opts = environment.parsed_options
    try:
        scenario = config_loader.load_scenario(opts.scenario or "probe")
        if scenario["mode"] != "probe":
            raise config_loader.ConfigError(
                f"Scenario '{scenario['name']}' has mode='{scenario['mode']}'; use exam_mode_entry.py instead."
            )
        target = config_loader.load_env(opts.target_env)
    except config_loader.ConfigError as exc:
        logger.error("Config error: %s", exc)
        if environment.runner:
            environment.runner.quit()
        raise SystemExit(2) from exc

    if not environment.host:
        environment.host = target["TARGET_URL"]

    if target.get("TARGET_TLS_INSECURE", "false").lower() == "true":
        ProbeUser.insecure = True
        ProbeUser.ssl_context_factory = None
    else:
        ProbeUser.insecure = False
        ProbeUser.ssl_context_factory = http_client.make_ssl_context_factory(target.get("TARGET_TLS_CA", ""))
    ProbeUser.timeout = float(scenario["timeout_s"])

    users = max(1, int(scenario.get("users", 10)))
    target_rps = float(scenario.get("target_rps", 50))
    ProbeUser.wait_time = constant_throughput(target_rps / users)
    logger.info("Probe targeting %s at %.1f RPS (%d users)", environment.host, target_rps, users)


def _check_non_empty(response) -> str | None:
    if not (response.content or b"").strip():
        return "Empty response body"
    return None


class ProbeUser(FastHttpUser):
    insecure = False
    timeout = 15.0

    @task(1)
    def check_health(self):
        http_client.send_request(self, "GET", "/health", name="GET /health", retries=0)

    @task(1)
    def check_version(self):
        http_client.send_request(
            self, "GET", "/api/version", name="GET /api/version",
            retries=0, validator=_check_non_empty,
        )
