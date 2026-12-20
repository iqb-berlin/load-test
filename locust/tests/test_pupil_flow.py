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
        self.created_units: set[str] = set()

    def request(self, method, path, **kwargs):
        self.calls.append((method, path, kwargs.get("json")))
        if path == "/api/session/login":
            return FakeResponse(200, b'{"token":"tok1","groupToken":"grp1"}', {"token": "tok1", "groupToken": "grp1"})
        if path == "/api/test":
            return FakeResponse(200, b"123")
        if path.startswith("/fs/file/"):
            return FakeResponse(200, b"x" * 20)
        if method == "PATCH" and path.startswith("/api/test/123/unit/") and path.endswith("/state"):
            alias = path.split("/")[5]
            self.created_units.add(alias)
            return FakeResponse(200, b"ok")
        if method == "PUT" and path.startswith("/api/test/123/unit/") and path.endswith("/response"):
            alias = path.split("/")[5]
            if alias not in self.created_units:
                return FakeResponse(
                    404,
                    b"Unit response could not be saved because the unit does not exist (yet). Please try again.",
                )
            return FakeResponse(200, b"ok")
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
    assert res["retries"] == 0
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

    # Unit state creation must happen before first response save for every visited unit.
    for alias in ("u1_a", "u2_a"):
        state_idx = paths.index(("PATCH", f"/api/test/123/unit/{alias}/state"))
        resp_idx = paths.index(("PUT", f"/api/test/123/unit/{alias}/response"))
        assert state_idx < resp_idx

    # All response timestamps must be strictly increasing.
    response_ts = [body["timeStamp"] for m, p, body in client.calls if p.endswith("/response")]
    assert len(response_ts) >= 2
    assert response_ts == sorted(set(response_ts))


def test_early_failure_stops_background_loader(monkeypatch):
    real_sleep = pupil_flow.gevent.sleep
    fake_now = [1000.0]
    monkeypatch.setattr(pupil_flow.time, "time", lambda: fake_now[0])

    def fake_sleep(s):
        fake_now[0] += s
        real_sleep(0)

    monkeypatch.setattr(pupil_flow.gevent, "sleep", fake_sleep)

    class BlockingBgFailingRespClient(RecordingClient):
        def request(self, method, path, **kwargs):
            if method == "GET" and path in (
                "/api/test/123/unit/U2/alias/u2_a",
                "/api/test/123/unit/U3/alias/u3_a",
            ):
                self.calls.append((method, path, kwargs.get("json")))
                real_sleep(0.05)
                return FakeResponse(200, b"ok")
            if method == "PUT" and path.endswith("/response"):
                self.calls.append((method, path, kwargs.get("json")))
                return FakeResponse(500, b"internal server error")
            return super().request(method, path, **kwargs)

    client = BlockingBgFailingRespClient()
    user = SimpleNamespace(client=client, timeout=10)
    row = {
        "account": "lt_c001_p02", "password": "pw2", "role": "pupil",
        "class_id": "c001", "planned_login_s": "0.0", "user_seed": "99:lt_c001_p02",
    }
    scenario = {
        "booklet_name": "BOOKLET.SAMPLE-1", "loading_mode": "LAZY",
        "lock_test_on_termination": False, "retries": 0,
        "exam_duration_s": 30, "response_interval_s": 10,
    }
    target = {"TARGET_WORKSPACE": "ws_1"}
    manifest = {
        "spa_assets": ["/"],
        "units": [
            {"unit_id": "U1", "alias": "u1_a", "resources": [{"name": "u1.voud", "expected_bytes": 20}]},
            {"unit_id": "U2", "alias": "u2_a", "resources": [{"name": "u2.voud", "expected_bytes": 20}]},
            {"unit_id": "U3", "alias": "u3_a", "resources": [{"name": "u3.voud", "expected_bytes": 20}]},
        ],
    }

    res = pupil_flow.run_pupil(user, row, scenario, target, manifest, start_epoch=1000.0)
    assert res["status"] == "FAILED"
    assert "response save failed" in res["fatal_error"]
    assert res["logged_in_s"] != ""
    assert res["ready_s"] != ""
    assert res["all_resources_s"] == ""

    calls_at_return = len(client.calls)
    real_sleep(0.1)
    assert len(client.calls) == calls_at_return
    paths = [(m, p) for m, p, _ in client.calls]
    assert ("GET", "/api/test/123/unit/U3/alias/u3_a") not in paths


