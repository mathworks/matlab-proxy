# Copyright 2026 The MathWorks, Inc.
"""Phase-independent machinery shared by startup and shutdown hooks.

Both phases discover hooks the same way, run each to completion bounded by a
per-hook timeout, inject the same MWI_HOOKSINFO_* context and write a per-phase
audit log. They differ only in policy: startup can abort the launch in strict mode,
shutdown always logs and continues. This module has no dependency on the aiohttp
app so it can be unit tested in isolation.
"""

import datetime
import os
import subprocess
import sys
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import NamedTuple

from matlab_proxy import constants
from matlab_proxy.util.mwi import environment_variables as mwi_env
from matlab_proxy.util.mwi import logger as mwi_logger

logger = mwi_logger.get()

PHASE_STARTUP = "STARTUP"
PHASE_SHUTDOWN = "SHUTDOWN"

# FAILED covers a non-zero exit and a failure to spawn the hook at all.
OUTCOME_COMPLETED = "COMPLETED"
OUTCOME_FAILED = "FAILED"
OUTCOME_TIMEOUT = "TIMEOUT"
OUTCOME_INTERRUPTED = "INTERRUPTED"

STOP_POLL_INTERVAL_S = 0.1


class HookResult(NamedTuple):
    """The outcome of running a single hook (startup or shutdown)."""

    hook: Path
    outcome: str
    exit_code: int | None  # None if the hook was killed or failed to spawn
    duration_s: float
    error: str = ""  # why the hook could not be started


def run_one_hook(
    hook: Path,
    env: dict[str, str],
    timeout: int | None,
    stop_event: threading.Event | None = None,
) -> HookResult:
    """Run a hook with sys.executable until it exits, times out, or is stopped.

    Shebang lines are not honored. Never raises.

    Args:
        hook: Path to the hook script.
        env: Environment for the hook subprocess.
        timeout: Per-hook timeout in seconds; None waits indefinitely.
        stop_event: When set, the running hook is killed and classified INTERRUPTED.

    Returns:
        HookResult: the classified outcome of this hook.
    """
    # Must be absolute: the hook runs with cwd=hook.parent, so a relative path would
    # get the parent prepended twice and fail to spawn.
    hook = Path(hook).resolve()
    cmd = [sys.executable, str(hook)]
    start = time.monotonic()
    try:
        # stdout/stderr are inherited, not captured: a background process started by
        # the hook inherits them too, and reading a pipe to EOF would wait for it.
        proc = subprocess.Popen(
            cmd, cwd=str(hook.parent), env=env, stdin=subprocess.DEVNULL
        )
    except Exception as e:
        # Classified FAILED so the phase's strict/advisory policy applies uniformly.
        duration = time.monotonic() - start
        return HookResult(hook, OUTCOME_FAILED, None, duration, f"spawn error: {e}")

    stopped_outcome = _wait_for_hook(proc, start, timeout, stop_event)
    duration = time.monotonic() - start
    if stopped_outcome is not None:
        return HookResult(hook, stopped_outcome, None, duration)
    outcome = OUTCOME_COMPLETED if proc.returncode == 0 else OUTCOME_FAILED
    return HookResult(hook, outcome, proc.returncode, duration)


def _wait_for_hook(
    proc: subprocess.Popen,
    start: float,
    timeout: int | None,
    stop_event: threading.Event | None,
) -> str | None:
    """Wait for the hook to exit, killing it on timeout or stop.

    Returns:
        OUTCOME_TIMEOUT or OUTCOME_INTERRUPTED if the hook was killed, else None.
    """
    deadline = None if timeout is None else start + timeout
    while True:
        # Wait in slices so a stop request is noticed promptly.
        wait_s = STOP_POLL_INTERVAL_S if stop_event is not None else None
        if deadline is not None:
            remaining = max(deadline - time.monotonic(), 0)
            wait_s = remaining if wait_s is None else min(wait_s, remaining)
        try:
            proc.wait(timeout=wait_s)
            return None
        except subprocess.TimeoutExpired:
            if stop_event is not None and stop_event.is_set():
                stopped_outcome = OUTCOME_INTERRUPTED
            elif deadline is not None and time.monotonic() >= deadline:
                stopped_outcome = OUTCOME_TIMEOUT
            else:
                continue
            proc.kill()
            proc.wait()
            return stopped_outcome


