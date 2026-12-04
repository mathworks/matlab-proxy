# Copyright 2026 The MathWorks, Inc.

"""Tests for matlab_proxy/util/mwi/startup_hooks.py."""

import logging
import os
import signal
import sys
import threading
import time
from pathlib import Path

import pytest

from matlab_proxy import constants
from matlab_proxy.util.mwi import environment_variables as mwi_env
from matlab_proxy.util.mwi import hooks_common, startup_hooks


def _write(dir_path: Path, name: str, content: str = "") -> Path:
    file_path = dir_path / name
    file_path.write_text(content)
    return file_path


def _hook_body(exit_code: int = 0, sleep_s: float = 0.0, stderr: str = "") -> str:
    lines = ["import sys, time"]
    if sleep_s:
        lines.append(f"time.sleep({sleep_s})")
    if stderr:
        lines.append(f"sys.stderr.write({stderr!r})")
    lines.append(f"sys.exit({exit_code})")
    return "\n".join(lines) + "\n"


# --- env var getters ---


def test_get_startup_hooks_dirs_empty_when_unset(monkeypatch):
    monkeypatch.delenv(mwi_env.get_env_name_startup_hooks_dir(), raising=False)
    assert mwi_env.get_startup_hooks_dirs() == []


def test_get_startup_hooks_dirs_splits_on_pathsep(monkeypatch):
    value = os.pathsep.join(["/manager/hooks", "/user/hooks"])
    monkeypatch.setenv(mwi_env.get_env_name_startup_hooks_dir(), value)
    assert mwi_env.get_startup_hooks_dirs() == ["/manager/hooks", "/user/hooks"]


# --- build_hook_environment (phase = STARTUP, shared MWI_HOOKSINFO_*) ---


def test_build_hook_environment_contains_hooksinfo_contract(monkeypatch):
    monkeypatch.setenv("SOME_INHERITED_VAR", "inherited")
    env = startup_hooks.build_hook_environment(
        matlab_proxy_pid=4242,
        app_port="12345",
        base_url="/matlab",
        log_dir="/tmp/logs",
    )

    assert env["SOME_INHERITED_VAR"] == "inherited"
    assert env[mwi_env.get_env_name_hooksinfo_schema()] == str(
        constants.HOOKS_SCHEMA_VERSION
    )
    assert env[mwi_env.get_env_name_hooksinfo_phase()] == "STARTUP"
    assert env[mwi_env.get_env_name_hooksinfo_matlab_proxy_pid()] == "4242"
    assert env[mwi_env.get_env_name_hooksinfo_app_port()] == "12345"
    assert env[mwi_env.get_env_name_hooksinfo_base_url()] == "/matlab"
    assert env[mwi_env.get_env_name_hooksinfo_log_dir()] == "/tmp/logs"
    assert mwi_env.get_env_name_shutdown_exit_reason() not in env
    assert mwi_env.get_env_name_shutdown_exit_code() not in env


def test_build_hook_environment_none_clears_inherited_value(monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_hooksinfo_log_dir(), "/user/requested")
    env = startup_hooks.build_hook_environment(
        matlab_proxy_pid=1,
        app_port="123",
        base_url=None,
        log_dir=None,
    )
    assert mwi_env.get_env_name_hooksinfo_log_dir() not in env
    assert mwi_env.get_env_name_hooksinfo_base_url() not in env


# --- audit_log_name ---


def test_audit_log_name_embeds_port():
    assert startup_hooks.audit_log_name("12345") == "startup_hooks.12345.log"


def test_audit_log_name_without_port():
    assert startup_hooks.audit_log_name() == "startup_hooks.log"


# --- run_startup_hooks: inert / discovery ---


def test_run_noop_when_hooks_dir_is_none():
    result = startup_hooks.run_startup_hooks(None, matlab_proxy_pid=1)
    assert result.results == [] and result.aborted is False


def test_run_returns_empty_for_missing_dir(tmp_path):
    result = startup_hooks.run_startup_hooks(str(tmp_path / "nope"), matlab_proxy_pid=1)
    assert result.results == [] and result.aborted is False


def test_run_returns_empty_when_no_hooks(tmp_path):
    result = startup_hooks.run_startup_hooks(str(tmp_path), matlab_proxy_pid=1)
    assert result.results == []


