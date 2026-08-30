"""Session persistence and manual login. Never stores or touches credentials.

Medium authenticates via Google OAuth or an emailed magic link, not a username/
password form, so the only supported login flow is: open a real, visible browser,
let the user complete Medium's own sign-in inside it, then persist the resulting
Playwright ``storage_state`` (cookies + localStorage) for reuse by later runs.
"""

from __future__ import annotations

import json
import time

from playwright.sync_api import Page, sync_playwright

from publisher import selectors
from publisher.config import Settings
from publisher.logger import get_logger
from publisher.utils import STEALTH_INIT_SCRIPT, browser_launch_kwargs

logger = get_logger("login")

MEDIUM_HOME_URL = "https://medium.com/"


class SessionExpiredError(Exception):
    """Raised when there is no persisted session, or it no longer authenticates."""


def load_storage_state(settings: Settings) -> dict | None:
    """Return the persisted storage_state JSON, or None if `login` hasn't been run yet."""
    path = settings.browser.storage_state_path
    if not path.is_file():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def _avatar_visible(page: Page, timeout: int) -> bool:
    try:
        selectors.resolve(page, selectors.SESSION_AVATAR, timeout=timeout)
        return True
    except selectors.SelectorResolutionError:
        return False


def validate_session(page: Page, timeout: int) -> bool:
    """Navigate to Medium's home page and check for a logged-in signal (the avatar)."""
    try:
        page.goto(MEDIUM_HOME_URL, wait_until="domcontentloaded", timeout=timeout)
    except Exception as exc:  # noqa: BLE001 - any navigation failure just means "not usable"
        logger.debug("Navigation during session validation failed: %s", exc)
        return False
    return _avatar_visible(page, timeout=timeout)


def require_valid_session(page: Page, timeout: int) -> None:
    """Raise SessionExpiredError with a clear next step if the session isn't usable."""
    if not validate_session(page, timeout=timeout):
        raise SessionExpiredError(
            "Medium session is missing or expired. Run: python -m publisher.app login"
        )


def interactive_login(settings: Settings) -> None:
    """Open a real, visible browser for the user to log in to Medium manually.

    Polls for the logged-in signal every ``settings.login.poll_interval_s`` (rather than
    one long wait) since email-based login can take real, unpredictable human time. On
    success, persists ``storage_state`` to ``settings.browser.storage_state_path``.
    """
    login_settings = settings.login
    storage_state_path = settings.browser.storage_state_path
    storage_state_path.parent.mkdir(parents=True, exist_ok=True)
    # A persistent profile dir (rather than a fresh throwaway context) means a
    # timed-out or interrupted login attempt doesn't lose Google's sign-in state --
    # retrying `login` resumes from wherever the browser profile last was, instead of
    # forcing Google/2FA from scratch again.
    profile_dir = storage_state_path.parent / "login_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)

    with sync_playwright() as playwright:
        context = playwright.chromium.launch_persistent_context(
            str(profile_dir),
            headless=False,
            viewport={
                "width": settings.browser.viewport_width,
                "height": settings.browser.viewport_height,
            },
            **browser_launch_kwargs(settings.browser.channel),
        )
        context.add_init_script(STEALTH_INIT_SCRIPT)
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(MEDIUM_HOME_URL, wait_until="domcontentloaded")

        logger.info(
            "A browser window has opened. Complete Medium's sign-in (Google or "
            "email) there -- this will detect it automatically once finished."
        )

        deadline = time.monotonic() + login_settings.max_wait_s
        logged_in = False
        while time.monotonic() < deadline:
            if _avatar_visible(page, timeout=login_settings.avatar_probe_ms):
                logged_in = True
                break
            time.sleep(login_settings.poll_interval_s)

        if not logged_in:
            context.close()
            raise SessionExpiredError(
                f"Timed out after {login_settings.max_wait_s:.0f}s waiting for login to "
                f"complete. Your progress was saved -- just run `login` again to continue."
            )

        context.storage_state(path=str(storage_state_path))
        logger.info("Login detected. Session saved to %s", storage_state_path)
        context.close()
