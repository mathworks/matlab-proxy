# Copyright 2023-2026 The MathWorks, Inc.

import asyncio
import json
import logging
import os
import stat
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from unittest.mock import AsyncMock, MagicMock

import pytest

from matlab_proxy import settings
from matlab_proxy.app_state import AppState
from matlab_proxy.constants import MWI_AUTH_TOKEN_NAME_FOR_HTTP
from matlab_proxy.util import mw
from matlab_proxy.util.dpop import DPoPKey
from matlab_proxy.util.mwi.exceptions import (
    EntitlementError,
    LicensingError,
    MatlabError,
    MatlabInstallError,
    OnlineLicensingError,
    XvfbError,
)
from tests.unit.test_constants import CHECK_MATLAB_STATUS_INTERVAL, FIVE_MAX_TRIES
from tests.unit.util import MockResponse


@pytest.fixture
def sample_settings_fixture(tmp_path):
    """A pytest fixture which returns a dict containing sample settings for the AppState class.

    Args:
        tmp_path : Builtin pytest fixture

    Returns:
        dict: A dictionary of sample settings
    """
    tmp_file = tmp_path / "parent_1" / "parent_2" / "tmp_file.json"
    return {
        "error": None,
        "warnings": [],
        "matlab_config_file": tmp_file,
        "mwi_server_url": "dummy",
        "mwi_logs_root_dir": Path(settings.get_mwi_config_folder(dev=True)),
        "app_port": 12345,
        "mwapikey": "asdf",
        "has_custom_code_to_execute": False,
        "mwi_idle_timeout": 100,
        "mwi_is_token_auth_enabled": False,
        "integration_name": "MATLAB Desktop",
    }


@pytest.fixture
async def app_state_fixture(sample_settings_fixture):
    """A pytest fixture which returns an instance of AppState class with no errors.

    Args:
        sample_settings_fixture (dict): A dictionary of sample settings to be used by

    Returns:
        AppState: An object of the AppState class
    """
    app_state = AppState(settings=sample_settings_fixture)
    app_state.processes = {"matlab": None, "xvfb": None}
    app_state.licensing = {"type": "existing_license"}

    yield app_state

    await app_state.stop_server_tasks()


@pytest.fixture
def sample_token_headers_fixture():
    return {MWI_AUTH_TOKEN_NAME_FOR_HTTP: "asdf"}


@pytest.fixture
def app_state_with_token_auth_fixture(
    app_state_fixture, sample_token_headers_fixture, tmp_path
):
    """Pytest fixture which returns AppState instance with token authentication enabled.

    Args:
        app_state_fixture (AppState): Pytest fixture
        tmp_path (str): Built-in pytest fixture

    Returns:
        (AppState, dict): Instance of the AppState class with token authentication enabled and token headers
    """
    tmp_matlab_ready_file = Path(tmp_path) / "tmp_file.txt"
    tmp_matlab_ready_file.touch()
    ((mwi_auth_token_name, mwi_auth_token_hash),) = sample_token_headers_fixture.items()
    app_state_fixture.matlab_session_files["matlab_ready_file"] = tmp_matlab_ready_file
    app_state_fixture.settings["mwi_is_token_auth_enabled"] = True
    app_state_fixture.settings["mwi_auth_token_name_for_env"] = mwi_auth_token_name
    app_state_fixture.settings["mwi_auth_token_name_for_http"] = (
        MWI_AUTH_TOKEN_NAME_FOR_HTTP
    )
    app_state_fixture.settings["mwi_auth_token_hash"] = mwi_auth_token_hash
    app_state_fixture.settings["mwi_server_url"] = "http://localhost:8888"

    return app_state_fixture


@pytest.fixture
async def mocker_os_patching_fixture(mocker, platform):
    """A pytest fixture which patches the is_* functions in system.py module

    Args:
        mocker : Built in pytest fixture
        platform (str): A string representing "windows", "linux" or "mac"

    Returns:
        mocker: Built in pytest fixture with patched calls to system.py module.
    """
    mocker.patch("matlab_proxy.app_state.system.is_linux", return_value=False)
    mocker.patch("matlab_proxy.app_state.system.is_windows", return_value=False)
    mocker.patch("matlab_proxy.app_state.system.is_mac", return_value=False)
    mocker.patch("matlab_proxy.app_state.system.is_posix", return_value=False)

    if platform == "linux":
        mocker.patch("matlab_proxy.app_state.system.is_linux", return_value=True)
        mocker.patch("matlab_proxy.app_state.system.is_posix", return_value=True)

    elif platform == "windows":
        mocker.patch("matlab_proxy.app_state.system.is_windows", return_value=True)
        mocker.patch("matlab_proxy.app_state.system.is_posix", return_value=False)

    else:
        mocker.patch("matlab_proxy.app_state.system.is_mac", return_value=True)
        mocker.patch("matlab_proxy.app_state.system.is_posix", return_value=True)

    return mocker


@dataclass(frozen=True)
class Mock_xvfb:
    """An immutable dataclass representing a mocked Xvfb process"""

    returncode: Optional[int]
    pid: Optional[int]

    async def wait(self) -> int:
        return self.returncode

    def terminate(self):
        """Mock terminate method"""
        pass


@dataclass(frozen=True)
class Mock_matlab:
    """An immutable dataclass representing a mocked MATLAB process"""

    returncode: Optional[int]
    pid: Optional[int]
    stderr: MagicMock = MagicMock()

    def is_running(self) -> bool:
        return self.returncode is None

    async def wait(self) -> int:
        return self.returncode

    def terminate(self):
        """Mock terminate method"""
        pass

    def kill(self):
        """Mock kill method"""
        pass


@pytest.mark.parametrize(
    "licensing, expected",
    [
        (None, False),
        ({"type": "nlm", "conn_str": "123@host"}, True),
        ({"type": "nlm"}, False),
        ({"type": "mhlm", "identity_token": "random_token"}, False),
        (
            {
                "type": "mhlm",
                "identity_token": "random_token",
                "source_id": "dummy_id",
                "expiry": "Jan 1, 1970",
                "entitlement_id": "123456",
            },
            True,
        ),
        ({"type": "existing_license"}, True),
        ({"type": "invalid_type"}, False),
        (
            {
                "type": "oauth",
                "source_id": "mw-cpi-matlab-proxy",
                "refresh_token": "refresh-abc",
                "entitlement_id": "123456",
            },
            True,
        ),
        (
            {
                "type": "oauth",
                "source_id": "mw-cpi-matlab-proxy",
                "refresh_token": None,
                "entitlement_id": "123456",
            },
            False,
        ),
        (
            {
                "type": "oauth",
                "source_id": "mw-cpi-matlab-proxy",
                "refresh_token": "refresh-abc",
                "entitlement_id": None,
            },
            False,
        ),
    ],
    ids=[
        "None licensing",
        "happy path-nlm",
        "incomplete nlm data",
        "incomplete mhlm data",
        "happy path-mhlm",
        "happy path-existing license",
        "invalid license",
        "happy path-oauth",
        "oauth missing refresh_token",
        "oauth missing entitlement_id",
    ],
)
def test_is_licensed(app_state_fixture, licensing, expected):
    """Test to check is_licensed()

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
        licensing (dict): Represents licensing information
        expected (bool): Expected return value.
    """
    # Arrange
    # Nothing to arrange

    # Act
    app_state_fixture.licensing = licensing

    # Assert
    assert app_state_fixture.is_licensed() == expected


@pytest.mark.parametrize(
    "err, expected_err",
    [
        (MatlabError(message="dummy error"), MatlabError(message="dummy")),
        (LicensingError(message="license issue"), None),
    ],
    ids=["Any error except licensing error", "licensing error"],
)
def test_unset_licensing(err, app_state_fixture, expected_err):
    """Test to check unset_liecnsing removes licensing from the AppState object

    Args:
        err (Exception): Custom exceptions defined in exceptions.py
        licensing (bool): Whether licensing info is removed
        expected_err (Exception): Expected exception
    """
    # Arrange
    app_state_fixture.error = err

    # Act
    app_state_fixture.unset_licensing()

    # Assert
    assert app_state_fixture.licensing == None
    assert type(app_state_fixture.error) is type(expected_err)


