# Copyright 2026 The MathWorks, Inc.
"""Startup hooks: run MWI_STARTUP_HOOKS_DIR scripts before MATLAB starts.

Hooks run one at a time, each to completion (bounded by MWI_STARTUP_HOOKS_TIMEOUT),
so a hook can rely on earlier hooks and matlab-proxy can rely on all of them having
finished. A failing hook is logged and startup continues, unless
MWI_STARTUP_HOOKS_STRICT is set, in which case the first failure aborts the launch.
A set stop_event (Ctrl+C / SIGTERM) stops the run. lifecycle_hooks drives this
module for the app. Design: proposals/lifecycle-hooks.md.
"""

import os
import signal
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from matlab_proxy import constants
from matlab_proxy.util.mwi import environment_variables as mwi_env
from matlab_proxy.util.mwi import hooks_common, validators
from matlab_proxy.util.mwi import logger as mwi_logger

logger = mwi_logger.get()

STARTUP_HOOKS_AUDIT_LOG_STEM = "startup_hooks"

# Re-exported from hooks_common.
OUTCOME_COMPLETED = hooks_common.OUTCOME_COMPLETED
OUTCOME_FAILED = hooks_common.OUTCOME_FAILED
OUTCOME_TIMEOUT = hooks_common.OUTCOME_TIMEOUT
OUTCOME_INTERRUPTED = hooks_common.OUTCOME_INTERRUPTED
HookResult = hooks_common.HookResult
discover_hooks = hooks_common.discover_hooks
discover_hooks_in_dirs = hooks_common.discover_hooks_in_dirs

# A terminal Ctrl+C signals the whole process group, so the hook usually dies a moment
# before matlab-proxy sets the stop event. Waiting this long before the next hook stops
# an interrupted run from starting (and then killing) another hook.
SIGNAL_DEATH_GRACE_S = 0.5
_TERMINATION_EXIT_CODES = {-signal.SIGINT, -signal.SIGTERM}


class StartupHookAbort(Exception):
    """Raised when a startup hook fails under strict mode.

    Carries the ExitReason so teardown runs the shutdown hooks with
    MWI_SHUTDOWN_EXIT_REASON=STARTUP_HOOK_FAILED.
    """

    def __init__(self, exit_reason=constants.ExitReason.STARTUP_HOOK_FAILED, hook=None):
        self.exit_reason = exit_reason
        self.hook = hook
        super().__init__(
            f"matlab-proxy startup aborted by a failing startup hook "
            f"({hook if hook is not None else 'unknown'}); "
            f"exit reason {exit_reason.name}."
        )


class StartupRunResult(NamedTuple):
    """The outcome of a whole startup-hook run."""

    results: list[HookResult]
    aborted: bool  # strict mode stopped the run
    interrupted: bool = False


class StartupHooksConfig(NamedTuple):
    dirs: list[str]
    timeout: int | None
    strict: bool
    warnings: list[str]  # fallbacks taken while reading the configuration


def read_config() -> StartupHooksConfig:
    """Read the startup-hook configuration from the environment, without logging."""
    dirs = mwi_env.get_startup_hooks_dirs()
    if not dirs:
        return StartupHooksConfig([], None, False, [])
    strict, strict_warnings = validators.validate_hook_bool(
        mwi_env.get_env_name_startup_hooks_strict()
    )
    timeout, timeout_warnings = validators.validate_hook_timeout(
        mwi_env.get_env_name_startup_hooks_timeout()
    )
    return StartupHooksConfig(
        dirs, timeout, strict, [*strict_warnings, *timeout_warnings]
    )


def audit_log_name(app_port: str | None = None) -> str:
    """Return ``startup_hooks.<app_port>.log`` (``startup_hooks.log`` if no port)."""
    return hooks_common.audit_log_name(STARTUP_HOOKS_AUDIT_LOG_STEM, app_port)


def build_hook_environment(
    *,
    matlab_proxy_pid: int,
    app_port: str | None,
    base_url: str | None,
    log_dir: str | None,
) -> dict[str, str]:
    """Build the environment passed to each startup hook subprocess."""
    return hooks_common.build_hook_environment(
        phase=hooks_common.PHASE_STARTUP,
        matlab_proxy_pid=matlab_proxy_pid,
        app_port=app_port,
        base_url=base_url,
        log_dir=log_dir,
    )


