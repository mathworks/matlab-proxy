# Copyright 2026 The MathWorks, Inc.

"""Tests for matlab_proxy/util/mwi/hooks_common.py."""

import logging
import os
import time
from pathlib import Path

from matlab_proxy.util.mwi import hooks_common

_SPAWN_BACKGROUND_HOOK = """\
import subprocess, sys
subprocess.Popen([sys.executable, "-c", "import time; time.sleep({sleep_s})"])
print("spawned background process", flush=True)
"""


def test_hook_that_leaves_a_background_process_completes_when_it_exits(tmp_path):
    hook = tmp_path / "10-spawn.py"
    hook.write_text(_SPAWN_BACKGROUND_HOOK.format(sleep_s=30))

    start = time.monotonic()
    result = hooks_common.run_one_hook(hook, dict(os.environ), timeout=10)

    assert time.monotonic() - start < 5
    assert result.outcome == hooks_common.OUTCOME_COMPLETED
    assert result.exit_code == 0


def test_timeout_is_not_extended_by_a_background_process(tmp_path):
    hook = tmp_path / "10-spawn-then-hang.py"
    hook.write_text(
        _SPAWN_BACKGROUND_HOOK.format(sleep_s=30) + "import time; time.sleep(30)\n"
    )

    start = time.monotonic()
    result = hooks_common.run_one_hook(hook, dict(os.environ), timeout=1)

    assert time.monotonic() - start < 5
    assert result.outcome == hooks_common.OUTCOME_TIMEOUT


def test_hook_output_goes_to_matlab_proxy_streams(tmp_path, capfd):
    hook = tmp_path / "10-say.py"
    hook.write_text("import sys\nprint('to stdout')\nsys.stderr.write('to stderr')\n")

    hooks_common.run_one_hook(hook, dict(os.environ), timeout=10)

    captured = capfd.readouterr()
    assert "to stdout" in captured.out
    assert "to stderr" in captured.err


def test_hook_reading_stdin_gets_eof_instead_of_waiting(tmp_path):
    hook = tmp_path / "10-prompt.py"
    hook.write_text("input('continue? ')\n")

    start = time.monotonic()
    result = hooks_common.run_one_hook(hook, dict(os.environ), timeout=10)

    assert time.monotonic() - start < 5
    assert result.outcome == hooks_common.OUTCOME_FAILED


def test_spawn_error_is_failed_with_reason(tmp_path):
    hook = tmp_path / "missing-dir" / "10-a.py"

    result = hooks_common.run_one_hook(hook, dict(os.environ), timeout=10)

    assert result.outcome == hooks_common.OUTCOME_FAILED
    assert result.exit_code is None
    assert result.error.startswith("spawn error:")


def _result(outcome, exit_code=None, error=""):
    return hooks_common.HookResult(Path("/h/10-a.py"), outcome, exit_code, 1.234, error)


def test_record_hook_result_audit_lines():
    record = hooks_common.record_hook_result
    lines = [
        record("Startup", "10-a.py", _result(hooks_common.OUTCOME_COMPLETED, 0)),
        record("Startup", "10-a.py", _result(hooks_common.OUTCOME_FAILED, 3)),
        record("Startup", "10-a.py", _result(hooks_common.OUTCOME_TIMEOUT)),
        record("Startup", "10-a.py", _result(hooks_common.OUTCOME_INTERRUPTED, -2)),
        record(
            "Startup",
            "10-a.py",
            _result(hooks_common.OUTCOME_FAILED, error="spawn error: boom"),
        ),
    ]
    tails = [line.split(" ", 1)[1] for line in lines]
    assert tails == [
        "COMPLETED 10-a.py (exit 0, 1.23s)",
        "FAILED    10-a.py (exit 3, 1.23s)",
        "TIMEOUT   10-a.py (1.23s)",
        "INTERRUPTED 10-a.py (exit -2, 1.23s)",
        "FAILED    10-a.py (exit None, 1.23s) | spawn error: boom",
    ]


def test_record_hook_result_logs_with_phase(caplog):
    with caplog.at_level(logging.INFO):
        hooks_common.record_hook_result(
            "Shutdown", "10-a.py", _result(hooks_common.OUTCOME_FAILED, 3)
        )
    messages = [(r.levelno, r.getMessage()) for r in caplog.records]
    assert messages == [
        (logging.WARNING, "Shutdown hook 10-a.py FAILED (exit 3) in 1.23s")
    ]
