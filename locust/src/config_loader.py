"""Simple, validated loader for target.env and scenario JSON files."""

import json
from pathlib import Path
from jsonschema import validate, ValidationError
from locust import events

LOCUST_ROOT = Path(__file__).resolve().parent.parent
SCENARIOS_DIR = LOCUST_ROOT / "scenarios"

PROBE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["name", "mode", "seed", "timeout_s", "retries", "users", "target_rps", "duration_s"],
    "properties": {
        "name": {"type": "string", "minLength": 1},
        "mode": {"const": "probe"},
        "seed": {"type": "integer", "minimum": 0},
        "timeout_s": {"type": "number", "exclusiveMinimum": 0},
        "retries": {"type": "integer", "minimum": 0},
        "users": {"type": "integer", "minimum": 1},
        "target_rps": {"type": "number", "exclusiveMinimum": 0},
        "duration_s": {"type": "integer", "minimum": 1},
    },
}

EXAM_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "name", "mode", "seed", "booklet_name", "loading_mode",
        "lock_test_on_termination", "timeout_s", "retries",
        "classes", "pupils_per_class", "arrival_window_s",
        "exam_duration_s", "response_interval_s", "unit_state_interval_s",
        "test_state_interval_s",
    ],
    "properties": {
        "name": {"type": "string", "minLength": 1},
        "mode": {"const": "exam"},
        "seed": {"type": "integer", "minimum": 0},
        "booklet_name": {"type": "string", "minLength": 1},
        "loading_mode": {"type": "string", "enum": ["LAZY", "EAGER"]},
        "lock_test_on_termination": {"type": "boolean"},
        "timeout_s": {"type": "number", "exclusiveMinimum": 0},
        "retries": {"type": "integer", "minimum": 0},
        "classes": {"type": "integer", "minimum": 1},
        "pupils_per_class": {"type": "integer", "minimum": 1},
        "arrival_window_s": {"type": "number", "minimum": 0},
        "exam_duration_s": {"type": "number", "exclusiveMinimum": 0},
        "response_interval_s": {"type": "number", "minimum": 5},
        "unit_state_interval_s": {"type": "number", "minimum": 6},
        "test_state_interval_s": {"type": "number", "minimum": 1},
    },
}

REQUIRED_ENV_KEYS = {"TARGET_URL", "TARGET_WORKSPACE"}
ALLOWED_ENV_KEYS = {
    "TARGET_URL", "TARGET_TLS_CA", "TARGET_TLS_INSECURE", "TARGET_WORKSPACE",
    "TARGET_BOOKLET_MANIFEST", "TARGET_ACCOUNTS_CSV",
    "TARGET_SSH_HOST", "TARGET_SSH_USER", "TARGET_COMPOSE_DIR",
    "TARGET_DB_NAME", "TARGET_DB_USER",
    "TARGET_ALLOW_LOADTEST", "TARGET_ALLOWED_HOST",
}


class ConfigError(ValueError):
    """Raised when target.env, scenario JSON, or CLI flags are invalid."""


def load_env(path_str: str) -> dict:
    if not path_str:
        raise ConfigError("Missing --target-env (e.g. --target-env config/target.env)")

    path = Path(path_str)
    if not path.is_file():
        path = LOCUST_ROOT / path_str
    if not path.is_file():
        raise ConfigError(f"Target env file not found: {path_str}")

    env = {}
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise ConfigError(f"{path}:{line_no}: expected KEY=VALUE")
        key, value = line.split("=", 1)
        key, value = key.strip(), value.strip().strip("'\"")
        if key not in ALLOWED_ENV_KEYS:
            raise ConfigError(f"{path}:{line_no}: unknown key '{key}'")
        env[key] = value

    missing = REQUIRED_ENV_KEYS - env.keys()
    if missing:
        raise ConfigError(f"{path}: missing required keys: {', '.join(sorted(missing))}")

    url = env["TARGET_URL"].rstrip("/")
    if not (url.startswith("http://") or url.startswith("https://")):
        raise ConfigError(f"{path}: TARGET_URL must start with http:// or https://")
    env["TARGET_URL"] = url

    ca = env.get("TARGET_TLS_CA", "")
    if ca and not Path(ca).is_file():
        raise ConfigError(f"{path}: TARGET_TLS_CA file not found: {ca}")

    for bool_key in ("TARGET_TLS_INSECURE", "TARGET_ALLOW_LOADTEST"):
        if bool_key in env and env[bool_key].lower() not in ("true", "false"):
            raise ConfigError(f"{path}: {bool_key} must be 'true' or 'false'")

    return env


def load_scenario(name_or_path: str) -> dict:
    if not name_or_path:
        raise ConfigError("Missing --scenario (e.g. --scenario smoke or path to JSON)")

    path = Path(name_or_path)
    if not path.is_file():
        path = SCENARIOS_DIR / (name_or_path if name_or_path.endswith(".json") else f"{name_or_path}.json")
    if not path.is_file():
        raise ConfigError(f"Scenario not found: {name_or_path}")

    try:
        scenario = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise ConfigError(f"Invalid JSON in {path}: {exc}") from exc

    mode = scenario.get("mode")
    if mode == "probe":
        schema = PROBE_SCHEMA
    elif mode == "exam":
        schema = EXAM_SCHEMA
    else:
        raise ConfigError(f"{path}: 'mode' must be 'probe' or 'exam'")

    try:
        validate(scenario, schema)
    except ValidationError as exc:
        raise ConfigError(f"{path}: {exc.message}") from exc

    return scenario


@events.init_command_line_parser.add_listener
def register_cli_options(parser):
    parser.add_argument("--scenario", type=str, default="", help="Scenario name or JSON path")
    parser.add_argument("--target-env", dest="target_env", type=str, default="", help="Path to target.env")
    parser.add_argument("--schedule", type=str, default="", help="Path to schedule.csv")
    parser.add_argument("--start-epoch", dest="start_epoch", type=float, default=0.0, help="UTC start epoch")
    parser.add_argument("--run-dir", dest="run_dir", type=str, default="", help="Output directory for run files")
