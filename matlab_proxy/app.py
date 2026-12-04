# Copyright 2020-2026 The MathWorks, Inc.

import asyncio
import base64
import hashlib
import json
import mimetypes
import pkgutil
import secrets
import sys
import time

import aiohttp
from aiohttp import client_exceptions, web
from aiohttp_session import setup as aiohttp_session_setup
from aiohttp_session.cookie_storage import EncryptedCookieStorage
from cryptography import fernet

import matlab_proxy
from matlab_proxy import constants, settings, util
from matlab_proxy.util import xvfb
from matlab_proxy.app_state import AppState
from matlab_proxy.constants import IS_CONCURRENCY_CHECK_ENABLED, ExitReason
from matlab_proxy.util import mw, mwi, system
from matlab_proxy.util.dpop import DPoPKey
from matlab_proxy.util.mwi import download, startup_hooks, token_auth
from matlab_proxy.util.mwi.lifecycle_hooks import LifecycleHooks
from matlab_proxy.util.mwi import environment_variables as mwi_env
from matlab_proxy.util.mwi.exceptions import (
    AppError,
    EntitlementError,
    InvalidTokenError,
    LicensingError,
)

mimetypes.add_type("font/woff", ".woff")
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("font/eot", ".eot")
mimetypes.add_type("font/ttf", ".ttf")
mimetypes.add_type("application/json", ".map")
mimetypes.add_type("image/png", ".ico")

# Explicitly add JS mime types to override any incorrect types
# Refer https://github.com/mathworks/matlab-proxy/issues/78 for details
mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("text/javascript", ".mjs")

# TODO It is bad practice to have global state in aiohttp applications, instead this
# mount point should be read in the application start up function, then if it is not
# an empty string, registering a subapp with the given prefix. In addition, if it is
# possible and does not mess-up the MATLAB iframe base_url detection, register a
# nested subapp (with a name unlikely to cause collisions) containing this API and the
# static serving.

# Setup logger for the integration and a web logger. Override any default loggers.
logger = mwi.logger.get(init=True)


def marshal_licensing_info(licensing_info):
    """Gather/Marshal licensing information for MHLM and NLM Licensing types.

    Args:
        licensing_info (Dict): Contains licensing information

    Returns:
        Dict: Licensing information specific to the type of Licensing.
    """
    if licensing_info is None:
        return None

    licensing_type = licensing_info.get("type")

    if licensing_type is None:
        return None

    if licensing_type == "mhlm":
        return {
            "type": "mhlm",
            "emailAddress": licensing_info["email_addr"],
            "entitlements": licensing_info.get("entitlements", []),
            "entitlementId": licensing_info.get("entitlement_id", None),
        }
    elif licensing_type == "oauth":
        return {
            "type": "oauth",
            "emailAddress": licensing_info.get("email_addr"),
            "entitlements": licensing_info.get("entitlements", []),
            "entitlementId": licensing_info.get("entitlement_id", None),
        }
    elif licensing_type == "nlm":
        return {
            "type": "nlm",
            "connectionString": licensing_info["conn_str"],
        }
    elif licensing_type == "existing_license":
        return {"type": "existing_license"}


def marshal_error(error):
    """Gather/Marshal error details.

    Args:
        error (Object): Instance of NetworkLicensingError or OnlineLicensingError or MatlabError

    Returns:
        Dict: Containing information about the error.
    """
    if error is None:
        return None
    if isinstance(error, AppError):
        return {
            "message": error.message,
            "logs": error.logs,
            "type": error.__class__.__name__,
        }
    else:
        return {"message": str(error), "logs": "", "type": error.__class__.__name__}


def create_status_response(app, loadUrl=None, client_id=None, is_active_client=None):
    """Send a generic status response about the state of server, MATLAB, MATLAB Licensing and the client session status.

    Args:
        app (aiohttp.web.Application): Web Server
        loadUrl (String, optional): Represents the root URL. Defaults to None.
        client_id (String, optional): Represents the generated client_id when concurrency check is enabled and client does not have a client_id. Defaults to None.
        is_active_client (Boolean, optional): Represents whether the current client is the active_client when concurrency check is enabled. Defaults to None.

    Returns:
        JSONResponse: A JSONResponse object containing the generic state of the server, MATLAB, MATLAB Licensing and the client session status.
    """
    state = app["state"]
    status = {
        "matlab": {
            "status": state.get_matlab_state(),
            "busyStatus": state.matlab_busy_state,
            "version": state.settings["matlab_version"],
        },
        "licensing": marshal_licensing_info(state.licensing),
        "loadUrl": loadUrl,
        "error": marshal_error(state.error),
        "warnings": state.warnings,
        "wsEnv": state.settings.get("ws_env", ""),
    }

    if client_id:
        status["clientId"] = client_id
    if is_active_client is not None:
        status["isActiveClient"] = is_active_client

    return web.json_response(status)


@token_auth.authenticate_access_decorator
async def clear_client_id(req):
    """API endpoint to reset the active client

    Args:
        req (HTTPRequest): HTTPRequest Object

    Returns:
        Response: an empty response in JSON format
    """
    state = req.app["state"]
    state.active_client = None
    logger.debug("Client Id was cleaned!!!")
    # This response is of no relevance to the front-end as the client has already exited
    return web.json_response({})


def reset_timer_decorator(endpoint):
    """This decorator resets the IDLE timer if MWI_IDLE_TIMEOUT environment variable is supplied.

    Args:
        endpoint (callable): An asynchronous function which is a request handler.
    """

    async def reset_timer(req):
        state = req.app["state"]

        if state.is_idle_timeout_enabled:
            await state.reset_timer()

        return await endpoint(req)

    return reset_timer


@token_auth.authenticate_access_decorator
async def get_auth_token(req):
    """API endpoint to return the auth token

    Args:
        req (HTTPRequest): HTTPRequest Object

    Returns:
        Response: auth token in JSON format
    """
    auth_token = await token_auth._get_token(req)

    return web.json_response(
        {
            "token": auth_token,
        }
    )


