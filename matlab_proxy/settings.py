# Copyright 2020-2026 The MathWorks, Inc.

import datetime
import os
import shutil
import socket
import ssl
import tempfile
import uuid
import xml.etree.ElementTree as ET
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

import matlab_proxy
from matlab_proxy import constants
from matlab_proxy.constants import MWI_AUTH_TOKEN_NAME_FOR_HTTP
from matlab_proxy.util import mwi, system
from matlab_proxy.util.cookie_jar import HttpOnlyCookieJar
from matlab_proxy.util.mwi import environment_variables as mwi_env
from matlab_proxy.util.mwi import session_name, token_auth
from matlab_proxy.util.mwi.exceptions import (
    FatalError,
    MatlabInstallError,
    UIVisibleFatalError,
)

logger = mwi.logger.get()


def get_process_startup_timeout():
    """Returns the timeout for a process launched by matlab-proxy as specified by MWI_PROCESS_START_TIMEOUT environment variable
    if valid, else returns the default value.

    Returns:
        int: timeout for a process launched by matlab-proxy
    """
    return _get_timeout_in_seconds(
        mwi_env.get_env_name_process_startup_timeout(),
        constants.DEFAULT_PROCESS_START_TIMEOUT,
        "process startup",
    )


def get_process_stop_timeout():
    """Returns the time to wait for MATLAB to exit after asking it to stop, before killing it,
    as specified by MWI_PROCESS_STOP_TIMEOUT environment variable if valid, else returns the default value.

    Returns:
        int: timeout in seconds for MATLAB to exit when stopped by matlab-proxy
    """
    return _get_timeout_in_seconds(
        mwi_env.get_env_name_process_stop_timeout(),
        constants.DEFAULT_PROCESS_STOP_TIMEOUT,
        "process stop",
    )


def _get_timeout_in_seconds(env_name, default_timeout, timeout_name):
    custom_timeout = os.getenv(env_name)

    if custom_timeout:
        if custom_timeout.isdigit():
            logger.info(f"Using custom {timeout_name} timeout {custom_timeout} seconds")
            return int(custom_timeout)

        else:
            logger.warning(
                f"The value set for {env_name}:{custom_timeout} is not a number. Using {default_timeout} as the default value"
            )
            return default_timeout

    logger.debug(
        f"Using {default_timeout} seconds as the default {timeout_name} timeout value"
    )

    return default_timeout


def get_matlab_executable_and_root_path():
    """Returns the path from the MWI_CUSTOM_MATLAB_ROOT environment variable if valid, else returns
    MATLAB root based on the matlab executable if found on the system path.

    Returns:
        pathlib.Path: pathlib.Path objects to MATLAB executable & MATLAB root.
    """

    # Use custom matlab root path if provided.
    custom_matlab_root_path = os.environ.get(mwi_env.get_env_name_custom_matlab_root())

    if custom_matlab_root_path:
        matlab_root_path = Path(custom_matlab_root_path)

        # Terminate process if invalid Custom Path was provided!
        matlab_root_path = mwi.validators.validate_matlab_root_path(
            matlab_root_path, is_custom_matlab_root=True
        )

        # Generate executable path from root path
        matlab_executable_path = matlab_root_path / "bin" / "matlab"
        if system.is_windows():
            matlab_executable_path = matlab_executable_path.with_suffix(".exe")

        logger.info(
            f"Using Custom MATLAB Executable: {matlab_executable_path} with Root: {matlab_root_path}"
        )
        return matlab_executable_path, matlab_root_path

    # Custom matlab root not specified, search for MATLAB on system path
    matlab_executable_path = shutil.which("matlab")

    if matlab_executable_path:
        matlab_root_path = Path(matlab_executable_path).resolve().parent.parent
        logger.debug(f"MATLAB root folder: {matlab_root_path}")
        matlab_root_path = mwi.validators.validate_matlab_root_path(
            matlab_root_path, is_custom_matlab_root=False
        )
        return matlab_executable_path, matlab_root_path

    # Control only gets here if custom matlab root was not set AND which matlab returned no results.
    # Note, error messages are formatted as multi-line strings and the front end displays them as is.
    raise MatlabInstallError(
        "Unable to find MATLAB on the system PATH. Add MATLAB to the system PATH, and restart matlab-proxy."
    )


