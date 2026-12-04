# Copyright 2026 The MathWorks, Inc.

import asyncio
import os

import pytest

from matlab_proxy.util import xvfb
from matlab_proxy.util import system
from matlab_proxy.util.mwi.exceptions import XvfbError

"""This file tests methods defined in xvfb.py file
"""


@pytest.fixture(autouse=True)
def mock_is_linux(mocker):
    """xvfb.start() asserts it is only invoked on Linux; force that here so the
    launch logic can be exercised regardless of the host OS."""
    mocker.patch("matlab_proxy.util.xvfb.system.is_linux", return_value=True)


@pytest.fixture(name="mock_spawn")
def mock_spawn_fixture(mocker):
    """Stubs out the pipe/command builder and the low-level spawn so start() can be
    tested without launching a real Xvfb. Returns the patched spawn mock."""
    mocker.patch(
        "matlab_proxy.util.xvfb._create_xvfb_cmd", return_value=(["Xvfb"], (3, 4))
    )
    fake_process = mocker.MagicMock(pid=1234)
    mock = mocker.patch(
        "matlab_proxy.util.xvfb._create_xvfb_process", return_value=(fake_process, "2")
    )
    mock.fake_process = fake_process
    return mock


def test_is_available_true(mocker):
    mocker.patch("shutil.which", return_value="/usr/bin/Xvfb")
    assert xvfb.is_available() is True


def test_is_available_false(mocker):
    mocker.patch("shutil.which", return_value=None)
    assert xvfb.is_available() is False


async def test_asserts_on_non_linux(mocker):
    """xvfb.start() must refuse to run on non-Linux systems."""
    mocker.patch("matlab_proxy.util.xvfb.system.is_linux", return_value=False)
    with pytest.raises(AssertionError):
        await xvfb.start()


async def test_start_returns_none_when_not_installed(mocker):
    """With Xvfb not on PATH, start() warns and returns None (MATLAB runs headless)."""
    mocker.patch("shutil.which", return_value=None)
    assert await xvfb.start() is None


async def test_start_returns_process_and_display(mocker, mock_spawn):
    """On success, start() returns the process and a ':'-prefixed display."""
    mocker.patch("shutil.which", return_value="/usr/bin/Xvfb")

    result = await xvfb.start()

    assert result == (mock_spawn.fake_process, ":2")


async def test_start_raises_when_installed_but_fails(mocker, mock_spawn):
    """An installed Xvfb that fails to launch surfaces as XvfbError."""
    mocker.patch("shutil.which", return_value="/usr/bin/Xvfb")
    mock_spawn.side_effect = XvfbError("boom")

    with pytest.raises(XvfbError):
        await xvfb.start()


async def test_start_filters_mwi_env(mocker, monkeypatch, mock_spawn):
    """start() must not leak matlab-proxy's own MWI_-prefixed env into Xvfb."""
    mocker.patch("shutil.which", return_value="/usr/bin/Xvfb")
    monkeypatch.setenv("MWI_AUTH_TOKEN", "secret")
    monkeypatch.setenv("PATH_LIKE", "keep-me")

    await xvfb.start()

    env = mock_spawn.call_args.args[2]
    assert "MWI_AUTH_TOKEN" not in env
    assert env.get("PATH_LIKE") == "keep-me"


@pytest.mark.skipif(
    not system.is_linux(),
    reason="os.pipe2 and loop.add_reader are only used on linux",
)
async def test_create_xvfb_process_cancelled_kills_xvfb_and_closes_pipe(mocker):
    """Cancelling the wait for the display number kills Xvfb (it runs in its own
    session and is not yet tracked by app_state) and closes both pipe descriptors."""
    fake_process = mocker.MagicMock(returncode=None)
    mocker.patch(
        "matlab_proxy.util.xvfb.asyncio.create_subprocess_exec",
        new_callable=mocker.AsyncMock,
        return_value=fake_process,
    )
    mocker.patch("matlab_proxy.util.xvfb.get_process_startup_timeout", return_value=60)
    xvfb_cmd, (read_fd, write_fd) = xvfb._create_xvfb_cmd()

    task = asyncio.create_task(
        xvfb._create_xvfb_process(xvfb_cmd, (read_fd, write_fd), {})
    )
    # Let the task run up to the wait for the display number.
    await asyncio.sleep(0)
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    fake_process.kill.assert_called_once()
    with pytest.raises(OSError):
        os.fstat(read_fd)
    with pytest.raises(OSError):
        os.fstat(write_fd)


@pytest.mark.skipif(
    not system.is_linux(),
    reason="os.pipe2 and loop.add_reader are only used on linux",
)
async def test_create_xvfb_process_timeout_closes_pipe(mocker):
    """When Xvfb reports no display number within the timeout, XvfbError is raised
    and both pipe descriptors are closed."""
    fake_process = mocker.MagicMock(returncode=None)
    fake_process.stderr.at_eof.return_value = True
    fake_process.wait = mocker.AsyncMock()
    mocker.patch(
        "matlab_proxy.util.xvfb.asyncio.create_subprocess_exec",
        new_callable=mocker.AsyncMock,
        return_value=fake_process,
    )
    mocker.patch(
        "matlab_proxy.util.xvfb.get_process_startup_timeout", return_value=0.01
    )
    xvfb_cmd, (read_fd, write_fd) = xvfb._create_xvfb_cmd()

    with pytest.raises(XvfbError):
        await xvfb._create_xvfb_process(xvfb_cmd, (read_fd, write_fd), {})

    fake_process.kill.assert_not_called()
    with pytest.raises(OSError):
        os.fstat(read_fd)
    with pytest.raises(OSError):
        os.fstat(write_fd)


@pytest.mark.skipif(
    not system.is_linux(),
    reason="Xvfb is only required on linux based operating systems",
)
async def test_start_launches_unique_displays():
    """Two Xvfb processes started with -displayfd get unique display numbers."""
    if not xvfb.is_available():
        pytest.skip("Xvfb is not installed on this system")

    result_1 = await xvfb.start()
    result_2 = await xvfb.start()

    assert result_1 is not None and result_2 is not None
    xvfb_1, display_1 = result_1
    xvfb_2, display_2 = result_2

    assert display_1 != display_2

    # Clean up
    xvfb_1.terminate()
    await xvfb_1.wait()
    xvfb_2.terminate()
    await xvfb_2.wait()
