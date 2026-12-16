"""Hardened HTTP helper for FastHttpUser (TLS, Testcenter retry curve, payload checks)."""

import gevent
import gevent.ssl

# Matches Testcenter frontend retry.interceptor.ts
RETRY_DELAYS = [0.05, 0.5, 1.0, 2.0]
NON_RETRYABLE_STATUS_CODES = (401, 403)


def make_ssl_context_factory(ca_path: str = ""):
    """Return an ssl_context_factory for FastHttpUser (use with insecure = False)."""
    cafile = ca_path.strip() or None

    def _factory():
        return gevent.ssl.create_default_context(cafile=cafile)

    return _factory


def scrub_secrets(text: str, secrets: list[str] | None = None) -> str:
    """Replace any token/password values in error strings with [REDACTED]."""
    if not secrets:
        return text
    cleaned = text
    for secret in secrets:
        if secret:
            cleaned = cleaned.replace(secret, "[REDACTED]")
    return cleaned


def validate_login_json(response) -> str | None:
    try:
        data = response.json()
    except Exception:
        return "Login response is not valid JSON"
    if not isinstance(data, dict) or not data.get("token") or not data.get("groupToken"):
        return "Login JSON missing 'token' or 'groupToken'"
    return None


def validate_test_id(response) -> str | None:
    body = (response.text or "").strip()
    if not body.isdigit():
        return f"Expected numeric testId, got {body[:40]!r}"
    return None


def make_file_validator(expected_bytes: int = 0, allow_html: bool = False):
    """Validate a downloaded file is non-empty, not an HTML redirect, and matches expected size."""

    def _validate(response) -> str | None:
        content = response.content or b""
        if len(content) == 0:
            return "Downloaded file is empty (0 bytes)"
        if not allow_html:
            head = content[:200].lstrip().lower()
            if head.startswith(b"<!doctype html") or head.startswith(b"<html"):
                return "Expected file content, got HTML page"
        if expected_bytes > 0 and len(content) != expected_bytes:
            return f"Size mismatch: expected {expected_bytes} bytes, got {len(content)}"
        return None

    return _validate


def _status_error(response) -> str:
    if response.status_code == 0:
        return f"No response: {response.error}"
    return f"HTTP {response.status_code}"


def send_request(
    user,
    method: str,
    path: str,
    name: str,
    retries: int = 4,
    validator=None,
    secrets: list[str] | None = None,
    **kwargs,
) -> tuple[object | None, int]:
    """Send an HTTP request with Testcenter's retry curve and optional response validation.

    Returns (response_or_None, retries_used).
    Transient retried attempts are NOT marked as Locust failures; only the final
    attempt is marked failed once retries are exhausted (or on 401/403).
    """
    timeout = getattr(user, "timeout", 60)

    for attempt in range(retries + 1):
        with user.client.request(
            method,
            path,
            name=name,
            timeout=timeout,
            catch_response=True,
            **kwargs,
        ) as response:
            err = None
            if not (200 <= response.status_code < 300):
                err = _status_error(response)
            elif validator is not None:
                err = validator(response)

            if err is None:
                response.success()
                return response, attempt

            will_retry = attempt < retries and response.status_code not in NON_RETRYABLE_STATUS_CODES
            if will_retry:
                # Don't pollute fatal failure counts with transient retried attempts.
                response.success()
            else:
                response.failure(scrub_secrets(err, secrets))
                return None, attempt

        delay = RETRY_DELAYS[min(attempt, len(RETRY_DELAYS) - 1)]
        gevent.sleep(delay)

    return None, retries