# @token_auth.authenticate_access_decorator
# Explicitly disabling authentication for this end-point,
# because the front end requires this endpoint to be available at all times.
async def get_env_config(req):
    """API Endpoint to get Matlab Web Desktop environment specific configuration.

    Args:
        req (HTTPRequest): HTTPRequest Object.

    Returns:
        JSONResponse: contains a Dict representing environment specific configuration serialized to JSON
    """
    state = req.app["state"]
    config = state.settings["env_config"]

    config["isConcurrencyEnabled"] = IS_CONCURRENCY_CHECK_ENABLED
    # In a previously authenticated session, if the url is accessed without the token(using session cookie), send the token as well.
    config["authentication"] = {
        "enabled": state.settings["mwi_is_token_auth_enabled"],
        "status": True if await token_auth.authenticate_request(req) else False,
    }

    config["matlab"] = {
        "version": state.settings["matlab_version"],
        "supportedVersions": constants.SUPPORTED_MATLAB_VERSIONS,
        "rootPath": str(state.settings.get("matlab_path", "")),
    }

    config["browserTitle"] = state.settings["browser_title"]

    # Tells the frontend which online sign-in UI to render: the OAuth device code
    # flow ("device_code") or the legacy MHLM iframe ("mhlm").
    # The frontend will fall back to "mhlm" if the server does not support device code flow.
    config["online_auth_method"] = state.settings.get("online_auth_method", "mhlm")

    # Send timeout duration for the idle timer as part of the response
    config["idleTimeoutDuration"] = state.settings["mwi_idle_timeout"]

    return web.json_response(config)


# @token_auth.authenticate_access_decorator
# Explicitly disabling authentication for this end-point,
# because the front end requires this endpoint to be available at all times.
@reset_timer_decorator
async def get_status(req):
    """API Endpoint to get the generic status of the server, MATLAB and MATLAB Licensing.

    Args:
        req (HTTPRequest): HTTPRequest Object.

    Returns:
        JSONResponse: JSONResponse object containing information about the server, MATLAB and MATLAB Licensing.
    """
    # Keep an existing authenticated browser session alive without requiring
    # authentication to access this endpoint.
    await token_auth.renew_session_cookie_if_valid(req)

    # The client sends the CLIENT_ID as a query parameter if the concurrency check has been set to true.
    state = req.app["state"]
    client_id = req.query.get("MWI_CLIENT_ID", None)
    transfer_session = json.loads(req.query.get("TRANSFER_SESSION", "false"))
    is_desktop = req.query.get("IS_DESKTOP", False)

    generated_client_id, is_active_client = state.get_session_status(
        is_desktop, client_id, transfer_session
    )

    return create_status_response(
        req.app, client_id=generated_client_id, is_active_client=is_active_client
    )


# @token_auth.authenticate_access_decorator
# Explicitly disabling authentication for this end-point, as it checks for authenticity internally.
async def authenticate(req):
    """API Endpoint to authenticate request to access server

    Returns:
        JSONResponse: JSONResponse object containing information about authentication status and error if any.
    """
    is_authenticated = await token_auth.authenticate_request(req)
    error = (
        None
        if is_authenticated
        else marshal_error(
            InvalidTokenError(
                "Token invalid. Please enter a valid token to authenticate"
            )
        )
    )
    # If there is an error, state.error is not updated because the client may have set the
    # token incorrectly which is not an error raised on the backend.

    return web.json_response(
        {
            "status": is_authenticated,
            "error": error,
        }
    )


@token_auth.authenticate_access_decorator
async def start_matlab(req):
    """API Endpoint to start MATLAB

    Args:
        req (HTTPRequest): HTTPRequest Object

    Returns:
        JSONResponse: JSONResponse object containing updated information on the state of MATLAB among other information.
    """
    state = req.app["state"]
    cookie_jar = req.app["settings"]["cookie_jar"]

    if cookie_jar:
        cookie_jar.clear()

    # Start MATLAB
    await state.start_matlab(restart_matlab=True)

    return create_status_response(req.app)


@token_auth.authenticate_access_decorator
async def stop_matlab(req):
    """API Endpoint to stop MATLAB

    Args:
        req (HTTPRequest): HTTPRequest Object.

    Returns:
        JSONResponse: JSONResponse object containing updated information on the state of MATLAB among other information.
    """
    state = req.app["state"]

    await state.stop_matlab()

    return create_status_response(req.app)


@token_auth.authenticate_access_decorator
async def set_licensing_info(req):
    """API Endpoint to set licensing information on the server side.

    Args:
        req (HTTPRequest): HTTPRequest Object

    Raises:
        Exception: If Licensing type is neither MHLM nor NLM.
        web.HTTPBadRequest: If any error with Licensing.

    Returns:
        JSONResponse: JSONResponse object containing updated information on the state of MATLAB among other information.
    """
    state = req.app["state"]

    data = await req.json()
    lic_type = data.get("type")

    try:
        if lic_type == "nlm":
            await state.set_licensing_nlm(data.get("connectionString"))

        elif lic_type == "mhlm":
            # If matlab version could not be determined on startup update
            # the value received from the front-end.
            if not state.settings.get(
                "matlab_version_determined_on_startup"
            ) and data.get("matlabVersion"):
                state.settings["matlab_version"] = data.get("matlabVersion")

            await state.set_licensing_mhlm(
                data.get("token"), data.get("emailAddress"), data.get("sourceId")
            )
            # The user committed to the classic flow. Any device authorization
            # left pending while that experience was hidden is no longer useful,
            # so discard its in-memory secrets instead of retaining them until a
            # future poll notices the code has expired.
            _clear_device_state(state)

        elif lic_type == "existing_license":
            state.set_licensing_existing_license()

        else:
            raise Exception(
                'License type must be "NLM" or "MHLM" or "ExistingLicense"!'
            )
    except Exception:
        raise web.HTTPBadRequest(text="Error with licensing!")

    # This is true for a user who has only one license associated with their account
    await __start_matlab_if_licensed(state)

    return create_status_response(req.app)


