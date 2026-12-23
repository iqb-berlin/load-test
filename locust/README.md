# Preparation
- Copy `locust.conf_template` as `locust.conf` and configure it to your liking. Git ignores this file.
- The template is set up for a Testcenter on localhost with its sample data and generated accounts.
- `locust.conf` holds the settings of the Testcenter under test and of Locust itself. Locust reads it from the directory it is started in.
- Every setting can also be given on the command line, e.g. `--users 50`, which overrides `locust.conf`.
  Locust's `--help` does not list the settings of the test scripts, because it is printed before the scripts are loaded.

## Test taker accounts
Every simulated user logs in with its own account. Create the accounts once per Testcenter and booklet:
- Run `python3 scripts/generate_testtakers.py <number of accounts> <booklet id>` in the `locust` directory,
  e.g. `python3 scripts/generate_testtakers.py 500 BOOKLET.SAMPLE-1`. It writes `loadtest-testtakers.xml`, which Git ignores.
- Upload the file in the admin area of the Testcenter to the workspace that holds the booklet.
- Create at least as many accounts as `users`. With several worker processes, add one more per process, because some numbers may be skipped.
- The accounts have the mode `run-hot-restart`: every login starts a new test, so they can be used for any number of runs.

## Settings
- `host` is the address of the Testcenter. Specify with 'http://' or 'https://', even for localhost.
  Locust does not check the certificate of the server, so a self-signed one works too.
