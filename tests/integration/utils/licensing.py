# Copyright 2024-2026 The MathWorks, Inc.
import os
import re
import logging
from playwright.sync_api import Page, Error, sync_playwright, expect
from tests.integration.utils import integration_tests_utils as utils
from tests.utils.logging_util import create_integ_test_logger

# Configure logging
_logger = create_integ_test_logger(__name__)

TIMEOUTS = {
    # Time in milliseconds
    "MHLM_VISIBLE": 60 * 1000,
    "TEXTBOX_VISIBLE": 5 * 1000,
    "MATLAB_STARTS": 3 * 60 * 1000,
    # The device code flow drives the MathWorks sign-in page and then waits for
    # the backend to poll for authorization, exchange the code and license
    # MATLAB, so it needs a generous window.
    "DEVICE_OAUTH_VISIBLE": 60 * 1000,
    "DEVICE_SIGN_IN_COMPLETES": 3 * 60 * 1000,
}


POLL_INTERVAL = 1000


def _get_matlab_proxy_url():
    # import integration_tests_utils as utils
    import matlab_proxy.util

    mwi_app_port = utils.get_random_free_port()
    mwi_base_url = "/matlab-test"

    input_env = {
        "MWI_APP_PORT": mwi_app_port,
        "MWI_BASE_URL": mwi_base_url,
    }

    loop = matlab_proxy.util.get_event_loop()
    # Run matlab-proxy in the background in an event loop
    proc = loop.run_until_complete(utils.start_matlab_proxy_app(input_env=input_env))

    utils.wait_server_info_ready(mwi_app_port)
    matlab_proxy_url = utils.get_connection_string(mwi_app_port)
    return matlab_proxy_url, proc, loop


def license_matlab_proxy():
    import requests

    matlab_proxy_url, proc, loop = _get_matlab_proxy_url()

    utils.poll_web_service(
        matlab_proxy_url,
        step=5,
        timeout=120,
        ignore_exceptions=(
            requests.exceptions.ConnectionError,
            requests.exceptions.SSLError,
        ),
    )

    licensing_with_online_licensing(matlab_proxy_url)
    utils.wait_matlab_proxy_ready(matlab_proxy_url)
    proc.terminate()
    loop.run_until_complete(proc.wait())


def licensing_with_online_licensing(matlab_proxy_url):
    """
    Use Playwright UI automation to license matlab-proxy.
    Uses TEST_USERNAME and TEST_PASSWORD from environment variables.

    Args:
        matlab_proxy_url (string): URL to access matlab-proxy
    """
    from playwright.sync_api import sync_playwright, expect

    # These are MathWorks Account credentials to license MATLAB
    # Throws 'KeyError' if the following environment variables are not set
    TEST_USERNAME = os.environ["TEST_USERNAME"]
    TEST_PASSWORD = os.environ["TEST_PASSWORD"]

    playwright, browser, page = _launch_browser()
    page.goto(matlab_proxy_url)

    # Select the MHLM tab so the browser-based sign-in form becomes visible before we drive
    # it.
    _select_mhlm_tab(page)

    # Find the MHLM licensing window in matlab-proxy
    login_iframe = _wait_for_login_iframe(page)

    # Fills in the username textbox
    email_text_box = _fill_in_username(TEST_USERNAME, login_iframe)
    email_text_box.press("Enter")

    # Fills in the password textbox
    password_text_box = _fill_in_password(TEST_PASSWORD, login_iframe)
    password_text_box.press("Enter")

    # Verifies if licensing is successful by checking the status information
    _verify_licensing(page)
    _close_resources(playwright, browser)


def license_matlab_proxy_device_code():
    """Device-code counterpart to license_matlab_proxy().

    Spawns a matlab-proxy process (with the OAuth device code flow enabled via
    the default config's oauth_client_id), licenses it by driving the device
    code sign-in end to end, waits for MATLAB to be ready, then tears the
    process down.
    """
    import requests

    matlab_proxy_url, proc, loop = _get_matlab_proxy_url()

    utils.poll_web_service(
        matlab_proxy_url,
        step=5,
        timeout=120,
        ignore_exceptions=(
            requests.exceptions.ConnectionError,
            requests.exceptions.SSLError,
        ),
    )

    licensing_with_device_code(matlab_proxy_url)
    utils.wait_matlab_proxy_ready(matlab_proxy_url)
    proc.terminate()
    loop.run_until_complete(proc.wait())


