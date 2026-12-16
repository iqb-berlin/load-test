# DEPRECATED: Legacy pre-V1 script. Use locust/src/locustfile.py instead.
import json
from jsonschema import validate
from locust import FastHttpUser, task, run_single_user, constant, between
import login_util

config = {}
resource_list = []
unit_list = []
global_id = 1

def load_config_file():
    global config # Declare config as global to modify it in this scope, for reading not necessary
    global resource_list
    global unit_list

    with open('config.json', 'r') as file: # relative to where `locust` command is run
        config = json.load(file)
        validate(config, login_util.config_schema)
    with open(config['resource_dir'] + 'resources.txt', 'r') as file: # relative to where `locust` command is run
        for line in file:
            resource_list.append(line.rstrip())
    with open(config['resource_dir'] + 'units.txt', 'r') as file: # relative to where `locust` command is run
        for line in file:
            unit_list.append(line.rstrip())


def get_units(i, headers, test_number):
    for file in unit_list:
        login_util.send_request(i, 'GET', '/api/test/' + test_number + '/unit/' + file, 'Unit: ' + file,
                                config['retries'], headers=headers)

def get_resources(i, groupToken, headers, test_number):
    for file in resource_list:
        workspace = config['workspace']
        if config['file_service_mode'] is False:
            login_util.send_request(i, 'GET', '/api/test/' + test_number + '/resource/' + file, file,
                                    config['retries'], headers=headers)
        else:
            login_util.send_request(i, 'GET', f"/fs/file/{groupToken}/{workspace}/Resource/{file}",
                                    'Resource: ' + file, config['retries'], headers=headers)


load_config_file()  # call this function on module level for class to attribute "host" to access it at class definition time
# timing of this code:
# -> module level code definitions and function calls
# -> class definition (w/ class attribute initial values are calculated here)
# -> locust @events and their hooks
# -> class instantiation (w/ instance attribute values are calculated here, when changed in __init__)

class QuickstartUser(FastHttpUser):
    host = config['hostname']
    timeout = config['timeout']
    wait_time = constant(10000)

    def __init__(self, *args, **kwargs):
        global global_id
        self.id = global_id
        global_id += 1
        super().__init__(*args, **kwargs)

    @task
    def load_test(self):
        #print('global id ', self.id)
        token, groupToken = login_util.get_tokens(self, config)
        headers = {'AuthToken': token}

        test_number = login_util.put_test(self, headers, config)

        login_util.get_test(self, headers, test_number, config)

        get_units(self, headers, test_number)

        get_resources(self, groupToken, headers, test_number)

if __name__ == "__main__":
    run_single_user(QuickstartUser)