def get_matlab_version(matlab_root_path):
    """Returns MATLAB version from VersionInfo.xml file present at matlab_root_path

    Args:
        matlab_root_path (pathlib.Path): pathlib.Path to MATLAB root.

    Returns:
        (str | None): Returns MATLAB version from VersionInfo.xml file.
    """
    if matlab_root_path is None:
        return None

    version_info_file_path = Path(matlab_root_path) / constants.VERSION_INFO_FILE_NAME
    if not version_info_file_path.exists():
        return None

    tree = ET.parse(version_info_file_path)
    root = tree.getroot()

    matlab_version = root.find("release").text

    # If the matlab on system PATH is a wrapper script, then it would not be possible to determine MATLAB root (inturn not being able to determine MATLAB version)
    # unless MWI_CUSTOM_MATLAB_ROOT is set. Raising only a warning as the matlab version is only required for communicating with MHLM.
    if not matlab_version:
        logger.warning(
            f"Could not determine MATLAB version from MATLAB root path: {matlab_root_path}. Set {mwi_env.get_env_name_custom_matlab_root()} to a valid MATLAB root path"
        )

    return matlab_version


def get_ws_env_settings():
    ws_env = (os.getenv("WS_ENV") or "").lower()
    ws_env_suffix = f"-{ws_env}" if "integ" in ws_env else ""

    return ws_env, ws_env_suffix


# Transient per-session fields populated during an active OAuth device flow.
# Keep this list shared with app cleanup so new fields are cleared automatically.
OAUTH_TRANSIENT_SETTING_KEYS = (
    "code_verifier",
    "code_challenge",
    "oauth_session_id",
    "dpop_key",
    "device_code",
    "device_code_interval",
    "device_auth_last_check",
    "device_auth_cached_status",
    # User-facing fields echoed back on each pending poll to rehydrate after a
    # page refresh.
    "device_user_code",
    "device_verification_uri",
    "device_verification_uri_complete",
    # Absolute wall-clock deadline for the device code.
    "device_code_expiry",
)


def get_oauth_settings(env_config, ws_env_suffix):
    """Compute OAuth device code flow settings.

    The device code flow is enabled only when the supplied env_config declares an
    ``oauth_client_id``. When it is absent, ``online_auth_method`` is set to
    "mhlm" so that the legacy MHLM iframe sign-in is used instead (graceful
    fallback for integrations that have not yet adopted the device code flow).

    Args:
        env_config (dict): The validated extension configuration.
        ws_env_suffix (str): The environment suffix for the MathWorks URLs.

    Returns:
        dict: OAuth related settings, including transient per-session fields.
    """
    oauth_client_id = env_config.get("oauth_client_id")

    return {
        "oauth_client_id": oauth_client_id,
        # "device_code" enables the OAuth device code flow, "mhlm" falls back to
        # the legacy iframe sign-in. The frontend reads this to decide which
        # sign-in UI to render.
        "online_auth_method": "device_code" if oauth_client_id else "mhlm",
        # MathWorks OAuth server base URL (signin host).
        "oauth_endpoint": f"https://signin{ws_env_suffix}.mathworks.com",
        **dict.fromkeys(OAUTH_TRANSIENT_SETTING_KEYS),
    }


def get_mwi_config_folder(dev=False):
    if dev:
        return get_test_temp_dir()

    else:
        config_folder_path = Path.home() / ".matlab" / "MWI"
        # In multi-host environments, Path.home() can be the same for
        # multiple hosts and can cause issues when different hosts launch
        # matlab-proxy on the same port.
        # Using hostname to be part of the path of the config folder would avoid collisions.
        hostname = socket.gethostname()
        if hostname:
            config_folder_path = config_folder_path / "hosts" / hostname

        logger.debug(
            f"{'Hostname could not be determined. ' if not hostname else ''}Using the folder: {config_folder_path} for storing all matlab-proxy related session information"
        )

        return config_folder_path


def get_mwi_logs_root_dir(dev=False):
    return get_mwi_config_folder(dev) / "ports"


