# Copyright 2022-2026 The MathWorks, Inc.
import asyncio
import subprocess

from matlab_proxy import util
from matlab_proxy.util import mwi
from matlab_proxy.util.mwi import environment_variables as mwi_env
from matlab_proxy.util.mwi.exceptions import (
    UIVisibleFatalError,
)

""" This file contains methods specific to non-posix / windows OS.
"""

logger = mwi.logger.get()

# Handle to the job object that ties the lifetime of child processes to matlab-proxy.
# It is never closed explicitly: Windows closes it when matlab-proxy exits, which
# kills every process still in the job.
_kill_on_exit_job = None


def _create_kill_on_close_job():
    """Creates a job object whose processes are killed when its last handle is closed.

    Returns:
        int: Handle to the job object.

    Raises:
        OSError: When the job object cannot be created or configured.
    """
    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [
            (name, ctypes.c_ulonglong)
            for name in (
                "ReadOperationCount",
                "WriteOperationCount",
                "OtherOperationCount",
                "ReadTransferCount",
                "WriteTransferCount",
                "OtherTransferCount",
            )
        ]

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
            ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    JobObjectExtendedLimitInformation = 9
    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        wintypes.LPVOID,
        wintypes.DWORD,
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise ctypes.WinError(ctypes.get_last_error())

    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not kernel32.SetInformationJobObject(
        job,
        JobObjectExtendedLimitInformation,
        ctypes.byref(info),
        ctypes.sizeof(info),
    ):
        err = ctypes.WinError(ctypes.get_last_error())
        kernel32.CloseHandle(job)
        raise err

    return job


def _ensure_children_die_with_matlab_proxy():
    """Places matlab-proxy in a kill-on-close job object.

    Processes started afterwards, including MATLAB and its children, inherit the job,
    so Windows kills them when matlab-proxy exits for any reason (e.g. its console
    window is closed). Joining before MATLAB is launched avoids racing to assign it.
    Failure is only logged, so that MATLAB can still be started.
    """
    global _kill_on_exit_job
    if _kill_on_exit_job is not None:
        return

    import ctypes
    from ctypes import wintypes

    try:
        job = _create_kill_on_close_job()

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

        if not kernel32.AssignProcessToJobObject(job, kernel32.GetCurrentProcess()):
            err = ctypes.WinError(ctypes.get_last_error())
            kernel32.CloseHandle(job)
            raise err

        _kill_on_exit_job = job
        logger.debug("matlab-proxy joined a kill-on-close job object")

    except OSError as err:
        logger.warning(
            "Unable to tie the lifetime of MATLAB to matlab-proxy. MATLAB might keep "
            "running if matlab-proxy is terminated abruptly. Error: %s",
            err,
        )


async def start_matlab(matlab_cmd, matlab_env):
    """Start the MATLAB process in windows. Returns the actual MATLAB process from the intermediate process.

    Args:
        matlab_cmd (List): Command to launch the MATLAB process.
        matlab_env (dict): Dictionary of environment variables to be passed to the MATLAB process.

    Raises:
        AssertionError: When assertions are not met.

    Returns:
        psutil.Process(): The MATLAB process object.
    """
    import psutil

    _ensure_children_die_with_matlab_proxy()

    # The stdout is used to suppress the MATLAB outputs from being shown in the terminal.
    # We set it to DEVNULL instead of PIPE because PIPE has a limited buffer size and can
    # block the process if the output exceeds the buffer limit.
    intermediate_proc = await asyncio.create_subprocess_exec(
        *matlab_cmd,
        env=matlab_env,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.STDOUT,
        # Console control events (Ctrl+C, Ctrl+Break) go to every process attached to
        # the console. Give MATLAB its own hidden console so they reach only
        # matlab-proxy, which then stops MATLAB gracefully.
        creationflags=subprocess.CREATE_NO_WINDOW,
    )

    # In testing mode, the devel.py file is run, which is the fake MATLAB server.
    # So, there is no need to check for an intermediate process when testing and can return
    # the same process as a psutil.Process() object.
    if mwi_env.is_testing_mode_enabled() or mwi_env.is_development_mode_enabled():
        proc = psutil.Process(intermediate_proc.pid)

        return proc

    matlab = None

    try:
        # The launcher has its own console (see CREATE_NO_WINDOW above), so it also
        # has a conhost.exe child. Wait for the MATLAB.exe child specifically.
        children = util.get_child_processes(
            intermediate_proc, process_name="MATLAB.exe"
        )

        assert (
            len(children) == 1
        ), "Multiple MATLAB processes were created. Was expecting only 1."

        matlab = children[0]

    except (AssertionError, UIVisibleFatalError) as err:
        raise err

    except psutil.NoSuchProcess:
        # We reach here when the intermediate process launched by matlab-proxy died
        # before we can query for its child processes. Hence, to find the actual MATLAB
        # process, we check all the processes name and parent process id. Ideally, this
        # approach should work in all cases unless MATLAB itself has exited / crashed.
        logger.debug(
            "Intermediate process not found. Querying all process to find MATLAB"
        )
        for process in psutil.process_iter():
            if (
                process.name() == "MATLAB.exe"
                and process.ppid() == intermediate_proc.pid
            ):
                matlab = process
                break

    assert matlab != None, "MATLAB Process ID not found"

    # Return the actual MATLAB processes
    return matlab
