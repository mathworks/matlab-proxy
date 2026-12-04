# Copyright 2026 The MathWorks, Inc.

"""Tests for matlab_proxy/util/mwi/shutdown_hooks.py."""

import logging
import os
import time
from pathlib import Path

from matlab_proxy import constants
from matlab_proxy.util.mwi import environment_variables as mwi_env
from matlab_proxy.util.mwi import hooks_common, shutdown_hooks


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


# --- get_shutdown_hooks_dirs (env var parsing) ---


def test_get_shutdown_hooks_dirs_empty_when_unset(monkeypatch):
    monkeypatch.delenv(mwi_env.get_env_name_shutdown_hooks_dir(), raising=False)
    assert mwi_env.get_shutdown_hooks_dirs() == []


def test_get_shutdown_hooks_dirs_single(monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), "/only/dir")
    assert mwi_env.get_shutdown_hooks_dirs() == ["/only/dir"]


def test_get_shutdown_hooks_dirs_splits_on_pathsep(monkeypatch):
    value = os.pathsep.join(["/manager/hooks", "/user/hooks"])
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), value)
    assert mwi_env.get_shutdown_hooks_dirs() == ["/manager/hooks", "/user/hooks"]


def test_get_shutdown_hooks_dirs_drops_empty_entries(monkeypatch):
    value = os.pathsep.join(["", "/a", "", "/b", ""])
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), value)
    assert mwi_env.get_shutdown_hooks_dirs() == ["/a", "/b"]


# --- discover_hooks ---


def test_discover_hooks_returns_empty_for_missing_dir(tmp_path):
    assert shutdown_hooks.discover_hooks(tmp_path / "does_not_exist") == []


def test_discover_hooks_returns_empty_for_file_path(tmp_path):
    file_path = _write(tmp_path, "not_a_dir.py")
    assert shutdown_hooks.discover_hooks(file_path) == []


def test_discover_hooks_selects_only_py_files(tmp_path):
    _write(tmp_path, "keep.py")
    _write(tmp_path, "ignore.txt")
    _write(tmp_path, "ignore.sh")
    result = [p.name for p in shutdown_hooks.discover_hooks(tmp_path)]
    assert result == ["keep.py"]


def test_discover_hooks_excludes_dot_and_dunder_files(tmp_path):
    _write(tmp_path, ".hidden.py")
    _write(tmp_path, "__init__.py")
    _write(tmp_path, "real.py")
    result = [p.name for p in shutdown_hooks.discover_hooks(tmp_path)]
    assert result == ["real.py"]


def test_discover_hooks_ignores_subdirectories(tmp_path):
    (tmp_path / "subdir.py").mkdir()  # a directory that ends in .py
    _write(tmp_path, "real.py")
    result = [p.name for p in shutdown_hooks.discover_hooks(tmp_path)]
    assert result == ["real.py"]


def test_discover_hooks_sorts_lexicographically(tmp_path):
    for name in ["20-b.py", "10-a.py", "100-c.py", "2-d.py"]:
        _write(tmp_path, name)
    result = [p.name for p in shutdown_hooks.discover_hooks(tmp_path)]
    assert result == ["10-a.py", "100-c.py", "2-d.py", "20-b.py"]


# --- discover_hooks_in_dirs (multi-directory) ---