def get_dev_settings(config):
    devel_file = Path(__file__).resolve().parent / "./devel.py"
    mwi_config_folder = get_mwi_config_folder(dev=True)
    ws_env, ws_env_suffix = get_ws_env_settings()
    (
        mwi_auth_token,
        mwi_auth_token_hash,
    ) = token_auth.generate_mwi_auth_token_and_hash().values()
    env_config = mwi.validators.validate_env_config(config)
    return {
        "error": None,
        "matlab_path": Path(),
        "matlab_version": "R2020b",
        "matlab_cmd": [
            "python",
            "-u",
            str(devel_file),
            "matlab",
        ],
        "base_url": os.environ.get(mwi_env.get_env_name_base_url(), ""),
        "app_port": os.environ.get(mwi_env.get_env_name_app_port(), 8000),
        "host_interface": "127.0.0.1",
        "mwapikey": str(uuid.uuid4()),
        "matlab_protocol": "http",
        "matlab_display": ":1",
        "nlm_conn_str": os.environ.get(mwi_env.get_env_name_network_license_manager()),
        "matlab_config_file": mwi_config_folder / "proxy_app_config.json",
        "ws_env": ws_env,
        "mwa_api_endpoint": f"https://login{ws_env_suffix}.mathworks.com/authenticationws/service/v4",
        "mhlm_api_endpoint": f"https://licensing{ws_env_suffix}.mathworks.com/mls/service/v1/entitlement/list",
        "mwa_login": f"https://login{ws_env_suffix}.mathworks.com",
        "mwi_custom_http_headers": mwi.custom_http_headers.get(),
        "env_config": env_config,
        **get_oauth_settings(env_config, ws_env_suffix),
        "integration_name": "MATLAB Desktop",
        "ssl_context": None,
        "mwi_logs_root_dir": get_mwi_logs_root_dir(dev=True),
        "mw_context_tags": get_mw_context_tags(matlab_proxy.get_default_config_name()),
        "mwi_server_url": None,
        "mwi_is_token_auth_enabled": mwi_auth_token is not None,
        "mwi_auth_status": False,
        "mwi_auth_token": mwi_auth_token,
        "mwi_auth_token_hash": mwi_auth_token_hash,
        "mwi_auth_token_name_for_http": MWI_AUTH_TOKEN_NAME_FOR_HTTP,
        "mwi_auth_token_name_for_env": mwi_env.get_env_name_mwi_auth_token().lower(),
        "mwi_use_existing_license": mwi.validators.validate_use_existing_licensing(
            os.getenv(mwi_env.get_env_name_mwi_use_existing_license(), "")
        ),
        "warnings": [],
        "mwi_idle_timeout": None,
        "cookie_jar": _get_cookie_jar(),
        "browser_title": session_name.get_browser_title("R2020b"),
    }


def get(config_name=matlab_proxy.get_default_config_name(), dev=False):
    """Returns the settings specific to the environment in which the server is running in
    If the environment variable 'TEST' is set  to true, will make some changes to the dev settings.

    Args:
        config : Dictionary as specified by the default_configuration.py file. Used to customize the app.
        dev (bool, optional): development environment. Defaults to False.

    Returns:
        Dict: Containing data on how to start MATLAB among other information.

    Raises:
        Initialization of settings is not exception safe.
        Exceptions of Type UIVisibleFatalError are not propagated upwards, and are instead set in the error data member.
        This will allow for the app to error out gracefully in the front end as well.

        All other exceptions will propagate upwards and result in the app to shutdown.
    """

    if dev:
        settings = get_dev_settings(config_name)

        # If running tests using Pytest, it will set environment variable TEST to true before running tests.
        # Will make test env specific changes before returning the settings.
        if mwi_env.is_testing_mode_enabled():
            # Set ready_delay value to 0 for faster fake MATLAB startup.
            ready_delay = ["--ready-delay", "0"]
            matlab_cmd = settings["matlab_cmd"]
            matlab_cmd[4:4] = ready_delay
            settings["matlab_cmd"] = matlab_cmd

            # Randomly picks an available port and updates the value of settings['app_port'] .
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.bind(("", 0))
            settings["app_port"] = s.getsockname()[1]
            s.close()

            # Set NLM Connection string. Server will start using this connection string for licensing
            settings["nlm_conn_str"] = "123@nlm"

    else:
        settings = {"error": None, "warnings": []}

        # Initializing server settings separately allows us to return
        # a minimal set of settings required to launch the server even if
        # there is an exception thrown when creating the matlab specific settings.
        settings.update(get_server_settings(config_name))

        settings.update(get_matlab_settings())

    return settings


