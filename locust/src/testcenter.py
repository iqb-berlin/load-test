"""Requests to the Testcenter that the user classes in locustfile.py share."""
import itertools
import json
import logging
import time
from collections.abc import Callable
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urljoin
from xml.etree import ElementTree

import gevent
from locust import events
from locust.exception import StopUser
from locust.runners import WorkerRunner

import settings  # noqa: F401 - registers the options of the test scripts

logger = logging.getLogger(__name__)
user_numbers = itertools.count(1)

ANSWERS_FILE = Path('confirmed-answers.jsonl')

# Delays in seconds before each retry, as in the retry interceptor of the Testcenter frontend
FRONTEND_RETRY_DELAYS = [0.05, 0.5, 1, 2]
# The frontend does not repeat requests that failed with these status codes
NON_RETRYABLE_STATUS_CODES = (401, 403)

# A check gets a response with a 2xx status and returns a failure message, or None if the response is fine.
# Responses are typed Any because HttpUser and FastHttpUser return different classes without a common base.
Check = Callable[[Any], str | None]


def now_ms() -> int:
    return time.time_ns() // 1_000_000


def get_retry_delay(attempt: int) -> float:
    return FRONTEND_RETRY_DELAYS[min(attempt, len(FRONTEND_RETRY_DELAYS) - 1)]


def get_failure_message(response: Any, check: Check | None) -> str | None:
    if response.status_code == 0:
        return f'No response: {response.error}'
    if not 200 <= response.status_code < 300:
        return f'HTTP {response.status_code}'
    return check(response) if check else None


def check_file(path: str) -> Check:
    """
    Returns a check for downloaded files: they must not be empty, and only HTML files may be an HTML page.
    A misconfigured server or proxy may answer with an error page and status 200 instead.
    """
    is_html = path.split('?')[0].lower().endswith(('.htm', '.html'))

    def check(response: Any) -> str | None:
        content = response.content or b''
        if not content:
            return 'Empty file'
        if not is_html and content[:100].lstrip().lower().startswith((b'<!doctype html', b'<html')):
            return 'HTML page instead of the file'
        return None
    return check


def send_request(user, method: str, path: str, name: str, retries: int, check: Check | None = None, **kwargs):
    """
    Counts only 2xx responses that pass `check` as success and repeats failed requests up to `retries` times.
    Repeated attempts are reported under the name with ' (retry)' appended.
    Returns the successful response, or None if all attempts failed.
    """
    for attempt in range(retries + 1):
        attempt_name = f'{name} (retry)' if attempt else name
        with user.client.request(method, path, name=attempt_name, timeout=user.timeout, catch_response=True,
                                 **kwargs) as response:
            failure = get_failure_message(response, check)
            if failure is None:
                response.success()
                return response
            response.failure(failure)
        if attempt == retries or response.status_code in NON_RETRYABLE_STATUS_CODES:
            return None
        gevent.sleep(get_retry_delay(attempt))


# The frontend repeats failed requests only on its test page (route /t, see retry.interceptor.ts).
# The app, login and test start are loaded before that page opens, so these requests are sent only once.


class AppFileParser(HTMLParser):
    """Collects the files that index.html references: scripts, styles, icons and the manifest."""

    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        url = attrs.get('src') if tag == 'script' else attrs.get('href') if tag == 'link' else None
        if url and '://' not in url:
            self.paths.append(urljoin('/', url))


def load_app(user):
    """
    Loads the frontend like a browser opening the Testcenter: index.html, the files it references and the
    configuration that app.component.ts requests. Files the app loads lazily later on are not included.
    """
    response = send_request(user, 'GET', '/', 'App: index.html', 0, check_file('index.html'))
    if response is None:
        raise StopUser()
    parser = AppFileParser()
    parser.feed(response.text)
    for path in parser.paths:
        send_request(user, 'GET', path, f'App: {path}', 0, check_file(path))
    send_request(user, 'GET', '/api/system/config', 'getSystemConfig', 0)
    send_request(user, 'GET', '/api/sys-check-mode', 'getSysCheckMode', 0)


@events.test_start.add_listener
def reset_user_numbers(**_kwargs):
    """Starts with the first account again when the web UI starts another run in the same process."""
    global user_numbers
    user_numbers = itertools.count(1)


def get_next_username(environment) -> str:
    """
    Returns the next numbered account: the username setting with a number appended, starting from 1.
    With several worker processes each worker counts for itself, so they take turns: with 4 workers, the first
    uses 1, 5, 9, ... and the second 2, 6, 10, ...
    """
    options = environment.parsed_options
    runner = environment.runner
    number = next(user_numbers)
    if isinstance(runner, WorkerRunner):
        worker_count = options.processes or options.expect_workers
        if not worker_count or runner.worker_index >= worker_count:
            logger.error('Set the worker count to match the workers, so that every user gets its own account.')
            raise StopUser()
        number = (number - 1) * worker_count + runner.worker_index + 1
    return f'{options.username}{number}'