def test_discover_hooks_in_dirs_preserves_dir_order_not_global_sort(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    # A global sort would order these the other way round.
    _write(first, "90-z.py")
    _write(second, "10-a.py")

    result = [p.name for p in shutdown_hooks.discover_hooks_in_dirs([first, second])]
    assert result == ["90-z.py", "10-a.py"]


def test_discover_hooks_in_dirs_sorts_within_each_dir(tmp_path):
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    _write(first, "20-b.py")
    _write(first, "10-a.py")
    _write(second, "40-d.py")
    _write(second, "30-c.py")

    result = [p.name for p in shutdown_hooks.discover_hooks_in_dirs([first, second])]
    assert result == ["10-a.py", "20-b.py", "30-c.py", "40-d.py"]


def test_discover_hooks_in_dirs_skips_missing_dirs(tmp_path):
    present = tmp_path / "present"
    present.mkdir()
    _write(present, "10-a.py")
    result = shutdown_hooks.discover_hooks_in_dirs([tmp_path / "missing", present])
    assert [p.name for p in result] == ["10-a.py"]


# --- audit_log_name ---


def test_audit_log_name_embeds_port():
    assert shutdown_hooks.audit_log_name("12345") == "shutdown_hooks.12345.log"


def test_audit_log_name_without_port():
    assert shutdown_hooks.audit_log_name() == "shutdown_hooks.log"
    assert shutdown_hooks.audit_log_name(None) == "shutdown_hooks.log"


# --- build_hook_environment ---


def test_build_hook_environment_contains_contract(monkeypatch):
    monkeypatch.setenv("SOME_INHERITED_VAR", "inherited")
    env = shutdown_hooks.build_hook_environment(
        matlab_proxy_pid=4242,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        app_port="12345",
        base_url="/matlab",
        log_dir="/tmp/logs",
    )

    assert env["SOME_INHERITED_VAR"] == "inherited"

    assert env[mwi_env.get_env_name_hooksinfo_schema()] == str(
        constants.HOOKS_SCHEMA_VERSION
    )
    assert env[mwi_env.get_env_name_hooksinfo_phase()] == "SHUTDOWN"
    assert env[mwi_env.get_env_name_hooksinfo_matlab_proxy_pid()] == "4242"
    assert env[mwi_env.get_env_name_shutdown_exit_reason()] == "NORMAL_SHUTDOWN"
    assert env[mwi_env.get_env_name_shutdown_exit_code()] == "0"
    assert env[mwi_env.get_env_name_hooksinfo_app_port()] == "12345"
    assert env[mwi_env.get_env_name_hooksinfo_base_url()] == "/matlab"
    assert env[mwi_env.get_env_name_hooksinfo_log_dir()] == "/tmp/logs"


def test_build_hook_environment_omits_none_values():
    env = shutdown_hooks.build_hook_environment(
        matlab_proxy_pid=1,
        exit_reason_name="IDLE_TIMEOUT",
        exit_code=100,
        app_port=None,
        base_url=None,
        log_dir=None,
    )
    assert mwi_env.get_env_name_hooksinfo_app_port() not in env
    assert mwi_env.get_env_name_hooksinfo_base_url() not in env
    assert mwi_env.get_env_name_hooksinfo_log_dir() not in env


def test_build_hook_environment_none_clears_inherited_value(monkeypatch):
    # e.g. a user-set MWI_HOOKSINFO_LOG_DIR that matlab-proxy could not use.
    monkeypatch.setenv(mwi_env.get_env_name_hooksinfo_log_dir(), "/user/requested")
    env = shutdown_hooks.build_hook_environment(
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        app_port="123",
        base_url=None,
        log_dir=None,
    )
    assert mwi_env.get_env_name_hooksinfo_log_dir() not in env


# --- run_shutdown_hooks: inert / discovery ---


def test_run_noop_when_hooks_dir_is_none():
    result = shutdown_hooks.run_shutdown_hooks(
        None, matlab_proxy_pid=1, exit_reason_name="NORMAL_SHUTDOWN", exit_code=0
    )
    assert result.results == []


def test_run_warns_and_returns_empty_for_missing_dir(tmp_path):
    result = shutdown_hooks.run_shutdown_hooks(
        str(tmp_path / "nope"),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )
    assert result.results == []


def test_run_returns_empty_when_no_hooks(tmp_path):
    result = shutdown_hooks.run_shutdown_hooks(
        str(tmp_path),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )
    assert result.results == []


def test_run_warns_and_audits_when_dir_has_no_hooks(tmp_path, caplog):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "cleanup.sh", "echo bye\n")

    with caplog.at_level(logging.WARNING):
        shutdown_hooks.run_shutdown_hooks(
            str(hooks_dir),
            matlab_proxy_pid=1,
            exit_reason_name="NORMAL_SHUTDOWN",
            exit_code=0,
            log_dir=str(log_dir),
        )

    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert mwi_env.get_env_name_shutdown_hooks_dir() in warnings[0]
    assert "cleanup.sh (not a .py file)" in warnings[0]
    content = (log_dir / shutdown_hooks.audit_log_name()).read_text()
    assert "running 0 shutdown hook(s)" in content
    assert f"WARNING  {warnings[0]}" in content


# --- run_shutdown_hooks: sequential order + completion ---


def test_run_executes_in_order_and_completes(tmp_path):
    # Each hook appends its name, so the file records actual execution order.
    order_file = tmp_path / "order.txt"
    for name in ["20-b.py", "10-a.py"]:
        _write(
            tmp_path,
            name,
            f"open(r'{order_file}', 'a').write({name!r} + '\\n')\n",
        )

    result = shutdown_hooks.run_shutdown_hooks(
        str(tmp_path),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )

    assert [r.outcome for r in result.results] == [
        shutdown_hooks.OUTCOME_COMPLETED,
        shutdown_hooks.OUTCOME_COMPLETED,
    ]
    assert [r.hook.name for r in result.results] == ["10-a.py", "20-b.py"]
    assert order_file.read_text().splitlines() == ["10-a.py", "20-b.py"]