def get_server_settings(config_name):
    """Get the settings required to launch the MATLAB-PROXY web server.

    Args:
    config : Dictionary as specified by the default_configuration.py file. Used to customize the app.
    dev (bool, optional): development environment. Defaults to False.

    Raises:
    This function is not exception safe, and all exceptions will result in the termination of the app.
    If you need to add exceptions which need to be presented in the UI, add them to get_matlab_settings
    """
    (
        mwi_auth_token,
        mwi_auth_token_hash,
    ) = token_auth.generate_mwi_auth_token_and_hash().values()
    mwi_config_folder = get_mwi_config_folder()

    # log file validation check is already done in logger.py
    mwi_log_file = os.getenv(mwi_env.get_env_name_log_file(), None)

    env_config = mwi.validators.validate_env_config(config_name)
    _, ws_env_suffix = get_ws_env_settings()
    short_desc = env_config["extension_name_short_description"]
    integration_name = (
        short_desc
        if env_config["extension_name"] == matlab_proxy.get_default_config_name()
        else f"{short_desc} - MATLAB Integration"
    )

    cookie_jar = _get_cookie_jar()
    return {
        "base_url": mwi.validators.validate_base_url(
            os.getenv(mwi_env.get_env_name_base_url(), "")
        ),
        # Set host interface to 0.0.0.0 to bind on all interfaces
        "host_interface": "0.0.0.0",
        # not_exception_safe, can_terminate_process by throwing FatalError
        "app_port": mwi.validators.validate_app_port_is_free(
            os.getenv(mwi_env.get_env_name_app_port())
        ),
        "env_config": env_config,
        **get_oauth_settings(env_config, ws_env_suffix),
        "integration_name": integration_name,
        "mwapikey": str(uuid.uuid4()),
        "matlab_protocol": "https",
        "matlab_config_file": mwi_config_folder / "proxy_app_config.json",
        "mwi_custom_http_headers": mwi.custom_http_headers.get(),
        # This directory will be used to store connector.securePort(matlab_ready_file) and its corresponding files. This will be
        # a central place to store logs of all the running instances of MATLAB launched by matlab-proxy
        "mwi_logs_root_dir": get_mwi_logs_root_dir(),
        "mwi_log_file": mwi_log_file,
        "mw_context_tags": get_mw_context_tags(config_name),
        # The url where the matlab-proxy server is accessible at
        "mwi_server_url": None,
        "mwi_is_token_auth_enabled": mwi_auth_token is not None,
        "mwi_auth_status": False,
        "mwi_auth_token": mwi_auth_token,
        "mwi_auth_token_hash": mwi_auth_token_hash,
        "mwi_auth_token_name_for_http": MWI_AUTH_TOKEN_NAME_FOR_HTTP,
        "mwi_auth_token_name_for_env": mwi_env.get_env_name_mwi_auth_token().lower(),
        "mwi_use_existing_license": mwi.validators.validate_use_existing_licensing(
            os.getenv(mwi_env.get_env_name_mwi_use_existing_license(), "")
        ),
        "ssl_context": _validate_ssl_files_and_get_ssl_context(mwi_config_folder),
        # validate_idle_timeout converts the timeout from minutes to seconds
        "mwi_idle_timeout": mwi.validators.validate_idle_timeout(
            os.getenv(mwi_env.get_env_name_shutdown_on_idle_timeout())
        ),
        "cookie_jar": cookie_jar,
    }


