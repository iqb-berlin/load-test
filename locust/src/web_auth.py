"""
Protects the Locust web UI with a username and password.

Load it next to a test script and enable it with --web-login. The credentials
come from the options --web-login-username and --web-login-password, which are
best set in a config file (see locust-ui.conf_template).
Without --web-login this module does nothing.
"""

import hmac
import secrets

from flask import Blueprint, redirect, request, session, url_for
from flask_login import UserMixin, login_user
from locust import events


class AuthUser(UserMixin):
    def __init__(self, username):
        self.username = username

    def get_id(self):
        return self.username


@events.init_command_line_parser.add_listener
def add_credential_options(parser):
    parser.add_argument('--web-login-username', default='', include_in_web_ui=False,
                        help='Username for the web UI login (requires --web-login)')
    parser.add_argument('--web-login-password', default='', include_in_web_ui=False,
                        help='Password for the web UI login (requires --web-login)')


def get_credentials(options) -> tuple[str, str]:
    if not options.web_login_username or not options.web_login_password:
        raise RuntimeError('--web-login requires --web-login-username and --web-login-password')
    return options.web_login_username, options.web_login_password


def is_valid_login(username: str, password: str, credentials: tuple[str, str]) -> bool:
    expected_username, expected_password = credentials
    is_username_valid = hmac.compare_digest(username.encode(), expected_username.encode())
    is_password_valid = hmac.compare_digest(password.encode(), expected_password.encode())
    return is_username_valid and is_password_valid


@events.init.add_listener
def add_web_login(environment, **_kwargs):
    options = environment.parsed_options
    if not environment.web_ui or not options.web_login:
        return

    credentials = get_credentials(options)
    base_path = options.web_base_path
    blueprint = Blueprint('web_auth', 'web_auth', url_prefix=base_path)

    environment.web_ui.login_manager.user_loader(AuthUser)
    # A new key on every start invalidates all sessions from earlier runs
    environment.web_ui.app.config['SECRET_KEY'] = secrets.token_hex(32)
    environment.web_ui.auth_args = {'username_password_callback': f'{base_path}/login_submit'}

    @blueprint.route('/login_submit', methods=['POST'])
    def submit_login():
        username = request.form.get('username', '')
        password = request.form.get('password', '')
        if is_valid_login(username, password, credentials):
            login_user(AuthUser(username))
            return redirect(url_for('locust.index'))
        session['auth_error'] = 'Invalid username or password'
        return redirect(url_for('locust.login'))

    environment.web_ui.app.register_blueprint(blueprint)
