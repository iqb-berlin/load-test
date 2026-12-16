"""Basic unit tests for config_loader.py."""

import json
import sys
from pathlib import Path
import pytest

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC_DIR))

import config_loader  # noqa: E402


def test_builtin_scenarios_load():
    probe = config_loader.load_scenario("probe")
    smoke = config_loader.load_scenario("smoke")
    assert probe["mode"] == "probe"
    assert smoke["mode"] == "exam"
    assert smoke["test_state_interval_s"] == 1


def test_unknown_key_in_scenario_fails(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"name": "x", "mode": "probe", "typo_key": 1}), encoding="utf-8")
    with pytest.raises(config_loader.ConfigError):
        config_loader.load_scenario(str(bad))


def test_response_interval_below_5s_fails(tmp_path):
    smoke = config_loader.load_scenario("smoke")
    smoke["response_interval_s"] = 2
    bad = tmp_path / "fast.json"
    bad.write_text(json.dumps(smoke), encoding="utf-8")
    with pytest.raises(config_loader.ConfigError):
        config_loader.load_scenario(str(bad))


def test_load_env_valid_and_invalid(tmp_path):
    good = tmp_path / "good.env"
    good.write_text("TARGET_URL=https://tc.example.invalid/\nTARGET_WORKSPACE=ws_1\n", encoding="utf-8")
    env = config_loader.load_env(str(good))
    assert env["TARGET_URL"] == "https://tc.example.invalid"
    assert env["TARGET_WORKSPACE"] == "ws_1"

    bad = tmp_path / "bad.env"
    bad.write_text("TARGET_URL=https://tc.example.invalid\nUNKNOWN_KEY=1\n", encoding="utf-8")
    with pytest.raises(config_loader.ConfigError, match="unknown key"):
        config_loader.load_env(str(bad))