def get_matlab_settings():
    """Returns the settings required to start MATLAB.

    Returns:
        Dict: Containing data on how to start MATLAB among other information.
    Raises:
    This function is not exception safe, and all exceptions will result in the termination of the app.
    Unless they are of type UIVisibleFatalError
    """

    ws_env, ws_env_suffix = get_ws_env_settings()
    mw_licensing_urls = _get_mw_licensing_urls(ws_env_suffix)
    nlm_conn_str = _get_nlm_conn_str()
    has_custom_code_to_execute, code_to_execute = _get_matlab_code_to_execute()
    err = None

    try:
        matlab_executable_path, matlab_root_path = get_matlab_executable_and_root_path()

    except UIVisibleFatalError as error:
        logger.error(f"Exception raised during initialization: {error}")
        # Set matlab root and executable path to None as MATLAB root could not be determined
        matlab_executable_path = matlab_root_path = None
        err = error

    matlab_version = get_matlab_version(matlab_root_path)
    matlab_version_determined_on_startup = bool(matlab_version)
    matlab_cmd = _get_matlab_cmd(
        matlab_executable_path, code_to_execute, matlab_version
    )

    return {
        "error": err,
        "matlab_version": matlab_version,
        "matlab_path": matlab_root_path,
        "matlab_version_determined_on_startup": matlab_version_determined_on_startup,
        "matlab_cmd": matlab_cmd,
        "ws_env": ws_env,
        **mw_licensing_urls,
        "nlm_conn_str": nlm_conn_str,
        "has_custom_code_to_execute": has_custom_code_to_execute,
        "browser_title": session_name.get_browser_title(matlab_version),
    }


def get_mw_context_tags(extension_name):
    """Returns a string which combines existing MW_CONTEXT_TAGS value and context tags
    specific to where matlab-proxy is being launched from.

    Returns:
        str: Which combines existing MW_CONTEXT_TAGS with one from matlab-proxy.
    """
    existing_mw_context_tags = os.getenv("MW_CONTEXT_TAGS", "")

    if existing_mw_context_tags:
        logger.debug(f'Existing MW_CONTEXT_TAGS:"{existing_mw_context_tags}"')
        existing_mw_context_tags += ","

    mwi_context_tags = matlab_proxy.get_mwi_ddux_value(extension_name)
    logger.debug(f'DDUX value for matlab-proxy "{mwi_context_tags}"')

    combined_context_tags = existing_mw_context_tags + mwi_context_tags
    logger.debug(
        f'Combined DDUX value to be used for MATLAB process: "{combined_context_tags}"'
    )

    return combined_context_tags


def get_test_temp_dir():
    """The temp directory to be used by tests"""
    test_temp_dir = Path(tempfile.gettempdir()) / "MWI" / "tests"
    test_temp_dir.mkdir(parents=True, exist_ok=True)

    return test_temp_dir


def _validate_ssl_files_and_get_ssl_context(mwi_config_folder):
    """Creates an SSL CONTEXT for use with the TCP Site.
    The certfile string must be the path to a single file in PEM format containing the
    certificate as well as any number of CA certificates needed to establish the certificate’s authenticity.
    The keyfile string, if present, must point to a file containing the private key in.
    Otherwise the private key will be taken from certfile as well.
    """
    is_self_signed_certificates = False
    env_name_enable_ssl = mwi_env.get_env_name_enable_ssl()
    is_ssl_enabled = mwi_env._is_env_set_to_true(env_name_enable_ssl)
    env_name_ssl_key_file = mwi_env.get_env_name_ssl_key_file()
    env_name_ssl_cert_file = mwi_env.get_env_name_ssl_cert_file()

    ssl_key_file, ssl_cert_file = (
        os.getenv(env_name_ssl_key_file, None),
        os.getenv(env_name_ssl_cert_file, None),
    )

    # Don't use SSL if the user has explicitly disabled SSL communication or not set the respective env var
    if not is_ssl_enabled:
        if ssl_cert_file:
            logger.warning(
                f"Ignoring provided SSL files, as {env_name_enable_ssl} is either unset or set to false"
            )
        return None

    # Validate that provided SSL files are valid files
    ssl_key_file, ssl_cert_file = mwi.validators.validate_ssl_key_and_cert_file(
        ssl_key_file, ssl_cert_file
    )

    if not ssl_cert_file and not ssl_key_file:
        logger.debug("Using auto-generated self-signed certificates")

        # certs dir under the MWI_CONFIG_FOLDER will hold the self-signed certificates
        mwi_certs_dir = mwi_config_folder / "certs"
        mwi_certs_dir.mkdir(parents=True, exist_ok=True)

        # New certs are generated for every run leading to functionally reliable system, alternative is
        # to check for existing certs and have error handling around expired/bad certs.
        ssl_cert_file, ssl_key_file = generate_new_self_signed_certs(mwi_certs_dir)
        is_self_signed_certificates = True
    try:
        ssl_context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        ssl_context.load_cert_chain(ssl_cert_file, ssl_key_file)
        logger.debug("Certificate chain was correctly loaded")
    except Exception as e:
        logger.error(f"Unable to load certificates. Error: {e}")

        # Setting to None to use http mode in the event of failing to setup self-signed certificates
        ssl_context = None

        # Raise a fatal error only in the event of an exception while loading customer-supplied ssl files
        if not is_self_signed_certificates:
            raise FatalError(e)

    return ssl_context