def test_slow_prelogin_http_does_not_inflate_login_lag(monkeypatch):
    fake_now = [1000.0]
    monkeypatch.setattr(pupil_flow.time, "time", lambda: fake_now[0])

    def fake_sleep(s):
        fake_now[0] += s

    monkeypatch.setattr(pupil_flow.gevent, "sleep", fake_sleep)

    class SlowPreloginClient(RecordingClient):
        def request(self, method, path, **kwargs):
            if path in ("/", "/api/system/config"):
                fake_now[0] += 2.5
            return super().request(method, path, **kwargs)

    client = SlowPreloginClient()
    user = SimpleNamespace(client=client, timeout=10)
    row = {
        "account": "lt_c001_p03", "password": "pw3", "role": "pupil",
        "class_id": "c001", "planned_login_s": "2.0", "user_seed": "7:lt_c001_p03",
    }
    scenario = {
        "booklet_name": "BOOKLET.SAMPLE-1", "loading_mode": "LAZY",
        "lock_test_on_termination": False, "retries": 0,
        "exam_duration_s": 10, "response_interval_s": 5,
    }
    target = {"TARGET_WORKSPACE": "ws_1"}
    manifest = {
        "units": [
            {"unit_id": "U1", "alias": "u1_a", "resources": [{"name": "u1.voud", "expected_bytes": 20}]},
        ],
    }

    res = pupil_flow.run_pupil(user, row, scenario, target, manifest, start_epoch=1000.0)
    assert res["status"] == "OK"
    planned = float(res["planned_login_s"])
    actual = float(res["actual_login_s"])
    ready = float(res["ready_s"])
    assert (actual - planned) < 0.05
    assert (ready - planned) >= 5.0

    paths = [(m, p) for m, p, _ in client.calls]
    assert ("GET", "/") in paths
    assert ("GET", "/index.html") not in paths


def test_htm_resource_allows_html_while_voud_rejects_html(monkeypatch):
    fake_now = [1000.0]
    monkeypatch.setattr(pupil_flow.time, "time", lambda: fake_now[0])
    monkeypatch.setattr(pupil_flow.gevent, "sleep", lambda s: fake_now.__setitem__(0, fake_now[0] + s))

    html_body = b"<!DOCTYPE html><html><body>Sample unit</body></html>"

    class HtmlResourceClient(RecordingClient):
        def request(self, method, path, **kwargs):
            if path.startswith("/fs/file/"):
                self.calls.append((method, path, kwargs.get("json")))
                return FakeResponse(200, html_body)
            return super().request(method, path, **kwargs)

    row = {
        "account": "lt_c001_p04", "password": "pw4", "role": "pupil",
        "class_id": "c001", "planned_login_s": "0.0", "user_seed": "11:lt_c001_p04",
    }
    scenario = {
        "booklet_name": "BOOKLET.SAMPLE-1", "loading_mode": "LAZY",
        "lock_test_on_termination": False, "retries": 0,
        "exam_duration_s": 10, "response_interval_s": 5,
    }
    target = {"TARGET_WORKSPACE": "ws_1"}

    # .HTM resource starting with <!DOCTYPE html> passes validation
    htm_manifest = {
        "spa_assets": ["/"],
        "units": [
            {"unit_id": "U1", "alias": "u1_a", "resources": [{"name": "SAMPLE_UNITCONTENTS.HTM", "expected_bytes": len(html_body)}]},
        ],
    }
    res_htm = pupil_flow.run_pupil(SimpleNamespace(client=HtmlResourceClient(), timeout=10), row, scenario, target, htm_manifest, start_epoch=1000.0)
    assert res_htm["status"] == "OK"

    # .voud resource starting with <!DOCTYPE html> still fails validation
    voud_manifest = {
        "spa_assets": ["/"],
        "units": [
            {"unit_id": "U1", "alias": "u1_a", "resources": [{"name": "unit1.voud", "expected_bytes": len(html_body)}]},
        ],
    }
    res_voud = pupil_flow.run_pupil(SimpleNamespace(client=HtmlResourceClient(), timeout=10), row, scenario, target, voud_manifest, start_epoch=1000.0)
    assert res_voud["status"] == "FAILED"
    assert "resource download failed (unit1.voud)" in res_voud["fatal_error"]


