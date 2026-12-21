from functools import cache
from pathlib import Path

from locust import FastHttpUser, task, run_single_user, constant
import login_util

global_id = 1


@cache
def read_list(resource_dir: str, name: str) -> list[str]:
    return [line.rstrip() for line in (Path(resource_dir) / name).read_text().splitlines()]


def get_units(i, headers, test_number):
    options = i.environment.parsed_options
    for file in read_list(options.resource_dir, 'units.txt'):
        login_util.send_request(i, 'GET', '/api/test/' + test_number + '/unit/' + file, 'Unit: ' + file,
                                options.retries, headers=headers)

def get_resources(i, groupToken, headers):
    options = i.environment.parsed_options
    for file in read_list(options.resource_dir, 'resources.txt'):
        login_util.send_request(i, 'GET', f"/fs/file/{groupToken}/{options.workspace}/Resource/{file}",
                                'Resource: ' + file, options.retries, headers=headers)


class QuickstartUser(FastHttpUser):
    wait_time = constant(10000)

    def __init__(self, *args, **kwargs):
        global global_id
        self.id = global_id
        global_id += 1
        super().__init__(*args, **kwargs)
        self.timeout = self.environment.parsed_options.timeout

    @task
    def load_test(self):
        #print('global id ', self.id)
        options = self.environment.parsed_options
        token, groupToken = login_util.get_tokens(self, options)
        headers = {'AuthToken': token}

        test_number = login_util.put_test(self, headers, options)

        login_util.get_test(self, headers, test_number, options)

        get_units(self, headers, test_number)

        get_resources(self, groupToken, headers)

if __name__ == "__main__":
    run_single_user(QuickstartUser)
