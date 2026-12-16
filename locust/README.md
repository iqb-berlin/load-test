# Preparation
- Copy your own version of `config.json_template` and `locust.conf_template` as `config.json` and `locust.conf` and configure them to your liking. Git ignores these files.
- The templates are set up for a Testcenter on localhost with its sample data.
- `config.json` handles arguments for the load scripts. `locust.conf` handles the Locust framework settings.

## Config and Resources
Configure test parameters in `config.json`. The scripts read it from the directory `locust` is started in.
- `hostname` is the hostname of the Testcenter. Specify with 'http://' or 'https://', even for localhost.
- `username` and `password` are the credentials for the Testcenter.
- `increment_user_id` makes the username differ for each simulated user. An incremented number is appended to the username.
    - If set to false all users use the same login, meaning that the user MUST be of type `run-hot-restart` in the Testtakers.xml
    - If set to true, the tested users must have the same name-prefix as given in `username` with a number appended, starting from 1.
      E.g. if `username` is `testuser`, the users must be named `testuser1`, `testuser2`, etc.
      Here the mode can be set to `run-hot-restart` or `run-hot-reload` in the Testtakers.xml.
- `booklet_name` is the Id of the booklet to be used. The booklet MUST NOT be assigned an attribute `code` in the Testtakers.xml.
  This booklet must exist in the workspace.
- `workspace` is the workspace to be used.
- `resource_dir` expects a directory, with 2 files present:
    - resources.txt and units.txt
    - These contain all the files that the program needs to download, each file on a new line. These files must exist in the workspace.
    - resources.txt and units.txt may be empty to skip loading the type of resource.
- `timeout` is the time in seconds after which a request counts as failed.
- `retries` is how often a failed request is repeated while the test runs, like the Testcenter frontend does (4 times, waiting 50 ms, 500 ms, 1 s and 2 s; further retries wait 2 s). `0` turns retries off.
  As in the frontend, login and test start are not repeated, and neither are requests that failed with 401 or 403.
  A user whose login, test start or test loading fails stops.
- `file_service_mode` selects how resources are loaded. Keep it `true`: current Testcenter versions only serve resources through the file service.

# Test Scripts
- `src/minimal.py` only requests the Testcenter version, as a baseline.
- `src/start_test.py` logs in, starts the booklet and loads all units and resources once per user, like a group of test takers starting at the same time.
- `src/unit_navigation.py` logs in once per user and then keeps changing unit and test states and saving responses, like test takers working on a booklet.
- `src/start_and_navigate.py` combines both: it starts the booklet like `start_test.py` and then navigates like `unit_navigation.py`.

# Running Locust
- Create a Python virtual environment and install the dependencies. On Debian this needs the package `python3-venv`.
  ```
  cd locust
  python3 -m venv venv
  source venv/bin/activate
  pip install -r requirements.txt
  ```
- Run `locust` in the `locust` directory. It starts the script set as `locustfile` in `locust.conf` in headless mode.
- To run another script, add `-f`, e.g. `locust -f src/unit_navigation.py`

## Web UI with login
Without `headless=true` Locust serves a web UI on port 8089 that anyone who can reach the port can use to start load tests.
To protect it with a username and password, `src/web_auth.py` adds a login page:
- Copy `locust-ui.conf_template` as `locust-ui.conf`, set `web-login-password` and restrict the file with `chmod 600 locust-ui.conf`. Git ignores this file.
- Start the web UI with `locust --config locust-ui.conf`. The settings from `locust.conf` still apply unless `locust-ui.conf` overrides them.
- To run another test script, override the locustfile and keep `src/web_auth.py`, e.g. `locust --config locust-ui.conf -f src/start_and_navigate.py,src/web_auth.py`
- Locust refuses to start with `--web-login` if the username or password is missing or empty.
- The UI uses plain HTTP, so the password is sent unencrypted. Only use it in a trusted network.
- Every start of Locust ends all existing logins.

# Testing Recipes
## Quick Testing
- If you want to quickly test a new user/spawn-rate/iteration setup, use the CLI arguments `--users (-u)`, `spawn-rate (-r)` to override the settings in `locust.conf` 

## Spike Testing
- When you want to declare a number of users that should be generated and run at once, set `users` and `spawn-rate` to the same number and run the test with the `--iterations <number>` or `-i <number>` flag with the same number as argument, e.g. `locust -f src/minimal.py -i 1000`

## Distribute the load generation
- When testing a lot of users, one process may not be able to generate the load. `locust --processes <number>` starts that many worker processes on the same machine. `locust --processes -1` starts one per CPU core.

# Generating Test Data (V1)

Run `scripts/generate_data.py` from inside the `locust/` directory (uses Python's standard library only):

## 1. Generate `Testtakers.xml` and `accounts.csv`

Generate 1 class (30 pupils + 1 teacher, plus 1 warmup class) for a `smoke` run:
```bash
cd locust
./.venv/bin/python scripts/generate_data.py testtakers \
  --classes 1 \
  --pupils-per-class 30 \
  --booklet BOOKLET.SAMPLE-1 \
  --out-xml data/Testtakers.xml \
  --out-csv data/accounts.csv
```

Generate the full 5,000-pupil scale (167 classes capped at 5,000 pupils + 167 teachers + 1 warmup class):
```bash
./.venv/bin/python scripts/generate_data.py testtakers \
  --classes 167 \
  --pupils-per-class 30 \
  --max-pupils 5000 \
  --booklet BOOKLET.SAMPLE-1 \
  --seed 42 \
  --out-xml data/Testtakers.xml \
  --out-csv data/accounts.csv
```

Optional flags:
- `--prefix lt` — username prefix (produces e.g. `lt_c001_p01` and `lt_c001_t01`).
- `--password ""` (or a fixed string) — use a fixed/empty password instead of seeded random passwords.
- `--no-warmup` — skip the extra `warmup` class.

Upload the generated `data/Testtakers.xml` into your Testcenter workspace via the Admin UI. `data/` is gitignored.

## 2. Generate `booklet_manifest.json`

Extract the ordered units and expected resource byte sizes from a local folder containing your Testcenter booklet XML, unit XMLs, and resource files (e.g., Testcenter's `sampledata/`):
```bash
cd locust
./.venv/bin/python scripts/generate_data.py manifest \
  --workspace-dir /path/to/testcenter/sampledata \
  --booklet-xml /path/to/testcenter/sampledata/Booklet.xml \
  --out data/booklet_manifest.json
```

# Troubleshooting

## ulimit
When running lots of users, the script may run into the OS-limit of open file descriptors.
You may need to raise the allowed value before running the script. You can do that with `ulimit`. For example:
```
ulimit -n 10000
```
For larger values you may have to change the allowed value for your user in `/etc/security/limits.conf`

