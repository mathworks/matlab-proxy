# Copyright 2026 The MathWorks, Inc.
"""Shutdown hooks: run MWI_SHUTDOWN_HOOKS_DIR scripts when matlab-proxy shuts down.

Same model as startup hooks: each hook runs to completion, bounded by
MWI_SHUTDOWN_HOOKS_TIMEOUT, and its outcome is recorded. Hooks also receive
MWI_SHUTDOWN_EXIT_REASON / MWI_SHUTDOWN_EXIT_CODE. They run sequentially by default
(worst case timeout x number of hooks); MWI_SHUTDOWN_HOOKS_PARALLEL trades ordering
for a teardown of about one timeout. There is no strict mode, as at shutdown there is
nothing left to abort. lifecycle_hooks drives this module for the app. Design:
proposals/lifecycle-hooks.md.
"""

import os
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple

from matlab_proxy.util.mwi import environment_variables as mwi_env
from matlab_proxy.util.mwi import hooks_common, validators
from matlab_proxy.util.mwi import logger as mwi_logger

logger = mwi_logger.get()

SHUTDOWN_HOOKS_AUDIT_LOG_STEM = "shutdown_hooks"

# Re-exported from hooks_common.
OUTCOME_COMPLETED = hooks_common.OUTCOME_COMPLETED
OUTCOME_FAILED = hooks_common.OUTCOME_FAILED
OUTCOME_TIMEOUT = hooks_common.OUTCOME_TIMEOUT
HookResult = hooks_common.HookResult
discover_hooks = hooks_common.discover_hooks
discover_hooks_in_dirs = hooks_common.discover_hooks_in_dirs


class ShutdownRunResult(NamedTuple):
    """The outcome of a whole shutdown-hook run."""

    results: list[HookResult]


class ShutdownHooksConfig(NamedTuple):
    dirs: list[str]
    timeout: int | None
    parallel: bool
    warnings: list[str]  # fallbacks taken while reading the configuration


def read_config() -> ShutdownHooksConfig:
    """Read the shutdown-hook configuration from the environment, without logging."""
    dirs = mwi_env.get_shutdown_hooks_dirs()
    if not dirs:
        return ShutdownHooksConfig([], None, False, [])
    timeout, timeout_warnings = validators.validate_hook_timeout(
        mwi_env.get_env_name_shutdown_hooks_timeout()
    )
    parallel, parallel_warnings = validators.validate_hook_bool(
        mwi_env.get_env_name_shutdown_hooks_parallel()
    )
    return ShutdownHooksConfig(
        dirs, timeout, parallel, [*timeout_warnings, *parallel_warnings]
    )


def audit_log_name(app_port: str | None = None) -> str:
    """Return ``shutdown_hooks.<app_port>.log`` (``shutdown_hooks.log`` if no port)."""
    return hooks_common.audit_log_name(SHUTDOWN_HOOKS_AUDIT_LOG_STEM, app_port)


def build_hook_environment(
    *,
    matlab_proxy_pid: int,
    exit_reason_name: str,
    exit_code: int,
    app_port: str | None,
    base_url: str | None,
    log_dir: str | None,
) -> dict[str, str]:
    """Build the environment passed to each shutdown hook subprocess."""
    extra = {
        mwi_env.get_env_name_shutdown_exit_reason(): exit_reason_name,
        mwi_env.get_env_name_shutdown_exit_code(): str(exit_code),
    }
    return hooks_common.build_hook_environment(
        phase=hooks_common.PHASE_SHUTDOWN,
        matlab_proxy_pid=matlab_proxy_pid,
        app_port=app_port,
        base_url=base_url,
        log_dir=log_dir,
        extra=extra,
    )


