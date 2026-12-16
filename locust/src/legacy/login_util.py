# DEPRECATED: Legacy pre-V1 helper. Use locust/src/http_client.py instead.
import json

import gevent
from locust.exception import StopUser

config_schema = {
    "type": "object",
    "properties": {
        "hostname": {"type": "string", "pattern": "^https?://"},
        "username": {"type": "string"},
        "password": {"type": "string"},
        "increment_user_id": {"type": "boolean"},
        "booklet_name": {"type": "string"},
        "workspace": {"type": "string"},
        "resource_dir": {"type": "string"},
        "retries": {"type": "number"},
        "timeout": {"type": "number"},
        "file_service_mode": {"type": "boolean"},
        "navigation_unit_id": {"type": "string", "minLength": 1},
        "navigation_unit_alias": {"type": "string", "minLength": 1},
        "navigation_tls_ca": {"type": "string", "minLength": 1}
    },
    "required": ["hostname", "username", "password", "increment_user_id", "booklet_name", "workspace",
                 "resource_dir", "retries", "timeout", "file_service_mode"]
}

# Delays in seconds before each retry, as in the retry interceptor of the Testcenter frontend
FRONTEND_RETRY_DELAYS = [0.05, 0.5, 1, 2]
# The frontend does not repeat requests that failed with these status codes
NON_RETRYABLE_STATUS_CODES = (401, 403)


def get_retry_delay(attempt: int) -> float:
    return FRONTEND_RETRY_DELAYS[min(attempt, len(FRONTEND_RETRY_DELAYS) - 1)]


def get_failure_message(response) -> str:
    if response.status_code == 0:
        return f'No response: {response.error}'
    return f'HTTP {response.status_code}'


def send_request(user, method: str, path: str, name: str, retries: int, **kwargs):
    """
    Counts only 2xx responses as success and repeats failed requests up to `retries` times.
    Returns the successful response, or None if all attempts failed.
    """
    for attempt in range(retries + 1):
        with user.client.request(method, path, name=name, timeout=user.timeout, catch_response=True,
                                 **kwargs) as response:
            if 200 <= response.status_code < 300:
                response.success()
                return response
            response.failure(get_failure_message(response))
        if attempt == retries or response.status_code in NON_RETRYABLE_STATUS_CODES:
            return None
        gevent.sleep(get_retry_delay(attempt))


# Login and test start happen before the test runs, where the frontend does not repeat requests
def get_tokens(user, config) -> tuple[str, str]:
    username = config['username']
    if config['increment_user_id'] is True:
        username += str(user.id)

    data = json.dumps({'name': username, 'password': config['password']})
    response = send_request(user, 'PUT', '/api/session/login', 'putSessionLogin', 0, data=data)
    if response is None:
        raise StopUser()
    session = response.json()
    return session['token'], session['groupToken']


def put_test(user, headers, config) -> str:
    data = json.dumps({'bookletName': config['booklet_name']})
    response = send_request(user, 'PUT', '/api/test', '/api/test', 0, data=data, headers=headers)
    if response is None:
        raise StopUser()
    return response.content.decode('utf-8')


def get_test(user, headers, test_number, config) -> None:
    response = send_request(user, 'GET', f'/api/test/{test_number}', 'GetTest', config['retries'],
                            headers=headers)
    if response is None:
        raise StopUser()

