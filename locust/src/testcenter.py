"""Requests to the Testcenter that the user classes in locustfile.py share."""
import json
from xml.etree import ElementTree

import gevent
from locust.exception import StopUser

import settings  # noqa: F401 - registers the options of the test scripts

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
def get_tokens(user, options) -> tuple[str, str]:
    username = options.username
    if options.increment_user_id:
        username += str(user.id)

    data = json.dumps({'name': username, 'password': options.password})
    response = send_request(user, 'PUT', '/api/session/login', 'putSessionLogin', 0, data=data)
    if response is None:
        raise StopUser()
    session = response.json()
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


def load_test_content(user, headers, group_token, test_number, test_data):
    """
    Loads the units, players and unit files of a started test in the order of the Testcenter frontend
    (test-loader.service.ts): first unit data and players unit by unit, then coding schemes and definitions.
    """
    retries = user.environment.parsed_options.retries
    file_path = f"/fs/file/{group_token}/ws_{test_data['workspaceId']}/"
    players = set()
    queue = []
    for unit_id, alias in get_units(test_data['xml']):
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
            send_request(user, 'GET', file_path + player, f'File: {player}', retries)

    for file in queue:
        send_request(user, 'GET', file_path + file, f'File: {file}', retries)
