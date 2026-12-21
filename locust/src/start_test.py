from xml.etree import ElementTree

from locust import FastHttpUser, task, run_single_user, constant
import login_util

global_id = 1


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
            login_util.send_request(user, 'GET', f'/api/test/{test_number}/unit/{unit_id}/alias/{alias}',
                                    f'Unit: {unit_id}', retries, headers=headers)
        player = files['usesPlayer'][0]
        if player not in players:
            players.add(player)
            login_util.send_request(user, 'GET', file_path + player, f'File: {player}', retries)

    for file in queue:
        login_util.send_request(user, 'GET', file_path + file, f'File: {file}', retries)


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
        options = self.environment.parsed_options
        token, groupToken = login_util.get_tokens(self, options)
        headers = {'AuthToken': token}

        test_number = login_util.put_test(self, headers, options)

        test_data = login_util.get_test(self, headers, test_number, options)

        load_test_content(self, headers, groupToken, test_number, test_data)

if __name__ == "__main__":
    run_single_user(QuickstartUser)