def licensing_with_device_code(matlab_proxy_url):
    """Use Playwright UI automation to license matlab-proxy via the OAuth device
    code flow. Uses TEST_USERNAME and TEST_PASSWORD from environment variables.

    The device code flow shows a short code and sends the user to the
    external MathWorks sign-in page to log in and approve
    the code. The matlab-proxy polls for that approval and, once granted,
    exchanges the code for tokens and starts MATLAB.

    Args:
        matlab_proxy_url (string): URL to access matlab-proxy
    """
    # These are MathWorks Account credentials to license MATLAB. Throws
    # 'KeyError' if the following environment variables are not set.
    TEST_USERNAME = os.environ["TEST_USERNAME"]
    TEST_PASSWORD = os.environ["TEST_PASSWORD"]

    playwright, browser, page = _launch_browser()
    try:
        page.goto(matlab_proxy_url)

        # Device OAuth is the default online experience when device code sign-in
        # is enabled, but select the online-license tab explicitly so this is
        # robust to tab ordering.
        _select_device_oauth_tab(page)

        # Start the flow and read the user code + verification URL that the
        # matlab-proxy UI renders
        _user_code, verification_uri = _start_device_flow_and_read_code(page)
        _logger.info("Device code flow started; user_code obtained from UI.")

        # Complete the sign-in and code approval on the external MathWorks page.
        # The user code is already embedded in verification_uri (?usercode=...),
        # so it does not need to be passed/typed separately.
        _authorize_device_on_mathworks(
            page.context,
            verification_uri,
            TEST_USERNAME,
            TEST_PASSWORD,
        )

        # The matlab-proxy page: the poll should now report
        # success and the app transitions to the licensed/Status Information UI.
        _verify_licensing(page)
    finally:
        _close_resources(playwright, browser)


def _select_device_oauth_tab(matlab_proxy_page):
    """Reveals the Device OAuth panel so its sign-in button is visible.

    The licensing modal renders a single "Online License Manager" tab;
    when device code sign-in is enabled this tab shows
    the Device OAuth experience by default.
    """
    online_license_tab = matlab_proxy_page.locator("#onlineLicense-tab")
    expect(
        online_license_tab,
        "Wait for the Online License Manager tab to appear",
    ).to_be_visible(timeout=TIMEOUTS["DEVICE_OAUTH_VISIBLE"])
    online_license_tab.click()


def _start_device_flow_and_read_code(matlab_proxy_page):
    """Clicks 'Sign in' to start the device flow, then reads the user code and
    verification URL from the pending screen.

    Returns:
        tuple(str, str): (user_code, verification_uri)
    """
    # The Device OAuth panel.
    device_panel = matlab_proxy_page.locator("#DeviceOAuth")
    expect(
        device_panel,
        "Wait for the Device OAuth panel to appear",
    ).to_be_visible(timeout=TIMEOUTS["DEVICE_OAUTH_VISIBLE"])

    sign_in_button = device_panel.get_by_role("button", name="Sign in")
    expect(
        sign_in_button,
        "Wait for the device-code 'Sign in' button",
    ).to_be_visible(timeout=TIMEOUTS["DEVICE_OAUTH_VISIBLE"])
    sign_in_button.click()

    # Once device authorize returns, the screen renders the code
    # and the verification URL as a link.
    code_box = device_panel.locator(".device-oauth-code-box")
    expect(
        code_box,
        "Wait for the device user code to be displayed",
    ).to_be_visible(timeout=TIMEOUTS["DEVICE_OAUTH_VISIBLE"])

    user_code = code_box.inner_text().strip()
    verification_uri = device_panel.locator(".device-oauth-url-box a").get_attribute(
        "href"
    )

    assert user_code, "Device user code was empty"
    assert verification_uri, "Device verification URI was empty"
    return user_code, verification_uri


def _authorize_device_on_mathworks(context, verification_uri, username, password):
    """
    Drive the external MathWorks sign-in + device-code approval in a new tab.
    """
    verification_page = context.new_page()
    try:
        verification_page.goto(verification_uri)

        # The MathWorks sign-in is a two-step form: enter the email and click
        # "Next", then the password field appears and is submitted with "Next"
        # again.
        email_box = verification_page.get_by_placeholder("Email")
        expect(
            email_box,
            "Wait for MathWorks sign-in email field",
        ).to_be_visible(timeout=TIMEOUTS["DEVICE_OAUTH_VISIBLE"])
        email_box.fill(username)
        email_box.press("Enter")
        password_box = verification_page.get_by_placeholder("Password")
        expect(
            password_box,
            "Wait for MathWorks sign-in password field",
        ).to_be_visible(timeout=TIMEOUTS["DEVICE_OAUTH_VISIBLE"])
        password_box.fill(password)
        password_box.press("Enter")

        # wait for the code-confirmation page's "Continue" button (its
        # appearance signals the post-login page has rendered), then click it.
        continue_button = verification_page.get_by_role(
            "button", name=re.compile(r"^\s*continue\s*$", re.IGNORECASE)
        )
        expect(
            continue_button,
            "Wait for the 'Continue' button on the code-confirmation page",
        ).to_be_visible(timeout=TIMEOUTS["DEVICE_OAUTH_VISIBLE"])
        _logger.info("Clicking 'Continue' on the code-confirmation page.")
        # The page can ignore a click made before it has finished loading, so
        # click until it navigates away.
        for _ in range(5):
            continue_button.first.click()
            try:
                expect(continue_button).to_be_hidden(timeout=5000)
                break
            except AssertionError:
                pass

        # grant consent on the review page. The expect()
        # below auto-waits for the consent page to render after the Continue click.
        authorize_button = verification_page.get_by_role(
            "button", name=re.compile(r"^\s*authorize\s*$", re.IGNORECASE)
        )
        expect(
            authorize_button,
            "Wait for the 'Authorize' button on the consent review page",
        ).to_be_visible(timeout=TIMEOUTS["DEVICE_OAUTH_VISIBLE"])
        _logger.info("Clicking 'Authorize' to grant consent.")
        authorize_button.first.click()

        # Wait for the consent to be processed before closing the tab: on success
        # the page navigates away, so the "Authorize" button is no longer visible.
        expect(
            authorize_button,
            "Wait for the consent page to navigate away after authorizing",
        ).to_be_hidden(timeout=TIMEOUTS["DEVICE_OAUTH_VISIBLE"])
    finally:
        verification_page.close()


