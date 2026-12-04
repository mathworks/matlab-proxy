# Copyright 2026 The MathWorks, Inc.

"""Tests for matlab_proxy/util/mwi/lifecycle_hooks.py."""

import asyncio
import logging
import os
import threading
import time
from pathlib import Path

import pytest

from matlab_proxy import constants
from matlab_proxy.util.mwi import environment_variables as mwi_env
from matlab_proxy.util.mwi import shutdown_hooks, startup_hooks
from matlab_proxy.util.mwi.lifecycle_hooks import LifecycleHooks


def _write(dir_path: Path, name: str, content: str = "") -> Path:
    file_path = dir_path / name
    file_path.write_text(content)
    return file_path


def _marker_hook(marker: Path, sleep_s: float = 0.0, exit_code: int = 0) -> str:
    return (
        "import pathlib, sys, time\n"
        f"time.sleep({sleep_s})\n"
        f"pathlib.Path(r'{marker}').touch()\n"
        f"sys.exit({exit_code})\n"
    )


class _FakeState:
    def __init__(self, mwi_logs_dir=None):
        self.settings = {"app_port": "8888", "base_url": "/matlab"}
        self.exit_reason = constants.ExitReason.NORMAL_SHUTDOWN
        self.mwi_logs_dir = mwi_logs_dir


@pytest.fixture(autouse=True)
def _no_hook_env(monkeypatch):
    for name in (
        mwi_env.get_env_name_startup_hooks_dir(),
        mwi_env.get_env_name_startup_hooks_timeout(),
        mwi_env.get_env_name_startup_hooks_strict(),
        mwi_env.get_env_name_shutdown_hooks_dir(),
        mwi_env.get_env_name_shutdown_hooks_timeout(),
        mwi_env.get_env_name_shutdown_hooks_parallel(),
        mwi_env.get_env_name_hooksinfo_log_dir(),
    ):
        monkeypatch.delenv(name, raising=False)


def _capture_runs(monkeypatch, module, name, result):
    calls = []

    def fake_run(hooks_dir, **kwargs):
        calls.append({"hooks_dir": hooks_dir, **kwargs})
        return result

    monkeypatch.setattr(module, name, fake_run)
    return calls


def _capture_startup_runs(monkeypatch):
    return _capture_runs(
        monkeypatch,
        startup_hooks,
        "run_startup_hooks",
        startup_hooks.StartupRunResult([], False),
    )


def _capture_shutdown_runs(monkeypatch):
    return _capture_runs(
        monkeypatch,
        shutdown_hooks,
        "run_shutdown_hooks",
        shutdown_hooks.ShutdownRunResult([]),
    )


# --- configuration ---


def test_config_warnings_are_logged_once_and_passed_to_every_run(
    tmp_path, monkeypatch, caplog
):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(tmp_path))
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_timeout(), "abc")
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_dir(), str(tmp_path))
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_strict(), "yes")
    startup_calls = _capture_startup_runs(monkeypatch)
    shutdown_calls = _capture_shutdown_runs(monkeypatch)

    with caplog.at_level(logging.WARNING):
        hooks = LifecycleHooks()
        asyncio.run(hooks.run_startup_hooks(_FakeState()))
        hooks.check_shutdown_configuration()
        asyncio.run(hooks.run_shutdown_hooks(_FakeState()))

    timeout_name = mwi_env.get_env_name_shutdown_hooks_timeout()
    strict_name = mwi_env.get_env_name_startup_hooks_strict()
    messages = [r.getMessage() for r in caplog.records]
    assert sum(m.startswith(timeout_name) for m in messages) == 1
    assert sum(m.startswith(strict_name) for m in messages) == 1
    assert startup_calls[0]["config_warnings"][0].startswith(strict_name)
    assert shutdown_calls[0]["config_warnings"][0].startswith(timeout_name)
    assert shutdown_calls[0]["timeout"] == 30


def test_config_is_read_when_created(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(tmp_path))
    hooks = LifecycleHooks()
    monkeypatch.delenv(mwi_env.get_env_name_shutdown_hooks_dir())

    assert hooks.shutdown_config.dirs == [str(tmp_path)]


def test_no_warnings_when_hooks_are_not_configured(monkeypatch, caplog):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_timeout(), "abc")
    with caplog.at_level(logging.WARNING):
        hooks = LifecycleHooks()
    assert hooks.shutdown_config.warnings == []
    assert not caplog.records


# --- startup ---


@pytest.mark.asyncio
async def test_startup_noop_without_env():
    result = await LifecycleHooks().run_startup_hooks(_FakeState())
    assert result.results == [] and result.aborted is False


