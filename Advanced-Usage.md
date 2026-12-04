# Advanced Usage

This page lists some of the advanced manuevers that may be of specific interest to help configure the package for use in your environment.

## Environment Variables

To control the behavior of the MATLAB Proxy, you can optionally specify the environment variables described in this section. You must specify these variables before starting the integration. For example, a network license server can be specified when you start the integration using the command below:

```bash
env MLM_LICENSE_FILE="1234@example.com" matlab-proxy-app
```

The following table describes all the environment variables that you can set to customize the behavior of this integration.

| Name | Type | Example Value | Description |
| ---- | ---- | ------------- | ----------- |
| **MLM_LICENSE_FILE** | string | `"1234@111.22.333.444"` | When you want to use either a license file or a network license manager to license MATLAB, specify this variable.</br> For example, specify the location of the network license manager to be `123@hostname`.|                                                                         
| **MWI_BASE_URL** | string | `"/matlab"` | Set to control the base URL of the app. MWI_BASE_URL should start with `/` or be `empty`. |
| **MWI_APP_PORT** | integer | `8080` | Specify the port for the HTTP server to listen on. |
| **MWI_APP_HOST** | string | `127.0.0.1` | Specify the host address to display the connection URL in the startup message.|
| **MWI_LOG_LEVEL** | string | `"CRITICAL"` | Specify the log level. Valid options are: `NOTSET`, `TRACE`, `DEBUG`, `INFO`, `WARN`, `ERROR`, `CRITICAL`. In addition to the standard Python [Log Levels (Python Documentation)](https://docs.python.org/3/library/logging.html#logging-levels), `matlab-proxy` supports a custom `TRACE` level. Use `TRACE` when you require more granular diagnostic information than `DEBUG` mode provides.<br />The default value is `INFO`. |
| **MWI_LOG_FILE** | string | `"/tmp/logs.txt"` | Specify the full path to the file where you want debug logs from this integration to be written. |
| **MWI_ENABLE_WEB_LOGGING** | string | `"True"` | Set this value to `"True"` to see additional web server logs. |
| **MWI_CUSTOM_HTTP_HEADERS** | string  |`'{"Content-Security-Policy": "frame-ancestors *.example.com:*"}'`<br /> OR <br />`"/path/to/your/custom/http-headers.json"` |Specify valid HTTP headers as JSON data in a string format. <br /> Alternatively, specify the full path to the JSON file containing valid HTTP headers instead. These headers are injected into the HTTP response sent to the browser. </br> For  more information, see the [Custom HTTP Headers](#custom-http-headers) section.|
| **TMPDIR** or **TMP** | string | `"/path/for/MATLAB/to/use/as/tmp"` | Set either one of these variables to control the temporary folder used by MATLAB. `TMPDIR` takes precedence over `TMP` and if neither variable is set, `/tmp` is the default value used by MATLAB. |
| **MWI_ENABLE_SSL** | string | `"False"` | When set to `True`, the values in `MWI_SSL_CERT_FILE & MWI_SSL_KEY_FILE` are used to configure matlab-proxy to use SSL. If you do not provide a CERT and KEY file using these variables, the software generates a self-signed certificate. Defaults to `False`.|
| **MWI_SSL_CERT_FILE** | string | `"/path/to/certificate.pem"` | The certfile string must be the path to a single file in PEM format containing the certificate as well as any number of CA certificates needed to establish the certificate’s authenticity. See [SSL Support](./SECURITY.md#ssl-support) for more information.|
| **MWI_SSL_KEY_FILE** | string | `"/path/to/keyfile.key"` | The keyfile string, if present, must point to a file containing the private key. Otherwise the private key will be taken from certfile as well. |
| **MWI_ENABLE_TOKEN_AUTH** | string | `"True"` | When you set the variable to `True`, matlab-proxy requires users to provide the security token to access the proxy. Optionally, set the token using the environment variable `MWI_AUTH_TOKEN`. If you do not specify `MWI_AUTH_TOKEN`, the software generates a token for you. <br />For more information, see [Token-Based Authentication](./SECURITY.md#token-based-authentication) for more information.
| **MWI_AUTH_TOKEN** | string (optional) | `"AnyURLSafeToken"` | Specify a custom `token` for matlab-proxy to use with [Token-Based Authentication](./SECURITY.md#token-based-authentication). A token can safely contain any combination of alpha numeric text along with the following permitted characters: `- .  _  ~`.<br />When absent matlab-proxy will generate a random URL safe token. |
| **MWI_USE_EXISTING_LICENSE** | string (optional) | `"True"` | When set to True, matlab-proxy will not ask you for additional licensing information and will try to launch an already activated MATLAB on your system PATH.
| **MWI_CUSTOM_MATLAB_ROOT** | string (optional) | `"/path/to/matlab/root/"` | Optionally, provide a custom path to MATLAB root. For more information see [Adding MATLAB to System Path](#adding-matlab-to-system-path) |
| **MWI_PROCESS_START_TIMEOUT** | integer (optional) | `1234` |  This field controls the time (in seconds) for which `matlab-proxy` waits for the processes it spins up, viz: MATLAB & Xvfb, to respond. By default, this value is `600 seconds`. A timeout could either indicate an issue with the spawned processes or be a symptom of a resource-constrained environment. Increase this value if your environment needs more time for the spawned processes to start.|
| **MWI_PROCESS_STOP_TIMEOUT** | integer (optional) | `15` | This field controls the time (in seconds) for which `matlab-proxy` waits for MATLAB to exit after asking it to stop, for example when you click Stop MATLAB or stop `matlab-proxy`. If MATLAB has not exited by then, `matlab-proxy` terminates it and reports that it did so. By default, this value is `15 seconds`. Values above `30 seconds` are not recommended: the browser stops waiting for the Stop MATLAB request after 30 seconds, although `matlab-proxy` keeps waiting for MATLAB to exit.|
| **MWI_MATLAB_STARTUP_SCRIPT** | string (optional) | `"addpath('/path/to/a/folder'), c=12"` | Executes string provided at MATLAB startup. For details, see [Run Custom MATLAB Startup Code](#run-custom-matlab-startup-code) |
| **MWI_SHUTDOWN_ON_IDLE_TIMEOUT** | integer (optional) | 60 | Defines the duration in minutes, that `matlab-proxy` remains idle before shutting down. Disable shutdown on idle by leaving the variable unset or by setting it to `0`; in both cases `matlab-proxy` will not shut down when idle. For details, [see Shutdown on Idle](#shutdown-on-idle). |
| **MWI_SESSION_NAME** | string (optional) | "My MATLAB" | Specifies the title of the browser tab, displayed as `{MWI_SESSION_NAME} - MATLAB R20xxy`. Default value is `MATLAB R20XXy`. |
| **MWI_STARTUP_HOOKS_DIR** | string (optional) | `"/opt/hooks/startup"` | Directory, or `os.pathsep`-separated ordered list of directories, holding startup hook `.py` files that matlab-proxy runs synchronously, in order, before starting MATLAB. Unset or empty disables startup hooks. For details, see [Lifecycle Hooks](#lifecycle-hooks). |
| **MWI_STARTUP_HOOKS_TIMEOUT** | integer (optional) | `30` | Per-hook timeout in seconds for startup hooks. A hook that exceeds it is terminated and treated as a failure. `0` disables the timeout (wait indefinitely; discouraged). Default is `30`. For details, see [Lifecycle Hooks](#lifecycle-hooks). |
| **MWI_STARTUP_HOOKS_STRICT** | string (optional) | `"True"` | When `True`, the first failed or timed-out startup hook aborts the launch (exit code `101`, `STARTUP_HOOK_FAILED`). When `False` (default), failures are logged and startup continues. For details, see [Lifecycle Hooks](#lifecycle-hooks). |
| **MWI_SHUTDOWN_HOOKS_DIR** | string (optional) | `"/opt/hooks/shutdown"` | Directory, or `os.pathsep`-separated ordered list of directories, holding shutdown hook `.py` files that matlab-proxy runs to completion when it shuts down cleanly. Unset or empty disables shutdown hooks. For details, see [Lifecycle Hooks](#lifecycle-hooks). |
| **MWI_SHUTDOWN_HOOKS_TIMEOUT** | integer (optional) | `30` | Per-hook timeout in seconds for shutdown hooks. A hook that exceeds it is terminated and recorded as a timeout. `0` disables the timeout (wait indefinitely; discouraged). Default is `30`. For details, see [Lifecycle Hooks](#lifecycle-hooks). |
| **MWI_SHUTDOWN_HOOKS_PARALLEL** | string (optional) | `"True"` | When `True`, shutdown hooks run concurrently and the whole batch is bounded by a single per-hook timeout. When `False` (default), hooks run sequentially in order (worst case `timeout × number-of-hooks`). For details, see [Lifecycle Hooks](#lifecycle-hooks). |
| **MWI_HOOKSINFO_LOG_DIR** | string (optional) | `"/var/log/matlab-proxy-hooks"` | Directory where hooks (and matlab-proxy's hook audit log) write. If unset or not writable, matlab-proxy falls back to its per-instance session directory. The resolved value is injected into each hook's environment. For details, see [Lifecycle Hooks](#lifecycle-hooks). |

## Lifecycle Hooks

matlab-proxy can run your own scripts at two points in its lifecycle: **startup**
(before MATLAB is started) and **shutdown** (when it exits cleanly). This lets you
prepare or tear down the environment around a session — mount storage, stage a
license, register the instance with a service, or clean up on the way out —
without modifying matlab-proxy itself.

The feature is **opt-in**: it does nothing unless you point matlab-proxy at a hook
directory. Startup and shutdown are independent — set either, both, or neither.

```bash
env MWI_STARTUP_HOOKS_DIR=/opt/hooks/startup \
    MWI_SHUTDOWN_HOOKS_DIR=/opt/hooks/shutdown \
    matlab-proxy-app
```

### Discovery and ordering

For each directory named by `MWI_STARTUP_HOOKS_DIR` / `MWI_SHUTDOWN_HOOKS_DIR`,
matlab-proxy:

1. Lists the directory non-recursively (subdirectories are ignored).
2. Selects regular files ending in `.py`, skipping dotfiles and `__`-prefixed
   files (for example `__pycache__` artifacts).
3. Sorts them by filename using a plain lexicographic sort (the `run-parts`
   convention). Use numeric prefixes such as `10-mount.py`, `20-register.py` to
   control order.

Each variable may name a single directory or an `os.pathsep`-separated ordered
list (`:` on POSIX, `;` on Windows), so nested launchers can each contribute a
directory. Discovery and ordering apply per directory, in the order listed; the
sort is not global across directories.

Hooks run under the same Python interpreter as matlab-proxy (`sys.executable
<hook_path>`); shebang lines are **not** honored.

### Startup hooks

Startup hooks run **synchronously and in order** before MATLAB starts, so a hook
that completes can stage state that a later hook — or MATLAB — depends on. They
also run **before matlab-proxy advertises its URL**: the "Access MATLAB at" line
is printed (and `mwi_server.info` written) only after all startup hooks have
finished, so a user is never told the server is ready while hooks are still firing.
In strict mode a failing hook aborts the launch before any URL is advertised.

- **Bounded.** Each hook is subject to a per-hook timeout,
  `MWI_STARTUP_HOOKS_TIMEOUT` (seconds; default `30`). A hook exceeding it is
  terminated and treated as a failure. Keep hooks short, or return quickly and
  continue longer work in a background process you spawn — startup latency is
  bounded by `timeout × number-of-hooks` in the worst case. A hook is finished
  when its own process exits; matlab-proxy does not wait for, or stop, processes
  the hook leaves running. On a timeout matlab-proxy kills only the hook's own
  process. (Ctrl+C in a terminal is different: the terminal sends it to every
  process started from it, including hooks and anything they started. A helper
  that must survive it should start itself in a new session or process group.)
- **Failure policy.** Governed by `MWI_STARTUP_HOOKS_STRICT`:
  - *Advisory* (default): a failing or timed-out hook is logged and matlab-proxy
    runs the remaining hooks and continues its own startup.
  - *Strict* (`MWI_STARTUP_HOOKS_STRICT=true`): the first failed/timed-out hook
    aborts the launch. matlab-proxy exits with reason `STARTUP_HOOK_FAILED` (code
    `101`) so the launching layer can tell startup was refused by a hook. Use
    this for "prepare or don't start" cases (mount storage, stage a license).
- **Interrupted startup.** If matlab-proxy is interrupted (Ctrl+C or `SIGTERM`), or
  receives a shutdown request, while startup hooks are running, the running hook is
  stopped and recorded as `INTERRUPTED` and the remaining startup hooks are not
  run. matlab-proxy does not print its URL or start MATLAB; it shuts down cleanly,
  so **shutdown hooks still run**, even though startup did not finish. Write
  shutdown hooks to cope with a partially completed startup (e.g. releasing a
  resource that may never have been acquired).
- **Output not captured.** Anything a hook prints goes to matlab-proxy's own
  stdout and stderr. See [Where hook output goes](#where-hook-output-goes).

### Shutdown hooks

Shutdown hooks run **to completion, bounded by a per-hook timeout**, when
matlab-proxy shuts down cleanly — the same run-and-record model as startup hooks.
matlab-proxy waits for each hook and records its real outcome, so you get the same
visibility at shutdown that you get at startup.

- **Bounded.** Each hook is subject to a per-hook timeout,
  `MWI_SHUTDOWN_HOOKS_TIMEOUT` (seconds; default `30`). A hook exceeding it is
  terminated and recorded as a timeout. Keep hooks short so a clean shutdown is not
  delayed; in the default sequential mode total shutdown time is bounded by
  `timeout × number-of-hooks` in the worst case. `0` disables the timeout
  (discouraged). If whatever launched matlab-proxy kills it rather than asking it
  to shut down, shutdown hooks do not run.
- **Order.** By default hooks run **sequentially, in order**, so a hook that
  completes can rely on an earlier hook's effects. Set
  `MWI_SHUTDOWN_HOOKS_PARALLEL=true` to run them concurrently instead, bounding the
  whole batch by a single timeout at the cost of ordering between hooks.
- **Don't rely on MATLAB.** Shutdown hooks run before matlab-proxy stops MATLAB,
  except after an idle timeout, when MATLAB has already been stopped. Write them so
  they do not need MATLAB to be running.
- **No strict mode.** Unlike startup, there is no abort policy — at shutdown there
  is nothing left to abort. A hook that fails or times out is classified, logged,
  and the remaining hooks still run (log-and-continue).
- **Outcome logging.** Each hook's outcome (`COMPLETED` / `FAILED` / `TIMEOUT`,
  with exit code and duration) is recorded in the hook audit log. Output is handled
  the same way as for startup hooks (see
  [Where hook output goes](#where-hook-output-goes)).

A failure to run a single hook (bad path, permissions) is logged and does not
prevent the remaining hooks from being attempted.

If `MWI_STARTUP_HOOKS_DIR` or `MWI_SHUTDOWN_HOOKS_DIR` is set but yields no hooks —
the directories do not exist, or contain no `*.py` files directly inside them —
matlab-proxy logs a warning and records it in the hook audit log, naming any
entries it ignored (for example `setup.sh (not a .py file)` or
`scripts/ (subdirectories are not searched)`), since this is usually a
misconfiguration.

Shutdown hook configuration is also checked **at startup**, right after the startup
hooks run and before the "Access MATLAB at" URL is printed, so you do not have to
wait until matlab-proxy exits to find a problem. matlab-proxy either warns (missing
directories, no hooks found) or logs a summary such as
`Shutdown hooks: 2 hook(s) found in /path (mode: sequential, per-hook timeout: 30s)`.
This is an early check only: the directories are read again when the shutdown hooks
run, so hooks added after startup still run, and the check is repeated (and recorded
in the audit log) at shutdown.

Invalid values for the timeout, strict and parallel settings (for example
`MWI_STARTUP_HOOKS_TIMEOUT=abc`) are reported once, when matlab-proxy starts, and the
default is used instead. Each warning is also recorded in that phase's audit log.

### Hook context

matlab-proxy injects context about the instance into each hook's environment. Hooks
must tolerate unknown or absent variables.

| Variable | Phase | Description |
| -------- | ----- | ----------- |
| `MWI_HOOKSINFO_SCHEMA` | both | Integer schema version of the context contract (currently `1`). |
| `MWI_HOOKSINFO_PHASE` | both | `STARTUP` or `SHUTDOWN` — the phase that fired this hook. |
| `MWI_HOOKSINFO_MATLAB_PROXY_PID` | both | PID of the matlab-proxy process. |
| `MWI_HOOKSINFO_APP_PORT` | both | Port this matlab-proxy instance serves on. |
| `MWI_HOOKSINFO_BASE_URL` | both | Base URL prefix this instance serves under. |
| `MWI_HOOKSINFO_LOG_DIR` | both | Resolved directory hooks should write logs into (see `MWI_HOOKSINFO_LOG_DIR` above). |
| `MWI_SHUTDOWN_EXIT_REASON` | shutdown | Symbolic reason: `NORMAL_SHUTDOWN`, `IDLE_TIMEOUT`, or `STARTUP_HOOK_FAILED`. |
| `MWI_SHUTDOWN_EXIT_CODE` | shutdown | Numeric exit code: `0`, `100`, or `101`. |

`MWI_HOOKSINFO_LOG_DIR` is resolved at hook-run time: if you set it to a
writable directory (or one that can be created), that path is used; otherwise
matlab-proxy falls back to its per-instance session directory
(`~/.matlab/MWI/hosts/<hostname>/ports/<app_port>/`). A user value that cannot be
used is rejected with a warning and *not* passed to hooks, so a hook never sees a
directory matlab-proxy itself could not write to.

### Where hook output goes

matlab-proxy does not capture hook output. A hook's stdout and stderr, and those of
any process it starts, are matlab-proxy's own stdout and stderr, so a `print` from a
hook appears on the terminal that started matlab-proxy. It does not appear in
`MWI_LOG_FILE` or in the hook audit log, which records only each hook's outcome,
exit code, and duration.

To keep a record of what a hook did, write it to a file under
`MWI_HOOKSINFO_LOG_DIR`. A process that a hook leaves running should do the same
rather than print to the terminal.

Hooks receive no input: their stdin is empty, so a hook that prompts for input
fails instead of waiting.

### Writing a hook

A hook is any `.py` file in a hooks directory. It reads its context from the
environment variables above and signals success or failure through its exit code.

```python
#!/usr/bin/env python3
# 10-register.py — a startup hook
import os
import sys

# Tolerate a schema version you do not understand: do nothing and succeed.
if os.environ.get("MWI_HOOKSINFO_SCHEMA") != "1":
    sys.exit(0)

port = os.environ.get("MWI_HOOKSINFO_APP_PORT")
log_dir = os.environ.get("MWI_HOOKSINFO_LOG_DIR")

try:
    register_instance(port)  # your logic here
except Exception as err:
    # Non-zero exit marks the hook FAILED. Under MWI_STARTUP_HOOKS_STRICT this
    # aborts the launch; otherwise it is logged and startup continues.
    print(f"registration failed: {err}", file=sys.stderr)
    sys.exit(1)

sys.exit(0)
```

Authoring conventions:

- **Tolerate unknown/absent variables.** A hook must not fail because a variable
  it does not use is missing or has an unexpected value.
- **Check the schema.** Read `MWI_HOOKSINFO_SCHEMA` and degrade gracefully (or
  exit `0` without acting) on a version you do not understand. Within a schema
  version, variables are never removed or repurposed; new variables only ever get
  added, which bumps the version.
- **Know your phase.** If the same hook is installed for both phases, read
  `MWI_HOOKSINFO_PHASE` (`STARTUP` / `SHUTDOWN`) to decide what to do.
- **Exit codes are recorded in both phases.** A non-zero exit marks a hook
  `FAILED` and a hook that overruns its timeout is marked `TIMEOUT`, in the audit
  log for either phase. The difference is the consequence: under
  `MWI_STARTUP_HOOKS_STRICT` a failing startup hook can abort the launch, whereas a
  failing shutdown hook is only logged (there is nothing left to abort). Either way,
  exit promptly and write detailed output to `MWI_HOOKSINFO_LOG_DIR`.

## Shutdown on Idle

Set the environment variable `MWI_SHUTDOWN_ON_IDLE_TIMEOUT` to the number of minutes with no user activity after which matlab-proxy will shutdown.

To disable shutdown on idle, either leave `MWI_SHUTDOWN_ON_IDLE_TIMEOUT` unset or set it to `0`.

This timer resets when we detect:
* Usage of MATLAB from the Desktop
* Execution of MATLAB code
* Execution of MATLAB code from jupyter notebooks

The timer also does not count down while MATLAB is starting, stopping, or busy.

When the timer runs out, matlab-proxy stops MATLAB and then shuts down, exiting with
code `100`. Any [shutdown hooks](#shutdown-hooks) run with
`MWI_SHUTDOWN_EXIT_REASON=IDLE_TIMEOUT`, after MATLAB has stopped.

<p align="center">
  <img width="800" src="./img/shutdown_warning.png">
</p>

Use this environment variable to clean up idle system resources.

## Adding MATLAB to System Path

When `matlab-proxy` starts, it expects the `matlab` executable to be present on  system PATH in the environment from which it was spawned.

`matlab-proxy` will error out if it is unable to find `matlab` on the PATH.

One can add it to the system PATH using the following commands:
```bash
# On Linux & MacOS
sudo ln -fs ${MATLAB_ROOT}/bin/matlab /usr/bin/matlab

# On Windows environments
setx PATH "${MATLAB_ROOT}\bin;%PATH%"
```
Where `MATLAB_ROOT` points to the folder in which MATLAB was installed.
Example values of `MATLAB_ROOT` on various platforms are:
```
On linux: /usr/local/MATLAB/R2023a
On MacOS: /Applications/MATLAB_R2023a.app
On Windows: C:\Program Files\MATLAB\R2023a
```

### Custom MATLAB Root

Use the environment variable `MWI_CUSTOM_MATLAB_ROOT` to specify the location of `MATLAB_ROOT`.

When this environment variable is set, `matlab-proxy` will not search the system PATH for MATLAB.

This might be useful in the following situations:

1. Changes to the system PATH are not possible or desirable.
2. There are multiple MATLAB installations on a system, and you want to use `matlab-proxy` with a particular installation of MATLAB.
3. The existing `matlab` executable on PATH is a user defined script as explained in this [issue](https://github.com/mathworks/matlab-proxy/issues/3).

Example usage:
```bash
env MWI_CUSTOM_MATLAB_ROOT=/opt/software/matlab/r2023a matlab-proxy-app
```



## Custom HTTP Headers 
If the web browser renders the MATLAB Proxy with some other content, then the browser could block the integration because of mismatch of `Content-Security-Policy` header in the response headers from the integration.
To avoid this, provide custom HTTP headers. This allows browsers to load the content.

For example, if this integration is rendered along with some other content on the domain `www.example.com`, to allow the browser to load the content, create a JSON file of the following form:

```json
{
  "Content-Security-Policy": "frame-ancestors *.example.com:* https://www.example.com:*;"
}
```
Specify the full path to this sample file in the environment variable `MWI_CUSTOM_HTTP_HEADERS`.
Alternatively, if you want to specify the custom HTTP headers as a string in the environment variable, in a bash shell type a command of the form below:

```bash
export MWI_CUSTOM_HTTP_HEADERS='{"Content-Security-Policy": "frame-ancestors *.example.com:* https://www.example.com:*;"}'
```

If you add the `frame-ancestors` directive, the browser does not block the content of this integration hosted on the domain `www.example.com`.


For more information about `Content-Security-Policy` header,  check the [Mozilla developer docs for Content-Security-Policy](https://developer.mozilla.org/en-US/docs/Web/HTTP/Headers/Content-Security-Policy).

**NOTE**: Setting custom HTTP headers is an advanced operation, only use this functionality if you are familiar with HTTP headers.


### Proxy Support

`matlab-proxy` support for proxies is based on the support available for them in the `aiohttp` package. [AIOHTTP Proxy Support](https://docs.aiohttp.org/en/stable/client_advanced.html#proxy-support).

`matlab-proxy` has configured its usage of `aiohttp` to honor the environment variables that are used to configure proxy environments. viz: `http_proxy, https_proxy, no_proxy` 

`matlab-proxy` however needs to communicate via HTTP(S) with several processes including MATLAB on the machine on which it is running, and will automatically add the following values into the `no_proxy` environment variable:
1. localhost
1. 0.0.0.0
1. 127.0.0.1

#### Example Usage

Start a web proxy on your machine using the `ubuntu/squid` container:
```bash
docker run --rm --name squid-container -e TZ=UTC -p 3128:3128 ubuntu/squid:5.2-22.04_beta
```

From another system terminal, configure the environment variables to use this server:
```bash
# Configure your environment to use the SQUID Container as its web proxy
export http_proxy=http://your.machine.fqdn.com:3128 && \
export HTTP_PROXY=${http_proxy} \
       HTTPS_PROXY=${http_proxy} \
       https_proxy=${http_proxy} \
       MW_PROXY_HOST=your.machine.fqdn.com MW_PROXY_PORT=3128 \
       PROXY_SETTINGS=${http_proxy}

# Start matlab-proxy-app from this terminal
matlab-proxy-app
```
Replace `your.machine.fqdn.com` with the FQDN for the machine on which the `ubuntu/squid` container is running.

The logs from the SQUID container terminal should show activity when attempting to login to MATLAB through matlab-proxy.

### Run Custom MATLAB Startup Code

Use the environment variable `MWI_MATLAB_STARTUP_SCRIPT` to specify MATLAB code to run at startup. 

When you start MATLAB using `matlab-proxy`, MATLAB will first run a `startup.m` file, if one exists on your path. For details, see [User-defined startup script for MATLAB](https://www.mathworks.com/help/matlab/ref/startup.html). MATLAB will then run any code you have provided as a string to the `MWI_MATLAB_STARTUP_SCRIPT` environment variable.


You might want to run code at startup to:
1. Add a folder to the MATLAB search path before you run a script.
2. Set a constant in the workspace.

For example, to set variables `c1` and `c2`, with values `124` and `'xyz'`, respectively, and to add the folder `C:\Windows\Temp` to the MATLAB search path, run the command:
```bash
env MWI_MATLAB_STARTUP_SCRIPT="c1=124, c2='xyz', addpath('C:\Windows\Temp')" matlab-proxy-app
```
To specify a script to run at startup, use the `run` command and provide the path to your script.
```bash
env MWI_MATLAB_STARTUP_SCRIPT="run('path/to/startup_script.m')" matlab-proxy-app
```

If the code you specify throws an error, then after MATLAB starts, you see a variable named `MATLABCustomStartupCodeError` of type `MException` in the workspace. To see the error message, run `disp(MATLABCustomStartupCodeError.message)` in the command window. To see the output of your code, open the file named `startup_code_output.txt` at the location `<USER-HOME-DIR>\.matlab\MWI\hosts\<HOSTNAME>\ports\<MATLAB-PROXY-PORT>\startup_code_output.txt`. The path to this file is also displayed in the terminal from where you started `matlab-proxy`.

Note: Restarting MATLAB from within `matlab-proxy` will run the specified code again.

#### Limitations

* Commands that require user input or open MATLAB editor windows are not supported. Using commands such as `keyboard`, `openExample` or `edit` will render `matlab-proxy` unresponsive.

----

Copyright 2020-2026 The MathWorks, Inc.

----
