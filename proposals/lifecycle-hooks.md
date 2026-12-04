# Lifecycle Hooks (Startup and Shutdown)

## Summary

Lifecycle hooks let whoever launches matlab-proxy run their own Python scripts at
the start and end of a matlab-proxy session. You put `.py` files in a directory and
point matlab-proxy at it:

- **Startup hooks** (`MWI_STARTUP_HOOKS_DIR`) run one at a time, in order, before
  MATLAB starts. You can configure a failing startup hook to stop the launch.
- **Shutdown hooks** (`MWI_SHUTDOWN_HOOKS_DIR`) run when matlab-proxy shuts down
  cleanly, before it exits.

matlab-proxy waits for every hook to finish, up to a timeout for each hook, and
records the result of each one. Hooks receive information about the matlab-proxy
instance through environment variables. The feature is off unless a hooks
directory is set.

## Motivation

matlab-proxy is often started by other software, for example the MATLAB
Integration for Jupyter, or by an administrator deploying it on a shared
platform. That software can start matlab-proxy and see it exit, but it has no way
to run its own logic as a session begins or ends. matlab-proxy itself offers no
extension point at either moment.

### Startup use cases

Before MATLAB starts, a deployment often needs to prepare things that MATLAB will
read or depend on:

- Copy a license file, credentials, or MATLAB preferences into place.
- Write configuration that MATLAB will read, such as a cluster profile for an
  existing cluster, a network license setting, or startup settings.
- Mount storage or open a tunnel that MATLAB needs, and stop the launch if that
  fails.
- Register the session with an external system, or announce that a session is
  starting.

### Shutdown use cases

When a session ends cleanly, a deployment may want to:

- Release a resource the session used, such as a parallel cluster.
- Tell an external system that the session has ended.
- Remove scratch files, credentials, or tunnels, usually the ones a startup hook
  created.

Shutdown hooks do not depend on MATLAB. They run when matlab-proxy shuts down,
even if MATLAB never started in that session.

## Proposed Feature

### Turning hooks on

Each phase is turned on by its own environment variable, set before matlab-proxy
starts:

- `MWI_STARTUP_HOOKS_DIR`: the directory that holds startup hooks.
- `MWI_SHUTDOWN_HOOKS_DIR`: the directory that holds shutdown hooks.

If a variable is unset or empty, that phase does nothing and matlab-proxy behaves
as it does today. You can set either variable, both, or neither. matlab-proxy does
not create these directories; whoever sets the variable is responsible for them.
To run the same script in both phases, list its directory in both variables; the
script can read `MWI_HOOKSINFO_PHASE` to find out which phase it is in.

### Writing a hook

A hook is a `.py` file placed directly in a hooks directory.

- **Which files run:** every `.py` file in the directory. matlab-proxy does not
  search subdirectories, and it skips files whose names start with `.` or `__`.
- **Order:** files run in filename order. Use number prefixes to control it, for
  example `10-mount-storage.py` and `20-write-profile.py`.
- **Python:** hooks run with the same Python as matlab-proxy, so they can import
  any package installed alongside it. Shebang lines are ignored.
- **Output:** a hook's output appears in matlab-proxy's terminal output. It does
  not receive any input.
- **Success and failure:** exiting with `0` means success. Any other exit code
  means failure.
- **Background work:** a hook is done when its own process exits. Processes it
  starts in the background keep running, and matlab-proxy neither waits for them
  nor stops them. A hook that has long work to do can start it in the background
  and exit right away.

If the variable is set but no hooks are found, matlab-proxy logs a warning that
lists the files it ignored and why. For shutdown hooks, this check also runs while
matlab-proxy starts up, so a mistake in the configuration shows up immediately
instead of at exit.

### Information passed to hooks

matlab-proxy sets these environment variables for every hook in both phases:

| Variable | Description |
| --- | --- |
| `MWI_HOOKSINFO_SCHEMA` | Version of this set of variables. Currently `1`. |
| `MWI_HOOKSINFO_PHASE` | `STARTUP` or `SHUTDOWN`. |
| `MWI_HOOKSINFO_MATLAB_PROXY_PID` | Process ID of matlab-proxy. |
| `MWI_HOOKSINFO_APP_PORT` | Port matlab-proxy is serving on. |
| `MWI_HOOKSINFO_BASE_URL` | Base URL matlab-proxy is serving under. |
| `MWI_HOOKSINFO_LOG_DIR` | Directory where hooks should write their own logs (see [Logs](#logs)). |

Shutdown hooks also receive:

| Variable | Description |
| --- | --- |
| `MWI_SHUTDOWN_EXIT_REASON` | Why matlab-proxy is shutting down: `NORMAL_SHUTDOWN`, `IDLE_TIMEOUT`, or `STARTUP_HOOK_FAILED`. |
| `MWI_SHUTDOWN_EXIT_CODE` | The matching exit code: `0`, `100`, or `101`. |

Hooks also receive the rest of matlab-proxy's environment.

Guidelines for hook authors:

- Ignore any variable you do not use, and do not fail if one is missing.
- Check `MWI_HOOKSINFO_SCHEMA`. If you do not recognize the version, exit with `0`
  without doing anything. Within a version, variables will not be removed or change
  meaning. Adding variables increases the version.

### Startup hooks

Startup hooks run once, after matlab-proxy has chosen its port and before it
starts MATLAB or shows the URL to the user. They do not run again if MATLAB
restarts during the session.

- **One at a time, in order.** Each hook finishes before the next one starts, so a
  later hook, and MATLAB, can rely on what an earlier hook set up.
- **Timeout.** `MWI_STARTUP_HOOKS_TIMEOUT` sets how many seconds each hook may run
  (default `30`). A hook that runs longer is stopped and counts as a failure. `0`
  removes the limit, which is not recommended.
- **What happens on failure.** `MWI_STARTUP_HOOKS_STRICT` decides:
  - **Off (default):** matlab-proxy logs the failure and carries on with the
    remaining hooks and with startup.
  - **On (`true`):** the first failure stops the launch. The remaining startup
    hooks do not run, the shutdown hooks run, and matlab-proxy exits with code
    `101` (`STARTUP_HOOK_FAILED`). The software that launched matlab-proxy can use
    this code to tell that a hook stopped the launch, rather than MATLAB or the
    server.

Startup hooks add to the time matlab-proxy takes to start, up to the timeout
multiplied by the number of hooks, so keep them short.

### Shutdown hooks

Shutdown hooks run once, when matlab-proxy shuts down cleanly. A clean shutdown is
one of:

- a shutdown request from the user or the launching software,
- the idle timeout (`MWI_SHUTDOWN_ON_IDLE_TIMEOUT`),
- Ctrl+C or `SIGTERM`,
- a launch stopped by a startup hook in strict mode.

Shutdown hooks do **not** run if matlab-proxy crashes or is force-killed (for
example with `SIGKILL`).

- **One at a time, in order (default).** Each hook finishes before the next one
  starts. Set `MWI_SHUTDOWN_HOOKS_PARALLEL=true` to run them all at once. Then the
  total time is about one timeout, but the hooks no longer run in a fixed order.
- **Timeout.** `MWI_SHUTDOWN_HOOKS_TIMEOUT` sets how many seconds each hook may run
  (default `30`). A hook that runs longer is stopped and logged as timed out. `0`
  removes the limit, which is not recommended.
- **Failures do not stop anything.** matlab-proxy is exiting anyway, so a failed
  hook is logged and the remaining hooks still run.

Shutdown hooks add to the time matlab-proxy takes to exit. Software that stops
matlab-proxy and then force-kills it after a deadline must leave enough time for
the hooks: the timeout multiplied by the number of hooks (or about one timeout in
parallel mode), plus the time MATLAB takes to stop. A hook whose work must outlive
matlab-proxy should start that work in the background.

### Shutting down while startup hooks are running

If matlab-proxy is asked to shut down while startup hooks are still running (Ctrl+C,
`SIGTERM`, or a shutdown request), it stops the running startup hook, skips the
rest, and does not start MATLAB. The shutdown hooks still run, with
`MWI_SHUTDOWN_EXIT_REASON=NORMAL_SHUTDOWN`. This does not count as a failure in
strict mode.

Because setup can be cut short, by an interruption or by a strict-mode failure,
shutdown hooks should cope with a startup that only partly finished.

### Logs

`MWI_HOOKSINFO_LOG_DIR` is the directory where hooks should write their own logs,
and where matlab-proxy writes a record of each hook run:

- Startup: `startup_hooks.<port>.log`
- Shutdown: `shutdown_hooks.<port>.log`

Each record lists the hooks that ran, their directories, and for each hook the
result (completed, failed with its exit code, timed out, or interrupted) and how
long it took. It also notes directories that were skipped, warnings about the
configuration, and whether strict mode stopped the launch. The port is part of the
filename so that several matlab-proxy instances can share one log directory.

You can set `MWI_HOOKSINFO_LOG_DIR` yourself. If it is unset, or matlab-proxy
cannot create or write to it, matlab-proxy logs a warning and uses its own
per-instance directory under `~/.matlab/MWI/` instead. Hooks always receive the
directory that matlab-proxy actually used. This variable is separate from
`MWI_LOG_FILE` (matlab-proxy's own log) and `MATLAB_LOG_DIR` (MATLAB's logs).

### Using more than one hooks directory

This section only matters when matlab-proxy is started through more than one layer
of software. In the Jupyter integration, for example:

```
user (sets the hooks variables)  →  MATLAB kernel  →  proxy manager  →  matlab-proxy
```

The user wants their hooks to run, and a layer in between may want to add hooks of
its own. Each layer keeps its hooks in a directory it owns. So that one layer does
not replace another's hooks, each hooks variable can hold a list of directories,
separated the same way as `PATH` (`:` on Linux and macOS, `;` on Windows). A
single directory is simply a list with one entry.

- Each layer adds its own directory to the start or end of the value it received,
  and never removes the others.
- Directories are processed in the order listed. Hooks are sorted by filename
  within each directory, not across directories. A layer that puts its directory
  first knows its hooks run before the others.
- If a directory appears more than once, its hooks run only once. Missing
  directories are skipped. Both are noted in the log.

The other variables stay single values. `MWI_HOOKSINFO_LOG_DIR` is shared by all
hooks, which should give their log files distinct names. The timeout, strict, and
parallel settings apply to the whole run.

### Settings

These are set by whoever launches matlab-proxy:

| Variable | Default | Description |
| --- | --- | --- |
| `MWI_STARTUP_HOOKS_DIR` | *(unset)* | Directory, or list of directories, holding startup hooks. |
| `MWI_SHUTDOWN_HOOKS_DIR` | *(unset)* | Directory, or list of directories, holding shutdown hooks. |
| `MWI_STARTUP_HOOKS_TIMEOUT` | `30` | Seconds each startup hook may run. `0` means no limit. |
| `MWI_SHUTDOWN_HOOKS_TIMEOUT` | `30` | Seconds each shutdown hook may run. `0` means no limit. |
| `MWI_STARTUP_HOOKS_STRICT` | `false` | If true, a failed startup hook stops the launch (exit code `101`). |
| `MWI_SHUTDOWN_HOOKS_PARALLEL` | `false` | If true, shutdown hooks run at the same time instead of one by one. |
| `MWI_HOOKSINFO_LOG_DIR` | matlab-proxy's own directory | Where hooks and matlab-proxy write hook logs. |

### Security

Any file in a hooks directory runs as the matlab-proxy user, with that user's
permissions and environment, including secrets such as `MWI_AUTH_TOKEN`. This is
the same level of trust as any other code the user runs, but note:

- Hooks are off unless a hooks directory is set.
- In strict mode, a bad startup hook can both run code and stop the session from
  starting.
- Use hooks directories that only the launching software can write to.
- Treat the environment a hook receives as sensitive.

### Compatibility

With neither hooks directory set, matlab-proxy behaves exactly as it does today.
Nothing existing changes meaning. The only addition outside the hooks settings is
the new exit code `101` (`STARTUP_HOOK_FAILED`).

### Out of scope

- This is not a general plugin system. Hooks run only at startup and shutdown, as
  separate processes, and cannot see inside matlab-proxy.
- There are no hooks for individual requests or for MATLAB restarts.
- Startup hooks cannot check whether MATLAB is ready; they run before MATLAB
  starts.
- Hooks do not set up the machine or cluster matlab-proxy runs on; they prepare
  configuration for the session.
- matlab-proxy does not give a shutdown hook more time than its timeout.
- The only ordering is filename order within each directory, and directory order
  within a list.

## Impact

- **A supported way to extend a session.** Deployments can prepare for and clean
  up after a session without modifying matlab-proxy or wrapping it in custom
  launch scripts.
- **"Set up, or don't start."** Strict mode lets a deployment refuse to start
  MATLAB when a required step fails, such as mounting storage or copying a license,
  instead of starting a session that will fail later in a confusing way. Exit code
  `101` tells the launching software exactly why.
- **Cleanup always matches setup.** Shutdown hooks run on every clean shutdown,
  including when startup was cut short, so whatever a startup hook created can be
  cleaned up.
- **Easy to see what happened.** Each run leaves a log showing which hooks ran and
  how each one ended, so administrators can find problems without rerunning the
  session.
- **Layers do not get in each other's way.** With lists of directories, the user and
  any software in between can each add hooks without overwriting the others.
- **No change for anyone else.** Users who do not set a hooks directory see no
  difference.

## Alternatives Considered

- **A fixed hooks location under `~/.matlab/MWI/`.** A per-instance location
  depends on the port, which is chosen at random at launch, so callers cannot know
  it ahead of time. A single location for the whole machine would run one
  instance's hooks for every instance. An environment variable lets the caller
  decide exactly which instances run which hooks.
- **Running hooks inside matlab-proxy.** Hooks could then access matlab-proxy's
  internals, but a misbehaving hook could break or freeze matlab-proxy. Running
  each hook as a separate process is safer.
- **Starting shutdown hooks without waiting for them.** An earlier draft did this
  so matlab-proxy could exit sooner. It was rejected because a hook had no
  guaranteed time to finish its cleanup, the log could only say a hook was started
  and not how it ended, and in containers a hook running on its own is killed with
  everything else at teardown anyway. Waiting, with a timeout, works the same way
  as startup.
- **Failing the launch by default when a startup hook fails.** A minor or optional
  hook could then take down every session. Strict mode is something you turn on.
- **Running startup hooks earlier or later.** Before the port is chosen, hooks
  could not be told the port or base URL. After MATLAB is ready is too late to
  prepare anything MATLAB reads at startup. Running in between, before the URL is
  shown, means users never reach a session whose hooks are still running.
- **Separate variable names for each phase.** The information about the instance is
  the same in both phases, so it uses one set of `MWI_HOOKSINFO_*` names, with
  `MWI_HOOKSINFO_PHASE` to tell the phases apart. The hooks directories stay
  separate per phase because they hold different scripts.
- **Passing information as command-line arguments.** Arguments depend on position,
  so adding one can break existing hooks. Environment variables can be added
  without affecting hooks that ignore them.
- **Honoring shebang lines.** That would allow hooks in other languages, but would
  behave differently across platforms and require files to be executable. Using
  matlab-proxy's own Python behaves the same everywhere.
- **Separate log directories for each hooks directory.** Keeping two lists in step
  is easy to get wrong. One shared log directory, with hooks naming their files
  distinctly, is enough.

## Open Questions

1. Should matlab-proxy warn about, or skip, a hooks directory that other users can
   write to?
2. Is `30` seconds the right default startup timeout? Long setup steps combined
   with strict mode could stop real deployments from starting.
3. Should the startup timeout apply to each hook, as proposed, or to all startup
   hooks together?
4. Should hooks receive a session ID, so startup and shutdown hooks for the same
   session can be matched in an external system? Process IDs and ports can be
   reused. This can be added in a later schema version.

## Glossary

- **Hook:** a `.py` file in a hooks directory.
- **Hooks directory:** a directory named by `MWI_STARTUP_HOOKS_DIR` or
  `MWI_SHUTDOWN_HOOKS_DIR`. Each variable can name a list of them.
- **Phase:** `STARTUP` or `SHUTDOWN`, the point in the session when a hook runs.
- **Clean shutdown:** a shutdown that goes through matlab-proxy's normal exit,
  ending with exit reason `NORMAL_SHUTDOWN` (0), `IDLE_TIMEOUT` (100), or
  `STARTUP_HOOK_FAILED` (101). A crash or force-kill is not a clean shutdown.
- **Strict mode:** `MWI_STARTUP_HOOKS_STRICT=true`, where a failed startup hook
  stops the launch.

---

Copyright 2026 The MathWorks, Inc.