def test_run_warns_and_audits_when_dir_has_no_hooks(tmp_path, caplog):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "setup.sh", "echo hi\n")
    (hooks_dir / "nested").mkdir()
    _write(hooks_dir / "nested", "10-a.py")
    _write(hooks_dir, ".hidden.py")

    with caplog.at_level(logging.WARNING):
        result = startup_hooks.run_startup_hooks(
            str(hooks_dir), matlab_proxy_pid=1, log_dir=str(log_dir)
        )

    assert result.results == []
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    message = warnings[0]
    assert mwi_env.get_env_name_startup_hooks_dir() in message
    assert str(hooks_dir) in message
    assert "nested/ (subdirectories are not searched)" in message
    assert "setup.sh (not a .py file)" in message
    # Dotfiles are never hooks, so they get no hint.
    assert ".hidden.py" not in message

    content = (log_dir / startup_hooks.audit_log_name()).read_text()
    assert "running 0 startup hook(s)" in content
    assert f"WARNING  {message}" in content


def test_run_warns_and_audits_when_all_dirs_missing(tmp_path, caplog):
    log_dir = tmp_path / "logs"
    log_dir.mkdir()
    missing = tmp_path / "nope"

    with caplog.at_level(logging.WARNING):
        startup_hooks.run_startup_hooks(
            str(missing), matlab_proxy_pid=1, log_dir=str(log_dir)
        )

    assert any(
        "none of its directories exist" in r.getMessage() for r in caplog.records
    )
    content = (log_dir / startup_hooks.audit_log_name()).read_text()
    assert f"SKIPPED  {missing} (not a directory)" in content
    assert "none of its directories exist" in content


def test_no_hooks_message_caps_and_qualifies_ignored_entries(tmp_path):
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    for i in range(hooks_common.MAX_IGNORED_ENTRIES_REPORTED + 2):
        _write(dir_a, f"{i}.sh")

    message = hooks_common.no_hooks_message(
        "startup", "MWI_STARTUP_HOOKS_DIR", [str(dir_a), str(dir_b)]
    )
    assert os.path.join(str(dir_a), "0.sh") in message
    assert "and 2 more" in message


# --- run_startup_hooks: sequential order + happens-before ---


def test_run_executes_in_order_and_completes(tmp_path):
    # Each hook appends its name, so the file records actual execution order.
    order_file = tmp_path / "order.txt"
    for name in ["20-b.py", "10-a.py"]:
        _write(
            tmp_path,
            name,
            f"open(r'{order_file}', 'a').write({name!r} + '\\n')\n",
        )

    result = startup_hooks.run_startup_hooks(str(tmp_path), matlab_proxy_pid=1)

    assert [r.outcome for r in result.results] == [
        startup_hooks.OUTCOME_COMPLETED,
        startup_hooks.OUTCOME_COMPLETED,
    ]
    assert [r.hook.name for r in result.results] == ["10-a.py", "20-b.py"]
    assert order_file.read_text().splitlines() == ["10-a.py", "20-b.py"]


def test_run_with_relative_hooks_dir(tmp_path, monkeypatch):
    # Hooks run with cwd set to their own directory, so a relative hook path would be
    # resolved against the wrong base.
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    marker = tmp_path / "ran.txt"
    _write(hooks_dir, "10-rel.py", f"open(r'{marker}', 'a').write('ran\\n')\n")

    monkeypatch.chdir(tmp_path)
    result = startup_hooks.run_startup_hooks("hooks", matlab_proxy_pid=1)

    assert [r.outcome for r in result.results] == [startup_hooks.OUTCOME_COMPLETED]
    assert result.results[0].hook.is_absolute()
    assert marker.read_text() == "ran\n"


def test_run_multi_dir_order_not_global_sort(tmp_path):
    manager = tmp_path / "manager"
    user = tmp_path / "user"
    manager.mkdir()
    user.mkdir()
    _write(manager, "90-manager.py", _hook_body(0))
    _write(user, "10-user.py", _hook_body(0))

    result = startup_hooks.run_startup_hooks(
        [str(manager), str(user)], matlab_proxy_pid=1
    )
    assert [r.hook.name for r in result.results] == ["90-manager.py", "10-user.py"]


# --- classification: COMPLETED / FAILED / TIMEOUT ---


def test_run_classifies_failed(tmp_path):
    _write(tmp_path, "10-fail.py", _hook_body(exit_code=3))
    result = startup_hooks.run_startup_hooks(str(tmp_path), matlab_proxy_pid=1)
    assert result.results[0].outcome == startup_hooks.OUTCOME_FAILED
    assert result.results[0].exit_code == 3