@token_auth.authenticate_access_decorator
async def update_entitlement(req):
    """API endpoint to update selected entitlement to start MATLAB with.

    Args:
        req (HTTPRequest): HTTPRequest Object

    Returns:
        JSONResponse: JSONResponse object containing updated information on the state of MATLAB among other information.
    """
    state = req.app["state"]
    data = await req.json()
    lic_type = data.get("type")

    # Set the entitlement id only if we are not already licensed
    if lic_type in ("mhlm", "oauth") and not state.is_licensed():
        entitlement_id = data.get("entitlement_id")
        logger.debug(f"Received type: {lic_type}, entitlement_id: {entitlement_id}")
        await state.update_user_selected_entitlement_info(entitlement_id)
        await __start_matlab_if_licensed(state)

    return create_status_response(req.app)


async def __start_matlab_if_licensed(state):
    # Start MATLAB if licensing is complete
    if state.is_licensed() and not isinstance(state.error, LicensingError):
        await state.start_matlab(restart_matlab=True)


def _clear_device_state(state):
    """Clear all transient device code flow state after a terminal outcome.

    This includes the PKCE verifier/challenge, the DPoP keypair, and the session
    id - not just the polling bookkeeping - so no auth secrets linger in memory
    once the flow has succeeded, been denied, expired, or errored.
    """
    for key in settings.OAUTH_TRANSIENT_SETTING_KEYS:
        state.settings[key] = None


@token_auth.authenticate_access_decorator
async def device_authorize(req):
    """Initiate the OAuth 2.0 Device Code flow.

    Returns user_code, verification_uri, and polling info to the frontend.
    The device_code is kept server-side (secret) and never sent to the frontend.
    """
    state = req.app["state"]

    # If the MATLAB version could not be determined on startup, the frontend
    # collects it from the user (via a dropdown) BEFORE starting the flow and sends
    # it here - mirroring how MHLM sends matlabVersion with set_licensing_info. We
    # record it now so it is known by the time poll_device_token licenses and starts
    # MATLAB, which is why the device flow needs no separate version-commit step.
    try:
        data = await req.json()
    except Exception:
        data = {}
    if not state.settings.get("matlab_version_determined_on_startup") and data.get(
        "matlabVersion"
    ):
        state.settings["matlab_version"] = data.get("matlabVersion")

    # Generate PKCE parameters (the code_verifier is used during token exchange).
    code_verifier = secrets.token_urlsafe(32)
    code_challenge_bytes = hashlib.sha256(code_verifier.encode()).digest()
    code_challenge = base64.urlsafe_b64encode(code_challenge_bytes).decode().rstrip("=")

    state.settings["code_verifier"] = code_verifier
    state.settings["code_challenge"] = code_challenge

    # Generate a fresh DPoP keypair for this session. The SAME key must be reused
    # for token exchange and all subsequent refreshes.
    dpop_key = DPoPKey()
    state.settings["dpop_key"] = dpop_key

    source_id = state.settings.get("oauth_session_id") or secrets.token_hex(8)
    state.settings["oauth_session_id"] = source_id

    try:
        device_response = await mw.device_authorize(
            state.settings["oauth_endpoint"],
            state.settings["oauth_client_id"],
            code_challenge,
            source_id,
            dpop_key=dpop_key,
        )

        # Store the device_code server-side (NEVER sent to the frontend).
        state.settings["device_code"] = device_response["device_code"]
        state.settings["device_code_interval"] = device_response.get("interval", 5)
        state.settings["device_auth_last_check"] = None
        state.settings["device_auth_cached_status"] = None

        # Persist the user-facing fields and an absolute deadline so poll_device_token
        # can re-serve them on every pending poll. This lets the frontend rehydrate the
        # same code/URL/countdown after a page refresh instead of starting a new flow.
        expires_in = device_response.get(
            "expires_in", constants.OAUTH_DEVICE_CODE_LIFESPAN_SECONDS
        )
        state.settings["device_user_code"] = device_response["user_code"]
        state.settings["device_verification_uri"] = device_response["verification_uri"]
        state.settings["device_verification_uri_complete"] = device_response.get(
            "verification_uri_complete"
        )
        state.settings["device_code_expiry"] = time.time() + expires_in

        # Return only user-facing info.
        return web.json_response(
            {
                "user_code": device_response["user_code"],
                "verification_uri": device_response["verification_uri"],
                "verification_uri_complete": device_response.get(
                    "verification_uri_complete"
                ),
                "expires_in": expires_in,
                "interval": device_response.get("interval", 5),
            }
        )

    except Exception as e:
        logger.error(f"Device authorization error: {e}")
        return web.json_response(
            {"error": f"Device authorization error: {e!s}"},
            status=502,
        )