def generate_new_self_signed_certs(mwi_certs_dir):
    """
    Generates a new self-signed certificate and corresponding private key, saves them as PEM files in the specified directory.
    The certificate is valid for 365 days from the time of creation.

    Parameters:
    - mwi_certs_dir (Path): A pathlib.Path object representing the directory where the certificate and key files will be saved.

    Returns:
    - tuple: A tuple containing the file paths (as strings) to the newly created certificate and private key PEM files.
             The first element is the path to the certificate file (cert.pem), and the second is the path to the key file (key.pem).

    Raises:
    - FileNotFoundError: If the mwi_certs_dir does not exist.
    - Any other exception that may occur during file writing or certificate generation.
    """
    cert_file = priv_key_file = None
    try:
        # Generate private key
        private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)

        # Self-signed certificate
        subject = issuer = x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "US"),
                x509.NameAttribute(NameOID.STATE_OR_PROVINCE_NAME, "Massachusetts"),
                x509.NameAttribute(NameOID.LOCALITY_NAME, "Natick"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "MathWorks Inc."),
                x509.NameAttribute(NameOID.COMMON_NAME, "mathworks.com"),
            ]
        )
        cert = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(issuer)
            .public_key(private_key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(datetime.datetime.utcnow())
            .not_valid_after(datetime.datetime.utcnow() + datetime.timedelta(days=365))
            .sign(private_key, hashes.SHA256())
        )

        # Write private key to file
        priv_key_file = mwi_certs_dir / "key.pem"
        with open(priv_key_file, "wb") as f:
            f.write(
                private_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.TraditionalOpenSSL,
                    encryption_algorithm=serialization.NoEncryption(),
                )
            )

        # Write certificate to file
        cert_file = mwi_certs_dir / "cert.pem"
        with open(cert_file, "wb") as f:
            f.write(cert.public_bytes(serialization.Encoding.PEM))

    except Exception as ex:
        logger.warning(
            f"Failed to generate self-signed certificates, proceeding with non-secure mode! Error: {ex}"
        )
        cert_file = priv_key_file = None

    return cert_file, priv_key_file


def _sanitize_file_path_for_matlab(filepath: str) -> str:
    """
    Replace single quotes in the filepath with double single quotes to preserve the quote when used in MATLAB code.
    """
    filepath_with_single_quotes_escaped = filepath.replace("'", "''")
    return filepath_with_single_quotes_escaped


def _get_matlab_code_to_execute():
    """Returns the code that needs to run on MATLAB startup.
    Will check for user provided custom MATLAB code and execute it along with the default startup script.

    Returns:
        tuple: With the first value representing whether there is custom MATLAB code to execute, and the second value representing the MATLAB code to execute.
    """
    matlab_code_dir = Path(__file__).resolve().parent / "matlab"
    matlab_startup_file = str(matlab_code_dir / "startup.m")
    matlab_code_file = str(matlab_code_dir / "evaluateUserMatlabCode.m")

    has_custom_code_to_execute = (
        len(os.getenv(mwi_env.get_env_name_custom_matlab_code(), "").strip()) > 0
    )

    # Sanitize file paths to avoid MATLAB not running the script due to early breakup of character array.
    mp_code_to_execute = f"try; run('{_sanitize_file_path_for_matlab(matlab_startup_file)}'); catch MATLABProxyInitializationError; disp(MATLABProxyInitializationError.message); end;"
    custom_code_to_execute = f"try; run('{_sanitize_file_path_for_matlab(matlab_code_file)}'); catch MATLABCustomStartupCodeError; disp(MATLABCustomStartupCodeError.message); end;"
    code_to_execute = (
        mp_code_to_execute + custom_code_to_execute
        if has_custom_code_to_execute
        else mp_code_to_execute
    )

    return has_custom_code_to_execute, code_to_execute