def test_milestone_timestamps_in_lazy_and_eager_modes(monkeypatch):
    real_sleep = pupil_flow.gevent.sleep
    fake_now = [1000.0]
    monkeypatch.setattr(pupil_flow.time, "time", lambda: fake_now[0])

    def fake_sleep(s):
        fake_now[0] += s
        real_sleep(0)

    monkeypatch.setattr(pupil_flow.gevent, "sleep", fake_sleep)

    class TimedClient(RecordingClient):
        def request(self, method, path, **kwargs):
            if path == "/api/session/login":
                fake_now[0] += 0.2
            elif path.endswith("/u1.voud"):
                fake_now[0] += 0.3
            elif path.endswith("/u2.voud"):
                fake_now[0] += 0.6
            elif path.endswith("/log"):
                fake_now[0] += 0.1
            return super().request(method, path, **kwargs)

    row = {
        "account": "lt_c001_p05", "password": "pw5", "role": "pupil",
        "class_id": "c001", "planned_login_s": "1.0", "user_seed": "5:lt_c001_p05",
    }
    target = {"TARGET_WORKSPACE": "ws_1"}
    manifest = {
        "spa_assets": ["/"],
        "units": [
            {"unit_id": "U1", "alias": "u1_a", "resources": [{"name": "u1.voud", "expected_bytes": 20}]},
            {"unit_id": "U2", "alias": "u2_a", "resources": [{"name": "u2.voud", "expected_bytes": 20}]},
        ],
    }

    # LAZY mode: Unit 2 loads asynchronously after ready_s -> logged_in_s < ready_s < all_resources_s < finish_s
    lazy_scenario = {
        "booklet_name": "BOOKLET.SAMPLE-1", "loading_mode": "LAZY",
        "lock_test_on_termination": False, "retries": 0,
        "exam_duration_s": 20, "response_interval_s": 5,
    }
    res_lazy = pupil_flow.run_pupil(SimpleNamespace(client=TimedClient(), timeout=10), row, lazy_scenario, target, manifest, start_epoch=1000.0)
    assert res_lazy["status"] == "OK"
    assert float(res_lazy["actual_login_s"]) < float(res_lazy["logged_in_s"])
    assert float(res_lazy["logged_in_s"]) < float(res_lazy["ready_s"])
    assert float(res_lazy["ready_s"]) < float(res_lazy["all_resources_s"])
    assert float(res_lazy["all_resources_s"]) < float(res_lazy["finish_s"])

    # EAGER mode: all units load synchronously before ready_s -> logged_in_s < all_resources_s < ready_s < finish_s
    fake_now[0] = 1000.0
    eager_scenario = dict(lazy_scenario, loading_mode="EAGER")
    res_eager = pupil_flow.run_pupil(SimpleNamespace(client=TimedClient(), timeout=10), row, eager_scenario, target, manifest, start_epoch=1000.0)
    assert res_eager["status"] == "OK"
    assert float(res_eager["actual_login_s"]) < float(res_eager["logged_in_s"])
    assert float(res_eager["logged_in_s"]) < float(res_eager["all_resources_s"])
    assert float(res_eager["all_resources_s"]) < float(res_eager["ready_s"])
    assert float(res_eager["ready_s"]) < float(res_eager["finish_s"])


def test_failed_login_and_interrupted_bg_leave_unreached_milestones_empty(monkeypatch):
    real_sleep = pupil_flow.gevent.sleep
    fake_now = [1000.0]
    monkeypatch.setattr(pupil_flow.time, "time", lambda: fake_now[0])
    monkeypatch.setattr(pupil_flow.gevent, "sleep", lambda s: (fake_now.__setitem__(0, fake_now[0] + s), real_sleep(0)))

    class FailingLoginClient(RecordingClient):
        def request(self, method, path, **kwargs):
            if path == "/api/session/login":
                return FakeResponse(401, b"unauthorized")
            return super().request(method, path, **kwargs)

    row = {
        "account": "lt_c001_p06", "password": "pw6", "role": "pupil",
        "class_id": "c001", "planned_login_s": "0.0", "user_seed": "6:lt_c001_p06",
    }
    scenario = {
        "booklet_name": "BOOKLET.SAMPLE-1", "loading_mode": "LAZY",
        "lock_test_on_termination": False, "retries": 0,
        "exam_duration_s": 10, "response_interval_s": 5,
    }
    target = {"TARGET_WORKSPACE": "ws_1"}
    manifest = {
        "spa_assets": ["/"],
        "units": [
            {"unit_id": "U1", "alias": "u1_a", "resources": [{"name": "u1.voud", "expected_bytes": 20}]},
            {"unit_id": "U2", "alias": "u2_a", "resources": [{"name": "u2.voud", "expected_bytes": 20}]},
        ],
    }

    res = pupil_flow.run_pupil(SimpleNamespace(client=FailingLoginClient(), timeout=10), row, scenario, target, manifest, start_epoch=1000.0)
    assert res["status"] == "FAILED"
    assert res["logged_in_s"] == ""
    assert res["ready_s"] == ""
    assert res["all_resources_s"] == ""
