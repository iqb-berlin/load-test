"""Realistic V1 HTTP-only pupil exam lifecycle (Testcenter cc91748)."""

import hashlib
import json
import random
import time
import gevent

import http_client

PUPIL_CSV_FIELDS = [
    "account", "role", "class_id", "planned_login_s", "actual_login_s",
    "logged_in_s", "ready_s", "all_resources_s", "finish_s", "status",
    "retries", "fatal_error", "missed_actions", "last_unit",
    "last_edit_seq", "last_answer_hash",
]


class _Clock:
    """Guarantees strictly increasing millisecond timestamps per pupil."""

    def __init__(self) -> None:
        self._last_ms = 0

    def now_ms(self) -> int:
        ms = time.time_ns() // 1_000_000
        if ms <= self._last_ms:
            ms = self._last_ms + 1
        self._last_ms = ms
        return ms


def _load_unit(user, headers, group_token, workspace, test_id, unit, retries, secrets):
    """Fetch one unit XML and all its resource files. Returns (ok, retries_used, err)."""
    total_retries = 0
    uid = unit["unit_id"]
    alias = unit["alias"]

    resp, r = http_client.send_request(
        user, "GET", f"/api/test/{test_id}/unit/{uid}/alias/{alias}",
        name="GET /api/test/:id/unit/:uid/alias/:alias",
        retries=retries, headers=headers, secrets=secrets,
    )
    total_retries += r
    if resp is None:
        return False, total_retries, f"unit load failed ({alias})"

    for res in unit.get("resources", []):
        fname = res["name"]
        allow_html = fname.lower().endswith((".html", ".htm"))
        validator = http_client.make_file_validator(
            expected_bytes=int(res.get("expected_bytes", 0)),
            allow_html=allow_html,
        )
        resp, r = http_client.send_request(
            user, "GET", f"/fs/file/{group_token}/{workspace}/Resource/{fname}",
            name="GET /fs/file/Resource",
            retries=retries, headers=headers, validator=validator, secrets=secrets,
        )
        total_retries += r
        if resp is None:
            return False, total_retries, f"resource download failed ({fname})"

    return True, total_retries, ""


def _background_load_units(
    user, headers, group_token, workspace, test_id, units, retries, secrets, bg_state, base_epoch: float
):
    """Sequential background download matching Testcenter's concatMap in LAZY mode."""
    for unit in units:
        ok, r, err = _load_unit(user, headers, group_token, workspace, test_id, unit, retries, secrets)
        bg_state["retries"] += r
        if not ok:
            bg_state["error"] = err
            return
    bg_state["all_resources_s"] = f"{max(0.0, time.time() - base_epoch):.3f}"


def _make_answer_payload(account: str, unit_id: str, alias: str, edit_seq: int, ts_ms: int) -> tuple[dict, str]:
    answer_val = f"{account}|{alias}|seq={edit_seq}"
    answers_json = json.dumps([{"id": "loadtest-field", "status": "VALUE_CHANGED", "value": answer_val}])
    payload = {
        "dataParts": {"answers": answers_json},
        "originalUnitId": unit_id,
        "responseType": "iqb-standard@1.3",
        "timeStamp": ts_ms,
    }
    digest = hashlib.sha256(answer_val.encode("utf-8")).hexdigest()[:16]
    return payload, digest