# config file is deleted when licensing info is not set i.e. set to None
def test_persist_licensing_when_licensing_info_is_not_set(app_state_fixture):
    """Test to check if data is not persisted to a file if licensing info is not present

    Args:
        tmp_path (Path): Built in pytest fixture
    """
    # Arrange
    # Nothing to arrange
    app_state_fixture.licensing = None

    # Act
    app_state_fixture.persist_config_data()

    # Assert
    assert os.path.exists(app_state_fixture.settings["matlab_config_file"]) is False


@pytest.mark.parametrize(
    "licensing_data",
    [
        ({"type": "nlm", "conn_str": "123@host"}),
        (
            {
                "type": "mhlm",
                "identity_token": "random_token",
                "source_id": "dummy_id",
                "expiry": "Jan 1, 1970",
                "entitlement_id": "123456",
            }
        ),
        ({"type": "existing_license"}),
    ],
    ids=["nlm type", "mhlm type", "existing license type"],
)
def test_persist_config_data(licensing_data: dict, tmp_path):
    """Test to check if persist_licensing() writes data to the file system

    Args:
        data (dict): Represents matlab-proxy licensing data
        tmp_path : Built-in pytest fixture.
    """
    # Arrange
    tmp_file = tmp_path / "parent_1" / "parent_2" / "tmp_file.json"
    settings = {
        "matlab_config_file": tmp_file,
        "error": None,
        "matlab_version": None,
        "warnings": [],
        "mwi_idle_timeout": None,
    }
    app_state = AppState(settings=settings)
    app_state.licensing = licensing_data

    cached_data = {"licensing": licensing_data, "matlab": {"version": None}}

    # Act
    app_state.persist_config_data()
    with open(tmp_file, "r") as file:
        got = file.read()

    # Assert
    assert json.loads(got) == cached_data


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="POSIX file-mode bits do not apply on Windows (os.chmod only toggles read-only).",
)
def test_persist_config_data_sets_owner_only_file_perms(tmp_path):
    """The cached config holds durable secrets (OAuth refresh_token + DPoP key,
    or the MHLM identity token), so persist_config_data() must write it 0o600
    (owner read/write only) to keep it out of reach of other users on the host.
    """
    # Arrange
    tmp_file = tmp_path / "parent_1" / "parent_2" / "tmp_file.json"
    settings = {
        "matlab_config_file": tmp_file,
        "error": None,
        "matlab_version": None,
        "warnings": [],
        "mwi_idle_timeout": None,
    }
    app_state = AppState(settings=settings)
    app_state.licensing = {"type": "existing_license"}

    # Act
    app_state.persist_config_data()

    # Assert
    assert stat.S_IMODE(tmp_file.stat().st_mode) == 0o600


validate_required_processes_test_data = [
    (None, None, "linux", False),  # xvfb is None == True
    (None, Mock_xvfb(None, 1), "linux", False),  # matlab is None == True
    (
        Mock_matlab(None, 1),
        Mock_xvfb(None, 1),
        "linux",
        True,
    ),  # All branches are skipped and nothing returned
    (
        Mock_matlab(None, 1),
        Mock_xvfb(123, 2),
        "linux",
        False,
    ),  # xvfb.returncode is not None == True
    (
        Mock_matlab(123, 1),
        Mock_xvfb(None, 2),
        "linux",
        False,
    ),  # matlab.returncode is not None == True
    (
        Mock_matlab(None, 1),
        None,
        "linux",
        True,
    ),  # Xvfb not found on path
]


@pytest.mark.parametrize(
    "matlab, xvfb, platform, expected",
    validate_required_processes_test_data,
    ids=[
        "processes_not_running",
        "matlab_not_running",
        "All_required_processes_running",
        "All_processes_running_with_xvfb_returning_non_zero_code",
        "All_processes_running_with_matlab_returning_non_zero_code",
        "xvfb_is_optional_matlab_starts_without_it",
    ],
)
def test_are_required_processes_ready(
    app_state_fixture, mocker_os_patching_fixture, mocker, matlab, xvfb, expected
):
    """Test to check if required processes are ready

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
        mocker_os_patching_fixture (mocker): Custom pytest fixture for mocking
        matlab (Mock_matlab): Represents a mocked MATLAB process
        xvfb (Mock_xvfb): Represents a mocked Xvfb process
        expected (bool): Expected return value based on process return code
    """
    # Arrange
    app_state_fixture.processes = {"matlab": matlab, "xvfb": xvfb}
    # The health check probes the PATH for Xvfb; model "Xvfb not installed" as the
    # absence of a tracked Xvfb process.
    mocker.patch("matlab_proxy.util.xvfb.is_available", return_value=bool(xvfb))

    # Act
    actual = app_state_fixture._are_required_processes_ready()

    # Assert
    assert actual == expected


# The test: test_track_embedded_connector has been split into:
# 1) test_track_embedded_connector_posix: Test to check if stop_matlab is called on posix systems.
# 2) test_track_embedded_connector : Test to check if stop_matlab is not called in windows.

# In windows, errors are shown as UI windows and calling stop_matlab() if MATLAB had not started in
# PROCESS_TIMEOUT seconds would remove the window thereby leaving the user without knowing why MATLAB
# failed to start.


@pytest.mark.parametrize("platform", [("linux"), ("mac")])
async def test_track_embedded_connector_posix(
    mocker_os_patching_fixture, app_state_fixture
):
    """Test to check track_embedded_connector task for posix platforms.

    Checks if stop_matlab() has been called when the embedded connector doesn't respond
    even after PROCESS_TIMEOUT seconds of starting MATLAB.

    Args:
        mocker_os_patching_fixture (mocker): Custom pytest fixture for mocking
        app_state_fixture (AppState): Object of AppState class with defaults set
    """

    # Arrange
    # Patching embedded_connector_start_time to EPOCH+1 seconds and state to be "down".

    # For this test, the embedded_connector_start_time can be patched to ant value 600(default PROCESS_TIMEOUT) seconds
    # before the current time.

    # To always ensure that the time difference between the embedded_connector_start_time
    # and the current time is greater than PROCESS_TIMEOUT, the embedded_connector_start_time is patched to
    # EPOCH + 1 seconds so that the time_diff = current_time -  embedded_connector_start_time is greater
    # than PROCESS_TIMEOUT always evaluates to True.

    mocker_os_patching_fixture.patch.object(
        app_state_fixture, "embedded_connector_start_time", new=float(1.0)
    )
    mocker_os_patching_fixture.patch.object(
        app_state_fixture, "embedded_connector_state", return_value="down"
    )

    # verify that stop_matlab() is called once
    spy = mocker_os_patching_fixture.spy(app_state_fixture, "stop_matlab")

    # Act
    await app_state_fixture._AppState__track_embedded_connector_state()

    # Assert
    spy.assert_called_once()


