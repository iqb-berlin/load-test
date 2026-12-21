"""
Settings of the test scripts, registered as Locust options.
Locust reads them like its own options: from locust.conf, a file given with --config, or the command line.
"""
from locust import events

REQUIRED = ('host', 'username', 'booklet_name', 'workspace', 'resource_dir')


@events.init_command_line_parser.add_listener
def add_options(parser):
    parser.add_argument('--username', default='', help='Login name of the test takers')
    parser.add_argument('--password', default='', is_secret=True, help='Password of the test takers')
    parser.add_argument('--increment-user-id', action='store_true',
                        help='Append a number starting from 1 to the username for each user')
    parser.add_argument('--booklet-name', default='', help='Id of the booklet to start')
    parser.add_argument('--workspace', default='', help='Id of the workspace')
    parser.add_argument('--resource-dir', default='', help='Directory with units.txt and resources.txt')
    parser.add_argument('--retries', type=int, default=4, help='How often a failed request is repeated')
    parser.add_argument('--timeout', type=float, default=60, help='Seconds after which a request counts as failed')
    parser.add_argument('--navigation-unit-id', default='UNIT.SAMPLE', help='Unit the navigation scripts use')
    parser.add_argument('--navigation-unit-alias', default='an_alias', help='Alias of that unit')
    parser.add_argument('--navigation-tls-ca', default='', help='CA file to verify the server certificate with')


@events.init.add_listener
def check_options(environment, **_kwargs):
    options = environment.parsed_options
    missing = [name.replace('_', '-') for name in REQUIRED if not getattr(options, name)]
    if missing:
        raise SystemExit(f'Missing settings: {", ".join(missing)}. Set them in locust.conf.')
