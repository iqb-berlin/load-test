"""
User classes for the different usage profiles of the Testcenter. Locust runs all of them unless the classes are
named on the command line, e.g. `locust StartUser`.
"""
import json

import urllib3
from locust import FastHttpUser, HttpUser, task, between, constant

import testcenter

# WorkUser does not check certificates, so there is no need to warn about it
urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


class VersionUser(FastHttpUser):
    """Only requests the Testcenter version, as a baseline."""

    @task
    def get_version(self):
        self.client.get('/api/version')


class StartUser(FastHttpUser):
    """
    Opens the app, logs in, starts the booklet and loads its content once, like test takers starting at the same time.
    """
    wait_time = constant(10000)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timeout = self.environment.parsed_options.timeout

    def on_start(self):
        self.username = testcenter.get_next_username(self.environment)

    @task
    def start_test(self):
        testcenter.start_test(self)


class WorkUser(HttpUser):
    """
    Starts the booklet like StartUser and then works on it: about every 5 seconds it either saves an answer, like the
    frontend's response buffer does while a test taker works, or moves on to the next unit. With the task weights it
    saves 11 answers per unit on average. After the last unit it starts over.
    """
    wait_time = between(4, 6)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.options = self.environment.parsed_options
        self.timeout = self.options.timeout
        self.save_count = 0
        self.confirmed_answers = {}
        self.unit_index = -1

    def on_start(self):
        # Test servers often have a self-signed certificate. FastHttpUser does not check certificates either.
        self.client.verify = False
        self.username = testcenter.get_next_username(self.environment)
        self.headers, self.test_number, self.units = testcenter.start_test(self)
        self.next_unit()

    def on_stop(self):
        testcenter.write_confirmed_answers(self)

    @task(11)
    def save_answer(self):
        unit_id, alias = self.units[self.unit_index]
        self.save_count += 1
        # A distinct value per test, unit and save, so that scripts/check_answers.py can find it afterwards
        answers = [{'id': 'load-test', 'status': 'VALUE_CHANGED',
                    'value': f'{self.username}|{self.test_number}|{alias}|{self.save_count}'}]
        new_response = {
            'dataParts': {'answers': json.dumps(answers)},
            'originalUnitId': unit_id,
            'responseType': 'iqb-standard@1.3',
            'timeStamp': testcenter.now_ms()
        }
        response = testcenter.send_request(self, 'PUT', f"/api/test/{self.test_number}/unit/{alias}/response",
                                           'putResponse', self.options.retries, headers=self.headers,
                                           json=new_response)
        if response is not None:
            self.confirmed_answers[alias] = self.save_count

    @task(1)
    def next_unit(self):
        # The Testcenter saves answers only for units that have a state, so entering a unit sends it first
        self.unit_index = (self.unit_index + 1) % len(self.units)
        unit_id, alias = self.units[self.unit_index]
        timestamp = testcenter.now_ms()
        new_unit_state = {
            'newState': [{'key': 'PLAYER', 'content': 'LOADING', 'timeStamp': timestamp},
                         {'key': 'PLAYER', 'content': 'RUNNING', 'timeStamp': timestamp}],
            'originalUnitId': unit_id
        }
        testcenter.send_request(self, 'PATCH', f"/api/test/{self.test_number}/unit/{alias}/state",
                                'patchUnitState', self.options.retries, headers=self.headers, json=new_unit_state)