def test_run_across_multiple_dirs_in_order(tmp_path):
    manager = tmp_path / "manager"
    user = tmp_path / "user"
    manager.mkdir()
    user.mkdir()
    _write(manager, "90-manager.py", _hook_body(0))
    _write(user, "10-user.py", _hook_body(0))

    result = shutdown_hooks.run_shutdown_hooks(
        [str(manager), str(user)],
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )
    assert [r.hook.name for r in result.results] == ["90-manager.py", "10-user.py"]


def test_run_multi_dir_skips_missing_and_uses_rest(tmp_path):
    present = tmp_path / "present"
    present.mkdir()
    _write(present, "10-a.py", _hook_body(0))

    result = shutdown_hooks.run_shutdown_hooks(
        [str(tmp_path / "missing"), str(present)],
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )
    assert [r.hook.name for r in result.results] == ["10-a.py"]


def test_run_dedupes_repeated_dir(tmp_path):
    d = tmp_path / "hooks"
    d.mkdir()
    _write(d, "10-a.py", _hook_body(0))

    result = shutdown_hooks.run_shutdown_hooks(
        [str(d), str(d) + os.sep, str(d)],  # same dir three ways
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )
    assert [r.hook.name for r in result.results] == ["10-a.py"]


# --- classification: COMPLETED / FAILED / TIMEOUT + log-and-continue ---


def test_run_classifies_failed(tmp_path):
    _write(tmp_path, "10-fail.py", _hook_body(exit_code=3))
    result = shutdown_hooks.run_shutdown_hooks(
        str(tmp_path),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )
    assert result.results[0].outcome == shutdown_hooks.OUTCOME_FAILED
    assert result.results[0].exit_code == 3


def test_run_classifies_timeout(tmp_path):
    _write(tmp_path, "10-slow.py", _hook_body(sleep_s=5))
    result = shutdown_hooks.run_shutdown_hooks(
        str(tmp_path),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        timeout=1,
    )
    assert result.results[0].outcome == shutdown_hooks.OUTCOME_TIMEOUT
    assert result.results[0].exit_code is None


def test_run_continues_past_failure(tmp_path):
    _write(tmp_path, "10-ok.py", _hook_body(0))
    _write(tmp_path, "20-fail.py", _hook_body(1))
    _write(tmp_path, "30-ok.py", _hook_body(0))

    result = shutdown_hooks.run_shutdown_hooks(
        str(tmp_path),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )
    assert [r.hook.name for r in result.results] == [
        "10-ok.py",
        "20-fail.py",
        "30-ok.py",
    ]


# --- parallel mode ---


def test_run_parallel_bounds_batch_by_one_timeout(tmp_path):
    for name in ["10-a.py", "20-b.py", "30-c.py"]:
        _write(tmp_path, name, _hook_body(sleep_s=1))

    start = time.monotonic()
    result = shutdown_hooks.run_shutdown_hooks(
        str(tmp_path),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        timeout=5,
        parallel=True,
    )
    elapsed = time.monotonic() - start

    assert all(r.outcome == shutdown_hooks.OUTCOME_COMPLETED for r in result.results)
    assert [r.hook.name for r in result.results] == ["10-a.py", "20-b.py", "30-c.py"]
    assert elapsed < 2.5


# --- audit log ---


def test_run_writes_audit_log_with_outcomes(tmp_path):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-ok.py", _hook_body(0))
    _write(hooks_dir, "20-fail.py", _hook_body(2))

    shutdown_hooks.run_shutdown_hooks(
        str(hooks_dir),
        matlab_proxy_pid=555,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        log_dir=str(log_dir),
    )

    audit = log_dir / shutdown_hooks.audit_log_name()
    assert audit.exists()
    content = audit.read_text()
    assert "running 2 shutdown hook(s)" in content
    assert "COMPLETED 10-ok.py (exit 0" in content
    assert "FAILED    20-fail.py (exit 2" in content