@pytest.mark.asyncio
async def test_startup_passes_context(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_dir(), str(tmp_path))
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_timeout(), "7")
    calls = _capture_startup_runs(monkeypatch)

    await LifecycleHooks().run_startup_hooks(_FakeState(mwi_logs_dir=tmp_path / "l"))

    assert calls[0]["hooks_dir"] == [str(tmp_path)]
    assert calls[0]["timeout"] == 7
    assert calls[0]["strict"] is False
    assert calls[0]["app_port"] == "8888"
    assert calls[0]["base_url"] == "/matlab"
    assert calls[0]["log_dir"] == str(tmp_path / "l")
    assert calls[0]["matlab_proxy_pid"] == os.getpid()


@pytest.mark.asyncio
async def test_startup_advisory_failure_does_not_raise(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_dir(), str(tmp_path))
    _write(tmp_path, "10-fail.py", _marker_hook(tmp_path / "ran", exit_code=1))

    result = await LifecycleHooks().run_startup_hooks(
        _FakeState(mwi_logs_dir=tmp_path / "logs")
    )

    assert result.results[0].outcome == startup_hooks.OUTCOME_FAILED
    assert result.aborted is False


@pytest.mark.asyncio
async def test_startup_strict_failure_raises_abort(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_dir(), str(tmp_path))
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_strict(), "true")
    _write(tmp_path, "10-fail.py", _marker_hook(tmp_path / "ran", exit_code=1))

    with pytest.raises(startup_hooks.StartupHookAbort) as excinfo:
        await LifecycleHooks().run_startup_hooks(
            _FakeState(mwi_logs_dir=tmp_path / "logs")
        )

    assert excinfo.value.exit_reason == constants.ExitReason.STARTUP_HOOK_FAILED
    assert excinfo.value.hook is not None and excinfo.value.hook.name == "10-fail.py"


@pytest.mark.asyncio
async def test_startup_runner_error_raises_abort_only_in_strict_mode(
    tmp_path, monkeypatch
):
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_dir(), str(tmp_path))

    def boom(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(startup_hooks, "run_startup_hooks", boom)

    result = await LifecycleHooks().run_startup_hooks(_FakeState())
    assert result.results == []

    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_strict(), "true")
    with pytest.raises(startup_hooks.StartupHookAbort):
        await LifecycleHooks().run_startup_hooks(_FakeState())


@pytest.mark.asyncio
async def test_startup_runs_only_once(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_dir(), str(tmp_path))
    calls = _capture_startup_runs(monkeypatch)

    hooks = LifecycleHooks()
    await hooks.run_startup_hooks(_FakeState())
    await hooks.run_startup_hooks(_FakeState())

    assert len(calls) == 1


@pytest.mark.asyncio
async def test_startup_derives_log_dir_when_mwi_logs_dir_unset(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_dir(), str(tmp_path))
    calls = _capture_startup_runs(monkeypatch)

    state = _FakeState(mwi_logs_dir=None)
    state.settings["mwi_logs_root_dir"] = tmp_path / "ports"
    await LifecycleHooks().run_startup_hooks(state)

    assert calls[0]["log_dir"] == str(tmp_path / "ports" / "8888")


def test_interrupt_is_noop_without_a_run():
    LifecycleHooks().interrupt_startup_hooks(wait_timeout=0)


def test_interrupt_stops_startup_and_waits_for_audit(tmp_path, monkeypatch):
    # interrupt_startup_hooks() must return only after the audit log is written.
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    _write(hooks_dir, "10-slow.py", _marker_hook(tmp_path / "slow", sleep_s=30))
    _write(hooks_dir, "20-next.py", _marker_hook(tmp_path / "next"))
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_dir(), str(hooks_dir))
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_timeout(), "60")
    hooks = LifecycleHooks()

    outcome = {}
    runner = threading.Thread(
        target=lambda: outcome.update(
            result=asyncio.run(
                hooks.run_startup_hooks(_FakeState(mwi_logs_dir=log_dir))
            )
        )
    )
    runner.start()
    time.sleep(1)  # let the slow hook start

    start = time.monotonic()
    hooks.interrupt_startup_hooks()
    assert time.monotonic() - start < 5

    content = (log_dir / startup_hooks.audit_log_name("8888")).read_text()
    assert "INTERRUPTED 10-slow.py" in content
    assert "INTERRUPTED before 20-next.py" in content
    runner.join(timeout=10)
    assert outcome["result"].interrupted is True
    assert not (tmp_path / "next").exists()


# --- shutdown ---


@pytest.mark.asyncio
async def test_shutdown_noop_without_env():
    result = await LifecycleHooks().run_shutdown_hooks(_FakeState())
    assert result.results == []


