from locust import FastHttpUser, task, run_single_user
import login_util  # noqa: F401 - registers the settings, so a missing host is reported


class MinimalUser(FastHttpUser):

    @task
    def test_fun(self):
        self.client.get('/api/version')

if __name__ == "__main__":
    run_single_user(MinimalUser)