def test_sequential_records_each_hook_as_it_finishes(tmp_path, mocker):
    """Each audit line is formatted right after its hook finishes, so its timestamp
    is that hook's completion time."""
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    _write(hooks_dir, "10-a.py", _hook_body(0))
    _write(hooks_dir, "20-b.py", _hook_body(0))
    _write(hooks_dir, "30-c.py", _hook_body(0))

    events = []

    real_run_one = hooks_common.run_one_hook

    def spy_run_one(hook, env, timeout):
        events.append(("run", hook.name))
        return real_run_one(hook, env, timeout)

    real_record = hooks_common.record_hook_result

    def spy_record(phase_word, label, result):
        events.append(("record", result.hook.name))
        return real_record(phase_word, label, result)

    mocker.patch.object(hooks_common, "run_one_hook", side_effect=spy_run_one)
    mocker.patch.object(hooks_common, "record_hook_result", side_effect=spy_record)

    shutdown_hooks.run_shutdown_hooks(
        str(hooks_dir),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        parallel=False,
    )

    assert events == [
        ("run", "10-a.py"),
        ("record", "10-a.py"),
        ("run", "20-b.py"),
        ("record", "20-b.py"),
        ("run", "30-c.py"),
        ("record", "30-c.py"),
    ]


def test_run_audit_log_records_config_warnings(tmp_path):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-a.py", _hook_body(0))

    shutdown_hooks.run_shutdown_hooks(
        str(hooks_dir),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        log_dir=str(log_dir),
        config_warnings=["MWI_SHUTDOWN_HOOKS_TIMEOUT='abc' is not an integer."],
    )

    content = (log_dir / shutdown_hooks.audit_log_name()).read_text()
    assert "WARNING  MWI_SHUTDOWN_HOOKS_TIMEOUT='abc' is not an integer." in content


def test_run_audit_log_appends_across_runs(tmp_path):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-a.py", _hook_body(0))

    for _ in range(2):
        shutdown_hooks.run_shutdown_hooks(
            str(hooks_dir),
            matlab_proxy_pid=1,
            exit_reason_name="NORMAL_SHUTDOWN",
            exit_code=0,
            log_dir=str(log_dir),
        )

    content = (log_dir / shutdown_hooks.audit_log_name()).read_text()
    assert content.count("running 1 shutdown hook(s)") == 2


def test_run_no_audit_log_without_log_dir(tmp_path):
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    _write(hooks_dir, "10-a.py", _hook_body(0))

    shutdown_hooks.run_shutdown_hooks(
        str(hooks_dir),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )
    assert not (hooks_dir / shutdown_hooks.audit_log_name()).exists()


def test_run_audit_records_skipped_dirs(tmp_path):
    good = tmp_path / "good"
    log_dir = tmp_path / "logs"
    good.mkdir()
    log_dir.mkdir()
    _write(good, "10-a.py", _hook_body(0))
    missing = tmp_path / "missing"

    shutdown_hooks.run_shutdown_hooks(
        [str(good), str(missing), str(good)],  # valid, missing, duplicate
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        log_dir=str(log_dir),
    )

    content = (log_dir / shutdown_hooks.audit_log_name()).read_text()
    assert f"SKIPPED  {missing} (not a directory)" in content
    assert f"SKIPPED  {good} (duplicate)" in content


def test_run_multi_dir_audit_uses_full_paths(tmp_path):
    d1 = tmp_path / "d1"
    d2 = tmp_path / "d2"
    log_dir = tmp_path / "logs"
    d1.mkdir()
    d2.mkdir()
    log_dir.mkdir()
    _write(d1, "cleanup.py", _hook_body(0))
    _write(d2, "cleanup.py", _hook_body(0))

    shutdown_hooks.run_shutdown_hooks(
        [str(d1), str(d2)],
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        log_dir=str(log_dir),
    )

    content = (log_dir / shutdown_hooks.audit_log_name()).read_text()
    assert str(d1 / "cleanup.py") in content
    assert str(d2 / "cleanup.py") in content


def test_run_audit_filename_embeds_port(tmp_path):
    hooks_dir = tmp_path / "hooks"
    log_dir = tmp_path / "logs"
    hooks_dir.mkdir()
    log_dir.mkdir()
    _write(hooks_dir, "10-a.py", _hook_body(0))

    shutdown_hooks.run_shutdown_hooks(
        str(hooks_dir),
        matlab_proxy_pid=1,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
        app_port="54321",
        log_dir=str(log_dir),
    )

    assert (log_dir / "shutdown_hooks.54321.log").exists()
    assert not (log_dir / "shutdown_hooks.log").exists()