def run_pupil(user, row: dict, scenario: dict, target: dict, manifest: dict, start_epoch: float) -> dict:
    """Execute one pupil's full HTTP exam journey and return a summary dict for pupils.csv."""
    account = row["account"]
    password = row["password"]
    planned_login_s = float(row["planned_login_s"])
    rng = random.Random(row["user_seed"])
    clock = _Clock()

    retries = int(scenario["retries"])
    workspace = target["TARGET_WORKSPACE"]
    booklet_name = scenario["booklet_name"]
    loading_mode = scenario.get("loading_mode", "LAZY")
    units = manifest.get("units", [])

    result = {
        "account": account,
        "role": row.get("role", "pupil"),
        "class_id": row["class_id"],
        "planned_login_s": f"{planned_login_s:.3f}",
        "actual_login_s": "",
        "logged_in_s": "",
        "ready_s": "",
        "all_resources_s": "",
        "finish_s": "",
        "status": "FAILED",
        "retries": 0,
        "fatal_error": "",
        "missed_actions": 0,
        "last_unit": "",
        "last_edit_seq": 0,
        "last_answer_hash": "",
    }
    secrets = [password] if password else []
    bg_greenlet = None
    bg_state = {"retries": 0, "error": "", "all_resources_s": ""}

    def fail(msg: str) -> dict:
        if bg_greenlet is not None and not bg_greenlet.ready():
            bg_greenlet.kill(block=True)
        if bg_state["all_resources_s"] and not result["all_resources_s"]:
            result["all_resources_s"] = bg_state["all_resources_s"]
        result["retries"] += bg_state["retries"]
        bg_state["retries"] = 0
        result["fatal_error"] = http_client.scrub_secrets(msg, secrets)
        result["finish_s"] = f"{max(0.0, time.time() - base_epoch):.3f}"
        return result

    base_epoch = start_epoch if start_epoch > 0 else time.time()
    wait_s = (base_epoch + planned_login_s) - time.time()
    if wait_s > 0:
        gevent.sleep(wait_s)

    result["actual_login_s"] = f"{max(0.0, time.time() - base_epoch):.3f}"

    # 1. App shell & system config
    for spa_path in manifest.get("spa_assets", ["/"]):
        resp, r = http_client.send_request(user, "GET", spa_path, name=f"GET {spa_path}", retries=retries, secrets=secrets)
        result["retries"] += r
        if resp is None:
            return fail(f"SPA load failed ({spa_path})")

    for cfg_path in ("/api/system/config", "/api/sys-check-mode"):
        resp, r = http_client.send_request(user, "GET", cfg_path, name=f"GET {cfg_path}", retries=retries, secrets=secrets)
        result["retries"] += r
        if resp is None:
            return fail(f"Config fetch failed ({cfg_path})")

    # 2. Login (0 retries, matching Testcenter frontend)
    resp, _ = http_client.send_request(
        user, "PUT", "/api/session/login", name="PUT /api/session/login",
        retries=0, json={"name": account, "password": password},
        validator=http_client.validate_login_json, secrets=secrets,
    )
    if resp is None:
        return fail("login failed")

    result["logged_in_s"] = f"{max(0.0, time.time() - base_epoch):.3f}"
    session = resp.json()
    token = session["token"]
    group_token = session["groupToken"]
    secrets.extend([token, group_token])
    headers = {"AuthToken": token}

    # 3. Start test (PUT /api/test has 0 retries; GET /api/test/:id has retries)
    resp, _ = http_client.send_request(
        user, "PUT", "/api/test", name="PUT /api/test",
        retries=0, headers=headers, json={"bookletName": booklet_name},
        validator=http_client.validate_test_id, secrets=secrets,
    )
    if resp is None:
        return fail("PUT /api/test failed")
    test_id = resp.text.strip()

    resp, r = http_client.send_request(
        user, "GET", f"/api/test/{test_id}", name="GET /api/test/:id",
        retries=retries, headers=headers, secrets=secrets,
    )
    result["retries"] += r
    if resp is None:
        return fail("GET /api/test/:id failed")

    # 4. Load units (Unit 1 first in LAZY mode, or all units in EAGER mode)
    if units:
        preload = units if loading_mode == "EAGER" else units[:1]
        for unit in preload:
            ok, r, err = _load_unit(user, headers, group_token, workspace, test_id, unit, retries, secrets)
            result["retries"] += r
            if not ok:
                return fail(err)

        if loading_mode == "LAZY" and len(units) > 1:
            bg_greenlet = gevent.spawn(
                _background_load_units,
                user, headers, group_token, workspace, test_id, units[1:], retries, secrets, bg_state, base_epoch,
            )
        else:
            result["all_resources_s"] = f"{max(0.0, time.time() - base_epoch):.3f}"
    else:
        result["all_resources_s"] = f"{max(0.0, time.time() - base_epoch):.3f}"

    # Initial test state + log -> marks "Time to Booklet Ready"
    resp, r = http_client.send_request(
        user, "PATCH", f"/api/test/{test_id}/state", name="PATCH /api/test/:id/state",
        retries=retries, headers=headers,
        json=[{"key": "CONTROLLER", "content": "RUNNING", "timeStamp": clock.now_ms()}],
        secrets=secrets,
    )
    result["retries"] += r
    if resp is None:
        return fail("initial test state failed")

    resp, r = http_client.send_request(
        user, "PUT", f"/api/test/{test_id}/log", name="PUT /api/test/:id/log",
        retries=retries, headers=headers,
        json=[{"key": "LOADCOMPLETE", "content": "", "timeStamp": clock.now_ms()}],
        secrets=secrets,
    )
    result["retries"] += r
    if resp is None:
        return fail("initial test log failed")

    ready_epoch = time.time()
    result["ready_s"] = f"{max(0.0, ready_epoch - base_epoch):.3f}"

    # 5. Work through booklet with fixed-clock schedule (no catch-up bursts)
    exam_duration_s = float(scenario["exam_duration_s"])
    save_interval_s = max(5.0, float(scenario["response_interval_s"]))
    exam_end = ready_epoch + exam_duration_s
    edit_seq = 0
    unit_count = max(1, len(units))
    per_unit_s = exam_duration_s / unit_count

    # Schedule fixed action times across the exam duration.
    next_action = ready_epoch + rng.uniform(save_interval_s * 0.5, save_interval_s)
    current_unit_idx = -1

    while units and next_action <= exam_end:
        now = time.time()
        if next_action > now:
            gevent.sleep(next_action - now)
        else:
            # Overdue rule: skip missed slots without bursting, emit one current update.
            overdue = now - next_action
            skipped = int(overdue // save_interval_s)
            if skipped > 0:
                result["missed_actions"] += skipped
                next_action += skipped * save_interval_s

        elapsed = max(0.0, time.time() - ready_epoch)
        unit_idx = min(unit_count - 1, int(elapsed / per_unit_s)) if per_unit_s > 0 else 0
        unit = units[unit_idx]
        uid, alias = unit["unit_id"], unit["alias"]

        unit_entered_this_tick = False
        if unit_idx != current_unit_idx:
            current_unit_idx = unit_idx
            resp, r = http_client.send_request(
                user, "PATCH", f"/api/test/{test_id}/unit/{alias}/state",
                name="PATCH /api/test/:id/unit/:alias/state",
                retries=retries, headers=headers,
                json={"newState": [{"key": "PLAYER", "content": "RUNNING", "timeStamp": clock.now_ms()}], "originalUnitId": uid},
                secrets=secrets,
            )
            result["retries"] += r
            if resp is None:
                return fail(f"unit state failed ({alias})")

            resp, r = http_client.send_request(
                user, "PATCH", f"/api/test/{test_id}/state", name="PATCH /api/test/:id/state",
                retries=retries, headers=headers,
                json=[{"key": "CURRENT_UNIT_ID", "content": alias, "timeStamp": clock.now_ms()}],
                secrets=secrets,
            )
            result["retries"] += r
            if resp is None:
                return fail(f"unit navigation state failed ({alias})")
            unit_entered_this_tick = True

        edit_seq += 1
        payload, digest = _make_answer_payload(account, uid, alias, edit_seq, clock.now_ms())
        resp, r = http_client.send_request(
            user, "PUT", f"/api/test/{test_id}/unit/{alias}/response",
            name="PUT /api/test/:id/unit/:alias/response",
            retries=retries, headers=headers, json=payload, secrets=secrets,
        )
        result["retries"] += r
        if resp is None:
            return fail(f"response save failed ({alias}, seq={edit_seq})")

        result["last_unit"] = alias
        result["last_edit_seq"] = edit_seq
        result["last_answer_hash"] = digest

        if not unit_entered_this_tick:
            resp, r = http_client.send_request(
                user, "PATCH", f"/api/test/{test_id}/unit/{alias}/state",
                name="PATCH /api/test/:id/unit/:alias/state",
                retries=retries, headers=headers,
                json={"newState": [{"key": "PLAYER", "content": "RUNNING", "timeStamp": clock.now_ms()}], "originalUnitId": uid},
                secrets=secrets,
            )
            result["retries"] += r
            if resp is None:
                return fail(f"unit state failed ({alias})")

        next_action += save_interval_s

    if bg_greenlet is not None:
        bg_greenlet.join()
        result["retries"] += bg_state["retries"]
        bg_state["retries"] = 0
        if bg_state["all_resources_s"]:
            result["all_resources_s"] = bg_state["all_resources_s"]
        if bg_state["error"]:
            return fail(f"background {bg_state['error']}")

    # 6. Finish: optional lock (OFF by default) + logout (DELETE /api/session)
    if scenario.get("lock_test_on_termination", False):
        resp, r = http_client.send_request(
            user, "PATCH", f"/api/test/{test_id}/lock", name="PATCH /api/test/:id/lock",
            retries=retries, headers=headers,
            json={"timeStamp": clock.now_ms(), "message": "end"}, secrets=secrets,
        )
        result["retries"] += r
        if resp is None:
            return fail("test lock failed")

    resp, r = http_client.send_request(
        user, "DELETE", "/api/session", name="DELETE /api/session",
        retries=retries, headers=headers, secrets=secrets,
    )
    result["retries"] += r
    if resp is None:
        return fail("logout failed")

    result["status"] = "OK"
    result["finish_s"] = f"{max(0.0, time.time() - base_epoch):.3f}"
    return result