def record_hook_result(phase_word: str, label: str, result: HookResult) -> str:
    """Log a finished hook's outcome and return its audit-log line.

    Args:
        phase_word: "Startup" or "Shutdown", used in log messages.
        label: How the hook is named in logs and the audit line.
    """
    duration = f"{result.duration_s:.2f}s"
    suffix = f" | {result.error}" if result.error else ""

    if result.outcome == OUTCOME_COMPLETED:
        logger.info("%s hook %s COMPLETED (exit 0) in %s", phase_word, label, duration)
        return f"{timestamp()} COMPLETED {label} (exit 0, {duration}){suffix}"
    if result.outcome == OUTCOME_TIMEOUT:
        logger.warning(
            "%s hook %s timed out and was killed after %s", phase_word, label, duration
        )
        return f"{timestamp()} TIMEOUT   {label} ({duration}){suffix}"
    if result.outcome == OUTCOME_INTERRUPTED:
        logger.warning(
            "%s hook %s INTERRUPTED (matlab-proxy is shutting down) after %s",
            phase_word,
            label,
            duration,
        )
        exit_desc = "" if result.exit_code is None else f"exit {result.exit_code}, "
        return f"{timestamp()} INTERRUPTED {label} ({exit_desc}{duration}){suffix}"
    logger.warning(
        "%s hook %s FAILED (exit %s) in %s%s",
        phase_word,
        label,
        result.exit_code,
        duration,
        suffix,
    )
    return (
        f"{timestamp()} FAILED    {label} (exit {result.exit_code}, {duration}){suffix}"
    )


def discover_hooks(hooks_dir: Path) -> list[Path]:
    """Return the *.py files directly in hooks_dir (excluding "." and "__" names),
    sorted by filename.

    Args:
        hooks_dir (Path): Directory to search for hook scripts.

    Returns:
        list[Path]: Sorted absolute hook script paths.
    """
    # Absolute so a relative MWI_*_HOOKS_DIR works with run_one_hook's cwd=hook.parent,
    # and so audit labels and the duplicate-dir check don't depend on our cwd.
    hooks_dir = Path(hooks_dir).resolve()
    if not hooks_dir.is_dir():
        return []

    hooks = [
        entry
        for entry in hooks_dir.iterdir()
        if entry.is_file()
        and entry.suffix == ".py"
        and not entry.name.startswith(".")
        and not entry.name.startswith("__")
    ]
    return sorted(hooks, key=lambda p: p.name)


def discover_hooks_in_dirs(hooks_dirs: Sequence[str | Path]) -> list[Path]:
    """Discover hooks per directory, in directory order (not one global sort).

    Concatenating rather than globally sorting lets each nesting layer decide
    whether its hooks run first or last by where it puts its directory in the list.

    Args:
        hooks_dirs: Ordered directories to search for hook scripts.

    Returns:
        list[Path]: Hook script paths in launch order.
    """
    hooks: list[Path] = []
    for hooks_dir in hooks_dirs:
        hooks.extend(discover_hooks(Path(hooks_dir)))
    return hooks


MAX_IGNORED_ENTRIES_REPORTED = 5