def run_startup_hooks(
    hooks_dir: str | Path | Sequence[str | Path] | None,
    *,
    matlab_proxy_pid: int,
    timeout: int | None = 30,
    strict: bool = False,
    app_port: str | None = None,
    base_url: str | None = None,
    log_dir: str | None = None,
    config_warnings: Sequence[str] | None = None,
    stop_event: threading.Event | None = None,
) -> StartupRunResult:
    """Run startup hooks sequentially, each bounded by timeout, and write the audit log.

    In strict mode the first FAILED/TIMEOUT hook stops the run (aborted=True). If
    stop_event is set, the running hook is killed, no further hooks run, and
    interrupted=True; an interrupt never counts as a strict-mode failure. Never raises.

    Args:
        hooks_dir: Directory or ordered list of directories.
        timeout: Per-hook timeout in seconds; None waits indefinitely.
        config_warnings: Config fallback warnings to record in the audit log.
    """
    hooks_dirs = hooks_common.normalize_hooks_dirs(hooks_dir)
    if not hooks_dirs:
        return StartupRunResult([], False)

    existing_dirs, skipped_dirs = hooks_common.filter_existing_dirs(
        hooks_dirs, phase_label="Startup hooks"
    )
    hooks = hooks_common.discover_hooks_in_dirs(existing_dirs)

    multi_dir = len(existing_dirs) > 1

    def _hook_label(hook: Path) -> str:
        return str(hook) if multi_dir else hook.name

    env = build_hook_environment(
        matlab_proxy_pid=matlab_proxy_pid,
        app_port=app_port,
        base_url=base_url,
        log_dir=log_dir,
    )

    dirs_desc = os.pathsep.join(existing_dirs or hooks_dirs)
    mode = "strict" if strict else "advisory"

    audit_lines: list[str] = [
        f"{hooks_common.timestamp()} matlab-proxy (pid {matlab_proxy_pid}) running "
        f"{len(hooks)} startup hook(s) from {dirs_desc} "
        f"(mode: {mode}, per-hook timeout: "
        f"{'disabled' if timeout is None else str(timeout) + 's'})"
    ]
    for skipped in skipped_dirs:
        audit_lines.append(f"{hooks_common.timestamp()} SKIPPED  {skipped}")
    # The terminal log is usually not retained, so record fallbacks (e.g. a bad
    # timeout replaced by the default) in the audit log too.
    for warning in config_warnings or []:
        audit_lines.append(f"{hooks_common.timestamp()} WARNING  {warning}")

    if not hooks:
        message = hooks_common.no_hooks_message(
            "startup", mwi_env.get_env_name_startup_hooks_dir(), existing_dirs
        )
        logger.warning(message)
        audit_lines.append(f"{hooks_common.timestamp()} WARNING  {message}")
        hooks_common.write_audit_log(
            STARTUP_HOOKS_AUDIT_LOG_STEM, log_dir, audit_lines, app_port=app_port
        )
        return StartupRunResult([], False)

    logger.info(
        "Running %d startup hook(s) from %s (mode: %s, per-hook timeout: %s)",
        len(hooks),
        dirs_desc,
        mode,
        "disabled" if timeout is None else f"{timeout}s",
    )
    if log_dir:
        logger.info(
            "Startup hook logs and audit record will be written under: %s", log_dir
        )

    results: list[HookResult] = []
    aborted = False
    interrupted = False
    for index, hook in enumerate(hooks):
        label = _hook_label(hook)
        if stop_event is not None and stop_event.is_set():
            interrupted = True
            not_run = len(hooks) - index
            logger.warning(
                "matlab-proxy was interrupted; not running the remaining %d "
                "startup hook(s).",
                not_run,
            )
            audit_lines.append(
                f"{hooks_common.timestamp()} INTERRUPTED before {label} "
                f"({not_run} startup hook(s) not run)"
            )
            break

        result = hooks_common.run_one_hook(hook, env, timeout, stop_event=stop_event)
        if stop_event is not None and result.exit_code in _TERMINATION_EXIT_CODES:
            stop_event.wait(SIGNAL_DEATH_GRACE_S)
        # A hook killed by the same Ctrl+C did not fail on its own.
        if (
            stop_event is not None
            and stop_event.is_set()
            and result.outcome == OUTCOME_FAILED
        ):
            result = result._replace(outcome=OUTCOME_INTERRUPTED)
        results.append(result)

        audit_lines.append(hooks_common.record_hook_result("Startup", label, result))
        if result.outcome == OUTCOME_INTERRUPTED:
            interrupted = True
            continue

        if strict and result.outcome != OUTCOME_COMPLETED:
            aborted = True
            logger.error(
                "Startup hook %s failed under strict mode; aborting matlab-proxy "
                "startup (no further startup hooks will run).",
                label,
            )
            audit_lines.append(
                f"{hooks_common.timestamp()} ABORTED  after {label} (strict mode)"
            )
            break

    hooks_common.write_audit_log(
        STARTUP_HOOKS_AUDIT_LOG_STEM, log_dir, audit_lines, app_port=app_port
    )

    return StartupRunResult(results, aborted, interrupted)
