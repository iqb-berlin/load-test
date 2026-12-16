"""Unit tests for locust/src/pupil_flow.py (V1.5)."""

import sys
from pathlib import Path
from types import SimpleNamespace

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC_DIR))

import pupil_flow  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, content=b"ok", json_data=None):
        self.status_code = status_code
        self.content = content
        self.text = content.decode("utf-8", errors="replace")
        self._json_data = json_data
        self.error = None

    def json(self):
        return self._json_data

    def success(self):
        pass

    def failure(self, _msg):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class RecordingClient:
    def __init__(self):
        self.calls = []

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs.get("json")))
        if path == "/api/session/login":
            return FakeResponse(200, b'{"token":"tok1","groupToken":"grp1"}', {"token": "tok1", "groupToken": "grp1"})
        if path == "/api/test":
            return FakeResponse(200, b"123")
        if path.startswith("/fs/file/"):
            return FakeResponse(200, b"x" * 20)
        return FakeResponse(200, b"ok")


def test_run_pupil_full_lazy_journey(monkeypatch):
    # Speed up gevent.sleep so the test finishes in milliseconds.
    fake_now = [1000.0]
    monkeypatch.setattr(pupil_flow.time, "time", lambda: fake_now[0])

    def fake_sleep(s):
        fake_now[0] += s

    monkeypatch.setattr(pupil_flow.gevent, "sleep", fake_sleep)

    client = RecordingClient()
    user = SimpleNamespace(client=client, timeout=10)
    row = {
        "account": "lt_c001_p01", "password": "pw1", "role": "pupil",
        "class_id": "c001", "planned_login_s": "0.0", "user_seed": "42:lt_c001_p01",
    }
    scenario = {
        "booklet_name": "BOOKLET.SAMPLE-1", "loading_mode": "LAZY",
        "lock_test_on_termination": False, "retries": 2,
        "exam_duration_s": 30, "response_interval_s": 10,
    }
    target = {"TARGET_WORKSPACE": "ws_1"}
    manifest = {
        "spa_assets": ["/", "/index.html"],
        "units": [
            {"unit_id": "U1", "alias": "u1_a", "resources": [{"name": "u1.voud", "expected_bytes": 20}]},
            {"unit_id": "U2", "alias": "u2_a", "resources": [{"name": "u2.voud", "expected_bytes": 20}]},
        ],
    }

    res = pupil_flow.run_pupil(user, row, scenario, target, manifest, start_epoch=1000.0)
    assert res["status"] == "OK"
    assert res["fatal_error"] == ""
    assert res["last_edit_seq"] >= 2
    assert res["last_answer_hash"] != ""

    paths = [(m, p) for m, p, _ in client.calls]
    assert ("PUT", "/api/session/login") in paths
    assert ("PUT", "/api/test") in paths
    assert ("GET", "/api/test/123/unit/U1/alias/u1_a") in paths
    assert ("GET", "/api/test/123/unit/U2/alias/u2_a") in paths
    assert ("GET", "/fs/file/grp1/ws_1/Resource/u1.voud") in paths
    assert ("DELETE", "/api/session") in paths
    # lock_test_on_termination is False by default
    assert ("PATCH", "/api/test/123/lock") not in paths

    # All response timestamps must be strictly increasing.
    response_ts = [body["timeStamp"] for m, p, body in client.calls if p.endswith("/response")]
    assert len(response_ts) >= 2
    assert response_ts == sorted(set(response_ts))
