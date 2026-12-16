"""Unit tests for locust/src/http_client.py (V1.3)."""

import sys
from pathlib import Path
from types import SimpleNamespace

SRC_DIR = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC_DIR))

import http_client  # noqa: E402


class FakeResponse:
    def __init__(self, status_code=200, content=b"", json_data=None, error=None):
        self.status_code = status_code
        self.content = content
        self.text = content.decode("utf-8", errors="replace")
        self._json_data = json_data
        self.error = error
        self.marked_success = False
        self.failure_msg = None

    def json(self):
        if self._json_data is None:
            raise ValueError("not json")
        return self._json_data

    def success(self):
        self.marked_success = True

    def failure(self, msg):
        self.failure_msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class FakeClient:
    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = 0

    def request(self, *_args, **_kwargs):
        resp = self._responses[self.calls]
        self.calls += 1
        return resp


def test_html_login_page_masquerading_as_file_fails(monkeypatch):
    monkeypatch.setattr(http_client.gevent, "sleep", lambda _s: None)
    html_resp = FakeResponse(status_code=200, content=b"<!DOCTYPE html><html>Login</html>")
    user = SimpleNamespace(client=FakeClient([html_resp]), timeout=10)

    resp, retries_used = http_client.send_request(
        user, "GET", "/fs/file/g/ws/Resource/unit.voud", "file",
        retries=0, validator=http_client.make_file_validator(expected_bytes=50, allow_html=False),
    )
    assert resp is None
    assert retries_used == 0
    assert html_resp.failure_msg == "Expected file content, got HTML page"


def test_transient_503_then_200_counts_1_retry_and_0_fatal_failures(monkeypatch):
    monkeypatch.setattr(http_client.gevent, "sleep", lambda _s: None)
    r1 = FakeResponse(status_code=503)
    r2 = FakeResponse(status_code=200, content=b"ok")
    user = SimpleNamespace(client=FakeClient([r1, r2]), timeout=10)

    resp, retries_used = http_client.send_request(user, "GET", "/api/test/1", "GetTest", retries=4)
    assert resp is r2
    assert retries_used == 1
    assert r1.failure_msg is None  # transient retry not recorded as fatal failure
    assert r2.marked_success is True


def test_http_401_does_not_retry_and_fails_immediately(monkeypatch):
    monkeypatch.setattr(http_client.gevent, "sleep", lambda _s: None)
    r1 = FakeResponse(status_code=401)
    r2 = FakeResponse(status_code=200)
    user = SimpleNamespace(client=FakeClient([r1, r2]), timeout=10)

    resp, retries_used = http_client.send_request(user, "GET", "/api/test/1", "GetTest", retries=4)
    assert resp is None
    assert retries_used == 0
    assert user.client.calls == 1
    assert r1.failure_msg == "HTTP 401"


def test_secret_scrubbing_and_validators():
    assert http_client.scrub_secrets("err for tok123 and pw99", ["tok123", "pw99"]) == (
        "err for [REDACTED] and [REDACTED]"
    )
    assert http_client.validate_login_json(FakeResponse(json_data={"token": "a", "groupToken": "b"})) is None
    assert http_client.validate_login_json(FakeResponse(json_data={"token": "a"})) is not None
    assert http_client.validate_test_id(FakeResponse(content=b"42")) is None
    assert http_client.validate_test_id(FakeResponse(content=b"not-a-number")) is not None