@pytest.mark.parametrize("platform", ["windows"])
async def test_track_embedded_connector(mocker_os_patching_fixture, app_state_fixture):
    """Test to check track_embedded_connector task on windows.

    In windows, since errors are shown in native UI windows , calling stop_matlab() would remove them,
    thereby not knowing the error with which MATLAB failed to start.

    Hence, this test checks that stop_matlab() is not called.

    Args:
        mocker_os_patching_fixture (mocker): Custom pytest fixture for mocking
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    # Arrange
    # Patching embedded_connector_start_time to EPOCH+1 seconds and state to be "down".

    # For this test, the embedded_connector_start_time can be patched to any value 600(default PROCESS_TIMEOUT) seconds
    # before the current time.

    # To always ensure that the time difference between the embedded_connector_start_time
    # and the current time is greater than PROCESS_TIMEOUT, the embedded_connector_start_time is patched to
    # EPOCH + 1 seconds so that the time_diff = current_time -  embedded_connector_start_time is greater
    # than PROCESS_TIMEOUT always evaluates to True.

    mocker_os_patching_fixture.patch.object(
        app_state_fixture, "embedded_connector_start_time", new=float(1.0)
    )
    mocker_os_patching_fixture.patch.object(
        app_state_fixture, "embedded_connector_state", return_value="down"
    )

    spy = mocker_os_patching_fixture.spy(app_state_fixture, "stop_matlab")

    # Act

    # Unlike the posix test (test_track_embedded_connector_posix) where the task track_embedded_connector_state()
    # would exit automatically after stopping MATLAB, in windows, the task will never exit(until the user checks the error
    # manually and clicks on "Stop MATLAB").

    # So, the task is manually stopped by raising a timeout error(set to 3 seconds). This is a generous amount of
    # time for the error to be set as a MatlabError in CI systems.
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(
            app_state_fixture._AppState__track_embedded_connector_state(),
            timeout=3,  # timeout of 3 seconds to account for CI systems. This is to wait for the error to be set as MatlabError.
        )

    # Assert
    spy.assert_not_called()  # In windows, MATLAB process should not be stopped so that the UI error window is not closed.
    assert isinstance(app_state_fixture.error, MatlabError)


@pytest.mark.parametrize(
    "platform, expected_output",
    [("linux", "stdout"), ("windows", "file"), ("mac", "stdout")],
)
async def test_setup_env_for_matlab(
    mocker_os_patching_fixture, platform, expected_output, app_state_fixture, tmp_path
):
    """Test to check MW_DIAGNOSTIC_DEST is set appropriately for posix and non-posix systems

    Args:
        mocker_os_patching_fixture (mocker): Custom pytest fixture for mocking
        platform (str): string describing a platform
        app_state_fixture (AppState): Object of AppState class with defaults set
        tmp_path (Path): Built-in pytest fixture for temporary paths
    """

    # Arrange
    app_state_fixture.licensing = {"type": "existing_license"}
    app_state_fixture.settings = {"mwapikey": None, "matlab_display": ":1"}
    app_state_fixture.mwi_logs_dir = tmp_path
    mocker_os_patching_fixture.patch(
        "matlab_proxy.app_state.logger.isEnabledFor", return_value=True
    )

    # Act
    matlab_env = await app_state_fixture._AppState__setup_env_for_matlab()

    # Assert
    assert expected_output in matlab_env["MW_DIAGNOSTIC_DEST"]


@pytest.mark.parametrize(
    "user_value, expected",
    [
        (None, "warmupAcademy"),
        ("", "warmupAcademy"),
        ("warmupGPU", "warmupGPU,warmupAcademy"),
        (" warmupGPU , warmupHelp ", "warmupGPU,warmupHelp,warmupAcademy"),
        ("warmupAcademy,warmupGPU", "warmupAcademy,warmupGPU"),
    ],
)
async def test_setup_env_for_matlab_suppresses_warmup_academy(
    monkeypatch, app_state_fixture, tmp_path, user_value, expected
):
    """warmupAcademy is always suppressed, preserving any user-supplied suppressions."""
    if user_value is None:
        monkeypatch.delenv("CONNECTOR_SUPPRESSED_LIFECYCLE_FUNCTIONS", raising=False)
    else:
        monkeypatch.setenv("CONNECTOR_SUPPRESSED_LIFECYCLE_FUNCTIONS", user_value)
    app_state_fixture.licensing = {"type": "existing_license"}
    app_state_fixture.settings = {"mwapikey": None}
    app_state_fixture.mwi_logs_dir = tmp_path

    matlab_env = await app_state_fixture._AppState__setup_env_for_matlab()

    assert matlab_env["CONNECTOR_SUPPRESSED_LIFECYCLE_FUNCTIONS"] == expected


async def test_requests_sent_by_matlab_proxy_have_headers(
    app_state_with_token_auth_fixture,
    sample_token_headers_fixture,
    mocker,
):
    """Test to check if token headers are included in requests sent by matlab-proxy when authentication is enabled.
    Test checks if the headers are included in the request to stop matlab and get connector status.

    Args:
        app_state_fixture_with_token_auth (AppState): Instance of AppState class with token authentication enabled
        sample_token_headers_fixture (dict): Dict which represents the token headers
        mocker : Built-in pytest fixture
    """
    # Arrange
    mock_resp = MockResponse(
        ok=True, payload={"messages": {"EvalResponse": [{"isError": None}]}}
    )
    mocked_req = mocker.patch("aiohttp.ClientSession.request", return_value=mock_resp)
    mock_xvfb = Mock_xvfb(None, 12345)
    mock_matlab = Mock_matlab(None, 12346)

    app_state = app_state_with_token_auth_fixture

    app_state.matlab_session_files["matlab_ready_file"] = (
        app_state.matlab_session_files["matlab_ready_file"].touch()
    )

    # Patching to make _are_required_processes_ready() to return True
    mocker.patch.object(
        AppState,
        "_are_required_processes_ready",
        return_value=True,
    )
    # Patching to make get_matlab_state() to return up
    mocker.patch.object(
        AppState,
        "get_matlab_state",
        return_value="up",
    )

    # Patching xvfb subprocess
    mocker.patch("matlab_proxy.util.xvfb.start", return_value=(mock_xvfb, ":12345"))

    # Patching xvfb subprocess
    mocker.patch.object(
        AppState, "_AppState__start_matlab_process", return_value=mock_matlab
    )

    # start matlab
    await app_state.start_matlab()

    # Wait for fake MATLAB to startup
    await asyncio.sleep(CHECK_MATLAB_STATUS_INTERVAL * 5)

    # Act
    # Send the stop request
    await app_state._AppState__send_stop_request_to_matlab()

    # Assert
    send_stop_matlab_request_headers = list(mocked_req.call_args_list)[0].kwargs[
        "headers"
    ]
    assert sample_token_headers_fixture == send_stop_matlab_request_headers


async def test_start_matlab_without_xvfb(app_state_fixture, mocker):
    """Test to check if Matlab process starts without throwing errors when Xvfb is not present

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
        mocker : Built-in pytest fixture
    """
    # Arrange
    # Xvfb not installed -> xvfb.start() returns None and MATLAB runs without it.
    mocker.patch("matlab_proxy.util.xvfb.start", return_value=None)
    mock_matlab = Mock_matlab(None, 1)

    # Starting asyncio tasks related to matlab is not required here as only Xvfb check is required.
    mocker.patch.object(
        AppState, "_AppState__start_matlab_process", return_value=mock_matlab
    )
    mocker.patch.object(
        AppState, "_AppState__matlab_stderr_reader_posix", return_value=None
    )
    mocker.patch.object(
        AppState, "_AppState__track_embedded_connector_state", return_value=None
    )
    mocker.patch.object(AppState, "_AppState__update_matlab_port", return_value=None)

    # Act
    await app_state_fixture.start_matlab()

    # Assert
    # Check if Xvfb has not started
    assert app_state_fixture.processes["xvfb"] is None
    # Check if Matlab started
    assert app_state_fixture.processes["matlab"] is mock_matlab


async def test_start_matlab_when_xvfb_fails_to_start(app_state_fixture, mocker):
    """Test that an installed but unstartable Xvfb is fatal: the error is set, MATLAB is
    not started, and the state is reset to 'down' with the state lock released, instead
    of staying at 'starting' with the lock held.

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
        mocker : Built-in pytest fixture
    """
    # Arrange
    # Force the Linux-only Xvfb branch to run regardless of the host OS.
    mocker.patch("matlab_proxy.app_state.system.is_linux", return_value=True)
    mocker.patch("matlab_proxy.util.xvfb.start", side_effect=XvfbError("boom"))
    mock_start_matlab_process = mocker.patch.object(
        AppState, "_AppState__start_matlab_process"
    )

    # Act
    await app_state_fixture.start_matlab()

    # Assert
    assert isinstance(app_state_fixture.error, XvfbError)
    assert app_state_fixture.get_matlab_state() == "down"
    assert not app_state_fixture.matlab_state_updater_lock.locked()
    mock_start_matlab_process.assert_not_called()


async def test_start_matlab_without_xvfb_and_matlab(app_state_fixture, mocker):
    """Test to check if MATLAB doesn't start and sets the error variable to MatlabInstallError when
    there is not MATLAB on system PATH

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
        mocker : Built-in pytest fixture
    """
    # Arrange
    # Xvfb not installed -> xvfb.start() returns None and MATLAB runs without it.
    mocker.patch("matlab_proxy.util.xvfb.start", return_value=None)
    app_state_fixture.settings["matlab_cmd"] = None

    # Act
    await app_state_fixture.start_matlab()

    # Assert
    # Check if Xvfb has not started
    assert app_state_fixture.processes["xvfb"] is None
    # Check if Matlab has not started
    assert app_state_fixture.processes["matlab"] is None
    # Check if MatlabInstallError is set as the error
    assert isinstance(app_state_fixture.error, MatlabInstallError)


@pytest.mark.parametrize(
    "is_desktop, client_id, is_client_id_present, expected_is_active_client",
    [
        (False, None, False, None),
        (False, "mock_id", False, None),
        (True, None, True, True),
        (True, "mock_id", False, True),
    ],
    ids=[
        "request_from_non-desktop_client",
        "request_from_non-desktop_client_having_mock_id",
        "request_from_desktop_client",
        "request_from_desktop_client_having_mock_id",
    ],
)
async def test_get_session_status(
    app_state_fixture,
    is_desktop,
    client_id,
    is_client_id_present,
    expected_is_active_client,
):
    """Test to check if correnct session response is returned based on various conditions.

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
        is_desktop (bool): A flag indicating whether the client is a desktop client.
        client_id (str or None): The client ID. If None, a new client ID may be generated.
        is_client_id_present (bool): Indicates whether the expected value of client_id is string or not.
        expected_is_active_client (bool): Indicates the expected value of is_active_client

    """
    # The value of transfer_session is a Don't Care condition as initially the value of client_id is always None.
    output_client_id, output_is_active_client = app_state_fixture.get_session_status(
        is_desktop, client_id, transfer_session=False
    )
    assert isinstance(output_client_id, str) == is_client_id_present, (
        "Expected client_id to be a string got None"
        if is_client_id_present
        else "Expected client_id to be None got a string value"
    )
    assert (
        output_is_active_client == expected_is_active_client
    ), f"Expected is_active_client to be {expected_is_active_client} got {output_is_active_client}"
    # For clean up of task_detect_client_status
    app_state_fixture.active_client = None


async def test_get_session_status_can_transfer_session(app_state_fixture):
    """Test to check whether transer session changes client id to the new id

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    app_state_fixture.active_client = "mock_id"
    app_state_fixture.get_session_status(
        is_desktop=True, client_id="new_id", transfer_session=True
    )
    assert app_state_fixture.active_client == "new_id"
    # For clean up of task_detect_client_status
    app_state_fixture.active_client = None


