import logging

from locust import run_single_user
from locust.exception import StopUser
from locust.runners import WorkerRunner

import login_util
import start_test
import unit_navigation

logger = logging.getLogger(__name__)


class StartAndNavigateUser(unit_navigation.NavigationUser):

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
        token, group_token = login_util.get_tokens(self, options)
        self.headers = {'AuthToken': token}
        self.test_number = login_util.put_test(self, self.headers, options)
        login_util.get_test(self, self.headers, self.test_number, options)

        start_test.get_units(self, self.headers, self.test_number)
        start_test.get_resources(self, group_token, self.headers)
        self.initialize_navigation()


if __name__ == "__main__":
    run_single_user(StartAndNavigateUser)
