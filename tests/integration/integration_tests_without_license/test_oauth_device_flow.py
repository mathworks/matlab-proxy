# Copyright 2026 The MathWorks, Inc.
"""Integration tests for the OAuth device code sign-in endpoints.

These tests exercise the real matlab-proxy process started by the module-scoped
``start_matlab_proxy_fixture``. The default extension config
ships an ``oauth_client_id``, so the process comes up with the device code flow
enabled.

"""

import json

import requests

from tests.integration.utils import integration_tests_utils as utils
from tests.utils.logging_util import create_integ_test_logger

_logger = create_integ_test_logger(log_name=__name__)


def test_env_config_reports_device_code_auth_method(parse_matlab_proxy_url):
    """With an oauth_client_id configured, /get_env_config must
    tell the frontend to render the device code sign-in UI."""
    parsed_url, headers, connection_scheme = parse_matlab_proxy_url
    uri = utils.build_uri(parsed_url, connection_scheme, "/get_env_config")

    with utils.session_with_retries(connection_scheme) as s:
        response = s.get(uri, headers=headers, verify=False)

    assert response.status_code == requests.codes.OK
    config = json.loads(response.text)
    assert config["online_auth_method"] == "device_code", (
        "Default config ships an oauth_client_id, so the OAuth device code flow "
        f"must be advertised. Got: {config.get('online_auth_method')!r}"
    )


def test_poll_device_token_is_idle_before_any_flow(parse_matlab_proxy_url):
    """polling before /device_authorize has been called must return the
    non-error 'idle' status (this is the normal pre-Start state the frontend
    polls on page load). A 200 here also proves the route is registered."""
    parsed_url, headers, connection_scheme = parse_matlab_proxy_url
    uri = utils.build_uri(parsed_url, connection_scheme, "/poll_device_token")

    with utils.session_with_retries(connection_scheme) as s:
        response = s.get(uri, headers=headers, verify=False)

    assert response.status_code == requests.codes.OK, (
        "poll_device_token route is expected to be registered when the device "
        f"code flow is enabled. Got HTTP {response.status_code}."
    )
    body = json.loads(response.text)
    assert body == {"status": "idle"}


def test_device_authorize_does_not_leak_device_code(parse_matlab_proxy_url):
    """/device_authorize must never return the secret device_code (or the
    PKCE code_verifier / DPoP key) to the browser; those are kept server-side.
    """
    parsed_url, headers, connection_scheme = parse_matlab_proxy_url
    uri = utils.build_uri(parsed_url, connection_scheme, "/device_authorize")

    with utils.session_with_retries(connection_scheme) as s:
        response = s.post(uri, headers=headers, json={}, verify=False)

    assert response.status_code == requests.codes.OK, (
        "device_authorize is expected to reach the OAuth server and return 200 "
        f"with the user-facing device-code fields. Got HTTP {response.status_code}: "
        f"{response.text}"
    )

    body = json.loads(response.text)

    # The secret device_code / PKCE verifier / DPoP key must NEVER be sent to the
    # browser.
    for secret_field in ("device_code", "code_verifier", "code_challenge", "dpop_key"):
        assert secret_field not in body, (
            f"device_authorize response leaked '{secret_field}'. "
            "Secrets must remain server-side."
        )

    # The user-facing fields must be present so the frontend can render the code
    # and verification URL for the user to approve on the MathWorks sign-in page.
    for user_facing_field in ("user_code", "verification_uri"):
        assert (
            user_facing_field in body
        ), f"Successful device_authorize must include '{user_facing_field}'."