@pytest.mark.asyncio
async def test_shutdown_passes_context(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(tmp_path))
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_timeout(), "12")
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_parallel(), "true")
    calls = _capture_shutdown_runs(monkeypatch)

    state = _FakeState(mwi_logs_dir=tmp_path / "logs")
    state.exit_reason = constants.ExitReason.IDLE_TIMEOUT
    await LifecycleHooks().run_shutdown_hooks(state)

    assert calls[0]["hooks_dir"] == [str(tmp_path)]
    assert calls[0]["exit_reason_name"] == "IDLE_TIMEOUT"
    assert calls[0]["exit_code"] == 100
    assert calls[0]["timeout"] == 12
    assert calls[0]["parallel"] is True
    assert calls[0]["app_port"] == "8888"
    assert calls[0]["base_url"] == "/matlab"
    assert calls[0]["log_dir"] == str(tmp_path / "logs")
    assert calls[0]["matlab_proxy_pid"] == os.getpid()


@pytest.mark.asyncio
async def test_shutdown_bad_config_warns_in_audit_log(tmp_path, monkeypatch):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-a.py")
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(hooks_dir))
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_timeout(), "abc")
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_parallel(), "sometimes")

    result = await LifecycleHooks().run_shutdown_hooks(_FakeState(mwi_logs_dir=log_dir))

    assert result.results[0].outcome == shutdown_hooks.OUTCOME_COMPLETED
    content = (log_dir / shutdown_hooks.audit_log_name("8888")).read_text()
    assert "WARNING  MWI_SHUTDOWN_HOOKS_TIMEOUT" in content
    assert "WARNING  MWI_SHUTDOWN_HOOKS_PARALLEL" in content


@pytest.mark.asyncio
async def test_shutdown_passes_multiple_dirs(tmp_path, monkeypatch):
    dirs = [str(tmp_path / "manager"), str(tmp_path / "user")]
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), os.pathsep.join(dirs))
    calls = _capture_shutdown_runs(monkeypatch)

    await LifecycleHooks().run_shutdown_hooks(_FakeState())

    assert calls[0]["hooks_dir"] == dirs


@pytest.mark.asyncio
async def test_shutdown_derives_log_dir_when_mwi_logs_dir_unset(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(tmp_path))
    calls = _capture_shutdown_runs(monkeypatch)

    state = _FakeState(mwi_logs_dir=None)
    state.settings["mwi_logs_root_dir"] = tmp_path / "ports"
    await LifecycleHooks().run_shutdown_hooks(state)

    assert calls[0]["log_dir"] == str(tmp_path / "ports" / "8888")


@pytest.mark.asyncio
async def test_shutdown_honors_user_log_dir(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(tmp_path))
    user_log_dir = tmp_path / "user_logs"  # does not exist yet
    monkeypatch.setenv(mwi_env.get_env_name_hooksinfo_log_dir(), str(user_log_dir))
    calls = _capture_shutdown_runs(monkeypatch)

    await LifecycleHooks().run_shutdown_hooks(_FakeState(tmp_path / "session"))

    assert calls[0]["log_dir"] == str(user_log_dir)
    assert user_log_dir.is_dir()


@pytest.mark.asyncio
async def test_shutdown_falls_back_when_user_log_dir_unwritable(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(tmp_path))
    # A path under an existing file, so mkdir must fail.
    blocker = _write(tmp_path, "blocker")
    monkeypatch.setenv(
        mwi_env.get_env_name_hooksinfo_log_dir(), str(blocker / "cannot" / "exist")
    )
    calls = _capture_shutdown_runs(monkeypatch)

    session_dir = tmp_path / "session"
    await LifecycleHooks().run_shutdown_hooks(_FakeState(mwi_logs_dir=session_dir))

    assert calls[0]["log_dir"] == str(session_dir)


@pytest.mark.asyncio
async def test_shutdown_runs_only_once(tmp_path, monkeypatch):
    # App cleanup can run more than once.
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(tmp_path))
    calls = _capture_shutdown_runs(monkeypatch)

    hooks = LifecycleHooks()
    for _ in range(3):
        await hooks.run_shutdown_hooks(_FakeState())

    assert len(calls) == 1


@pytest.mark.asyncio
async def test_shutdown_never_raises(monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), "/some/dir")

    def boom(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(shutdown_hooks, "run_shutdown_hooks", boom)

    result = await LifecycleHooks().run_shutdown_hooks(_FakeState())
    assert result.results == []


def test_check_shutdown_configuration_never_raises(monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), "/some/dir")

    def boom(*args, **kwargs):
        raise OSError("x")

    monkeypatch.setattr(shutdown_hooks, "check_configuration", boom)

    assert LifecycleHooks().check_shutdown_configuration() == []