async def test_detect_active_client_status_can_reset_active_client(app_state_fixture):
    """Test to check whether the value of active client is being reset due to the client inactivity.

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    app_state_fixture.active_client = "mock_id"
    await app_state_fixture.detect_active_client_status(
        sleep_time=0, max_inactive_count=0
    )
    assert (
        app_state_fixture.active_client == None
    ), "Expected the active_client to be None"


@pytest.mark.parametrize(
    "session_file_count, has_custom_code_to_execute", [(2, True), (1, False)]
)
def test_create_logs_dir_for_MATLAB(
    app_state_fixture, session_file_count, has_custom_code_to_execute
):
    """Test to check create_logs_dir_for_MATLAB()

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    # Arrange
    app_state_fixture.settings["has_custom_code_to_execute"] = (
        has_custom_code_to_execute
    )

    # Act
    app_state_fixture.create_logs_dir_for_MATLAB()

    # Assert
    for _, session_file_path in app_state_fixture.matlab_session_files.items():
        # Check session files are present in mwi logs directory
        assert app_state_fixture.mwi_logs_dir == Path(session_file_path).parent

    assert len(app_state_fixture.matlab_session_files) == session_file_count


async def test_check_idle_timer_started(app_state_fixture):
    """Test to check if the IDLE timer starts automatically

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    # Arrange
    # Nothing to arrange

    # Act
    # constructor is called automatically

    # Assert
    assert app_state_fixture.is_idle_timeout_enabled is True
    assert "decrement_idle_timer" in app_state_fixture.server_tasks
    assert app_state_fixture.idle_timeout_lock is not None


async def test_reset_timer(app_state_fixture):
    """Test to check if the IDLE timer is reset to its initial value

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    # Arrange
    # Sleep for 1 second for the decrement_timer task to decrease IDLE timer by
    # more than 1 second. This is for decreasing flakiness of this test on different platforms.
    await asyncio.sleep(CHECK_MATLAB_STATUS_INTERVAL + CHECK_MATLAB_STATUS_INTERVAL)

    # Act
    await app_state_fixture.reset_timer()

    # Assert
    assert (
        app_state_fixture.get_remaining_idle_timeout()
        == app_state_fixture.settings["mwi_idle_timeout"]
    )


async def test_decrement_timer(app_state_fixture):
    """Test to check if the IDLE timer value decrements automatically

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    # Arrange
    # Nothing to arrange
    # decrement_timer task is started automatically by the constructor

    # Sleep for 1 second for the decrement_timer task to decrease IDLE timer by
    # more than 1 second. This is for decreasing flakiness of this test on different platforms.
    await asyncio.sleep(CHECK_MATLAB_STATUS_INTERVAL + CHECK_MATLAB_STATUS_INTERVAL)

    # Act
    # Nothing to act

    # Assert
    assert (
        app_state_fixture.get_remaining_idle_timeout()
        < app_state_fixture.settings["mwi_idle_timeout"]
    )


async def test_decrement_timer_runs_out(sample_settings_fixture, mocker):
    """Test to check if the IDLE timer eventually runs out.

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    # Arrange
    # Set the IDLE timeout to a low value
    idle_timeout = 1
    sample_settings_fixture["mwi_idle_timeout"] = idle_timeout
    app_state = AppState(settings=sample_settings_fixture)
    mock_xvfb = Mock_xvfb(None, 12345)
    mock_matlab = Mock_matlab(None, 12346)

    app_state.licensing = {"type": "existing_license"}

    # mock util.get_event_loop() to return a new event_loop for the test to assert
    mock_loop = asyncio.new_event_loop()
    mocker.patch("matlab_proxy.app_state.util.get_event_loop", return_value=mock_loop)
    # Patching xvfb subprocess
    mocker.patch("matlab_proxy.util.xvfb.start", return_value=(mock_xvfb, ":12345"))

    # Patching xvfb subprocess
    mocker.patch.object(
        AppState, "_AppState__start_matlab_process", return_value=mock_matlab
    )

    # Act
    # Wait for a little more time than idle_timeout to decrease flakiness of this test on different platforms.
    # MATLAB state is set to 'down' by stop_matlab() which is called once the decrement timer runs out.
    await asyncio.sleep(idle_timeout * FIVE_MAX_TRIES)

    # Assert
    assert not mock_loop.is_running()
    assert app_state.get_matlab_state() == "down"

    # Cleanup
    mock_loop.stop()
    await app_state.stop_server_tasks()


@pytest.mark.parametrize(
    "connector_status, matlab_status",
    [("down", "starting"), ("up", "up")],
    ids=["connector_down", "connector_up"],
)
async def test_update_matlab_state_based_on_connector_state(
    app_state_fixture, connector_status, matlab_status
):
    """Test to check if MATLAB state is updated correctly based on connector state

    Args:
        app_state_fixture (AppState): Object of AppState class with defaults set
        connector_status (str): Represents connector status
        matlab_status (str): Represents expected MATLAB status
    """
    # Arrange
    app_state_fixture.embedded_connector_state = connector_status

    # Act
    await app_state_fixture._AppState__update_matlab_state_based_on_connector_state()

    # Assert
    assert app_state_fixture.get_matlab_state() == matlab_status