@token_auth.authenticate_access_decorator
async def poll_device_token(req):
    """Poll for OAuth tokens using the device code flow with smart caching.

    The frontend polls every 1 second. The backend only hits the OAuth server
    every 'interval' seconds (as specified by the OAuth server).
    """
    state = req.app["state"]

    device_code = state.settings.get("device_code")
    code_verifier = state.settings.get("code_verifier")

    if not device_code or not code_verifier:
        # No flow in progress (fresh load, or state was cleared after a terminal
        # outcome). This is not an error - it is the normal pre-Start state, so the
        # frontend renders the "Start" screen.
        return web.json_response({"status": "idle"})

    # A flow is in progress but its code has already expired: clear the stale state
    # and report expiry in the response body so the frontend can offer a restart.
    # The status query itself succeeded, so return HTTP 200.
    expiry = state.settings.get("device_code_expiry")
    if expiry is not None and time.time() >= expiry:
        _clear_device_state(state)
        return web.json_response(
            {
                "status": "error",
                "error_code": "expired_token",
                "error": "Device code expired",
            },
            status=200,
        )

    def _pending_response():
        """Build a pending response that echoes the user-facing fields, so the
        frontend can rehydrate the same code/URL/countdown after a page refresh."""
        payload = {
            "status": "pending",
            "message": "Waiting for user to authorize",
            "user_code": state.settings.get("device_user_code"),
            "verification_uri": state.settings.get("device_verification_uri"),
            "verification_uri_complete": state.settings.get(
                "device_verification_uri_complete"
            ),
        }
        if expiry is not None:
            payload["expires_in"] = max(0, int(expiry - time.time()))
        return web.json_response(payload)

    # Smart caching: only poll the OAuth server every `interval` seconds. On
    # intermediate frontend polls, return the cached PENDING status.
    current_time = time.time()
    last_check = state.settings.get("device_auth_last_check") or 0
    interval = state.settings.get("device_code_interval") or 5
    cached_status = state.settings.get("device_auth_cached_status")

    if (current_time - last_check) < interval and cached_status == "PENDING":
        return _pending_response()

    try:
        oauth_host = state.settings["oauth_endpoint"]
        client_id = state.settings["oauth_client_id"]

        auth_status = await mw.check_device_auth_status(
            oauth_host, device_code, client_id
        )
        status_value = auth_status.get("status", "PENDING")

        state.settings["device_auth_last_check"] = current_time
        state.settings["device_auth_cached_status"] = status_value

        if status_value == "PENDING":
            return _pending_response()

        elif status_value == "DENIED":
            _clear_device_state(state)
            return web.json_response(
                {
                    "status": "error",
                    "error": f"You must authorize the application to start MATLAB. Provide access in the other tab ({state.settings.get('oauth_endpoint')})",
                },
                status=403,
            )

        elif status_value == "EXPIRED":
            _clear_device_state(state)
            return web.json_response(
                {
                    "status": "error",
                    "error_code": "expired_token",
                    "error": "Device code expired",
                },
                status=200,
            )

        elif status_value in ("AUTHORIZED", "TOKEN_ISSUED"):
            # User authorized! Exchange the device_code for tokens.
            token_url = f"{oauth_host}/oauth2/v1/oauth/token"
            dpop_key = state.settings.get("dpop_key")

            token_response = await mw.exchange_device_token(
                token_url, device_code, client_id, code_verifier, dpop_key=dpop_key
            )

            await state.set_licensing_from_token_response(token_response)
            _clear_device_state(state)

            await __start_matlab_if_licensed(state)

            return web.json_response(
                {
                    "status": "success",
                    "licensing": marshal_licensing_info(state.licensing),
                }
            )

        else:
            return _pending_response()

    except EntitlementError as e:
        # Authorization succeeded, but this account cannot license the selected
        # MATLAB release. Discard the partially constructed OAuth state and any
        # stale cached entry, then surface the actionable entitlement message.
        client_id = state.settings.get("oauth_client_id")
        if state.licensing and state.licensing.get("type") == "oauth":
            client_id = state.licensing.get("client_id") or client_id
        if client_id:
            state._remove_oauth_client_entry(client_id)
        state.unset_licensing()
        _clear_device_state(state)
        return web.json_response(
            {"status": "error", "error": e.message},
            status=403,
        )

    except Exception as e:
        # If we were in an AUTHORIZED state and the exchange failed, the flow must
        # be restarted. For transient errors during the status check, keep polling.
        if state.settings.get("device_auth_cached_status") in (
            "AUTHORIZED",
            "TOKEN_ISSUED",
        ):
            _clear_device_state(state)
            return web.json_response(
                {
                    "status": "error",
                    "error": f"Token exchange failed: {e!s}. Try signing in again.",
                },
                status=500,
            )
        logger.trace(f"Transient error during device token poll: {e}")
        return _pending_response()


@token_auth.authenticate_access_decorator
async def licensing_info_delete(req):
    """API Endpoint to stop MATLAB and remove licensing details.

    Args:
        req (HTTPRequest): HTTPRequest Object
    Returns:
        JSONResponse: JSONResponse object containing updated information on the state of MATLAB among other information.
    """
    state = req.app["state"]

    # Removing license information implies terminating MATLAB
    await state.stop_matlab()

    # When removing licensing data, if matlab version was fetched from the user, remove it
    # on the server side to have a complete 'reset'.
    if state.licensing["type"] in ("mhlm", "oauth") and not state.settings.get(
        "matlab_version_determined_on_startup"
    ):
        state.settings["matlab_version"] = None

    # For OAuth, revoke the refresh token server-side (best-effort) before
    # discarding it, then remove only the current client's entry from the shared
    # cache (other integrations' tokens must be preserved), then clear in-memory state.
    if state.licensing["type"] == "oauth":
        refresh_token = state.licensing.get("refresh_token")
        if refresh_token:
            revoke_url = f"{state.settings['oauth_endpoint']}/oauth2/v1/oauth/revoke"
            await mw.revoke_oauth_token(
                revoke_url,
                state.licensing.get("client_id"),
                refresh_token,
                dpop_key=state.licensing.get("dpop_key"),
            )
        state._remove_oauth_client_entry(state.licensing.get("client_id"))
        state.unset_licensing()
        return create_status_response(req.app)

    # Unset licensing information
    state.unset_licensing()

    # Persist config information
    state.persist_config_data()

    return create_status_response(req.app)


@token_auth.authenticate_access_decorator
async def shutdown_integration_delete(req):
    """API Endpoint to shutdown the Integration

    Args:
        req (HTTPRequest): HTTPRequest Object
    """
    state = req.app["state"]
    if state.is_shutting_down:
        logger.debug("Shutdown already in progress")
        return create_status_response(req.app, "../")

    logger.info(f"Shutting down {state.settings['integration_name']}...")
    state.is_shutting_down = True

    try:
        state.exit_reason = ExitReason[req.query.get("reason", "").upper()]
    except KeyError:
        pass
    res = create_status_response(req.app, "../")

    # Schedule the shutdown to happen after the response is sent
    asyncio.create_task(_shutdown_after_response(req.app))

    return res