- `username` is the login name without its number. Each simulated user appends its own number, starting from 1:
  `loadtest` stands for `loadtest1`, `loadtest2`, etc. See [Test taker accounts](#test-taker-accounts).
- `password` is the password of all accounts. The generated accounts have none.
- `booklet-name` is the Id of the booklet to be used. The booklet MUST NOT be assigned an attribute `code` in the Testtakers.xml.
  The scripts load its units and their files in the same order as the Testcenter frontend, using the file list the Testcenter returns when the test starts.
- `timeout` is the time in seconds after which a request counts as failed.
- `retries` is how often a failed request is repeated while the test runs, like the Testcenter frontend does (4 times, waiting 50 ms, 500 ms, 1 s and 2 s; further retries wait 2 s). `0` turns retries off.
  As in the frontend, the app, login and test start are not repeated. Repeated attempts appear as `<name> (retry)` in the statistics.
- Locust's own settings, e.g. `locustfile`, `users`, `spawn-rate` and `run-time`, are described in the [Locust documentation](https://docs.locust.io/en/stable/configuration.html).

# User Classes
`src/locustfile.py` has one user class per usage profile. `src/testcenter.py` holds the requests they share.
- `VersionUser` only requests the Testcenter version, as a baseline.
- `StartUser` starts the test once per user, like a group of test takers starting at the same time:
  it loads the app (`index.html`, the files it references and the app configuration), logs in, starts the booklet,
  loads all units and their files, reports that loading is complete and sets the test running.
  The row `Test start (total)` shows the whole time from opening the app until the test runs.
  Files the app only loads later on are not included. On a local dev stack the app is served by the development server, so its timings differ from a production server.
- `WorkUser` starts the test like `StartUser` and then, about every 5 seconds, either saves an answer, like the frontend does while a test taker works,
  or moves on to the next unit. The task weights make it save 11 answers per unit on average.
  It goes through the units of the booklet in order, sends the unit state when entering a unit, and starts over after the last unit.
  Each answer is different per test taker, unit and save, e.g. `loadtest3|172|UNIT.SAMPLE|7` with the test number 172.
  See [Checking the answers](#checking-the-answers) for how to check afterwards that they were saved.

# Running Locust
- Create a Python virtual environment and install the dependencies. On Debian this needs the package `python3-venv`.
  ```
  cd locust
  python3 -m venv venv
  source venv/bin/activate
  pip install -r requirements.txt
  ```
- Run `locust` in the `locust` directory, followed by the user classes to use, e.g. `locust StartUser`. It runs headless as set in `locust.conf`.
- Without a user class, Locust runs all classes at once, splitting the users between them. Locust cannot read the user classes from `locust.conf`.
- `locust --list` shows the available user classes.
- Failures or stopped users mean the Testcenter did not cope with the load. A user that cannot start the test stops and is not replaced.
  Empty downloads and error pages instead of files count as failures too.

## Checking the answers
The report of Locust shows which answers the Testcenter confirmed, but not whether it really has them. To check that after a run of `WorkUser`:
- Run `python3 scripts/check_answers.py <admin name>` in the directory Locust was started in. The admin needs read access to the workspace.
  The script asks for the password, or takes it from the environment variable `TESTCENTER_ADMIN_PASSWORD`.
- If the server has a self-signed certificate, add `--insecure`. The script then does not check whether it is really talking to your server,
  so only use it in a trusted network.
- It compares `confirmed-answers.jsonl` with the response report of the Testcenter and lists answers that are missing or outdated.
  Locust writes this file at the end of a run. The next run deletes it.
- The Testcenter keeps only the last answer per test and unit, so only these are checked.
- Worker processes on other machines write their own file there. Check each of them with `--file <path>`.
- The script cannot log in if the Testcenter has brute force protection turned on for admins.

## Monitoring the server
`scripts/monitor.sh` shows how hard the server of the Testcenter is working during a run. It runs on that server and prints a CSV line every 5 seconds:
CPU, memory and network of the whole server, the database connections, and the CPU and memory of each container.

Set it up once per server. It needs access to Docker, which is why it runs as the user of the Testcenter, here `iqb`:
- Copy the script to the server and install it as root: `sudo install -D -o root -g root -m 755 monitor.sh /opt/loadtest/monitor.sh`.
  Only root may be able to change the files in this directory, because access to Docker is as powerful as root.
- Allow the SSH user, here `loadtest`, to run it. Add this line with `sudo visudo -f /etc/sudoers.d/loadtest`:
  ```
  loadtest ALL=(iqb) NOPASSWD: /opt/loadtest/*
  ```

Start it on your machine shortly before Locust, with the number of seconds to measure. `tee` shows the values and saves them:
```
ssh loadtest@<server> sudo -u iqb /opt/loadtest/monitor.sh 600 | tee server-load.csv
```
- For a Testcenter on your own machine, run `scripts/monitor.sh 600 | tee server-load.csv`. The network values don't include connections to localhost.
- The CPU of the whole server is at most 100 %. For containers, 100 % is one CPU core, as in `docker stats`. The number of cores is printed at the start.
- `iowait` is time spent waiting for the disk, `steal` is time taken by other virtual machines on the same host.
- `timestamp` has the same format as in the CSV files that Locust writes with `csv` and `csv-full-history`.
- At the end it reports whether containers stopped or restarted.
- The numbers have a decimal point. When opening the file with a German Excel or LibreOffice, import it with the language English.

## Web UI with login
Without `headless=true` Locust serves a web UI on port 8089 that anyone who can reach the port can use to start load tests.
To protect it with a username and password, `src/web_auth.py` adds a login page:
- Copy `locust-ui.conf_template` as `locust-ui.conf`, set `web-login-password` and restrict the file with `chmod 600 locust-ui.conf`. Git ignores this file.
- Start the web UI with `locust --config locust-ui.conf`. The settings from `locust.conf` still apply unless `locust-ui.conf` overrides them.
- The UI lets you pick the user classes before starting a test.
- Locust refuses to start with `--web-login` if the username or password is missing or empty.
- The UI uses plain HTTP, so the password is sent unencrypted. Only use it in a trusted network.
- Every start of Locust ends all existing logins.

# Testing Recipes
## Quick Testing
- If you want to quickly test a new user/spawn-rate/iteration setup, use the CLI arguments `--users (-u)`, `spawn-rate (-r)` to override the settings in `locust.conf` 

## Spike Testing
- When you want to declare a number of users that should be generated and run at once, set `users` and `spawn-rate` to the same number and run the test with the `--iterations <number>` or `-i <number>` flag with the same number as argument, e.g. `locust VersionUser -i 1000`

## Distribute the load generation
- When testing a lot of users, one process may not be able to generate the load. `locust --processes <number>` starts that many worker processes on the same machine. `locust --processes -1` starts one per CPU core.

# Troubleshooting

## ulimit
When running lots of users, the script may run into the OS-limit of open file descriptors.
You may need to raise the allowed value before running the script. You can do that with `ulimit`. For example:
```
ulimit -n 10000
```
For larger values you may have to change the allowed value for your user in `/etc/security/limits.conf`