def _get_nlm_conn_str():
    """Get the Network License Manager (NLM) connection string.

    Returns:
        str: The NLM connection string provided by the MLM_LICENSE_FILE environment variable.
    """
    # NLM Connection String provided by MLM_LICENSE_FILE environment variable
    nlm_conn_str = mwi.validators.validate_mlm_license_file(
        os.environ.get(mwi_env.get_env_name_network_license_manager())
    )

    return nlm_conn_str


def _get_mw_licensing_urls(ws_env_suffix):
    """Get the MathWorks licensing URLs.

    Args:
        ws_env_suffix (str): The environment suffix for the licensing URLs.

    Returns:
        dict: A dictionary containing the MathWorks licensing URLs for authentication and entitlement.
    """
    return {
        "mwa_api_endpoint": f"https://login{ws_env_suffix}.mathworks.com/authenticationws/service/v4",
        "mhlm_api_endpoint": f"https://licensing{ws_env_suffix}.mathworks.com/mls/service/v1/entitlement/list",
        "mwa_login": f"https://login{ws_env_suffix}.mathworks.com",
    }


def _get_matlab_cmd(matlab_executable_path, code_to_execute, matlab_version=None):
    """Construct the MATLAB command with appropriate flags and arguments.

    Args:
        matlab_executable_path (str): The path to the MATLAB executable.
        code_to_execute (str): The MATLAB code to execute on startup.
        matlab_version (str | None): MATLAB release, e.g. "R2024b". When None, the
            legacy flags are passed: newer releases only warn about them, while
            older releases may need -softwareopengl to render without a GPU.

    Returns:
        list: A list of command-line arguments to launch MATLAB with the specified configuration.
    """
    if not matlab_executable_path:
        return None

    # flag to hide MATLAB Window
    flag_to_hide_desktop = ["-nodesktop"]
    if system.is_windows():
        # Not "-log": it delays MATLAB's exit by ~40s when finish.m writes to stderr,
        # and the launcher's output is discarded anyway.
        flag_to_hide_desktop.extend(["-noDisplayDesktop", "-wait"])

    profile_matlab_startup = (
        "-timing" if mwi_env.Experimental.is_matlab_startup_profiling_enabled() else ""
    )

    # Not needed from R2025a. Newer releases only warn about them: R2025b that
    # -softwareopengl will be removed, R2026b that both are unrecognized or removed.
    # Release strings ("R2024b", "R2025a") sort chronologically as plain strings.
    legacy_flags = (
        ["-nosplash", "-softwareopengl"]
        if not matlab_version or matlab_version < "R2025a"
        else []
    )

    return [
        matlab_executable_path,
        *legacy_flags,
        *flag_to_hide_desktop,
        "-externalUI",
        profile_matlab_startup,
        "-r",
        code_to_execute,
    ]


def _get_cookie_jar():
    """Returns an instance of HttpOnly cookie jar if MWI_USE_COOKIE_CACHE environment variable is set to True

    Returns:
        HttpOnlyCookieJar: An instance of HttpOnly cookie jar if MWI_USE_COOKIE_CACHE environment variable is set to True, otherwise None.
    """
    cookie_jar = None
    if mwi_env.Experimental.should_use_cookie_cache():
        logger.info(
            f"Environment variable {mwi_env.Experimental.get_env_name_use_cookie_cache()} is set. matlab-proxy server will cache cookies from MATLAB"
        )
        cookie_jar = HttpOnlyCookieJar()

    return cookie_jar