async def test_startup_logs_are_cleared_only_once_when_matlab_is_up(
    mocker, app_state_fixture, caplog
):
    """Test that MATLAB's startup stderr is printed only at DEBUG and cleared when MATLAB first
    becomes 'up', and that stderr written later survives the state flipping back to 'starting'.
    """

    # Arrange
    class StopTask(Exception):
        pass

    def set_state(state):
        app_state_fixture._AppState__matlab_state = state

    def set_busy_state():
        app_state_fixture.matlab_busy_state = "busy"

    def flap_to_starting():
        set_state("starting")
        app_state_fixture.logs["matlab"].append(b"Written after startup\n")

    def stop():
        raise StopTask

    steps = iter(
        [
            lambda: set_state("up"),
            set_busy_state,
            flap_to_starting,
            lambda: set_state("up"),
            stop,
        ]
    )
    mocker.patch.object(
        app_state_fixture,
        "_AppState__update_matlab_state_based_on_endpoint_to_use",
        side_effect=lambda _: next(steps)(),
    )
    app_state_fixture.logs["matlab"].extend([b"Url:\n", b"https://127.0.0.1:31515\n"])

    # Act
    with caplog.at_level(logging.DEBUG, logger="MATLABProxyApp"):
        with pytest.raises(StopTask):
            await app_state_fixture._AppState__update_matlab_state()

    # Assert
    assert app_state_fixture._get_matlab_stderr_lines() == ["Written after startup"]
    url_records = [r for r in caplog.records if "127.0.0.1:31515" in r.getMessage()]
    assert url_records
    assert all(r.levelno == logging.DEBUG for r in url_records)


@pytest.mark.parametrize(
    "matlab_status, matlab_busy_status",
    [("starting", None), ("up", "busy"), ("up", "idle")],
    ids=["No response from busy status endpoint", "MATLAB is busy", "MATLAB is idle"],
)
async def test_update_matlab_state_using_busy_endpoint(
    mocker, app_state_fixture, matlab_status, matlab_busy_status
):
    """Test to check if MATLAB and its busy status updates correctly when the
    busy status endpoint is used.

    Args:
        mocker (mocker): Built-in pytest fixture
        app_state_fixture (AppState): Object of AppState class with defaults set
        matlab_status (str): Represents MATLAB status
        matlab_busy_status (str): Represents MATLAB busy status
    """
    # Arrange
    mocker.patch(
        "matlab_proxy.app_state.mwi.embedded_connector.request.get_busy_state",
        return_value=matlab_busy_status,
    )

    # Act
    await app_state_fixture._AppState__update_matlab_state_using_busy_status_endpoint()

    # Assert
    assert app_state_fixture.get_matlab_state() == matlab_status
    assert app_state_fixture.matlab_busy_state == matlab_busy_status


@pytest.mark.parametrize(
    "connector_status, matlab_status, matlab_busy_status",
    [("down", "starting", None), ("up", "up", "busy")],
    ids=["connector_down", "connector_up"],
)
async def test_update_matlab_state_using_ping_endpoint(
    mocker, app_state_fixture, connector_status, matlab_status, matlab_busy_status
):
    """Test to check if MATLAB and its busy status updates correctly when the
    ping endpoint is used.

    Args:
        mocker (mocker): Built-in pytest fixture
        app_state_fixture (AppState): Object of AppState class with defaults set
        connector_status (str): Represents Connector status
        matlab_status (str): Represents MATLAB status
        matlab_busy_status (str): Represents MATLAB busy status
    """
    # Arrange
    mocker.patch(
        "matlab_proxy.app_state.mwi.embedded_connector.request.get_state",
        return_value=connector_status,
    )

    # Act
    await app_state_fixture._AppState__update_matlab_state_using_ping_endpoint()

    # Assert
    assert app_state_fixture.get_matlab_state() == matlab_status
    assert app_state_fixture.matlab_busy_state == matlab_busy_status


async def test_update_matlab_state_based_on_endpoint_to_use_required_processes_not_ready(
    mocker, app_state_fixture
):
    """Test to check if MATLAB state is 'down' when the required processes are not ready

    Args:
        mocker (mocker): Built-in pytest fixture
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    # Arrange
    mocker.patch(
        "matlab_proxy.app_state.mwi.embedded_connector.request.get_state",
        return_value="up",
    )

    await app_state_fixture._AppState__update_matlab_state_based_on_endpoint_to_use(
        app_state_fixture._AppState__update_matlab_state_using_ping_endpoint
    )

    assert app_state_fixture.get_matlab_state() == "down"


async def test_update_matlab_state_based_on_endpoint_to_use_happy_path(
    mocker, tmp_path, app_state_fixture
):
    """Test to check if MATLAB state is 'starting' when the required processes
    are up but the ready file is not created yet.

    Args:
        mocker (mocker): Built-in pytest fixture
        tmp_path (Path): Built-in pytest fixture
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    # Arrange
    mocker.patch.object(
        AppState,
        "_are_required_processes_ready",
        return_value=True,
    )
    tmp_file = tmp_path / Path("dummy")
    tmp_file.touch()
    app_state_fixture.matlab_session_files["matlab_ready_file"] = tmp_file

    # Act
    await app_state_fixture._AppState__update_matlab_state_based_on_endpoint_to_use(
        app_state_fixture._AppState__update_matlab_state_using_ping_endpoint
    )

    # Assert
    await assert_matlab_state(app_state_fixture, "starting", FIVE_MAX_TRIES)


async def assert_matlab_state(app_state_fixture, expected_matlab_status, count):
    """Tries to assert the MATLAB state to expected_matlab_status for count times.
    Will raise Assertion error after.

    The count is needed to decrease flakiness of this tests when run on different platforms.

    Args:
        app_state_fixture (AppState): Instance of AppState class.
        expected_matlab_status (str): Expected MATLAB status
        count (int): Max tries for assertion before AssertionError is raised.

    Raises:
        AssertionError: Raised when assertion fails after 'count' tries
    """
    i = 0
    while i < count:
        try:
            assert app_state_fixture.get_matlab_state() == expected_matlab_status
            return

        except:
            await asyncio.sleep(CHECK_MATLAB_STATUS_INTERVAL)

        i += 1

    raise AssertionError(
        f"MATLAB status failed to change to '{expected_matlab_status}'"
    )


@pytest.mark.parametrize(
    "matlab_ready_file, expected_matlab_status",
    [
        (None, "starting"),
        (Path("dummy"), "up"),
    ],
    ids=[
        "no_matlab_ready_file_formed",
        "matlab_ready_file_created",
    ],
)
async def test_check_matlab_connector_status_auto_updates_based_on_matlab_ready_file(
    mocker, app_state_fixture, matlab_ready_file, expected_matlab_status
):
    """Test to check if the status of MATLAB is updated automatically

    Args:
        mocker (mocker): Built-in pytest fixture
        app_state_fixture (AppState): Object of AppState class with defaults set
        matlab_ready_file (Path): Path to the ready file
        expected_matlab_status (str): Expected MATLAB status
    """
    # Arrange
    mocker.patch.object(
        AppState,
        "_are_required_processes_ready",
        return_value=True,
    )
    if matlab_ready_file:
        matlab_ready_file.touch()
        print("File eixts ", matlab_ready_file.exists())

    app_state_fixture.matlab_session_files["matlab_ready_file"] = matlab_ready_file

    mock_xvfb = Mock_xvfb(None, 12345)
    mock_matlab = Mock_matlab(None, 12346)

    # Patching xvfb subprocess
    mocker.patch("matlab_proxy.util.xvfb.start", return_value=(mock_xvfb, ":12345"))

    # Patching xvfb subprocess
    mocker.patch.object(
        AppState, "_AppState__start_matlab_process", return_value=mock_matlab
    )

    # MATLAB state should be 'down' first
    assert app_state_fixture.get_matlab_state() == "down"

    mocker.patch.object(
        AppState, "_AppState__matlab_stderr_reader_posix", new=AsyncMock()
    )
    mocker.patch.object(
        AppState, "_AppState__track_embedded_connector_state", new=AsyncMock()
    )
    mocker.patch.object(AppState, "_AppState__update_matlab_port", new=AsyncMock())
    mocker.patch(
        "matlab_proxy.app_state.mwi.embedded_connector.request.get_state",
        return_value="up",
    )

    # Act
    await app_state_fixture.start_matlab()

    if matlab_ready_file:
        app_state_fixture.matlab_session_files["matlab_ready_file"].touch()

    # Nothing to act upon as the _update_matlab_state() is started by start_matlab().
    # Have to wait here for the atleast the same interval as the __update_matlab_state_based_on_endpoint_to_use()
    # for the MATLAB status to update from 'down' to 'up'

    # Assert
    await asyncio.sleep(CHECK_MATLAB_STATUS_INTERVAL)
    await assert_matlab_state(app_state_fixture, expected_matlab_status, FIVE_MAX_TRIES)