def test_run_classifies_timeout(tmp_path):
    _write(tmp_path, "10-slow.py", _hook_body(sleep_s=5))
    result = startup_hooks.run_startup_hooks(
        str(tmp_path), matlab_proxy_pid=1, timeout=1
    )
    assert result.results[0].outcome == startup_hooks.OUTCOME_TIMEOUT
    assert result.results[0].exit_code is None


# --- failure policy: advisory vs strict ---


def test_advisory_continues_past_failure(tmp_path):
    _write(tmp_path, "10-ok.py", _hook_body(0))
    _write(tmp_path, "20-fail.py", _hook_body(1))
    _write(tmp_path, "30-ok.py", _hook_body(0))

    result = startup_hooks.run_startup_hooks(
        str(tmp_path), matlab_proxy_pid=1, strict=False
    )
    assert [r.hook.name for r in result.results] == [
        "10-ok.py",
        "20-fail.py",
        "30-ok.py",
    ]
    assert result.aborted is False


def test_strict_stops_at_first_failure(tmp_path):
    _write(tmp_path, "10-ok.py", _hook_body(0))
    _write(tmp_path, "20-fail.py", _hook_body(1))
    _write(tmp_path, "30-ok.py", _hook_body(0))

    result = startup_hooks.run_startup_hooks(
        str(tmp_path), matlab_proxy_pid=1, strict=True
    )
    assert [r.hook.name for r in result.results] == ["10-ok.py", "20-fail.py"]
    assert result.aborted is True


# --- audit log ---


def test_run_writes_audit_log_with_outcomes(tmp_path):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-ok.py", _hook_body(0))
    _write(hooks_dir, "20-fail.py", _hook_body(2))

    startup_hooks.run_startup_hooks(
        str(hooks_dir),
        matlab_proxy_pid=555,
        app_port="8888",
        log_dir=str(log_dir),
    )

    audit = log_dir / startup_hooks.audit_log_name("8888")
    assert audit.exists()
    content = audit.read_text()
    assert "running 2 startup hook(s)" in content
    assert "COMPLETED 10-ok.py (exit 0" in content
    assert "FAILED    20-fail.py (exit 2" in content


def test_run_audit_log_records_config_warnings(tmp_path):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-a.py", _hook_body(0))

    startup_hooks.run_startup_hooks(
        str(hooks_dir),
        matlab_proxy_pid=1,
        log_dir=str(log_dir),
        config_warnings=["MWI_STARTUP_HOOKS_TIMEOUT='abc' is not an integer."],
    )

    content = (log_dir / startup_hooks.audit_log_name()).read_text()
    assert "WARNING  MWI_STARTUP_HOOKS_TIMEOUT='abc' is not an integer." in content


def test_run_audit_records_skipped_dirs(tmp_path):
    good = tmp_path / "good"
    log_dir = tmp_path / "logs"
    good.mkdir()
    log_dir.mkdir()
    _write(good, "10-a.py", _hook_body(0))
    missing = tmp_path / "missing"

    startup_hooks.run_startup_hooks(
        [str(good), str(missing), str(good)],  # valid, missing, duplicate
        matlab_proxy_pid=1,
        log_dir=str(log_dir),
    )

    content = (log_dir / startup_hooks.audit_log_name()).read_text()
    assert f"SKIPPED  {missing} (not a directory)" in content
    assert f"SKIPPED  {good} (duplicate)" in content


def test_run_audit_records_abort_in_strict(tmp_path):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-fail.py", _hook_body(1))

    startup_hooks.run_startup_hooks(
        str(hooks_dir), matlab_proxy_pid=1, strict=True, log_dir=str(log_dir)
    )
    content = (log_dir / startup_hooks.audit_log_name()).read_text()
    assert "ABORTED  after 10-fail.py (strict mode)" in content


# --- run_startup_hooks: interruption (Ctrl+C / SIGTERM during startup) ---


def _marker_hook(marker: Path, sleep_s: float = 0.0) -> str:
    return (
        "import pathlib, time\n"
        f"time.sleep({sleep_s})\n"
        f"pathlib.Path(r'{marker}').touch()\n"
    )


def test_stop_event_set_before_run_runs_no_hooks(tmp_path):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-a.py", _marker_hook(tmp_path / "a"))
    _write(hooks_dir, "20-b.py", _marker_hook(tmp_path / "b"))
    stop = threading.Event()
    stop.set()

    result = startup_hooks.run_startup_hooks(
        str(hooks_dir), matlab_proxy_pid=1, log_dir=str(log_dir), stop_event=stop
    )

    assert result.results == [] and result.interrupted is True
    assert not (tmp_path / "a").exists() and not (tmp_path / "b").exists()
    content = (log_dir / startup_hooks.audit_log_name()).read_text()
    assert "INTERRUPTED before 10-a.py (2 startup hook(s) not run)" in content


