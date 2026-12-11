import json
import time
from tenacity import retry, wait_chain, wait_fixed
from jsonschema import validate
from locust import HttpUser, task, run_single_user, between
from locust.exception import StopUser
import login_util

# Module Definitions
config = {}
global_id = 1
wait_retries_frontend=[wait_fixed(0.05), wait_fixed(0.5), wait_fixed(1), wait_fixed(2)]

def load_config_file():
    global config # Declare config as global to modify it in this scope, for reading not necessary

    with open('config.json', 'r') as file:
        config = json.load(file)
        validate(config, login_util.config_schema)

@retry(wait=wait_chain(*wait_retries_frontend))
def get_test(i):
    login_util.get_test(i, i.headers, i.test_number)

# Module initialisation
load_config_file()  # call this function on module level for class to attribute "host" to access it at class definition time

class NavigationUser(HttpUser):
    host = config['hostname']
    timeout = config['timeout']
    retries = config['retries']
    wait_time = between(0.5,3)
    unit_id = 'UNIT.SAMPLE'
    unit_alias = 'an_alias'

    def __init__(self, *args, **kwargs):
        global global_id
        self.id = global_id
        global_id += 1
        super().__init__(*args, **kwargs)

    def on_start(self) -> None:
        print('global id ', self.id)

        token, groupToken = login_util.get_tokens(self, config)
        self.headers = {'AuthToken': token}

        self.test_number = login_util.put_test(self, self.headers, config)

        get_test(self)
        self.initialize_navigation()

    def initialize_navigation(self):
        if not self.move_unit():
            raise StopUser()

    @task(1)
    @retry(wait=wait_chain(*wait_retries_frontend))
    def move_unit(self):
        newUnitState = {
            'newState': [
                {
                'content': 'LOADING',
                'key': 'PLAYER',
                'timeStamp': 1744900611009
                },
                {
                    'content': 'LOADING',
                    'key': 'PLAYER',
                    'timeStamp': 1744900611009
                },
                {
                    'content': 'LOADING',
                    'key': 'PLAYER',
                    'timeStamp': 1744900611009
                },
                {
                    'content': 'LOADING',
                    'key': 'PLAYER',
                    'timeStamp': 1744900611009
                },
                {
                    'content': 'LOADING',
                    'key': 'PLAYER',
                    'timeStamp': 1744900611009
                },
                {
                    'content': 'LOADING',
                    'key': 'PLAYER',
                    'timeStamp': 1744900611009
                },
                {
                    'content': 'LOADING',
                    'key': 'PLAYER',
                    'timeStamp': 1744900611009
                },
                {
                    'content': 'LOADING',
                    'key': 'PLAYER',
                    'timeStamp': 1744900611009
                },
                {
                    'content': 'LOADING',
                    'key': 'PLAYER',
                    'timeStamp': 1744900611009
                },
                {
                    'content': 'LOADING',
                    'key': 'PLAYER',
                    'timeStamp': 1744900611009
                },
            ],
            'originalUnitId': self.unit_id
        }

        newTestState = [
            {
            'content': 'HAS_NOT',
            'key': 'FOCUS',
            'timeStamp': 1744900611009
            },
            {
                'content': 'HAS_NOT',
                'key': 'FOCUS',
                'timeStamp': 1744900611009
            },
            {
                'content': 'HAS_NOT',
                'key': 'FOCUS',
                'timeStamp': 1744900611009
            },
            {
                'content': 'HAS_NOT',
                'key': 'FOCUS',
                'timeStamp': 1744900611009
            },
            {
                'content': 'HAS_NOT',
                'key': 'FOCUS',
                'timeStamp': 1744900611009
            },
            {
                'content': 'HAS_NOT',
                'key': 'FOCUS',
                'timeStamp': 1744900611009
            },
            {
                'content': 'HAS_NOT',
                'key': 'FOCUS',
                'timeStamp': 1744900611009
            },
            {
                'content': 'HAS_NOT',
                'key': 'FOCUS',
                'timeStamp': 1744900611009
            },
            {
                'content': 'HAS_NOT',
                'key': 'FOCUS',
                'timeStamp': 1744900611009
            },
            {
                'content': 'HAS_NOT',
                'key': 'FOCUS',
                'timeStamp': 1744900611009
            },
        ]

        unit_state = self.client.patch(
            f"/api/test/{self.test_number}/unit/{self.unit_alias}/state",
            headers=self.headers, json=newUnitState, name='moveToUnit', timeout=self.timeout
        )

        self.client.patch(f"/api/test/{self.test_number}/state", headers=self.headers,
                               data=json.dumps(newTestState), name='moveToTest', timeout=self.timeout)
        return 200 <= unit_state.status_code < 300

    @task(3)
    @retry(wait=wait_chain(*wait_retries_frontend))
    def put_response(self):
        newResponse = {
            'dataParts': {
                'answers': '[{"id":"required-text-field","status":"VALUE_CHANGED","value":"eei"},{"id":"readonly-text-field","status":"VALUE_CHANGED","value":"read-only"},{"id":"text-field","status":"VALUE_CHANGED","value":"ei"},{"id":"number-field","status":"VALUE_CHANGED","value":""},{"id":"date-field","status":"VALUE_CHANGED","value":""},{"id":"email-field","status":"VALUE_CHANGED","value":"ei"},{"id":"range-field","status":"VALUE_CHANGED","value":"6"},{"id":"radio-group","status":"VALUE_CHANGED","value":""},{"id":"check-box","status":"VALUE_CHANGED","value":""},{"id":"select-box","status":"VALUE_CHANGED","value":"a"},{"id":"list-field","status":"VALUE_CHANGED","value":"eiei"},{"id":"text-area","status":"VALUE_CHANGED","value":"Type something...eiei"},{"id":"multi-select","status":"VALUE_CHANGED","value":"blue"},{"id":"","status":"VALUE_CHANGED","value":["a","b","c","d"]},{"id":"editable-named-required","status":"VALUE_CHANGED","value":""}]'
            },
            'originalUnitId': self.unit_id,
            'responseType': 'iqb-standard@1.3',
            'timeStamp': time.time_ns() // 1_000_000
        }

        self.client.put(f"/api/test/{self.test_number}/unit/{self.unit_alias}/response", headers=self.headers,
                             json=newResponse, name='putResponse', timeout=self.timeout)


if __name__ == "__main__":
    run_single_user(NavigationUser)