async def test_update_matlab_state_switches_to_busy_endpoint(
    mocker, tmp_path, app_state_fixture
):
    """Test to check if the endpoint to determine MATLAB state changes from the ping
    endpoint to busy status endpoint after the first successful ping request.

    Args:
        mocker (mocker): Built-in pytest fixture
        tmp_path (Path): Built-in pytest fixture
        app_state_fixture (AppState): Object of AppState class with defaults set
    """
    # Arrange
    # Setup mocks for the first ping request to be successful
    mock_xvfb = Mock_xvfb(None, 12345)
    mock_matlab = Mock_matlab(None, 12346)

    # Patching xvfb subprocess
    mocker.patch("matlab_proxy.util.xvfb.start", return_value=(mock_xvfb, ":12345"))

    # Patching xvfb subprocess
    mocker.patch.object(
        AppState, "_AppState__start_matlab_process", return_value=mock_matlab
    )
    mocker.patch.object(
        AppState,
        "_are_required_processes_ready",
        return_value=True,
    )
    mocker.patch(
        "matlab_proxy.app_state.mwi.embedded_connector.request.get_state",
        return_value="up",
    )
    mocker.patch.object(
        AppState, "_AppState__matlab_stderr_reader_posix", new=AsyncMock()
    )
    mocker.patch.object(
        AppState, "_AppState__track_embedded_connector_state", new=AsyncMock()
    )
    mocker.patch.object(AppState, "_AppState__update_matlab_port", new=AsyncMock())

    # MATLAB state should be 'down' first
    assert app_state_fixture.get_matlab_state() == "down"

    await app_state_fixture.start_matlab()

    tmp_file = tmp_path / Path("dummy")
    tmp_file.touch()
    app_state_fixture.matlab_session_files["matlab_ready_file"] = tmp_file
    mocked_busy_status_endpoint_function = mocker.patch.object(
        app_state_fixture, "_AppState__update_matlab_state_using_busy_status_endpoint"
    )

    # Act
    # Nothing to act upon as the _update_matlab_state() is started automatically in the constructor.
    # Have to wait here for the atleast the same interval as the __update_matlab_state_based_on_endpoint_to_use()
    # for the MATLAB status to update from 'down'

    # Wait for the ping endpoint request. Waiting for more time than what
    # is needed to decrease flakiness of this test on different platforms.
    await asyncio.sleep(1 * FIVE_MAX_TRIES)

    # Assert
    assert mocked_busy_status_endpoint_function.call_count > 1


async def test_get_licensing_env_vars_mhlm(app_state_fixture, mocker):
    """Test that mhlm licensing returns correct env vars after fetching access token."""
    # Arrange
    app_state_fixture.licensing = {
        "type": "mhlm",
        "identity_token": "test_token",
        "source_id": "test_source",
        "entitlement_id": "test_entitlement",
    }
    app_state_fixture.settings["mwa_api_endpoint"] = "http://fake-api"

    mock_fetch = mocker.patch(
        "matlab_proxy.app_state.mw.fetch_access_token",
        new_callable=AsyncMock,
        return_value={"token": "access_token_value"},
    )

    # Act
    result = await app_state_fixture._AppState__get_licensing_env_vars()

    # Assert
    mock_fetch.assert_called_once_with("http://fake-api", "test_token", "test_source")
    assert result["MLM_WEB_LICENSE"] == "true"
    assert result["MLM_WEB_USER_CRED"] == "access_token_value"
    assert result["MLM_WEB_ID"] == "test_entitlement"
    assert "MHLM_CONTEXT" in result


async def test_get_licensing_env_vars_mhlm_raises_on_error(app_state_fixture, mocker):
    """Test that OnlineLicensingError propagates from mhlm licensing path."""
    # Arrange
    app_state_fixture.licensing = {
        "type": "mhlm",
        "identity_token": "test_token",
        "source_id": "test_source",
        "entitlement_id": "test_entitlement",
    }
    app_state_fixture.settings["mwa_api_endpoint"] = "http://fake-api"

    mocker.patch(
        "matlab_proxy.app_state.mw.fetch_access_token",
        new_callable=AsyncMock,
        side_effect=OnlineLicensingError("token fetch failed"),
    )

    # Act & Assert
    with pytest.raises(OnlineLicensingError):
        await app_state_fixture._AppState__get_licensing_env_vars()


async def test_get_licensing_env_vars_nlm(app_state_fixture):
    """Test that nlm licensing returns MLM_LICENSE_FILE with connection string."""
    # Arrange
    app_state_fixture.licensing = {
        "type": "nlm",
        "conn_str": "27000@license-server",
    }

    # Act
    result = await app_state_fixture._AppState__get_licensing_env_vars()

    # Assert
    assert result == {"MLM_LICENSE_FILE": "27000@license-server"}


async def test_get_licensing_env_vars_existing_license(app_state_fixture):
    """Test that existing_license returns an empty dict."""
    # Arrange
    app_state_fixture.licensing = {"type": "existing_license"}

    # Act
    result = await app_state_fixture._AppState__get_licensing_env_vars()

    # Assert
    assert result == {}


@pytest.mark.parametrize(
    "returncode, logs, expect_error, expected_log",
    [
        (1, [b"MATLAB crashed"], True, "MATLAB crashed"),
        (0, [b"Some output"], False, "MATLAB stderr:\nSome output"),
        (1, [], True, None),
        (0, [], False, None),
        (0, [b"\n", b"  \n"], False, None),
    ],
    ids=[
        "non-zero exit with logs sets an error",
        "zero exit with logs prints them",
        "non-zero exit without logs sets an error",
        "zero exit without logs only reports the code",
        "blank logs are treated as no logs",
    ],
)
async def test_handle_matlab_output(
    app_state_fixture, mocker, caplog, returncode, logs, expect_error, expected_log
):
    """Test that the exit code is reported, logs are printed when present and an error is set for non-zero exits."""
    # Arrange
    mocker.patch("matlab_proxy.app_state.system.is_posix", return_value=True)
    app_state_fixture.processes["matlab"] = Mock_matlab(returncode=returncode, pid=1)
    app_state_fixture.logs["matlab"].extend(logs)
    # MATLAB is being stopped by matlab-proxy; errors must still be reported.
    app_state_fixture._AppState__matlab_state = "stopping"

    # Act
    with caplog.at_level(logging.INFO, logger="MATLABProxyApp"):
        await app_state_fixture.handle_matlab_output()

    # Assert
    assert f"MATLAB has exited with code: {returncode}" in caplog.text
    assert isinstance(app_state_fixture.error, MatlabError) == expect_error
    if expected_log:
        assert expected_log in caplog.text
    else:
        assert "MATLAB stderr:" not in caplog.text