def _verify_licensing(page):
    """Assert licensing succeeded by waiting for the 'Status Information' UI.

    Shared by both the device-code and MHLM flows, which land on the
    same licensed UI.
    """
    status_info = page.get_by_text("Status Information")
    expect(
        status_info,
        "Verify licensing succeeded. This might fail if the credentials are "
        "invalid or (device-code) the code was not approved in time.",
    ).to_be_visible(timeout=TIMEOUTS["DEVICE_SIGN_IN_COMPLETES"])


def _select_mhlm_tab(matlab_proxy_page):
    """Selects the classic MHLM experience when Device OAuth is the default.
    Device-code integrations first surface a "Try another way" button that reveals
    the classic licensing tabs, after which the Online License Manager tab must
    be selected to show the MHLM form.
    """
    online_license_tab = matlab_proxy_page.locator("#onlineLicense-tab")
    expect(
        online_license_tab,
        "Wait for the Online License Manager tab to appear",
    ).to_be_visible(timeout=TIMEOUTS["MHLM_VISIBLE"])
    online_license_tab.click()

    # Device-code integrations surface a "Try another way" button that
    # reveals the classic MHLM form. Wait for either it or the MHLM form.
    mhlm_div = matlab_proxy_page.locator("#MHLM")
    switch_to_old_experience = matlab_proxy_page.get_by_role(
        "button", name="Try another way"
    )
    expect(
        mhlm_div.or_(switch_to_old_experience).first,
        "Wait for the MHLM form or the classic online licensing switch to appear",
    ).to_be_visible(timeout=TIMEOUTS["MHLM_VISIBLE"])

    if switch_to_old_experience.is_visible():
        switch_to_old_experience.click()


def _wait_for_login_iframe(matlab_proxy_page):
    """Waits for the MHLM/Online Licensing form to appear."""
    mhlm_div = matlab_proxy_page.locator("#MHLM")
    expect(
        mhlm_div,
        "Wait for MHLM licensing window to appear. This might fail if the MATLAB is already licensed",
    ).to_be_visible(timeout=TIMEOUTS["MHLM_VISIBLE"])

    # The login iframe is present within the MHLM Div
    login_iframe = mhlm_div.frame_locator("#loginframe")
    return login_iframe


def _launch_browser(headless: bool = True) -> tuple:
    """Launches the browser and returns the browser and page objects."""

    playwright = sync_playwright().start()
    # Newer Chrome (M138+) guards access to local-network resources behind a
    # native "Local Network Access" permission prompt ("...wants to access
    # devices on your local network - Allow/Block"). The MathWorks device
    # verification page trips this check, and Playwright cannot dismiss a native
    # browser dialog, so the flow would hang. Disable the feature so the prompt
    # never appears during automation.
    browser = playwright.chromium.launch(
        headless=headless,
        args=["--disable-features=LocalNetworkAccessChecks,LocalNetworkAccess"],
    )
    context = browser.new_context(ignore_https_errors=True)
    page = context.new_page()
    return playwright, browser, page


def _close_resources(playwright, browser):
    """Closes the browser and playwright resources properly."""
    browser.close()
    playwright.stop()


def _fill_in_username(username, login_iframe):
    """Inputs the provided username string into the MHLM login form."""
    email_text_box = login_iframe.locator("#userId")
    expect(
        email_text_box,
        "Wait for email ID textbox to appear",
    ).to_be_visible(timeout=TIMEOUTS["TEXTBOX_VISIBLE"])
    email_text_box.fill(username)
    return email_text_box


def _fill_in_password(password, login_iframe):
    """Inputs the provided password string into the MHLM login form."""
    password_text_box = login_iframe.locator("#password")
    expect(password_text_box, "Wait for password textbox to appear").to_be_visible(
        timeout=TIMEOUTS["TEXTBOX_VISIBLE"]
    )
    password_text_box.fill(password)
    return password_text_box