def get_tokens(user, options) -> tuple[str, str]:
    data = json.dumps({'name': user.username, 'password': options.password})
    response = send_request(user, 'PUT', '/api/session/login', 'putSessionLogin', 0, data=data)
    if response is None:
        raise StopUser()
    session = response.json()
    user.group_label = session['groupLabel']
    return session['token'], session['groupToken']


def put_test(user, headers, options) -> str:
    data = json.dumps({'bookletName': options.booklet_name})
    response = send_request(user, 'PUT', '/api/test', '/api/test', 0, data=data, headers=headers)
    if response is None:
        raise StopUser()
    return response.content.decode('utf-8')


def get_test(user, headers, test_number, options) -> dict:
    response = send_request(user, 'GET', f'/api/test/{test_number}', 'GetTest', options.retries,
                            headers=headers)
    if response is None:
        raise StopUser()
    return response.json()


def get_units(booklet_xml: str) -> list[tuple[str, str]]:
    """Returns the units of a booklet in order as (id, alias), including the units inside testlets."""
    units = ElementTree.fromstring(booklet_xml).iter('Unit')
    return [(unit.attrib['id'], unit.get('alias', unit.attrib['id'])) for unit in units]


def load_test_content(user, headers, group_token, test_number, test_data, units):
    """
    Loads the units, players and unit files of a started test in the order of the Testcenter frontend
    (test-loader.service.ts): first unit data and players unit by unit, then coding schemes and definitions.
    Then reports that loading is complete, as the frontend does.
    """
    retries = user.environment.parsed_options.retries
    file_path = f"/fs/file/{group_token}/ws_{test_data['workspaceId']}/"
    players = set()
    queue = []
    for unit_id, alias in units:
        files = test_data['resources'][unit_id.upper()]
        definition = files.get('isDefinedBy', [])[:1]
        queue += files.get('usesScheme', [])[:1] + definition

        # On the first start, the definition file holds everything the unit data would provide
        if not (test_data['firstStart'] and definition):
            send_request(user, 'GET', f'/api/test/{test_number}/unit/{unit_id}/alias/{alias}',
                         f'Unit: {unit_id}', retries, headers=headers)
        player = files['usesPlayer'][0]
        if player not in players:
            players.add(player)
            send_request(user, 'GET', file_path + player, f'File: {player}', retries, check_file(player))

    for file in queue:
        send_request(user, 'GET', file_path + file, f'File: {file}', retries, check_file(file))

    send_request(user, 'PUT', f'/api/test/{test_number}/log', 'putTestLog', retries, headers=headers,
                 json=[{'key': 'LOADCOMPLETE', 'content': '', 'timeStamp': now_ms()}])


def start_test(user) -> tuple[dict, str, list[tuple[str, str]]]:
    """
    Opens the app, logs in, starts the booklet, loads its content and sets the test running, like a test taker
    starting a test. Returns the headers for further requests, the test number and the units of the booklet.
    Reports the whole time a test taker waits until the test runs as 'Test start (total)'.
    """
    started = time.perf_counter()
    try:
        result = run_test_start(user)
    except Exception:
        report_test_start(user, started, failed=True)
        raise
    report_test_start(user, started, failed=False)
    return result


def run_test_start(user) -> tuple[dict, str, list[tuple[str, str]]]:
    options = user.environment.parsed_options
    load_app(user)
    token, group_token = get_tokens(user, options)
    headers = {'AuthToken': token}
    test_number = put_test(user, headers, options)
    test_data = get_test(user, headers, test_number, options)
    user.workspace_id = test_data['workspaceId']
    units = get_units(test_data['xml'])
    load_test_content(user, headers, group_token, test_number, test_data, units)
    send_request(user, 'PATCH', f'/api/test/{test_number}/state', 'patchTestState', options.retries,
                 headers=headers, json=[{'key': 'CONTROLLER', 'content': 'RUNNING', 'timeStamp': now_ms()}])
    return headers, test_number, units


def report_test_start(user, started: float, failed: bool):
    """Reports the test start to Locust like a request, so it gets its own row in the statistics."""
    user.environment.events.request.fire(
        request_type='START', name='Test start (total)', response_time=(time.perf_counter() - started) * 1000,
        response_length=0, exception=Exception('Test start did not finish') if failed else None, context={}
    )


@events.test_start.add_listener
def delete_confirmed_answers(environment, **_kwargs):
    """Deletes the file of the last run. With several processes the master does this before the workers start."""
    if not isinstance(environment.runner, WorkerRunner):
        ANSWERS_FILE.unlink(missing_ok=True)


def write_confirmed_answers(user):
    """
    Adds a line with the last answer per unit that the Testcenter confirmed, for scripts/check_answers.py.
    All processes add to the same file.
    """
    if not user.confirmed_answers:
        return
    line = json.dumps({'host': user.host, 'workspaceId': user.workspace_id, 'groupLabel': user.group_label,
                       'username': user.username, 'testNumber': user.test_number, 'answers': user.confirmed_answers})
    with ANSWERS_FILE.open('a', encoding='utf-8') as file:
        file.write(line + '\n')
