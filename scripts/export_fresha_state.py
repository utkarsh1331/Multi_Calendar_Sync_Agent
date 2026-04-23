import json
import sys
from pathlib import Path

from playwright.sync_api import sync_playwright
from playwright_stealth import stealth_sync

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from bots.fresha_bot import _ensure_logged_in  # noqa: E402
from config import (  # noqa: E402
    BROWSER_DATA_DIR_FRESHA,
    CHROME_EXECUTABLE,
    FRESHA_COOKIE_STATE_PATH,
    FRESHA_LOCATION_ID,
)
from services.browser_lock import browser_bot_lock  # noqa: E402


def main():
    output = Path(FRESHA_COOKIE_STATE_PATH)
    if not output.is_absolute():
        output = PROJECT_ROOT / output

    with browser_bot_lock("fresha"), sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=BROWSER_DATA_DIR_FRESHA,
            executable_path=CHROME_EXECUTABLE,
            headless=True,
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
            state = ctx.storage_state()
            state["user_agent"] = page.evaluate("navigator.userAgent")
            output.write_text(json.dumps(state, indent=2), encoding="utf-8")
            print(f"[FreshaState] Wrote {len(state.get('cookies', []))} cookies to {output}")
        finally:
            ctx.close()


if __name__ == "__main__":
    main()