def _ignored_entries(hooks_dir: str | Path) -> list[str]:
    """Describe entries discover_hooks skipped, other than "." and "__" names."""
    try:
        entries = sorted(Path(hooks_dir).iterdir(), key=lambda p: p.name)
    except Exception:
        return []
    ignored = []
    for entry in entries:
        if entry.name.startswith(".") or entry.name.startswith("__"):
            continue
        if entry.is_dir():
            ignored.append(f"{entry.name}/ (subdirectories are not searched)")
        elif entry.suffix != ".py":
            ignored.append(f"{entry.name} (not a .py file)")
    return ignored


def no_hooks_message(phase_label: str, env_var_name: str, dirs: Sequence[str]) -> str:
    """Return the warning for configured hook directories that yielded no hooks.

    Args:
        phase_label: e.g. "startup".
        env_var_name: Env var that configured the directories.
        dirs: The existing directories that were searched (may be empty).
    """
    if not dirs:
        return (
            f"{env_var_name} is set but none of its directories exist; "
            f"no {phase_label} hooks will run."
        )
    message = (
        f"{env_var_name} is set but no {phase_label} hooks (*.py files) were found in "
        f"{os.pathsep.join(dirs)}; no {phase_label} hooks will run."
    )
    ignored = [
        os.path.join(d, item) if len(dirs) > 1 else item
        for d in dirs
        for item in _ignored_entries(d)
    ]
    if ignored:
        shown = ignored[:MAX_IGNORED_ENTRIES_REPORTED]
        more = len(ignored) - len(shown)
        message += (
            " Ignored: " + ", ".join(shown) + (f", and {more} more" if more else "")
        )
        message += "."
    return message


def normalize_hooks_dirs(
    hooks_dir: str | Path | Sequence[str | Path] | None,
) -> list[str]:
    """Coerce hooks_dir into a list of directory strings.

    A single string is one directory; os.pathsep splitting is done by get_*_hooks_dirs.
    """
    if not hooks_dir:
        return []
    if isinstance(hooks_dir, (str, Path)):
        return [str(hooks_dir)]
    return [str(d) for d in hooks_dir if d]


def filter_existing_dirs(
    hooks_dirs: Sequence[str | Path], *, phase_label: str = "Hook"
) -> tuple[list[str], list[str]]:
    """Drop missing and duplicate (by resolved path) directories, keeping order.

    Args:
        hooks_dirs: Ordered directory strings/paths to filter.
        phase_label: Human label used in warning text (e.g. "Startup hooks").

    Returns:
        tuple[list[str], list[str]]: (existing dirs, "<dir> (reason)" skip records).
    """
    existing_dirs: list[str] = []
    skipped_dirs: list[str] = []
    seen_canonical = set()
    for d in hooks_dirs:
        d = str(d)
        if not Path(d).is_dir():
            logger.warning(
                "%s directory %s does not exist or is not a directory; skipping it.",
                phase_label,
                d,
            )
            skipped_dirs.append(f"{d} (not a directory)")
            continue
        # Duplicates by resolved path ("/x" vs "/x/", or two nesting layers adding the
        # same dir) run once; the first occurrence wins so precedence is preserved.
        try:
            canonical = str(Path(d).resolve())
        except Exception:
            canonical = os.path.normpath(d)
        if canonical in seen_canonical:
            logger.debug(
                "%s directory %s is a duplicate; skipping repeat.", phase_label, d
            )
            skipped_dirs.append(f"{d} (duplicate)")
            continue
        seen_canonical.add(canonical)
        existing_dirs.append(d)
    return existing_dirs, skipped_dirs


