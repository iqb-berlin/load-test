"""
User classes for the different usage profiles of the Testcenter. Locust runs all of them unless the classes are
named on the command line, e.g. `locust StartUser`.
"""
import itertools
import json
import logging
import time

from locust import FastHttpUser, HttpUser, task, between, constant
from locust.exception import StopUser
from locust.runners import WorkerRunner

import testcenter

logger = logging.getLogger(__name__)
user_ids = itertools.count(1)

# Answers of the sample unit that WorkUser saves
ANSWERS = '[{"id":"required-text-field","status":"VALUE_CHANGED","value":"eei"},{"id":"readonly-text-field","status":"VALUE_CHANGED","value":"read-only"},{"id":"text-field","status":"VALUE_CHANGED","value":"ei"},{"id":"number-field","status":"VALUE_CHANGED","value":""},{"id":"date-field","status":"VALUE_CHANGED","value":""},{"id":"email-field","status":"VALUE_CHANGED","value":"ei"},{"id":"range-field","status":"VALUE_CHANGED","value":"6"},{"id":"radio-group","status":"VALUE_CHANGED","value":""},{"id":"check-box","status":"VALUE_CHANGED","value":""},{"id":"select-box","status":"VALUE_CHANGED","value":"a"},{"id":"list-field","status":"VALUE_CHANGED","value":"eiei"},{"id":"text-area","status":"VALUE_CHANGED","value":"Type something...eiei"},{"id":"multi-select","status":"VALUE_CHANGED","value":"blue"},{"id":"","status":"VALUE_CHANGED","value":["a","b","c","d"]},{"id":"editable-named-required","status":"VALUE_CHANGED","value":""}]'


def now_ms() -> int:
    return time.time_ns() // 1_000_000


class VersionUser(FastHttpUser):
    """Only requests the Testcenter version, as a baseline."""

    @task
    def get_version(self):
        self.client.get('/api/version')


class StartUser(FastHttpUser):
    """Logs in, starts the booklet and loads its content once, like test takers starting at the same time."""
    wait_time = constant(10000)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.id = next(user_ids)
        self.timeout = self.environment.parsed_options.timeout

    @task
    def start_test(self):
        options = self.environment.parsed_options
        token, group_token = testcenter.get_tokens(self, options)
        headers = {'AuthToken': token}
        test_number = testcenter.put_test(self, headers, options)
        test_data = testcenter.get_test(self, headers, test_number, options)
        testcenter.load_test_content(self, headers, group_token, test_number, test_data)


class WorkUser(HttpUser):
    """Starts the booklet like StartUser and then keeps changing unit and test states and saving responses."""
    wait_time = between(0.5, 3)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.id = next(user_ids)
        self.options = self.environment.parsed_options
        self.timeout = self.options.timeout
        self.unit_id = self.options.navigation_unit_id
        self.unit_alias = self.options.navigation_unit_alias

    def on_start(self):
        options = self.options
        runner = self.environment.runner
        if options.increment_user_id and isinstance(runner, WorkerRunner):
            worker_count = options.processes or options.expect_workers
            if not worker_count or runner.worker_index >= worker_count:
                logger.error("Set the worker count to match the workers when using numbered accounts.")
                raise StopUser()
            self.id = (self.id - 1) * worker_count + runner.worker_index + 1

        self.client.verify = options.navigation_tls_ca or True
        token, group_token = testcenter.get_tokens(self, options)
        self.headers = {'AuthToken': token}
        self.test_number = testcenter.put_test(self, self.headers, options)
        test_data = testcenter.get_test(self, self.headers, self.test_number, options)
        testcenter.load_test_content(self, self.headers, group_token, self.test_number, test_data)
        if not self.move_unit():
            raise StopUser()

    @task(1)
    def move_unit(self):
        timestamp = now_ms()
        new_unit_state = {
            'newState': [{'content': 'LOADING', 'key': 'PLAYER', 'timeStamp': timestamp}] * 9,
            'originalUnitId': self.unit_id
        }
        new_test_state = [{'content': 'HAS_NOT', 'key': 'FOCUS', 'timeStamp': timestamp}] * 10

        unit_state = testcenter.send_request(
            self, 'PATCH', f"/api/test/{self.test_number}/unit/{self.unit_alias}/state", 'moveToUnit',
            self.options.retries, headers=self.headers, json=new_unit_state
        )
        testcenter.send_request(self, 'PATCH', f"/api/test/{self.test_number}/state", 'moveToTest',
                                self.options.retries, headers=self.headers, data=json.dumps(new_test_state))
        return unit_state is not None

    @task(3)
    def put_response(self):
        new_response = {
            'dataParts': {'answers': ANSWERS},
            'originalUnitId': self.unit_id,
            'responseType': 'iqb-standard@1.3',
            'timeStamp': now_ms()
        }
        testcenter.send_request(self, 'PUT', f"/api/test/{self.test_number}/unit/{self.unit_alias}/response",
                                'putResponse', self.options.retries, headers=self.headers, json=new_response)