@pytest.mark.parametrize(
    "returncode, expect_error",
    [(0, False), (1, True), (15, True)],
    ids=["clean exit", "non-zero exit", "killed by matlab-proxy"],
)
async def test_handle_matlab_output_windows(
    app_state_fixture, mocker, caplog, returncode, expect_error
):
    """Test that on Windows the exit code comes from psutil's blocking wait() and is reported like on POSIX."""
    # Arrange
    mocker.patch("matlab_proxy.app_state.system.is_posix", return_value=False)
    matlab = MagicMock()
    matlab.wait.return_value = returncode
    app_state_fixture.processes["matlab"] = matlab

    # Act
    with caplog.at_level(logging.INFO, logger="MATLABProxyApp"):
        await app_state_fixture.handle_matlab_output()

    # Assert
    matlab.wait.assert_called_once_with()
    assert f"MATLAB has exited with code: {returncode}" in caplog.text
    assert isinstance(app_state_fixture.error, MatlabError) == expect_error


async def test_handle_matlab_output_windows_without_exit_code(
    app_state_fixture, mocker, caplog
):
    """Test that on Windows a missing exit code is logged and not reported as an error."""
    # Arrange
    mocker.patch("matlab_proxy.app_state.system.is_posix", return_value=False)
    matlab = MagicMock()
    matlab.wait.return_value = None
    app_state_fixture.processes["matlab"] = matlab

    # Act
    with caplog.at_level(logging.INFO, logger="MATLABProxyApp"):
        await app_state_fixture.handle_matlab_output()

    # Assert
    assert "Its exit code is not available" in caplog.text
    assert app_state_fixture.error is None


# ---------------------------------------------------------------------------
# OAuth 2.0 device code licensing
# ---------------------------------------------------------------------------


def _make_oauth_app_state(tmp_path, client_id="mw-cpi-matlab-proxy"):
    """Build a bare AppState wired with a temp cache file and OAuth settings.

    Uses AppState directly (no server tasks) as the persistence/restore paths
    under test do not require the running event-loop tasks.
    """
    tmp_file = tmp_path / "parent_1" / "parent_2" / "proxy_app_config.json"
    settings = {
        "matlab_config_file": tmp_file,
        "error": None,
        "warnings": [],
        "matlab_version": "R2024b",
        "mwi_idle_timeout": None,
        "oauth_client_id": client_id,
        "oauth_endpoint": "https://signin.mathworks.com",
        "mhlm_api_endpoint": "https://licensing.mathworks.com/mls/service/v1/entitlement/list",
        "dpop_key": None,
    }
    return AppState(settings=settings)


def _oauth_token_response(email="user@example.com", entitlements_single=True):
    """A representative MathWorks OAuth token response (nested mwa_token)."""
    return {
        "mwa_token": {
            "accessTokenString": "access-token-abc",
            "expirationDate": "2030-01-15T10:30:00.000+0000",
            "referenceDetail": {
                "email": email,
                "firstName": "John",
                "lastName": "Doe",
                "displayName": "John Doe",
                "userId": "12345",
            },
        },
        "refresh_token": "refresh-token-xyz",
        "refresh_expires_in": 3600,
    }


async def test_set_licensing_from_token_response_parses_nested_mwa_token(
    tmp_path, mocker
):
    """Token-response parsing must lift fields out of the nested mwa_token object,
    fetch entitlements, and auto-select when only one is returned."""
    app_state = _make_oauth_app_state(tmp_path)
    mocker.patch.object(
        mw,
        "fetch_entitlements",
        new=AsyncMock(return_value=[{"id": "ent-1", "label": "MATLAB"}]),
    )

    before_expiry = datetime.now(timezone.utc) + timedelta(seconds=3600)
    await app_state.set_licensing_from_token_response(_oauth_token_response())
    after_expiry = datetime.now(timezone.utc) + timedelta(seconds=3600)

    lic = app_state.licensing
    assert lic["type"] == "oauth"
    assert lic["client_id"] == "mw-cpi-matlab-proxy"
    assert lic["source_id"] == "mw-cpi-matlab-proxy"
    assert lic["email_addr"] == "user@example.com"
    assert lic["first_name"] == "John"
    assert lic["token"] == "access-token-abc"
    assert lic["refresh_token"] == "refresh-token-xyz"
    # A single entitlement is auto-selected.
    assert lic["entitlement_id"] == "ent-1"
    # The durable expiry comes from the server-provided lifetime.
    refresh_token_expiry = datetime.fromisoformat(lic["refresh_token_expiry"])
    assert before_expiry <= refresh_token_expiry <= after_expiry


async def test_set_licensing_from_token_response_handles_entitlement_error(
    tmp_path, mocker
):
    """An invalid entitlement must clear partial OAuth state and propagate the
    error so the caller can present it in the appropriate context."""
    app_state = _make_oauth_app_state(tmp_path)
    error = EntitlementError(
        "Your MathWorks account is not linked to a valid MATLAB license."
    )
    mocker.patch.object(
        mw,
        "fetch_entitlements",
        new=AsyncMock(side_effect=error),
    )

    with pytest.raises(EntitlementError) as exc_info:
        await app_state.set_licensing_from_token_response(_oauth_token_response())

    assert exc_info.value is error
    assert app_state.licensing is None
    assert app_state.settings["matlab_config_file"].exists() is False


async def test_set_licensing_from_token_response_allows_missing_refresh_expiry(
    tmp_path, mocker
):
    """A successful response need not include optional refresh-expiry metadata."""
    app_state = _make_oauth_app_state(tmp_path)
    mocker.patch.object(
        mw,
        "fetch_entitlements",
        new=AsyncMock(return_value=[{"id": "ent-1", "label": "MATLAB"}]),
    )
    token_response = _oauth_token_response()
    token_response.pop("refresh_expires_in")

    await app_state.set_licensing_from_token_response(token_response)

    assert app_state.licensing["refresh_token"] == "refresh-token-xyz"
    assert app_state.licensing["refresh_token_expiry"] is None


async def test_set_licensing_from_token_response_no_autoselect_when_multiple(
    tmp_path, mocker
):
    """With more than one entitlement, no entitlement is auto-selected."""
    app_state = _make_oauth_app_state(tmp_path)
    mocker.patch.object(
        mw,
        "fetch_entitlements",
        new=AsyncMock(
            return_value=[
                {"id": "ent-1", "label": "MATLAB"},
                {"id": "ent-2", "label": "Simulink"},
            ]
        ),
    )

    await app_state.set_licensing_from_token_response(_oauth_token_response())

    assert app_state.licensing["entitlement_id"] is None
    assert len(app_state.licensing["entitlements"]) == 2


async def test_persist_oauth_config_data_writes_clients_array(tmp_path, mocker):
    """OAuth licensing must persist into a multi-client clients[] array, storing the
    durable credential (refresh_token + serialized dpop_key) but NOT the access token.
    """
    app_state = _make_oauth_app_state(tmp_path)
    dpop_key = DPoPKey()
    app_state.settings["dpop_key"] = dpop_key
    mocker.patch.object(
        mw,
        "fetch_entitlements",
        new=AsyncMock(return_value=[{"id": "ent-1", "label": "MATLAB"}]),
    )

    await app_state.set_licensing_from_token_response(_oauth_token_response())

    with open(app_state.settings["matlab_config_file"]) as f:
        cached = json.load(f)

    assert cached["licensing"]["type"] == "oauth"
    clients = cached["licensing"]["clients"]
    assert len(clients) == 1
    entry = clients[0]
    assert entry["client_id"] == "mw-cpi-matlab-proxy"
    assert entry["refresh_token"] == "refresh-token-xyz"
    assert entry["entitlement_id"] == "ent-1"
    assert entry["dpop_key"]["private_key_pem"].startswith("-----BEGIN PRIVATE KEY")
    assert entry["matlab"]["version"] == "R2024b"
    # The ephemeral access token must never be persisted.
    assert "token" not in entry


async def test_persist_oauth_preserves_other_clients(tmp_path, mocker):
    """Persisting one client must not clobber another integration's cached entry
    in the shared config file."""
    app_state = _make_oauth_app_state(tmp_path)
    mocker.patch.object(
        mw,
        "fetch_entitlements",
        new=AsyncMock(return_value=[{"id": "ent-1", "label": "MATLAB"}]),
    )

    # Pre-seed the shared file with a different integration's client entry.
    cfg_file = app_state.settings["matlab_config_file"]
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    with open(cfg_file, "w") as f:
        json.dump(
            {
                "licensing": {
                    "type": "oauth",
                    "clients": [
                        {
                            "client_id": "some-other-integration",
                            "refresh_token": "keep-me",
                        }
                    ],
                }
            },
            f,
        )

    await app_state.set_licensing_from_token_response(_oauth_token_response())

    with open(cfg_file) as f:
        cached = json.load(f)
    client_ids = {c["client_id"] for c in cached["licensing"]["clients"]}
    assert client_ids == {"some-other-integration", "mw-cpi-matlab-proxy"}