async def _shutdown_after_response(app):
    # Shutdown the application after a short delay to allow the response to be fully sent
    # back to the client before the server is stopped
    await asyncio.sleep(0.1)

    # aiohttp shutdown to be invoked before cleanup -
    # https://docs.aiohttp.org/en/stable/web_reference.html#aiohttp.web.Application.shutdown
    await app.shutdown()
    await app.cleanup()

    loop = util.get_event_loop()

    # Cancel remaining tasks (except this one: _shutdown_after_response)
    running_tasks = asyncio.all_tasks(loop)
    current_task = asyncio.current_task()
    if current_task:
        running_tasks.discard(current_task)

    await util.cancel_tasks(running_tasks)

    # Stop the event loop from this task
    loop.call_soon_threadsafe(loop.stop)


# @token_auth.authenticate_access_decorator
# Explicitly disabling authentication for this end-point, as authenticity is checked by the redirected endpoint.
async def root_redirect(request):
    """API Endpoint to return the root index.html file.

    Args:
        request (HTTPRequest): HTTPRequest Object

    Returns:
        HTTPResponse: HTTPResponse Object containing the index.html file.
    """
    base_url = request.app["settings"]["base_url"]
    query_params = f"?{request.query_string}" if request.query_string else ""
    response_url = f"{base_url}/index.html{query_params}"

    return aiohttp.web.HTTPFound(response_url)


async def static_get(req):
    """Returns HTTP Response objects for the static files

    Args:
        req (HTTPRequest): HTTPRequest object

    Returns:
        HTTPResponse: HTTPResponse object containing the static file.
    """
    details = req.app["static_route_table"][req.path]
    return web.Response(
        headers=details["headers"],
        status=200,
        body=pkgutil.get_data(details["mod"], details["name"]),
    )


def make_static_route_table(app):
    """Traverses the built static files in ./gui folder and adds to a Dict.
    Key for the Dict is the complete path to a file
    Value for the Dict is the header and other information.

    Args:
        app (aiohttp server): The aiohttp server.

    Returns:
        Dict: Containing information about the static files and header information.
    """
    from importlib import resources

    from matlab_proxy import gui
    from matlab_proxy.gui import static
    from matlab_proxy.gui.static import css, js, media

    base_url = app["settings"]["base_url"]

    table = {}

    for mod, parent in [
        (gui.__name__, ""),
        (static.__name__, "/static"),
        (css.__name__, "/static/css"),
        (js.__name__, "/static/js"),
        (media.__name__, "/static/media"),
    ]:
        for entry in resources.files(mod).iterdir():
            name = entry.name
            if not resources.files(mod).joinpath(name).is_dir():
                if name != "__init__.py":
                    # Special case for manifest.json
                    if "manifest.json" in name:
                        content_type = "application/manifest+json"
                    else:
                        content_type = mimetypes.guess_type(name)[0]

                    headers = {"content-type": content_type}
                    headers.update(app["settings"]["mwi_custom_http_headers"])

                    table[f"{base_url}{parent}/{name}"] = {
                        "mod": mod,
                        "name": name,
                        "headers": headers,
                    }

    return table


