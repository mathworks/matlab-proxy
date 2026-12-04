# Copyright 2026 The MathWorks, Inc.
"""Runs the startup and shutdown hooks of one matlab-proxy instance.

Design: proposals/lifecycle-hooks.md.
"""

import asyncio
import os
import threading

from matlab_proxy.util.mwi import hooks_common, shutdown_hooks, startup_hooks
from matlab_proxy.util.mwi import logger as mwi_logger

logger = mwi_logger.get()

# Safety bound only: the running hook is killed within STOP_POLL_INTERVAL_S.
INTERRUPT_WAIT_TIMEOUT_S = 10


class LifecycleHooks:
    """Runs each phase's hooks at most once, with configuration read once.

    Configuration warnings are logged when the object is created, and recorded again
    in each phase's audit log.
    """

    def __init__(self):
        self.startup_config = startup_hooks.read_config()
        self.shutdown_config = shutdown_hooks.read_config()
        for warning in (*self.startup_config.warnings, *self.shutdown_config.warnings):
            logger.warning(warning)

        self._startup_started = False
        self._shutdown_started = False
        self._startup_stop = threading.Event()
        # Set once the startup run, including its audit log, has finished.
        self._startup_done = threading.Event()

    async def run_startup_hooks(self, state) -> startup_hooks.StartupRunResult:
        """Run the startup hooks in a worker thread.

        Raises:
            StartupHookAbort: strict mode and a hook failed (after the audit log is
                written), or the run itself failed.
        """
        config = self.startup_config
        if not config.dirs or self._startup_started:
            return startup_hooks.StartupRunResult([], False)
        self._startup_started = True

        def _run() -> startup_hooks.StartupRunResult:
            try:
                return startup_hooks.run_startup_hooks(
                    config.dirs,
                    matlab_proxy_pid=os.getpid(),
                    timeout=config.timeout,
                    strict=config.strict,
                    **_instance_context(state),
                    config_warnings=config.warnings,
                    stop_event=self._startup_stop,
                )
            finally:
                self._startup_done.set()

        try:
            result = await asyncio.to_thread(_run)
        except Exception as e:
            # A runner error (not a hook failure) must not take down startup in
            # advisory mode; in strict mode we cannot confirm the hooks succeeded.
            logger.warning("Error while running startup hooks: %s", e)
            if config.strict:
                raise startup_hooks.StartupHookAbort() from e
            return startup_hooks.StartupRunResult([], False)

        if result.aborted:
            failing = result.results[-1].hook if result.results else None
            raise startup_hooks.StartupHookAbort(hook=failing)
        return result

    def interrupt_startup_hooks(
        self, wait_timeout: float = INTERRUPT_WAIT_TIMEOUT_S
    ) -> None:
        """Stop an in-progress startup run and wait for it to finish.

        Neither signals nor task cancellation stop the worker thread, so without this
        the remaining startup hooks would keep running alongside the shutdown hooks.
        Waiting also ensures the startup audit log is written first. Returns at once if
        no run was started or the run has finished.
        """
        if not self._startup_started:
            return
        self._startup_stop.set()
        if not self._startup_done.wait(wait_timeout):
            logger.warning(
                "Startup hooks did not stop within %ss of the interrupt; continuing "
                "shutdown.",
                wait_timeout,
            )

    def check_shutdown_configuration(self) -> list[str]:
        """Log shutdown-hook directory problems (or a summary). Never raises."""
        try:
            return shutdown_hooks.check_configuration(self.shutdown_config)
        except Exception as e:
            logger.debug("Could not check shutdown hook configuration: %s", e)
            return []

    async def run_shutdown_hooks(self, state) -> shutdown_hooks.ShutdownRunResult:
        """Run the shutdown hooks in a worker thread. Never raises."""
        config = self.shutdown_config
        # App cleanup can run twice (the shutdown_integration handler, then
        # create_and_start_app after the loop stops).
        if not config.dirs or self._shutdown_started:
            return shutdown_hooks.ShutdownRunResult([])
        self._shutdown_started = True

        try:
            return await asyncio.to_thread(
                shutdown_hooks.run_shutdown_hooks,
                config.dirs,
                matlab_proxy_pid=os.getpid(),
                exit_reason_name=state.exit_reason.name,
                exit_code=int(state.exit_reason),
                timeout=config.timeout,
                parallel=config.parallel,
                **_instance_context(state),
                config_warnings=config.warnings,
            )
        except Exception as e:
            # Shutdown hooks must never interfere with matlab-proxy's own shutdown.
            logger.warning("Error while running shutdown hooks: %s", e)
            return shutdown_hooks.ShutdownRunResult([])


def _instance_context(state) -> dict:
    """Return the app_port, base_url and log_dir arguments for a hook run."""
    settings = state.settings
    app_port = settings.get("app_port")
    return {
        "app_port": str(app_port) if app_port else None,
        "base_url": settings.get("base_url"),
        "log_dir": hooks_common.resolve_log_dir(state, settings),
    }