def build_hook_environment(
    *,
    phase: str,
    matlab_proxy_pid: int,
    app_port: str | None,
    base_url: str | None,
    log_dir: str | None,
    extra: dict[str, str | None] | None = None,
) -> dict[str, str]:
    """Build the hook environment: os.environ plus the MWI_HOOKSINFO_* context.

    Args:
        phase: PHASE_STARTUP or PHASE_SHUTDOWN.
        matlab_proxy_pid: PID of the matlab-proxy process.
        app_port: Port this instance serves on.
        base_url: Base url prefix this instance serves under.
        log_dir: Resolved directory hooks may write their own logs into.
        extra: Phase-specific variables to overlay.

    Returns:
        dict[str, str]: Environment mapping for the hook subprocess.
    """
    env: dict[str, str] = os.environ.copy()

    contract: dict[str, str | None] = {
        mwi_env.get_env_name_hooksinfo_schema(): str(constants.HOOKS_SCHEMA_VERSION),
        mwi_env.get_env_name_hooksinfo_phase(): phase,
        mwi_env.get_env_name_hooksinfo_matlab_proxy_pid(): str(matlab_proxy_pid),
        mwi_env.get_env_name_hooksinfo_app_port(): app_port,
        mwi_env.get_env_name_hooksinfo_base_url(): base_url,
        mwi_env.get_env_name_hooksinfo_log_dir(): log_dir,
    }
    if extra:
        contract.update(extra)

    for key, value in contract.items():
        if value is not None:
            env[key] = str(value)
        else:
            # Clear inherited values so a user log dir that resolve_log_dir rejected
            # doesn't reach hooks as if matlab-proxy had set it.
            env.pop(key, None)

    return env


def audit_log_name(stem: str, app_port: str | None = None) -> str:
    """Return ``<stem>.<app_port>.log``, so instances sharing a log dir (as under
    matlab_proxy_manager) get separate files; ``<stem>.log`` if the port is unknown."""
    if app_port:
        return f"{stem}.{app_port}.log"
    return f"{stem}.log"


def timestamp() -> str:
    """Return a local ISO-8601 timestamp (seconds resolution)."""
    return datetime.datetime.now().isoformat(timespec="seconds")


def write_audit_log(
    stem: str,
    log_dir: str | None,
    lines: list[str],
    app_port: str | None = None,
) -> None:
    """Append lines to the phase's audit log under log_dir.

    Best-effort: a write failure is logged and swallowed so it never interferes with
    matlab-proxy's own startup or shutdown.
    """
    if not log_dir:
        return
    try:
        audit_path = Path(log_dir) / audit_log_name(stem, app_port)
        audit_path.parent.mkdir(parents=True, exist_ok=True)
        with open(audit_path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        logger.info("Hook audit record written to: %s", audit_path)
    except Exception as e:
        logger.warning("Failed to write hook audit log %s: %s", stem, e)


def is_dir_writable(path: str) -> bool:
    """Return True if path is (or can be created as) a writable directory."""
    try:
        dir_path = Path(path)
        dir_path.mkdir(parents=True, exist_ok=True)
        return dir_path.is_dir() and os.access(dir_path, os.W_OK)
    except Exception:
        return False


def default_log_dir(state, settings: dict) -> str | None:
    """Return state.mwi_logs_dir, else mwi_logs_root_dir/<app_port> from settings.

    state.mwi_logs_dir is only set once MATLAB has been started.
    """
    if state.mwi_logs_dir:
        return str(state.mwi_logs_dir)

    logs_root = settings.get("mwi_logs_root_dir")
    app_port = settings.get("app_port")
    if logs_root and app_port is not None:
        return str(Path(logs_root) / str(app_port))

    return None


def resolve_log_dir(state, settings: dict) -> str | None:
    """Return the user's MWI_HOOKSINFO_LOG_DIR if writable, else default_log_dir.

    A rejected user value is warned about here and never reaches hooks: callers pass
    the returned dir to build_hook_environment, which overwrites the variable with
    it, or clears the variable when it is None.
    """
    default = default_log_dir(state, settings)

    user_value = mwi_env.get_hooksinfo_log_dir()
    if not user_value:
        return default

    if is_dir_writable(user_value):
        return user_value

    logger.warning(
        "Hooks log directory %s (from %s) is not accessible or writable; "
        "using %s instead.",
        user_value,
        mwi_env.get_env_name_hooksinfo_log_dir(),
        default,
    )
    return default