def test_stop_event_kills_running_hook_and_skips_the_rest(tmp_path):
    # No signal reaches the hook itself (e.g. SIGTERM sent to matlab-proxy only).
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-slow.py", _marker_hook(tmp_path / "slow", sleep_s=30))
    _write(hooks_dir, "20-next.py", _marker_hook(tmp_path / "next"))
    stop = threading.Event()
    threading.Timer(0.5, stop.set).start()

    start = time.monotonic()
    result = startup_hooks.run_startup_hooks(
        str(hooks_dir),
        matlab_proxy_pid=1,
        timeout=60,
        log_dir=str(log_dir),
        stop_event=stop,
    )
    elapsed = time.monotonic() - start

    assert elapsed < 5
    assert result.interrupted is True and result.aborted is False
    assert [r.outcome for r in result.results] == [startup_hooks.OUTCOME_INTERRUPTED]
    assert result.results[0].exit_code is None
    assert not (tmp_path / "slow").exists() and not (tmp_path / "next").exists()
    content = (log_dir / startup_hooks.audit_log_name()).read_text()
    assert "INTERRUPTED 10-slow.py" in content
    assert "INTERRUPTED before 20-next.py (1 startup hook(s) not run)" in content


def test_interrupt_does_not_trigger_strict_abort(tmp_path):
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    _write(hooks_dir, "10-slow.py", _marker_hook(tmp_path / "slow", sleep_s=30))
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()

    result = startup_hooks.run_startup_hooks(
        str(hooks_dir), matlab_proxy_pid=1, strict=True, stop_event=stop
    )

    assert result.interrupted is True and result.aborted is False


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX signal semantics")
def test_hook_killed_by_same_ctrl_c_is_interrupted_not_failed(tmp_path, monkeypatch):
    # A terminal Ctrl+C signals the whole process group, so the hook dies of SIGINT
    # just before matlab-proxy sets the stop event.
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(
        hooks_dir,
        "10-ctrl-c.py",
        "import os, signal, time\n"
        "signal.signal(signal.SIGINT, signal.SIG_DFL)\n"
        "os.kill(os.getpid(), signal.SIGINT)\n"
        "time.sleep(30)\n",
    )
    _write(hooks_dir, "20-next.py", _marker_hook(tmp_path / "next"))
    stop = threading.Event()

    real_run_one = hooks_common.run_one_hook

    def run_one_then_signal_parent(*args, **kwargs):
        result = real_run_one(*args, **kwargs)
        threading.Timer(0.1, stop.set).start()
        return result

    monkeypatch.setattr(hooks_common, "run_one_hook", run_one_then_signal_parent)
    result = startup_hooks.run_startup_hooks(
        str(hooks_dir), matlab_proxy_pid=1, log_dir=str(log_dir), stop_event=stop
    )

    assert [r.outcome for r in result.results] == [startup_hooks.OUTCOME_INTERRUPTED]
    assert result.results[0].exit_code == -signal.SIGINT
    assert result.interrupted is True
    assert not (tmp_path / "next").exists()
    content = (log_dir / startup_hooks.audit_log_name()).read_text()
    assert f"INTERRUPTED 10-ctrl-c.py (exit {-signal.SIGINT}," in content
    assert "INTERRUPTED before 20-next.py" in content


# --- end-to-end real subprocess ---


def test_run_end_to_end_receives_context_and_completes(tmp_path):
    hooks_dir = tmp_path / "start"
    hooks_dir.mkdir()
    marker = tmp_path / "marker.txt"

    hook_body = (
        "import os\n"
        f"open(r'{marker}', 'w').write(\n"
        "    os.environ.get('MWI_HOOKSINFO_PHASE', '') + ':' +\n"
        "    os.environ.get('MWI_HOOKSINFO_MATLAB_PROXY_PID', '') + ':' +\n"
        "    os.environ.get('MWI_HOOKSINFO_APP_PORT', '')\n"
        ")\n"
    )
    _write(hooks_dir, "10-marker.py", hook_body)

    result = startup_hooks.run_startup_hooks(
        str(hooks_dir), matlab_proxy_pid=4321, app_port="9999"
    )

    assert result.results[0].outcome == startup_hooks.OUTCOME_COMPLETED
    assert marker.exists()
    assert marker.read_text() == "STARTUP:4321:9999"