@token_auth.authenticate_access_decorator
async def matlab_view(req):
    """API Endpoint which proxies requests to the MATLAB Embedded Connector

    Args:
        req (HTTPRequest): HTTPRequest Object

    Raises:
        ValueError: When unable to handle WebSocket Request.
        web.HTTPNotFound: When a non-existing file is requested.

    Returns:
        WebSocketResponse or HTTPResponse: based on the Request type.
    """
    reqH = req.headers.copy()

    state = req.app["state"]
    matlab_port = state.matlab_port
    matlab_protocol = req.app["settings"]["matlab_protocol"]
    mwapikey = req.app["settings"]["mwapikey"]
    matlab_base_url = f"{matlab_protocol}://127.0.0.1:{matlab_port}"
    cookie_jar = req.app["settings"]["cookie_jar"]

    cookies_from_jar = cookie_jar.get_dict() if cookie_jar else None

    # If we are trying to send request to matlab while the matlab_port is still not assigned
    # by embedded connector, return service not available and log a message
    if not matlab_port:
        logger.trace(
            "MATLAB hasn't fully started, please retry after embedded connector has started"
        )
        raise web.HTTPServiceUnavailable()

    # WebSocket
    if _is_websocket_upgrade_request(req.method, reqH):
        ws_server = web.WebSocketResponse(
            max_msg_size=constants.MAX_WEBSOCKET_MESSAGE_SIZE_IN_MB, compress=True
        )
        await ws_server.prepare(req)

        async with aiohttp.ClientSession(
            cookies=(
                cookies_from_jar if cookie_jar else req.cookies
            ),  # If cookie jar is not provided, use the cookies from the incoming request
            trust_env=True,
            connector=aiohttp.TCPConnector(ssl=False),
        ) as client_session:
            try:
                async with client_session.ws_connect(
                    matlab_base_url + req.path_qs,
                    max_msg_size=constants.MAX_WEBSOCKET_MESSAGE_SIZE_IN_MB,  # max websocket message size from MATLAB to browser
                    compress=12,  # enable websocket messages compression
                ) as ws_client:

                    async def wsforward(ws_from, ws_to):
                        async for msg in ws_from:
                            mt = msg.type
                            md = msg.data

                            # When a websocket is closed by the MATLAB JSD, it sends out a few http requests to the Embedded Connector about the events
                            # that had occured (figureWindowClosed etc.)
                            # The Embedded Connector responds by sending a message of type 'Error' with close code as Abnormal closure.
                            # When this happens, matlab-proxy can safely exit out of the loop
                            # and close the websocket connection it has with the Embedded Connector (ws_client)
                            if (
                                mt == aiohttp.WSMsgType.ERROR
                                and ws_from.close_code
                                == aiohttp.WSCloseCode.ABNORMAL_CLOSURE
                            ):
                                break

                            if mt == aiohttp.WSMsgType.TEXT:
                                await ws_to.send_str(md)
                            elif mt == aiohttp.WSMsgType.BINARY:
                                await ws_to.send_bytes(md)
                            elif mt == aiohttp.WSMsgType.PING:
                                await ws_to.ping()
                            elif mt == aiohttp.WSMsgType.PONG:
                                await ws_to.pong()
                            elif ws_to.closed:
                                await ws_to.close(
                                    code=ws_to.close_code, message=msg.extra
                                )
                            elif mt == aiohttp.WSMsgType.ERROR:
                                logger.error(f"WebSocket error received: {msg}")
                                if "exceeds limit" in str(msg.data):
                                    logger.error(
                                        f"Message too large: {msg.data}. Please refresh browser tab to reconnect."
                                    )
                                break
                            else:
                                raise ValueError(f"Unexpected message type: {msg}")

                    await asyncio.wait(
                        [
                            asyncio.create_task(
                                wsforward(ws_server, ws_client)
                            ),  # browser to MATLAB
                            asyncio.create_task(
                                wsforward(ws_client, ws_server)
                            ),  # MATLAB to browser
                        ],
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    return ws_server

            # Expected when MATLAB has just exited and the browser tries to reconnect.
            except (
                client_exceptions.ServerDisconnectedError,
                client_exceptions.ClientConnectionError,
            ) as err:
                logger.debug(
                    f"Failed to create web socket connection as MATLAB may not be running: {err}"
                )

            except Exception as err:
                logger.error(
                    f"Failed to create web socket connection with error: {err}"
                )

            # The response has already been prepared, so the failure can only be reported
            # to the browser through the close frame; raising would just log a traceback.
            await ws_server.close(
                code=aiohttp.WSCloseCode.INTERNAL_ERROR,
                message=b"Failed to establish websocket connection with MATLAB",
            )
            return ws_server

    # Standard HTTP Request
    else:
        # Proxy, injecting request header, disabling request timeouts
        timeout = aiohttp.ClientTimeout(total=None)
        async with aiohttp.ClientSession(
            trust_env=True,
            connector=aiohttp.TCPConnector(ssl=False),
            timeout=timeout,
        ) as client_session:
            try:
                req_body = await transform_body(req)
                req_url = await transform_request_url(
                    req, matlab_base_url=matlab_base_url
                )
                # Set content length in case of modification
                reqH["Content-Length"] = str(len(req_body))
                reqH["x-forwarded-proto"] = "http"

                async with client_session.request(
                    req.method,
                    req_url,
                    headers={**reqH, "mwapikey": mwapikey},
                    allow_redirects=False,
                    data=req_body,
                    params=None,
                    cookies=cookies_from_jar,  # Pass cookies from  cookie_jar for HTTP requests to MATLAB. This value will
                    # be none if cookie jar is not enabled
                ) as res:
                    headers = res.headers.copy()
                    body = await res.read()

                    response = web.Response(
                        status=res.status, headers=headers, body=body
                    )

                    # Purpose of the cookie-jar in matlab-proxy is to:
                    # 1) Update the cookies within it when the Embedded Connector sends back Set-Cookie headers in the response.
                    # 2) Read these cookies from the cookie jar and insert them into subsequent requests to the Embedded Connector.

                    # Due to matlab-proxy's PING requests to EC, the number cookies present in the cookie-jar and their
                    # value will be more than the ones present on the browser side.
                    # Example: The JSESSIONID cookie will be present in the cookie-jar but not on the browser side.
                    # This inconsistency of cookies between the browser and matlab-proxy's cookie-jar is expected and okay
                    # as these cookies are HttpOnly cookies.

                    # Incase the Embedded Connector sends cookies which are not HttpOnly, then additional logic needs to be written
                    # to update the response with cookies from the cookie jar before it is forwarded to the browser.
                    if cookie_jar:
                        # Update the cookies in the cookie jar with the Set-Cookie headers in the response.
                        cookie_jar.update_from_response_headers(headers)

                    response.headers.update(
                        req.app["settings"]["mwi_custom_http_headers"]
                    )

                    return response

            # Handles any pending HTTP requests from the browser when the MATLAB process is terminated before responding to them.
            except (
                client_exceptions.ServerDisconnectedError,
                client_exceptions.ClientConnectionError,
            ):
                logger.trace(
                    "Failed to forward HTTP request as MATLAB process may not be running."
                )
                raise web.HTTPServiceUnavailable()

            # Some other exception has been raised (by MATLAB Embedded Connector), log the error and return 404
            except Exception as err:
                logger.error(
                    f"Failed to forward HTTP request to MATLAB with error: {err}"
                )
                raise web.HTTPNotFound()


def _is_websocket_upgrade_request(request_method, request_headers):
    """Check if the request is a WebSocket upgrade request.

    Args:
        method (str): The HTTP method
        headers (dict): The request headers

    Returns:
        bool: True if the request is a WebSocket upgrade request, False otherwise
    """
    # According to RFC6455 (https://www.rfc-editor.org/rfc/rfc6455.html)
    # the values of 'connection' and 'upgrade'  keys of request header
    # should be ASCII case-insensitive matches.
    #
    # Different browsers may send different values for connection header, so we check if literal 'upgrade'
    # is present in the header value. E.g. Firefox sets connection header to "keep-alive, Upgrade"
    # while Chrome sets it to "Upgrade".
    return (
        "upgrade" in request_headers.get("connection", "").lower()
        and request_headers.get("upgrade", "").lower() == "websocket"
        and request_method == "GET"
    )


async def transform_request_url(req, matlab_base_url):
    """
    Performs any transformations that may be required on the URL.

    If the request is identified as a download request it transforms the request URL to
    support downloading the file.

    The original constructed URL is returned, when there are no transformations to be applied.

    Args:
        req: The request object that contains the relative URL and other request information.
        matlab_base_url: The base URL of the MATLAB service to which the relative URL should be appended.

    Returns:
        A string representing the transformed URL, or the original URL.
    """
    original_request_url = f"{matlab_base_url}{req.rel_url}"

    if download.is_download_request(req):
        download_url = await download.get_download_url(req)
        if download_url:
            transformed_request_url = f"{matlab_base_url}{download_url}"
            logger.debug(f"Transformed Request url: {transformed_request_url}")
            return transformed_request_url

    return original_request_url


async def transform_body(req):
    """Transform HTTP POST requests as required by the MATLAB JavaScript Desktop.

    Args:
        req (HTTPRequest): HTTPRequest Object.

    Returns:
        String: String containing JSON object representing the body of a HTTPResponse.
    """

    body = await req.read()

    # Only attempt to rewrite requests known to need rewriting
    if req.method == "POST" and req.rel_url.path.endswith("messageservice/json/secure"):
        data = json.loads(body)
        # Change messages.ClientType.properties.TYPE if necessary
        try:
            replace = False
            for client_type in data["messages"]["ClientType"]:
                if client_type["properties"]["TYPE"] == "jsd":
                    client_type["properties"]["TYPE"] = "jsd_rmt_tmw"
                    replace = True

            if replace is True:
                body = json.dumps(data)
        except KeyError:
            pass

    return body


async def license_init(app):
    """Initializes licensing for the app and is one of the starter tasks when
    the server is started.

    Args:
        app (aiohttp server): The aiohttp server.
    """
    state = app["state"]

    try:
        await state.init_licensing()
    except asyncio.CancelledError:
        pass


async def matlab_starter(app):
    """Upon app startup, start MATLAB if able to do so.

    Args:
        app (aiohttp server): The aiohttp server.
    """
    state = app["state"]

    try:
        if state.is_licensed() and state.get_matlab_state() == "down":
            await state.start_matlab()
    except asyncio.CancelledError:
        # Ensure MATLAB is terminated
        await state.stop_matlab()


async def start_background_tasks(app):
    """Runs startup tasks asynchronously.
    Initiates licensing and starts matlab asynchronously.

    Args:
        app (aiohttp_server): Instance of aiohttp server
    """
    await license_init(app)
    await matlab_starter(app)


async def run_startup_hooks_before_serving(app):
    """Runs startup hooks, then checks the shutdown-hook configuration.

    The check runs after the startup hooks because a startup hook may create or
    populate the shutdown hooks directory.

    Args:
        app (aiohttp_server): Instance of aiohttp server
    """
    hooks = app["lifecycle_hooks"]
    result = await hooks.run_startup_hooks(app["state"])
    if result.interrupted:
        # Only a shutdown already in progress interrupts the run, and it cancels this
        # task when done. Continuing would start MATLAB during that shutdown.
        await asyncio.Event().wait()
    hooks.check_shutdown_configuration()


async def cleanup_background_tasks(app):
    """Runs cleanup tasks asynchronously.
    Stops any running tasks and stops matlab asynchronously.

    Args:
        app (aiohttp_server): Instance of aiohttp server
    """
    state = app["state"]
    hooks = app["lifecycle_hooks"]

    # Every clean shutdown passes here, including a shutdown request that arrives
    # while startup hooks are still running in their worker thread.
    await asyncio.to_thread(hooks.interrupt_startup_hooks)
    await hooks.run_shutdown_hooks(state)

    # First stop matlab
    state.clean_up_mwi_server_session()

    await state.stop_matlab()

    # Cleanup server tasks
    server_tasks = state.server_tasks
    await util.cancel_tasks(server_tasks)


def create_session_cookie_storage():
    """Create encrypted storage with a random, short-lived session cookie."""
    uniqify_session_cookie = secrets.token_hex()
    fernet_key = fernet.Fernet.generate_key()
    encryption = fernet.Fernet(fernet_key)
    return EncryptedCookieStorage(
        encryption,
        cookie_name="matlab-proxy-session-" + uniqify_session_cookie,
        max_age=constants.SESSION_COOKIE_MAX_AGE_SECONDS,
    )


def configure_and_start(app):
    """Configure the site for the app and update app with appropriate values

    Args:
        app (aiohttp.web.Application): A aiohttp web server.

    Returns:
        aiohttp.web.Application: Updated web server.
    """
    loop = util.get_event_loop()

    # Setup the session storage,
    # Uniqified per session to prevent multiple proxy servers on the same FQDN from interfering with each other.
    aiohttp_session_setup(app, create_session_cookie_storage())

    # Setup runner
    runner = web.AppRunner(
        app, access_log=logger if mwi_env.is_web_logging_enabled() else None
    )
    loop.run_until_complete(runner.setup())

    # Prepare site to start, then set port of the app.
    site = util.prepare_site(app, runner)

    # This would be required when MWI_APP_PORT env variable is not set and the site starts on a random port.
    app["settings"]["app_port"] = site._port

    # Update the site origin in settings.
    # The origin will be used for communicating with the Embedded connector.
    app["settings"]["mwi_server_url"] = util.get_access_url(app)

    loop.run_until_complete(site.start())

    logger.debug("Starting MATLAB proxy app")
    logger.debug(
        f" with base_url: {app['settings']['base_url']} and app_port:{app['settings']['app_port']}."
    )

    # Before create_server_info_file, so the URL is not advertised while hooks run.
    loop.run_until_complete(run_startup_hooks_before_serving(app))

    app["state"].create_server_info_file()

    # Startup tasks are being done here as app.on_startup leads
    # to a race condition for mwi_server_url information which is
    # extracted from the site info.
    loop.run_until_complete(start_background_tasks(app))
    return app


# config has a default initializer because it needs to be callable without inputs from ADEV servers
def _propagate_startup_warnings(state):
    """Detects startup-time environment issues and propagates them.

    Each warning is logged and appended to ``state.warnings`` so the frontend can
    display it. This is the single place to add future startup checks.

    Args:
        state (AppState): The application state whose ``warnings`` list is updated.
    """
    # On Linux, warn if Xvfb is unavailable. MATLAB still starts, but graphical
    # features such as plots and figures need a virtual display provided by Xvfb.
    if system.is_linux() and not xvfb.is_available():
        logger.warning(xvfb.XVFB_NOT_AVAILABLE_WARNING)
        state.warnings.append(xvfb.XVFB_NOT_AVAILABLE_WARNING)


def create_app(config_name=matlab_proxy.get_default_config_name()):
    """Creates the web server and adds the routes,settings and env_config to the server.

    Returns:
        aiohttp server: An aiohttp server with routes, settings and env_config.
    """
    app = web.Application(client_max_size=constants.MAX_HTTP_REQUEST_SIZE)

    # Get application settings
    app["settings"] = settings.get(
        config_name, dev=mwi_env.is_development_mode_enabled()
    )

    # Initialise application state
    app["state"] = AppState(app["settings"])
    app["lifecycle_hooks"] = LifecycleHooks()

    _propagate_startup_warnings(app["state"])

    # In development mode, the node development server proxies requests to this
    # development server instead of serving the static files directly
    if not mwi_env.is_development_mode_enabled():
        app["static_route_table"] = make_static_route_table(app)
        for key in app["static_route_table"].keys():
            app.router.add_route("GET", key, static_get)

    base_url = app["settings"]["base_url"]
    app.router.add_route("GET", f"{base_url}/get_status", get_status)
    app.router.add_route("POST", f"{base_url}/authenticate", authenticate)
    app.router.add_route("GET", f"{base_url}/get_auth_token", get_auth_token)
    app.router.add_route("GET", f"{base_url}/get_env_config", get_env_config)
    app.router.add_route("PUT", f"{base_url}/start_matlab", start_matlab)
    app.router.add_route("POST", f"{base_url}/clear_client_id", clear_client_id)
    app.router.add_route("DELETE", f"{base_url}/stop_matlab", stop_matlab)
    app.router.add_route("PUT", f"{base_url}/set_licensing_info", set_licensing_info)
    app.router.add_route("PUT", f"{base_url}/update_entitlement", update_entitlement)

    # Register the OAuth device code flow routes only when this integration has
    # opted in by providing an oauth_client_id. Otherwise the legacy MHLM iframe
    # sign-in is used and these routes are not available.
    if app["settings"].get("online_auth_method") == "device_code":
        app.router.add_route("POST", f"{base_url}/device_authorize", device_authorize)
        app.router.add_route("GET", f"{base_url}/poll_device_token", poll_device_token)

    app.router.add_route(
        "DELETE", f"{base_url}/set_licensing_info", licensing_info_delete
    )
    app.router.add_route(
        "DELETE", f"{base_url}/shutdown_integration", shutdown_integration_delete
    )
    app.router.add_route("*", f"{base_url}/", root_redirect)
    app.router.add_route("*", f"{base_url}", root_redirect)

    app.router.add_route("*", f"{base_url}/{{proxyPath:.*}}", matlab_view)
    app.on_shutdown.append(cleanup_background_tasks)

    return app


def create_and_start_app(config_name):
    """Creates and start the web server. Will block until the server is interrupted or is shut down

    Args:
        config_name (str): Name of the configuration to use with matlab-proxy.
    """
    exit_code = int(ExitReason.UNEXPECTED_ERROR)

    try:
        util.system.configure_no_proxy_in_env(logger)

        # Create, configure and start the app.
        app = create_app(config_name)

        # Before startup, so an interrupt during startup hooks is torn down gracefully.
        loop = util.add_signal_handlers(util.get_event_loop())

        startup_aborted = False
        try:
            app = configure_and_start(app)
        except startup_hooks.StartupHookAbort as exc:
            # Fall through to the graceful teardown so shutdown hooks still run.
            startup_aborted = True
            app["state"].exit_reason = exc.exit_reason
            logger.error("Startup aborted by a failing startup hook (strict mode).")
        except asyncio.CancelledError:
            # A shutdown request (e.g. DELETE /shutdown_integration) during startup
            # cancels the task run_until_complete is driving.
            startup_aborted = True
            logger.info(
                "Shutdown requested during startup; completing shutdown "
                f"(reason: {app['state'].exit_reason.name})."
            )
        except SystemExit:
            # Only an interrupt from our signal handler is a clean shutdown.
            if not util.interrupt_signal_caught:
                raise
            startup_aborted = True
            logger.info(
                "Interrupted during startup; shutting down "
                f"(reason: {app['state'].exit_reason.name})."
            )

        loop = util.get_event_loop()

        if not startup_aborted:
            try:
                # Further execution is stopped here until an interrupt is raised
                loop.run_forever()

            except SystemExit:
                pass

        # After handling the interrupt, proceed with shutting down the server gracefully.
        try:
            # aiohttp shutdown to be invoked before cleanup -
            # https://docs.aiohttp.org/en/stable/web_reference.html#aiohttp.web.Application.shutdown
            loop.run_until_complete(app.shutdown())
            loop.run_until_complete(app.cleanup())

            running_tasks = asyncio.all_tasks(loop)

            # Gracefully cancel all running background tasks
            loop.run_until_complete(util.cancel_tasks(running_tasks))

        except Exception:
            pass

        state = app["state"]
        logger.info(
            f"Finished shutting down (reason: {state.exit_reason.name}, "
            f"code: {int(state.exit_reason)}). Thank you for using the MATLAB proxy."
        )
        loop.close()
        exit_code = int(state.exit_reason)

    except SystemExit:
        logger.exception("Unexpected SystemExit raised during execution.")

    except Exception:
        logger.exception("Unexpected error caused shutdown.")

    sys.exit(exit_code)


def print_version_and_exit():
    """prints the version of the package and exits"""
    from importlib.metadata import version

    matlab_proxy_version = version(__name__.split(".")[0])
    print(f"{matlab_proxy_version}")
    sys.exit(0)


def main():
    """Starting point of the integration. Creates the web app and runs indefinitely."""
    if util.parse_main_cli_args()["version"]:
        print_version_and_exit()

    # The integration needs to be called with --config flag.
    # Parse the passed cli arguments.
    desired_configuration_name = util.parse_main_cli_args()["config"]

    create_and_start_app(config_name=desired_configuration_name)


# In support of enabling debugging in a Python Debugger (VSCode)
if __name__ == "__main__":
    main()