def test_remove_oauth_client_entry_removes_only_matching(tmp_path):
    """Removing a client entry must drop only that client, leaving others intact."""
    app_state = _make_oauth_app_state(tmp_path)
    cfg_file = app_state.settings["matlab_config_file"]
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    with open(cfg_file, "w") as f:
        json.dump(
            {
                "licensing": {
                    "type": "oauth",
                    "clients": [
                        {"client_id": "mw-cpi-matlab-proxy", "refresh_token": "a"},
                        {"client_id": "some-other-integration", "refresh_token": "b"},
                    ],
                }
            },
            f,
        )

    app_state._remove_oauth_client_entry("mw-cpi-matlab-proxy")

    with open(cfg_file) as f:
        cached = json.load(f)
    remaining = [c["client_id"] for c in cached["licensing"]["clients"]]
    assert remaining == ["some-other-integration"]


def test_remove_oauth_client_entry_deletes_file_when_empty(tmp_path):
    """When the last client is removed, the whole cached config file is deleted."""
    app_state = _make_oauth_app_state(tmp_path)
    cfg_file = app_state.settings["matlab_config_file"]
    cfg_file.parent.mkdir(parents=True, exist_ok=True)
    with open(cfg_file, "w") as f:
        json.dump(
            {
                "licensing": {
                    "type": "oauth",
                    "clients": [
                        {"client_id": "mw-cpi-matlab-proxy", "refresh_token": "a"}
                    ],
                }
            },
            f,
        )

    app_state._remove_oauth_client_entry("mw-cpi-matlab-proxy")

    assert cfg_file.exists() is False


async def test_init_oauth_from_cache_finds_matching_client_and_refreshes(
    tmp_path, mocker
):
    """Cache restore must locate this client's entry by client_id, load its DPoP key,
    and refresh to obtain a fresh access token."""
    app_state = _make_oauth_app_state(tmp_path)
    dpop_key = DPoPKey()
    future_expiry = (datetime.now(timezone.utc) + timedelta(days=30)).isoformat()

    # A refresh is always attempted on restore; stub it out.
    refresh = mocker.patch.object(
        app_state, "_refresh_oauth_licensing", new=AsyncMock()
    )

    licensing = {
        "type": "oauth",
        "clients": [
            {
                "client_id": "mw-cpi-matlab-proxy",
                "refresh_token": "refresh-abc",
                "refresh_token_expiry": future_expiry,
                "entitlement_id": "ent-1",
                "entitlements": [{"id": "ent-1", "label": "MATLAB"}],
                "email_addr": "user@example.com",
                "dpop_key": dpop_key.to_dict(),
                "matlab": {"version": "R2024b"},
            }
        ],
    }

    await app_state._init_oauth_licensing_from_cache(licensing)

    refresh.assert_awaited_once()
    assert app_state.licensing["client_id"] == "mw-cpi-matlab-proxy"
    assert app_state.licensing["refresh_token"] == "refresh-abc"
    # The persisted DPoP key is restored into settings for reuse on refresh.
    assert isinstance(app_state.settings["dpop_key"], DPoPKey)


async def test_init_oauth_from_cache_preserves_identity_when_refresh_omits_it(
    tmp_path, mocker
):
    """Refreshing cached OAuth licensing must not erase cached user identity.

    The device-code token exchange returns referenceDetail, but the refresh
    endpoint may omit this stable profile metadata.
    """
    app_state = _make_oauth_app_state(tmp_path)
    app_state.settings["mwi_use_existing_license"] = False

    identity = {
        "email_addr": "user@example.com",
        "first_name": "John",
        "last_name": "Doe",
        "display_name": "John Doe",
        "user_id": "12345",
    }
    entitlements = [{"id": "ent-1", "label": "MATLAB"}]
    cached_config = {
        "licensing": {
            "type": "oauth",
            "clients": [
                {
                    "client_id": "mw-cpi-matlab-proxy",
                    "refresh_token": "refresh-abc",
                    "refresh_token_expiry": (
                        datetime.now(timezone.utc) + timedelta(days=30)
                    ).isoformat(),
                    "entitlement_id": "ent-1",
                    "entitlements": entitlements,
                    "dpop_key": DPoPKey().to_dict(),
                    "matlab": {"version": "R2024b"},
                    **identity,
                }
            ],
        }
    }
    config_file = app_state.settings["matlab_config_file"]
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(json.dumps(cached_config))

    refresh_response = _oauth_token_response()
    refresh_response["mwa_token"].pop("referenceDetail")
    mocker.patch.object(
        mw,
        "refresh_oauth_token",
        new=AsyncMock(return_value=refresh_response),
    )
    mocker.patch.object(
        mw,
        "fetch_entitlements",
        new=AsyncMock(return_value=entitlements),
    )

    await app_state.init_licensing()

    in_memory_identity = {field: app_state.licensing[field] for field in identity}
    assert in_memory_identity == identity

    persisted_entry = json.loads(config_file.read_text())["licensing"]["clients"][0]
    persisted_identity = {field: persisted_entry[field] for field in identity}
    assert persisted_identity == identity
    assert persisted_entry["refresh_token"] == "refresh-token-xyz"


async def test_init_oauth_from_cache_no_matching_client_requires_signin(
    tmp_path, mocker
):
    """If no cached entry matches this client_id, licensing is cleared (sign-in required)."""
    app_state = _make_oauth_app_state(tmp_path)
    refresh = mocker.patch.object(
        app_state, "_refresh_oauth_licensing", new=AsyncMock()
    )

    licensing = {
        "type": "oauth",
        "clients": [
            {"client_id": "some-other-integration", "refresh_token": "refresh-abc"}
        ],
    }

    await app_state._init_oauth_licensing_from_cache(licensing)

    assert app_state.licensing is None
    refresh.assert_not_awaited()


async def test_init_oauth_from_cache_expired_refresh_token_requires_signin(
    tmp_path, mocker
):
    """A cached refresh token past its computed expiry short-circuits to sign-in
    (no doomed refresh call) and drops the entry."""
    app_state = _make_oauth_app_state(tmp_path)
    refresh = mocker.patch.object(
        app_state, "_refresh_oauth_licensing", new=AsyncMock()
    )
    remove = mocker.patch.object(app_state, "_remove_oauth_client_entry")
    past_expiry = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()

    licensing = {
        "type": "oauth",
        "clients": [
            {
                "client_id": "mw-cpi-matlab-proxy",
                "refresh_token": "refresh-abc",
                "refresh_token_expiry": past_expiry,
                "dpop_key": DPoPKey().to_dict(),
            }
        ],
    }

    await app_state._init_oauth_licensing_from_cache(licensing)

    assert app_state.licensing is None
    refresh.assert_not_awaited()
    remove.assert_called_once_with("mw-cpi-matlab-proxy")


async def test_init_oauth_from_cache_ignored_when_no_client_id_configured(
    tmp_path, mocker
):
    """If this config has no oauth_client_id, cached OAuth data is ignored (fall back)."""
    app_state = _make_oauth_app_state(tmp_path)
    app_state.settings["oauth_client_id"] = None
    refresh = mocker.patch.object(
        app_state, "_refresh_oauth_licensing", new=AsyncMock()
    )

    licensing = {
        "type": "oauth",
        "clients": [
            {"client_id": "mw-cpi-matlab-proxy", "refresh_token": "refresh-abc"}
        ],
    }

    await app_state._init_oauth_licensing_from_cache(licensing)

    assert app_state.licensing is None
    refresh.assert_not_awaited()
