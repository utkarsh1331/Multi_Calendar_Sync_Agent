import os
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(__file__))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from playwright.sync_api import sync_playwright
from playwright_stealth import stealth_sync

from bots.fresha_bot import _ensure_logged_in
from config import BROWSER_DATA_DIR_FRESHA, CHROME_EXECUTABLE, FRESHA_LOCATION_ID
from services.browser_lock import browser_bot_lock


def main():
    with browser_bot_lock(), sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=BROWSER_DATA_DIR_FRESHA,
            executable_path=CHROME_EXECUTABLE,
            headless=False,
            no_viewport=True,
            args=["--disable-blink-features=AutomationControlled"],
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            stealth_sync(page)
            page.goto(
                f"https://partners.fresha.com/calendar?location_id={FRESHA_LOCATION_ID}",
                timeout=60000,
                wait_until="domcontentloaded",
            )
            page.wait_for_timeout(2500)
            _ensure_logged_in(page)
            page.goto(
                f"https://partners.fresha.com/calendar?location_id={FRESHA_LOCATION_ID}",
                timeout=60000,
                wait_until="domcontentloaded",
            )
            page.wait_for_timeout(5000)
            page.screenshot(path="fresha_login_check.png", full_page=True)
            if page.locator("input[type='email'], input[type='password']").count() > 0:
                raise RuntimeError("Still on Fresha login page after login attempt.")
            print(f"[FreshaLoginCheck] OK url={page.url}")
        finally:
            ctx.close()


if __name__ == "__main__":
    main()
