#!/usr/bin/env python3
"""
Checks after a run of WorkUser that the Testcenter has all the answers it confirmed.
Compares confirmed-answers.jsonl, which Locust writes, with the response report of the Testcenter.
Usage: python3 scripts/check_answers.py <admin name>
"""
import argparse
import getpass
import json
import os
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ANSWERS_FILE = 'confirmed-answers.jsonl'
PASSWORD_VARIABLE = 'TESTCENTER_ADMIN_PASSWORD'
TIMEOUT = 300
MAX_LISTED_PROBLEMS = 20


def request(url: str, token: str = '', data: dict | None = None):
    headers = {'Content-Type': 'application/json', 'Accept': 'application/json'}
    if token:
        headers['AuthToken'] = token
    body = json.dumps(data).encode() if data else None
    http_request = urllib.request.Request(url, body, headers, method='PUT' if data else 'GET')
    with urllib.request.urlopen(http_request, timeout=TIMEOUT) as response:
        # The report is empty if a group has no answers
        return json.loads(response.read() or '[]')


def disable_certificate_check():
    context = ssl.create_default_context()
    context.check_hostname = False
    context.verify_mode = ssl.CERT_NONE
    urllib.request.install_opener(urllib.request.build_opener(urllib.request.HTTPSHandler(context=context)))


def get_saved_answers(host: str, token: str, workspace_id: int, group_labels: set[str]) -> dict[str, int]:
    """Returns the number of the saved answer by 'username|test number|unit'. Loads the report group by group."""
    workspace_url = f'{host}/api/workspace/{workspace_id}'
    groups = [group['groupName'] for group in request(f'{workspace_url}/results', token)
              if group['groupLabel'] in group_labels]
    saved = {}
    for group in groups:
        for row in request(f'{workspace_url}/report/response?dataIds={urllib.parse.quote(group)}', token):
            for part in row['responses']:
                if part['id'] != 'answers':
                    continue
                for answer in json.loads(part['content']):
                    if answer['id'] != 'load-test':
                        continue
                    key, _, number = answer['value'].rpartition('|')
                    # Ignores an answer that was saved for another test taker or unit, so it counts as missing
                    if key.startswith(row['loginname'] + '|') and key.endswith('|' + row['unitname']):
                        saved[key] = int(number)
    return saved


def main():
    parser = argparse.ArgumentParser(description='Checks that the Testcenter has all the answers it confirmed.')
    parser.add_argument('admin', help='Name of an admin with read access to the workspace. The password is asked for, '
                                      f'or taken from the environment variable {PASSWORD_VARIABLE}')
    parser.add_argument('--file', type=Path, default=Path(ANSWERS_FILE), help=f'Default: {ANSWERS_FILE}')
    parser.add_argument('--insecure', action='store_true',
                        help='Do not check the certificate of the server, e.g. if it is self-signed')
    args = parser.parse_args()
    if args.insecure:
        disable_certificate_check()

    if not args.file.exists():
        sys.exit(f'{args.file} not found. Run WorkUser first.')
    test_takers = [json.loads(line) for line in args.file.read_text(encoding='utf-8').splitlines()]
    confirmed = {f"{test_taker['username']}|{test_taker['testNumber']}|{unit}": number
                 for test_taker in test_takers for unit, number in test_taker['answers'].items()}
    if not confirmed:
        sys.exit('No answers to check.')

    # All test takers of a run use the same Testcenter and booklet
    host = test_takers[0]['host'].rstrip('/')
    workspace_id = test_takers[0]['workspaceId']
    password = os.environ.get(PASSWORD_VARIABLE) or getpass.getpass(f'Password of {args.admin} on {host}: ')
    try:
        token = request(f'{host}/api/session/admin', data={'name': args.admin, 'password': password})['token']
        saved = get_saved_answers(host, token, workspace_id, {test_taker['groupLabel'] for test_taker in test_takers})
    except urllib.error.HTTPError as error:
        sys.exit(f'{error.url}: HTTP {error.code} {error.read().decode(errors="replace")[:300]}')
    except OSError as error:
        sys.exit(f'{host}: {error}')

    missing = [key for key in confirmed if key not in saved]
    # A newer answer than the confirmed one is fine: the run may have ended before its confirmation arrived
    outdated = [key for key in confirmed if key in saved and saved[key] < confirmed[key]]
    problems = [f'Missing: {key}|{confirmed[key]}' for key in missing]
    problems += [f'Outdated: {key}|{confirmed[key]}, saved is {saved[key]}' for key in outdated]
    for problem in problems[:MAX_LISTED_PROBLEMS]:
        print(problem)
    if len(problems) > MAX_LISTED_PROBLEMS:
        print(f'... and {len(problems) - MAX_LISTED_PROBLEMS} more')
    print(f'{len(confirmed)} answers of {len(test_takers)} test takers checked: '
          f'{len(confirmed) - len(problems)} correct, {len(missing)} missing, {len(outdated)} outdated')
    sys.exit(1 if problems else 0)


if __name__ == '__main__':
    main()