def test_run_end_to_end_records_outcome_and_context(tmp_path):
    hooks_dir = tmp_path / "finish"
    hooks_dir.mkdir()
    marker = tmp_path / "marker.txt"

    hook_body = (
        "import os\n"
        f"open(r'{marker}', 'w').write(\n"
        "    os.environ.get('MWI_SHUTDOWN_EXIT_REASON', '') + ':' +\n"
        "    os.environ.get('MWI_HOOKSINFO_MATLAB_PROXY_PID', '')\n"
        ")\n"
    )
    _write(hooks_dir, "10-marker.py", hook_body)

    result = shutdown_hooks.run_shutdown_hooks(
        str(hooks_dir),
        matlab_proxy_pid=4321,
        exit_reason_name="NORMAL_SHUTDOWN",
        exit_code=0,
    )

    assert [r.hook.name for r in result.results] == ["10-marker.py"]
    assert result.results[0].outcome == shutdown_hooks.OUTCOME_COMPLETED
    assert marker.exists(), "hook subprocess did not run"
    assert marker.read_text() == "NORMAL_SHUTDOWN:4321"


# --- hooks_common.is_dir_writable ---


def test_is_dir_writable_creates_and_accepts(tmp_path):
    target = tmp_path / "a" / "b"
    assert hooks_common.is_dir_writable(str(target)) is True
    assert target.is_dir()


def test_is_dir_writable_rejects_unmakeable_path(tmp_path):
    blocker = _write(tmp_path, "blocker")  # a regular file
    assert hooks_common.is_dir_writable(str(blocker / "child")) is False


# --- check_configuration (early, startup-time check of the shutdown-hook config) ---


def test_check_configuration_noop_when_unset(monkeypatch, caplog):
    monkeypatch.delenv(mwi_env.get_env_name_shutdown_hooks_dir(), raising=False)
    with caplog.at_level(logging.INFO):
        assert shutdown_hooks.check_configuration(shutdown_hooks.read_config()) == []
    assert not [r for r in caplog.records if "hook" in r.getMessage().lower()]


def test_check_configuration_summarizes_sound_config(tmp_path, monkeypatch, caplog):
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    marker = tmp_path / "ran"
    _write(hooks_dir, "10-a.py", f"open(r'{marker}', 'w')\n")
    _write(hooks_dir, "20-b.py", f"open(r'{marker}', 'w')\n")
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(hooks_dir))
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_timeout(), "12")
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_parallel(), "true")

    with caplog.at_level(logging.INFO):
        assert shutdown_hooks.check_configuration(shutdown_hooks.read_config()) == []

    messages = [r.getMessage() for r in caplog.records]
    assert any(
        "Shutdown hooks: 2 hook(s) found in" in m
        and "mode: parallel" in m
        and "per-hook timeout: 12s" in m
        for m in messages
    )
    assert not [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert not marker.exists()


def test_check_configuration_warns_when_no_hooks(tmp_path, monkeypatch, caplog):
    hooks_dir = tmp_path / "hooks"
    hooks_dir.mkdir()
    _write(hooks_dir, "cleanup.sh", "echo bye\n")
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(hooks_dir))

    with caplog.at_level(logging.WARNING):
        warnings = shutdown_hooks.check_configuration(shutdown_hooks.read_config())

    assert len(warnings) == 1
    assert "cleanup.sh (not a .py file)" in warnings[0]
    assert "Checked at startup" in warnings[0]
    assert warnings[0] in [r.getMessage() for r in caplog.records]


def test_check_configuration_warns_about_missing_dir(tmp_path, monkeypatch, caplog):
    good = tmp_path / "good"
    good.mkdir()
    _write(good, "10-a.py")
    missing = tmp_path / "nope"
    monkeypatch.setenv(
        mwi_env.get_env_name_shutdown_hooks_dir(),
        os.pathsep.join([str(missing), str(good)]),
    )

    with caplog.at_level(logging.INFO):
        warnings = shutdown_hooks.check_configuration(shutdown_hooks.read_config())

    logged = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings == [f"{missing} (not a directory)"]
    assert any(str(missing) in m and "does not exist" in m for m in logged)
    assert any(
        "Shutdown hooks: 1 hook(s) found" in r.getMessage() for r in caplog.records
    )


def test_read_config_collects_fallback_warnings(tmp_path, monkeypatch):
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_dir(), str(tmp_path))
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_timeout(), "abc")
    monkeypatch.setenv(mwi_env.get_env_name_shutdown_hooks_parallel(), "maybe")

    config = shutdown_hooks.read_config()

    assert config.timeout == 30 and config.parallel is False
    assert [w.split("=")[0] for w in config.warnings] == [
        mwi_env.get_env_name_shutdown_hooks_timeout(),
        mwi_env.get_env_name_shutdown_hooks_parallel(),
    ]