def run_shutdown_hooks(
    hooks_dir: str | Path | Sequence[str | Path] | None,
    *,
    matlab_proxy_pid: int,
    exit_reason_name: str,
    exit_code: int,
    timeout: int | None = 30,
    parallel: bool = False,
    app_port: str | None = None,
    base_url: str | None = None,
    log_dir: str | None = None,
    config_warnings: Sequence[str] | None = None,
) -> ShutdownRunResult:
    """Run shutdown hooks, each bounded by timeout, and write the audit log.

    Sequential in discovery order unless parallel. Failures are logged and the
    remaining hooks still run. Never raises.

    Args:
        hooks_dir: Directory or ordered list of directories.
        timeout: Per-hook timeout in seconds; None waits indefinitely.
        config_warnings: Config fallback warnings to record in the audit log.
    """
    hooks_dirs = hooks_common.normalize_hooks_dirs(hooks_dir)
    if not hooks_dirs:
        return ShutdownRunResult([])

    existing_dirs, skipped_dirs = hooks_common.filter_existing_dirs(
        hooks_dirs, phase_label="Shutdown hooks"
    )
    hooks = hooks_common.discover_hooks_in_dirs(existing_dirs)

    # Two directories may each hold a "cleanup.py", so use full paths then.
    multi_dir = len(existing_dirs) > 1

    def _hook_label(hook: Path) -> str:
        return str(hook) if multi_dir else hook.name

    env = build_hook_environment(
        matlab_proxy_pid=matlab_proxy_pid,
        exit_reason_name=exit_reason_name,
        exit_code=exit_code,
        app_port=app_port,
        base_url=base_url,
        log_dir=log_dir,
    )

    dirs_desc = os.pathsep.join(existing_dirs or hooks_dirs)
    mode = "parallel" if parallel else "sequential"

    audit_lines: list[str] = [
        f"{hooks_common.timestamp()} matlab-proxy (pid {matlab_proxy_pid}) running "
        f"{len(hooks)} shutdown hook(s) from {dirs_desc} "
        f"(mode: {mode}, per-hook timeout: "
        f"{'disabled' if timeout is None else str(timeout) + 's'}, "
        f"reason: {exit_reason_name}, code: {exit_code})"
    ]
    for skipped in skipped_dirs:
        audit_lines.append(f"{hooks_common.timestamp()} SKIPPED  {skipped}")
    # The terminal log is usually not retained, so record fallbacks (e.g. a bad
    # timeout replaced by the default) in the audit log too.
    for warning in config_warnings or []:
        audit_lines.append(f"{hooks_common.timestamp()} WARNING  {warning}")

    if not hooks:
        message = hooks_common.no_hooks_message(
            "shutdown", mwi_env.get_env_name_shutdown_hooks_dir(), existing_dirs
        )
        logger.warning(message)
        audit_lines.append(f"{hooks_common.timestamp()} WARNING  {message}")
        hooks_common.write_audit_log(
            SHUTDOWN_HOOKS_AUDIT_LOG_STEM, log_dir, audit_lines, app_port=app_port
        )
        return ShutdownRunResult([])

    logger.info(
        "Running %d shutdown hook(s) from %s (mode: %s, per-hook timeout: %s, "
        "reason: %s)",
        len(hooks),
        dirs_desc,
        mode,
        "disabled" if timeout is None else f"{timeout}s",
        exit_reason_name,
    )
    if log_dir:
        logger.info(
            "Shutdown hook logs and audit record will be written under: %s", log_dir
        )

    if parallel:
        results = _run_parallel(hooks, env, timeout)
        for hook, result in zip(hooks, results):
            audit_lines.append(
                hooks_common.record_hook_result("Shutdown", _hook_label(hook), result)
            )
    else:
        # Record each hook as it finishes. Recording after the whole batch would give
        # every line the same timestamp and make sequential hooks look concurrent.
        results = []
        for hook in hooks:
            result = hooks_common.run_one_hook(hook, env, timeout)
            results.append(result)
            audit_lines.append(
                hooks_common.record_hook_result("Shutdown", _hook_label(hook), result)
            )

    hooks_common.write_audit_log(
        SHUTDOWN_HOOKS_AUDIT_LOG_STEM, log_dir, audit_lines, app_port=app_port
    )

    return ShutdownRunResult(results)


def _run_parallel(
    hooks: list[Path], env: dict[str, str], timeout: int | None
) -> list["HookResult"]:
    """Run all hooks concurrently, returning results in discovery order.

    Each hook is still bounded by its own timeout, so the batch takes about one
    timeout. Discovery order keeps audit lines aligned with the sequential mode.
    """
    with ThreadPoolExecutor(max_workers=len(hooks)) as executor:
        futures = [
            executor.submit(hooks_common.run_one_hook, hook, env, timeout)
            for hook in hooks
        ]
        return [f.result() for f in futures]


def check_configuration(config: ShutdownHooksConfig) -> list[str]:
    """Log shutdown-hook directory problems (or a summary) at startup.

    Runs no hooks and writes no audit record: the directory may still change before
    shutdown (e.g. a startup hook populates it), so the shutdown run repeats the
    checks. Returns the warnings logged.
    """
    if not config.dirs:
        return []

    existing_dirs, skipped_dirs = hooks_common.filter_existing_dirs(
        config.dirs, phase_label="Shutdown hooks"
    )
    # filter_existing_dirs logs the missing-dir warnings itself. Duplicates are
    # harmless (they run once), so only missing dirs count as warnings.
    warnings = [s for s in skipped_dirs if s.endswith("(not a directory)")]

    hooks = hooks_common.discover_hooks_in_dirs(existing_dirs)
    if not hooks:
        message = (
            hooks_common.no_hooks_message(
                "shutdown", mwi_env.get_env_name_shutdown_hooks_dir(), existing_dirs
            )
            + " (Checked at startup; hooks added before shutdown will still run.)"
        )
        logger.warning(message)
        warnings.append(message)
        return warnings

    logger.info(
        "Shutdown hooks: %d hook(s) found in %s (mode: %s, per-hook timeout: %s); "
        "they will run when matlab-proxy shuts down.",
        len(hooks),
        os.pathsep.join(existing_dirs),
        "parallel" if config.parallel else "sequential",
        "disabled" if config.timeout is None else f"{config.timeout}s",
    )
    return warnings
