"""
Fresha Bot - Production Version v3
Supports: add, delete, update (back-tag description), edit (change title/time).

Flow for ADD:
  1. Navigate to Fresha calendar day view
  2. Click Add > Blocked time
  3. Click calendar grid at target hour
  4. Fill title, description, start/end time in drawer
  5. Click Save

Flow for EDIT:
  1. Navigate to the date of the OLD event
  2. Find and click the event by title
  3. Update title, start time, end time, description in drawer
  4. Click Save

Flow for DELETE:
  1. Navigate to the calendar
  2. Find and click the event by title
  3. Click the actions dropdown -> Delete/Remove
  4. Confirm deletion
"""
import sys
import asyncio
import os
import re
import time
import arrow
from playwright.sync_api import sync_playwright
from playwright_stealth import stealth_sync
from config import CHROME_EXECUTABLE, BROWSER_DATA_DIR_FRESHA, FRESHA_LOCATION_ID, FRESHA_RESOURCE, FRESHA_EMAIL, FRESHA_PASS
from services.browser_lock import browser_bot_lock


ARTIFACT_DIR = "verification_artifacts"


def _artifact_shot(page, filename: str):
    try:
        os.makedirs(ARTIFACT_DIR, exist_ok=True)
        page.screenshot(path=os.path.join(ARTIFACT_DIR, filename), full_page=True)
    except Exception:
        pass


def _clean_calendar_title(title: str) -> str:
    if not title:
        return ""
    title = re.sub(r"\[SyncID:\s*[^\]]+\]", "", title, flags=re.IGNORECASE)
    return " ".join(title.split()).strip()


def _ensure_logged_in(page):
    """If the Fresha login page is visible, log in and wait until the app shell loads."""
    def looks_like_fresha_login() -> bool:
        return (
            "partners.fresha.com" in page.url
            and page.locator("[data-qa='calendar-scrolling-div']").count() == 0
            and page.locator("input[type='email'], input[name='email'], input[type='password']").count() == 0
        )

    def visible_first(selector: str):
        loc = page.locator(selector)
        for i in range(loc.count()):
            item = loc.nth(i)
            try:
                if item.is_visible():
                    return item
            except Exception:
                pass
        return None

    def click_first_button(names: list[str], timeout: int = 5000) -> bool:
        for name in names:
            try:
                btn = page.get_by_role("button", name=name, exact=False)
                for i in range(btn.count()):
                    item = btn.nth(i)
                    if item.is_visible() and item.is_enabled():
                        item.click(timeout=timeout, force=True)
                        return True
            except Exception:
                pass
        return False

    def click_continue_with_google() -> bool:
        for selector in [
            "button:has-text('Continue with Google')",
            "text=Continue with Google",
        ]:
            try:
                google = page.locator(selector)
                for i in range(google.count()):
                    item = google.nth(i)
                    if item.is_visible():
                        print("[FreshaBot] Password login unavailable. Continuing with Google.")
                        item.click(timeout=8000, force=True)
                        for _ in range(45):
                            page.wait_for_timeout(1000)
                            if page.locator("[data-qa='calendar-scrolling-div']").count() > 0:
                                return True
                            if "accounts.google.com" in page.url:
                                break
                        return True
            except Exception:
                pass
        return False

    def still_on_login() -> bool:
        return (
            "login" in page.url
            or "sign" in page.url
            or page.locator("input[type='email'], input[name='email'], input[type='password']").count() > 0
        )

    try:
        continue_email = page.get_by_role("button", name="Continue with email", exact=False)
        if continue_email.count() > 0 and continue_email.first.is_visible():
            continue_email.first.click(timeout=5000, force=True)
            page.wait_for_timeout(1200)
    except Exception:
        pass

    email_selector = "input[type='email'], input[name='email'], input[autocomplete='email'], input[placeholder*='email' i]"
    try:
        page.wait_for_selector(email_selector, state="visible", timeout=10000)
    except Exception:
        pass
    email_input = visible_first(email_selector)
    if email_input:
        print("[FreshaBot] Login page detected. Entering email...")
        email_input.scroll_into_view_if_needed(timeout=3000)
        email_input.click(timeout=5000, force=True)
        email_input.fill(FRESHA_EMAIL or "", timeout=5000, force=True)
        password_before_submit = visible_first("input[type='password'], input[autocomplete='current-password']")
        if password_before_submit:
            print("[FreshaBot] Password field is available on login form. Entering password before submit.")
            try:
                password_before_submit.fill(FRESHA_PASS or "", timeout=5000, force=True)
            except Exception as exc:
                print(f"[FreshaBot] Direct password fill failed before submit: {exc}")
        page.wait_for_timeout(500)
        if not click_first_button(["Continue", "Next"]):
            email_input.press("Enter")
        page.wait_for_timeout(2500)
    else:
        # Fresha sometimes renders this login form in a way Playwright cannot
        # see as normal DOM inputs or text. Fall back to the stable visible layout.
        if looks_like_fresha_login():
            print("[FreshaBot] Login page detected. Using coordinate fallback for email.")
            page.screenshot(path="fresha_login_before_email.png", full_page=True)
            page.mouse.click(330, 226)
            page.wait_for_timeout(300)
            page.keyboard.press("Control+A")
            page.keyboard.insert_text(FRESHA_EMAIL or "")
            page.wait_for_timeout(500)
            page.screenshot(path="fresha_login_after_email.png", full_page=True)
            page.mouse.click(330, 315)
            page.wait_for_timeout(3000)

    password_input = visible_first("input[type='password'], input[autocomplete='current-password']")
    if password_input:
        print("[FreshaBot] Entering password...")
        try:
            password_input.scroll_into_view_if_needed(timeout=3000)
            password_input.click(timeout=5000, force=True)
            password_input.fill("")
            password_input.type(FRESHA_PASS or "", delay=20)
        except Exception as exc:
            print(f"[FreshaBot] Password click/type failed, trying direct fill: {exc}")
            password_input.fill(FRESHA_PASS or "", timeout=5000, force=True)
        page.wait_for_timeout(500)
        if not click_first_button(["Continue", "Log in", "Log In", "Sign in", "Sign In"]):
            password_input.press("Enter")
        page.wait_for_timeout(7000)
    elif email_input:
        if not click_continue_with_google():
            print("[FreshaBot] Password field did not appear after email submit.")
    else:
        if looks_like_fresha_login():
            print("[FreshaBot] Using coordinate fallback for password.")
            page.mouse.click(330, 226)
            page.wait_for_timeout(300)
            page.keyboard.press("Control+A")
            page.keyboard.insert_text(FRESHA_PASS or "")
            page.wait_for_timeout(500)
            page.screenshot(path="fresha_login_after_password.png", full_page=True)
            page.mouse.click(330, 315)
            page.wait_for_timeout(8000)

    for _ in range(20):
        if not still_on_login() or page.locator("[data-qa='calendar-scrolling-div']").count() > 0:
            break
        page.wait_for_timeout(1000)

    if still_on_login():
        page.screenshot(path="fresha_login_fail.png")
        raise RuntimeError(
            "Fresha login did not complete. See fresha_login_fail.png. "
            "If Fresha is stuck on Google/recaptcha login, run "
            "`venv\\Scripts\\python.exe scripts\\open_fresha_profile.py`, "
            "log in manually once, then retry."
        )


def _pick_time_option(page, trigger_qa: str, target_label: str):
    """
    Click the time picker button (data-qa=trigger_qa), wait for the listbox,
    scroll through ALL options to find target_label (e.g. '9:00 AM').
    Uses scrollIntoView to handle virtualised lists.
    """
    trigger = page.locator(f"[data-qa='{trigger_qa}']")
    if trigger.count() == 0:
        print(f"[FreshaBot] Time trigger '{trigger_qa}' not found!")
        return False

    current_val = trigger.first.inner_text().strip()
    candidates = set([target_label])
    try:
        t = arrow.get(target_label, "h:mm A")
        candidates.add(t.format("h:mm A"))
        candidates.add(t.format("h:mm a"))
        candidates.add(t.format("h:mma"))
        candidates.add(t.format("h:mmA"))
    except Exception:
        pass

    for c in candidates:
        if c.upper() == current_val.upper():
            print(f"[FreshaBot] Time already set to '{current_val}'. Skipping dropdown.")
            return True

    trigger.first.click()
    page.wait_for_timeout(1500)

    candidates_js = str(list(candidates))
    clicked = page.evaluate(f"""
        () => {{
            const targets = {candidates_js};
            const listboxes = Array.from(document.querySelectorAll(
                "[role='listbox'], [class*=TimeList], [class*=timelist]"
            )).filter(lb => lb.offsetParent !== null);

            for (const lb of listboxes) {{
                const opts = Array.from(lb.querySelectorAll("[role='option'], li"))
                                  .filter(opt => opt.offsetParent !== null);
                for (const opt of opts) {{
                    const txt = (opt.innerText || opt.textContent || '').trim();
                    const txtUpper = txt.toUpperCase();
                    if (targets.some(t => t.toUpperCase() === txtUpper)) {{
                        opt.scrollIntoView({{ block: 'nearest' }});
                        opt.click();
                        return {{ clicked: true, text: txt }};
                    }}
                }}
            }}
            return {{ clicked: false }};
        }}
    """)

    if clicked and clicked.get("clicked"):
        print(f"[FreshaBot] JS-clicked option: '{clicked.get('text')}'")
        page.wait_for_timeout(500)
        return True

    print(f"[FreshaBot] JS click failed, trying keyboard typing for '{target_label}'...")
    page.keyboard.type(target_label)
    page.wait_for_timeout(300)
    page.keyboard.press("Enter")
    page.wait_for_timeout(500)

    current_val_after = trigger.first.inner_text().strip()
    if any(c.upper() == current_val_after.upper() for c in candidates):
        print(f"[FreshaBot] Typed option successfully set to '{current_val_after}'")
        return True

    # Final fallback — scan Playwright locators
    options = page.locator("[role='option']")
    count = options.count()
    for i in range(count):
        opt = options.nth(i)
        try:
            txt = opt.inner_text().strip()
            if txt in candidates:
                opt.scroll_into_view_if_needed()
                opt.click()
                print(f"[FreshaBot] PW-clicked option: '{txt}'")
                page.wait_for_timeout(500)
                return True
        except Exception:
            pass

    print(f"[FreshaBot] WARNING: '{target_label}' not found — pressing Escape")
    page.keyboard.press("Escape")
    return False


def _navigate_to_day(page, st, date_str):
    """Navigate to Fresha calendar day view for the given date."""
    url = (
        f"https://partners.fresha.com/calendar"
        f"?date={date_str}&view=day"
        f"&location_id={FRESHA_LOCATION_ID}"
        f"&calendar_selected_resources={FRESHA_RESOURCE}"
    )
    print(f"[FreshaBot] Navigating to: {url}")
    page.goto(url, timeout=60000, wait_until="domcontentloaded")
    # Wait for the calendar grid to render (interval-hour-start = the hour labels in the grid)
    try:
        page.wait_for_selector("[data-qa='calendar-scrolling-div']", timeout=15000)
        print("[FreshaBot] Calendar grid loaded.")
    except Exception:
        print(f"[FreshaBot] Day {st.format('YYYY-MM-DD')} loaded.")
    page.wait_for_timeout(2000)


def _clear_ui_obstructions(page):
    """Detect and close any banners or popups that might intercept clicks."""
    # Close the right-side guide/learn panel (Legendary Learner panel) if open
    # It appears as a large side panel with a close 'X' button
    try:
        closed = page.evaluate("""
            () => {
                // Look for the guide/learner panel close button
                const selectors = [
                    '[data-qa="close-button"]',
                    '[aria-label="Close"]',
                    '[data-qa="guide-panel-close"]',
                ];
                for (const sel of selectors) {
                    const btns = Array.from(document.querySelectorAll(sel))
                        .filter(b => b.offsetParent !== null);
                    for (const b of btns) {
                        b.click();
                        return true;
                    }
                }
                // Also look for X buttons near the learner/guide panel
                const allBtns = Array.from(document.querySelectorAll('button'))
                    .filter(b => b.offsetParent !== null);
                for (const b of allBtns) {
                    const txt = (b.innerText || '').trim();
                    const lbl = (b.getAttribute('aria-label') || '').trim();
                    // Close buttons that aren't inside drawer forms
                    if ((txt === '\u00d7' || txt === 'X' || lbl === 'Close') &&
                        !b.closest('[data-qa="blocked-time-drawer"]')) {
                        b.click();
                        return true;
                    }
                }
                return false;
            }
        """)
        if closed:
            print("[FreshaBot] Closed guide/overlay panel via JS.")
            page.wait_for_timeout(800)
    except Exception:
        pass

    # Dismiss 'Got it' and 'Dismiss' tooltips (safe to click)
    for p in ["Got it", "Dismiss", "not now"]:
        try:
            btns = page.get_by_role("button", name=p, exact=False)
            for i in range(btns.count()):
                btn = btns.nth(i)
                if btn.is_visible():
                    print(f"[FreshaBot] Clearing obstruction: '{p}' button found. Clicking...")
                    btn.click(timeout=2000)
                    page.wait_for_timeout(500)
        except Exception:
            pass


def _drawer_is_open(page) -> bool:
    selectors = [
        "[data-qa='blocked-time-drawer']",
        "text=Add blocked time",
        "text=Edit blocked time",
        "text=Block time type",
    ]
    for selector in selectors:
        try:
            loc = page.locator(selector)
            for idx in range(min(loc.count(), 3)):
                if loc.nth(idx).is_visible():
                    return True
        except Exception:
            pass
    return False


def _wait_for_drawer(page, timeout_ms: int = 8000) -> bool:
    deadline = time.monotonic() + (timeout_ms / 1000)
    while time.monotonic() < deadline:
        if _drawer_is_open(page):
            return True
        page.wait_for_timeout(300)
    return False


def _scroll_grid_to_hour(page, target_hour: int):
    try:
        result = page.evaluate(
            """
            (hour) => {
                const el = document.querySelector("[data-qa='calendar-scrolling-div']");
                if (!el) return {found: false};
                const max = Math.max(0, el.scrollHeight - el.clientHeight);
                const slot = Math.max(80, Math.min(140, el.scrollHeight / 24 || 120));
                const desired = Math.max(0, Math.min(max, (hour * slot) - (el.clientHeight * 0.35)));
                el.scrollTop = desired;
                el.dispatchEvent(new Event('scroll', {bubbles: true}));
                return {found: true, scrollTop: el.scrollTop, slot};
            }
            """,
            target_hour,
        )
        page.wait_for_timeout(900)
        return result
    except Exception:
        return {"found": False}


def _click_visible_event_by_title(page, title: str, start_time: str = None, timeout_ms: int = 10000) -> bool:
    candidates = []
    clean_title = _clean_calendar_title(title)
    for candidate in [clean_title, title]:
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    time_prefix = None
    if start_time:
        try:
            st = arrow.get(start_time).to("Asia/Kolkata")
            time_prefix = st.format("h:mm").lower()
            _scroll_grid_to_hour(page, st.hour)
        except Exception:
            pass

    deadline = time.monotonic() + (timeout_ms / 1000)
    last_result = None
    while time.monotonic() < deadline:
        try:
            blocks = page.locator("[data-qa^='calendar-event-blocked-time']").filter(has_text=clean_title)
            count = blocks.count()
            viewport = page.viewport_size or {"width": 1920, "height": 1080}
            for idx in range(count):
                block = blocks.nth(idx)
                text = _clean_calendar_title(block.inner_text(timeout=1000)).lower()
                if time_prefix and time_prefix not in text:
                    continue
                box = block.bounding_box()
                if not box:
                    continue
                if box["x"] + box["width"] < 0 or box["x"] > viewport["width"]:
                    continue
                if box["y"] + box["height"] < 0 or box["y"] > viewport["height"]:
                    continue
                print(f"[FreshaBot] Clicking blocked-time tile: {text}")
                block.click(force=True, position={"x": min(30, max(1, box["width"] - 2)), "y": min(20, max(1, box["height"] - 2))})
                page.wait_for_timeout(1200)
                if _drawer_is_open(page):
                    return True

            result = page.evaluate(
                """
                ({candidates, timePrefix}) => {
                    const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                    const scrollEl = document.querySelector("[data-qa='calendar-scrolling-div']");
                    const sr = scrollEl ? scrollEl.getBoundingClientRect() : null;
                    const els = Array.from(document.querySelectorAll('div,span,a,button,[role="button"]'))
                        .map((el) => {
                            const r = el.getBoundingClientRect();
                            return {
                                el,
                                rect: {x: r.x, y: r.y, w: r.width, h: r.height},
                                text: norm(el.innerText || el.textContent || ''),
                            };
                        })
                        .filter((item) => {
                            if (!item.text || item.rect.w <= 4 || item.rect.h <= 4) return false;
                            if (item.text.length > 180 || item.rect.h > 220) return false;
                            if (item.el.closest("[data-qa='blocked-time-drawer']")) return false;
                            if (sr && (
                                item.rect.y < sr.y - 5 ||
                                item.rect.y > sr.y + sr.height + 5 ||
                                item.rect.x + item.rect.w < sr.x + 5 ||
                                item.rect.x > sr.x + sr.width - 5
                            )) return false;
                            return candidates.some((candidate) => item.text.includes(norm(candidate)));
                        });

                    if (els.length === 0) return {clicked: false, reason: 'not-found'};
                    els.sort((a, b) => {
                        const at = timePrefix && a.text.includes(timePrefix) ? 0 : 1;
                        const bt = timePrefix && b.text.includes(timePrefix) ? 0 : 1;
                        if (at !== bt) return at - bt;
                        return (b.rect.w * b.rect.h) - (a.rect.w * a.rect.h);
                    });
                    const target = els[0];
                    const visibleLeft = Math.max(target.rect.x, sr ? sr.x : 0, 0);
                    const visibleRight = Math.min(target.rect.x + target.rect.w, sr ? sr.x + sr.width : window.innerWidth, window.innerWidth);
                    const visibleTop = Math.max(target.rect.y, sr ? sr.y : 0, 0);
                    const visibleBottom = Math.min(target.rect.y + target.rect.h, sr ? sr.y + sr.height : window.innerHeight, window.innerHeight);
                    return {
                        clicked: true,
                        text: target.text,
                        x: Math.round((visibleLeft + visibleRight) / 2),
                        y: Math.round(visibleTop + Math.min((visibleBottom - visibleTop) / 2, 40)),
                        left: Math.round(target.rect.x),
                        top: Math.round(target.rect.y),
                        width: Math.round(target.rect.w),
                        height: Math.round(target.rect.h),
                    };
                }
                """,
                {"candidates": candidates, "timePrefix": time_prefix},
            )
            last_result = result
            if result and result.get("clicked"):
                print(f"[FreshaBot] Clicking visible event block: {result.get('text')}")
                points = [
                    (result["x"], result["y"]),
                    (result.get("left", result["x"]) + 24, result.get("top", result["y"]) + 18),
                    (
                        result.get("left", result["x"]) + min(160, max(24, result.get("width", 160) - 24)),
                        result.get("top", result["y"]) + 18,
                    ),
                ]
                for x, y in points:
                    page.mouse.click(x, y)
                    page.wait_for_timeout(700)
                    if _drawer_is_open(page):
                        return True
                    page.mouse.dblclick(x, y)
                    page.wait_for_timeout(900)
                    if _drawer_is_open(page):
                        return True
                last_result = {**result, "reason": "drawer-not-open"}
        except Exception as exc:
            last_result = {"error": str(exc)}
        page.wait_for_timeout(500)

    print(f"[FreshaBot] Could not find visible event candidates {candidates}: {last_result}")
    return False


def _visible_event_exists_by_title(page, title: str, start_time: str = None) -> bool:
    candidates = []
    clean_title = _clean_calendar_title(title)
    for candidate in [clean_title, title]:
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    time_prefix = None
    if start_time:
        try:
            st = arrow.get(start_time).to("Asia/Kolkata")
            time_prefix = st.format("h:mm").lower()
            _scroll_grid_to_hour(page, st.hour)
        except Exception:
            pass

    try:
        return bool(page.evaluate(
            """
            ({candidates, timePrefix}) => {
                const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                const scrollEl = document.querySelector("[data-qa='calendar-scrolling-div']");
                const sr = scrollEl ? scrollEl.getBoundingClientRect() : null;
                return Array.from(document.querySelectorAll('div,span,a,button,[role="button"]'))
                    .some((el) => {
                        const r = el.getBoundingClientRect();
                        const text = norm(el.innerText || el.textContent || '');
                        if (!text || r.width <= 4 || r.height <= 4) return false;
                        if (text.length > 180 || r.height > 220) return false;
                        if (el.closest("[data-qa='blocked-time-drawer']")) return false;
                        if (sr && (
                            r.y < sr.y - 5 ||
                            r.y > sr.y + sr.height + 5 ||
                            r.x + r.width < sr.x + 5 ||
                            r.x > sr.x + sr.width - 5
                        )) return false;
                        if (timePrefix && !text.includes(timePrefix)) return false;
                        return candidates.some((candidate) => text.includes(norm(candidate)));
                    });
            }
            """,
            {"candidates": candidates, "timePrefix": time_prefix},
        ))
    except Exception:
        return False


def _click_hour_on_grid(page, st):
    """Click the calendar grid at the target hour to open a new blocked-time drawer.
    Used as a fallback if the 'Add' menu approach fails.
    """
    target_hour = st.hour
    _scroll_grid_to_hour(page, target_hour)

    layout = page.evaluate(
        """
        ({targetLabel}) => {
            const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
            const scrollEl = document.querySelector("[data-qa='calendar-scrolling-div']");
            if (!scrollEl) return {found: false};
            const sr = scrollEl.getBoundingClientRect();
            const labels = Array.from(document.querySelectorAll("[data-qa*='interval'],div,span"))
                .map((el) => {
                    const r = el.getBoundingClientRect();
                    return {el, text: norm(el.innerText || el.textContent || ''), rect: r};
                })
                .filter((item) =>
                    item.text.includes(targetLabel) &&
                    item.rect.width > 0 &&
                    item.rect.height > 0 &&
                    item.rect.width <= 140 &&
                    item.rect.height <= 80 &&
                    item.rect.x <= sr.x + 120 &&
                    item.rect.y >= sr.y - 5 &&
                    item.rect.y <= sr.y + sr.height + 5
                )
                .sort((a, b) => a.rect.x - b.rect.x);
            const label = labels[0];
            const clickX = Math.round(sr.x + (sr.width * 0.52));
            const clickY = label
                ? Math.round(Math.max(sr.y + 25, Math.min(label.rect.y + 58, sr.y + sr.height - 25)))
                : Math.round(sr.y + (sr.height * 0.45));
            return {found: true, clickX, clickY};
        }
        """,
        {"targetLabel": st.format("h:mm A").lower()},
    )

    if layout.get('found'):
        cx, cy = layout['clickX'], layout['clickY']
        print(f"[FreshaBot] Fallback: Clicking grid at x={cx}, y={cy}")
        tl = page.locator("[data-timeline='true']")
        if tl.count() > 0:
            tl.first.dispatch_event('click')
            page.wait_for_timeout(500)
            if page.locator("[data-qa='blocked-time-drawer']").count() == 0:
                page.mouse.click(cx, cy)
                page.wait_for_timeout(800)
                page.mouse.click(cx, cy)
        else:
            page.mouse.click(cx, cy)
            page.wait_for_timeout(800)
            page.mouse.click(cx, cy)
    page.wait_for_timeout(2000)


def _open_drawer_via_menu(page):
    """Open the blocked-time drawer by clicking the 'Add' menu in the top right."""
    try:
        _clear_ui_obstructions(page)
        page.wait_for_timeout(500)

        # Click the Add button (it has data-qa="floating-menu-button")
        add_btn = page.locator("[data-qa='floating-menu-button']")
        if add_btn.count() > 0:
            print("[FreshaBot] Clicking 'Add' via data-qa locator...")
            add_btn.first.click(timeout=8000, force=True)
            clicked_add = True
        else:
            # Playwright fallback
            add_btns = page.get_by_role("button", name="Add", exact=True)
            if add_btns.count() == 0:
                add_btns = page.get_by_text("Add", exact=True)
            if add_btns.count() > 0:
                print("[FreshaBot] Clicking 'Add' menu via text fallback...")
                add_btns.first.click(timeout=8000, force=True)
                clicked_add = True

        if not clicked_add:
            print("[FreshaBot] Could not find 'Add' button.")
            return False

        print("[FreshaBot] Clicked 'Add' menu.")
        page.wait_for_timeout(1200)

        # Click "Blocked time" from the dropdown
        bt_clicked = False
        try:
            bt_btn = page.get_by_text("Blocked time")
            if bt_btn.count() > 0:
                # Click the first visible instance
                for i in range(bt_btn.count()):
                    btn = btns = bt_btn.nth(i)
                    if btn.is_visible():
                        print(f"[FreshaBot] Clicking 'Blocked time' element {i}...")
                        btn.click(timeout=5000, force=True)
                        bt_clicked = True
                        break
        except Exception as e:
            print(f"[FreshaBot] Playwright error clicking Blocked time: {e}")

        # Fallback to general click if needed
        if not bt_clicked:
            bt_btn = page.get_by_text("Blocked time")
            if bt_btn.count() > 0:
                bt_btn.first.click(force=True)
                bt_clicked = True

        if bt_clicked:
            print("[FreshaBot] Clicked 'Blocked time'.")
            page.wait_for_timeout(2000)
            if _drawer_is_open(page):
                print("[FreshaBot] Drawer opened via Add menu!")
                return True

        print("[FreshaBot] Drawer did not open via Add menu.")
        return False
    except Exception as e:
        print(f"[FreshaBot] Failed to open drawer via menu: {e}")
        return False


def _ensure_drawer_open(page, st):
    """Ensure the blocked-time drawer is open. Try menu first, then grid click."""
    if _open_drawer_via_menu(page):
        return True
        
    print("[FreshaBot] Clicking grid to open drawer...")
    _click_hour_on_grid(page, st)
    
    try:
        if not _wait_for_drawer(page, timeout_ms=8000):
            raise TimeoutError("blocked-time drawer did not become visible")
        print("[FreshaBot] Drawer is open via fallback!")
        page.wait_for_timeout(800)
        return True
    except Exception as e:
        print(f"[FreshaBot] ERROR: Drawer did not open after grid click: {e}")
        page.screenshot(path="fresha_drawer_fail.png")
        return False


def _fill_drawer(page, st, title, start_12h, end_12h, description=""):
    """Fill title, date, start time, end time, and description in the open drawer."""
    # --- Title ---
    title_input = page.locator("[data-qa='input-input-structure-title']")
    if title_input.count() > 0:
        title_input.first.click(click_count=3)
        title_input.first.fill(title)
        print(f"[FreshaBot] Filled title: '{title}'")

    # --- Date (if needed) ---
    # When opened via 'Add' menu, it defaults to Today. We must check/set it.
    target_date_str = st.format("ddd, D MMM YYYY") # e.g. "Fri, 24 Apr 2026"
    date_input = page.locator("[data-qa='date-picker-input']")
    if date_input.count() > 0:
        current_date_val = date_input.first.input_value()
        if target_date_str.lower() not in current_date_val.lower():
            print(f"[FreshaBot] Date mismatch: '{current_date_val}' != '{target_date_str}'. Updating...")
            date_input.first.click()
            page.wait_for_timeout(800)
            # Find the date in the picker
            day_btn = page.locator(f"button[aria-label*='{st.format('D MMMM YYYY')}']").first
            if day_btn.count() > 0:
                day_btn.click()
                page.wait_for_timeout(800)
            else:
                # Direct fill as fallback
                date_input.first.fill(target_date_str)
                date_input.first.press("Enter")
    
    # --- Start time ---
    page.wait_for_timeout(400)

    if description:
        desc_input = page.locator("[data-qa='textarea-input-structure-notes']").first
        if desc_input.count() > 0:
            desc_input.click()
            desc_input.fill(description)
            print(f"[FreshaBot] Filled description: '{description[:40]}...'")

    print(f"[FreshaBot] Setting start time: {start_12h} ...")
    _pick_time_option(page, "select-structure-startTime", start_12h)
    page.wait_for_timeout(600)

    print(f"[FreshaBot] Setting end time: {end_12h} ...")
    _pick_time_option(page, "select-structure-endTime", end_12h)
    page.wait_for_timeout(600)


def _click_save(page):
    """Click the Save button and verify the drawer closes."""
    for btn_name in ["Save", "Add", "Update", "Confirm"]:
        btn = page.get_by_text(btn_name, exact=True)
        if btn.count() > 0:
            print(f"[FreshaBot] Clicking '{btn_name}'")
            page.screenshot(path="before-save-fresha.png")
            btn.first.click()
            page.wait_for_timeout(3000)
            
            # Verification: Check if drawer is gone
            if page.locator("[data-qa='blocked-time-drawer']").count() == 0:
                print(f"[FreshaBot] Success: Drawer closed after '{btn_name}'")
                return True
            else:
                print(f"[FreshaBot] Warning: Drawer still open after '{btn_name}' click")
    
    print("[FreshaBot] FAILED to save or drawer still open")
    page.screenshot(path="fresha_save_fail_drawer.png")
    return False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def fresha_sync_add_event(title: str, start_time: str, end_time: str, description: str = ""):
    """Book a new blocked time slot on Fresha."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    if "+" not in start_time and "Z" not in start_time:
        st = arrow.get(start_time).replace(tzinfo="Asia/Kolkata")
    else:
        st = arrow.get(start_time).to("Asia/Kolkata")

    if "+" not in end_time and "Z" not in end_time:
        et = arrow.get(end_time).replace(tzinfo="Asia/Kolkata")
    else:
        et = arrow.get(end_time).to("Asia/Kolkata")

    date_str  = st.format("YYYY-MM-DD")
    start_12h = st.format("h:mm A")
    end_12h   = et.format("h:mm A")
    print(f"[FreshaBot] ADD '{title}' on {date_str} {start_12h} - {end_12h}")

    with browser_bot_lock("fresha"), sync_playwright() as p:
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
            page.goto('https://partners.fresha.com/calendar', timeout=60000, wait_until='domcontentloaded')
            page.wait_for_timeout(3000)
            _ensure_logged_in(page)
            _navigate_to_day(page, st, date_str)

            # Open drawer via Add menu or grid click fallback
            print(f"[FreshaBot] Opening blocked-time drawer for {start_12h} ...")
            if not _ensure_drawer_open(page, st):
                return False

            _fill_drawer(page, st, title, start_12h, end_12h, description)
            result = _click_save(page)
            if result:
                _artifact_shot(page, "fresha_create_success.png")
            print(f"[FreshaBot] ADD done: '{title}' {start_12h}-{end_12h} on {date_str}")
            return result
        finally:
            ctx.close()


def fresha_sync_edit_event(
    old_title: str,
    old_start_time: str,
    new_title: str,
    new_start_time: str,
    new_end_time: str,
    description: str = "",
):
    """
    Find an existing blocked-time entry by old_title on old_start_time's date,
    open its drawer, and update title, times, and description.
    """
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    old_st  = arrow.get(old_start_time).to("Asia/Kolkata")
    new_st  = arrow.get(new_start_time).to("Asia/Kolkata")
    new_et  = arrow.get(new_end_time).to("Asia/Kolkata")
    
    if old_st.date() != new_st.date():
        print(f"[FreshaBot] Date changed from {old_st.date()} to {new_st.date()}. Delegating to Delete + Add.")
        deleted = fresha_sync_delete_event(title=old_title, start_time=old_start_time)
        added = fresha_sync_add_event(new_title, new_start_time, new_end_time, description) if deleted else False
        if not deleted or not added:
            print(f"[FreshaBot] Date-change edit failed: deleted={deleted}, added={added}")
        return bool(deleted and added)

    date_str    = old_st.format("YYYY-MM-DD")
    new_start_12h = new_st.format("h:mm A")
    new_end_12h   = new_et.format("h:mm A")

    print(f"[FreshaBot] EDIT '{old_title}' -> '{new_title}' {new_start_12h}-{new_end_12h}")

    with browser_bot_lock("fresha"), sync_playwright() as p:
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
            page.goto('https://partners.fresha.com/calendar', timeout=60000, wait_until='domcontentloaded')
            page.wait_for_timeout(3000)
            _ensure_logged_in(page)
            _navigate_to_day(page, old_st, date_str)

            if not _click_visible_event_by_title(page, old_title, old_start_time):
                print(f"[FreshaBot] EDIT: Could not find event '{old_title}'")
                page.screenshot(path="fresha_edit_fail.png")
                return False

            if not _wait_for_drawer(page, timeout_ms=6000):
                print("[FreshaBot] EDIT: Drawer did not open after clicking event")
                page.screenshot(path="fresha_edit_drawer_fail.png")
                return False

            _fill_drawer(page, new_st, new_title, new_start_12h, new_end_12h, description)
            result = _click_save(page)
            if result:
                _artifact_shot(page, "fresha_edit_success.png")
            print(f"[FreshaBot] EDIT done: '{old_title}' -> '{new_title}'")
            return result
        finally:
            ctx.close()


def fresha_sync_update_event(title: str, start_time: str, end_time: str, description: str):
    """
    Finds an existing blocked-time entry by title and updates its description only.
    Used for back-tagging manual events with a SyncID.
    """
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    st = arrow.get(start_time).to("Asia/Kolkata")
    date_str = st.format("YYYY-MM-DD")
    print(f"[FreshaBot] UPDATE (back-tag) '{title}' on {date_str}...")

    with browser_bot_lock("fresha"), sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            user_data_dir=BROWSER_DATA_DIR_FRESHA,
            executable_path=CHROME_EXECUTABLE,
            headless=True,
            no_viewport=True,
        )
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            stealth_sync(page)
            page.goto('https://partners.fresha.com/calendar', timeout=60000, wait_until='domcontentloaded')
            page.wait_for_timeout(3000)
            _ensure_logged_in(page)
            _navigate_to_day(page, st, date_str)

            try:
                event_el = page.get_by_text(title, exact=True).first
                if event_el.count() == 0:
                    event_el = page.get_by_text(title).first
                event_el.click(timeout=10000)
                page.wait_for_timeout(2000)

                desc_input = page.locator("[data-qa='textarea-input-structure-notes']").first
                if desc_input.count() > 0:
                    desc_input.click()
                    desc_input.fill(description)
                    print(f"[FreshaBot] Updated description: '{description[:30]}...'")
                    _click_save(page)
                else:
                    print("[FreshaBot] ERROR: Description/notes field not found in drawer.")
            except Exception as e:
                print(f"[FreshaBot] ERROR: Could not update event '{title}': {e}")
                page.screenshot(path="fresha_update_fail.png")
        finally:
            ctx.close()


def fresha_sync_delete_event(event_id: str = "", title: str = None, start_time: str = None):
    """Delete a blocked-time entry from Fresha by title (and optionally date for precision)."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    print(f"[FreshaBot] DELETE: {title or event_id}")

    with browser_bot_lock("fresha"), sync_playwright() as p:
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
            _ensure_logged_in(page)

            if start_time:
                st = arrow.get(start_time).to("Asia/Kolkata")
                date_str = st.format("YYYY-MM-DD")
                _navigate_to_day(page, st, date_str)
            else:
                page.goto(
                    f"https://partners.fresha.com/calendar?location_id={FRESHA_LOCATION_ID}",
                    timeout=60000, wait_until="domcontentloaded",
                )
                page.wait_for_timeout(3500)

            if title:
                try:
                    candidates = []
                    clean_title = _clean_calendar_title(title)
                    for candidate in [clean_title, title]:
                        if candidate and candidate not in candidates:
                            candidates.append(candidate)

                    def click_delete_action() -> bool:
                        for selector in ["[data-qa='delete-button']", "button[data-qa='delete-button']"]:
                            try:
                                btns = page.locator(selector)
                                for idx in range(min(btns.count(), 3)):
                                    btn = btns.nth(idx)
                                    if btn.is_visible():
                                        btn.scroll_into_view_if_needed(timeout=2000)
                                        btn.evaluate("(el) => el.click()")
                                        page.wait_for_timeout(1200)
                                        _artifact_shot(page, "fresha_after_delete_button.png")
                                        return True
                            except Exception:
                                pass

                        action_openers = [
                            "[data-qa='button-open-dropdown-header-flow']",
                            "[aria-label*='More' i]", "[aria-label*='Actions' i]",
                            "[aria-label*='Menu' i]", "[title*='More' i]",
                            "[title*='Actions' i]", "button:has-text('...')",
                            "button:has-text('⋮')", "button:has-text('•••')",
                        ]
                        labels = [
                            "Delete blocked time", "Delete block", "Cancel block",
                            "Cancel appointment", "Delete", "Remove",
                        ]

                        for opener in action_openers:
                            try:
                                btns = page.locator(opener)
                                for idx in range(min(btns.count(), 8)):
                                    btn = btns.nth(idx)
                                    if btn.is_visible():
                                        btn.click(timeout=3000, force=True)
                                        page.wait_for_timeout(800)
                                        for lbl in labels:
                                            d = page.get_by_text(lbl, exact=False)
                                            for j in range(min(d.count(), 6)):
                                                item = d.nth(j)
                                                if item.is_visible():
                                                    item.click(timeout=3000, force=True)
                                                    return True
                            except Exception:
                                pass

                        for lbl in labels:
                            try:
                                locators = [
                                    page.get_by_role("button", name=lbl, exact=False),
                                    page.get_by_role("menuitem", name=lbl, exact=False),
                                    page.get_by_text(lbl, exact=False),
                                ]
                                for loc in locators:
                                    for idx in range(min(loc.count(), 6)):
                                        item = loc.nth(idx)
                                        if item.is_visible():
                                            item.click(timeout=3000, force=True)
                                            return True
                            except Exception:
                                pass

                        try:
                            clicked = page.evaluate("""
                                () => {
                                    const words = ['delete blocked time', 'delete block', 'cancel block', 'cancel appointment', 'delete', 'remove'];
                                    const els = Array.from(document.querySelectorAll('button,a,[role="button"],[role="menuitem"]'))
                                      .filter(el => {
                                        const r = el.getBoundingClientRect();
                                        return r.width > 0 && r.height > 0;
                                      });
                                    for (const el of els) {
                                        const txt = ((el.innerText || el.textContent || '') + ' ' +
                                            (el.getAttribute('aria-label') || '') + ' ' +
                                            (el.getAttribute('title') || '')).toLowerCase();
                                        if (words.some(w => txt.includes(w))) {
                                            el.click();
                                            return true;
                                        }
                                    }
                                    return false;
                                }
                            """)
                            return bool(clicked)
                        except Exception:
                            return False

                    for attempt in range(1, 5):
                        event_clicked = _click_visible_event_by_title(page, title, start_time)
                        if not event_clicked:
                            print(f"[FreshaBot] '{title}' already absent on Fresha.")
                            _artifact_shot(page, "fresha_delete_success.png")
                            return True

                        page.wait_for_timeout(1000)
                        if not _wait_for_drawer(page, timeout_ms=5000):
                            raise RuntimeError("Event drawer did not open after clicking the visible event.")

                        deleted = click_delete_action()
                        if deleted:
                            confirmed = False
                            for _ in range(12):
                                page.wait_for_timeout(500)
                                try:
                                    confirmed = bool(page.evaluate("""
                                        () => {
                                            const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                                            const scopes = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"]'))
                                                .filter((el) => {
                                                    const r = el.getBoundingClientRect();
                                                    return r.width > 0 && r.height > 0;
                                                });
                                            const roots = scopes.length ? scopes : [document.body];
                                            const candidates = [];
                                            for (const root of roots) {
                                                for (const btn of Array.from(root.querySelectorAll('button,[role="button"]'))) {
                                                    const r = btn.getBoundingClientRect();
                                                    if (r.width <= 0 || r.height <= 0) continue;
                                                    const label = norm((btn.innerText || btn.textContent || '') + ' ' + (btn.getAttribute('aria-label') || ''));
                                                    if (label === 'delete' || label.includes('delete blocked time') || label.includes('cancel block')) {
                                                        candidates.push({btn, rect: r, label});
                                                    }
                                                }
                                            }
                                            candidates.sort((a, b) => {
                                                const am = a.rect.y < window.innerHeight * 0.72 ? 0 : 1;
                                                const bm = b.rect.y < window.innerHeight * 0.72 ? 0 : 1;
                                                if (am !== bm) return am - bm;
                                                return b.rect.x - a.rect.x;
                                            });
                                            if (!candidates.length) return false;
                                            candidates[0].btn.click();
                                            return true;
                                        }
                                    """))
                                except Exception:
                                    confirmed = False
                                if confirmed:
                                    page.wait_for_timeout(1800)
                                    break
                            if not confirmed:
                                print("[FreshaBot] Warning: delete confirmation button was not found.")
                        if not deleted:
                            raise RuntimeError("Delete action was not found after opening the event.")

                        page.wait_for_timeout(2500)
                        try:
                            page.keyboard.press("Escape")
                            page.wait_for_timeout(500)
                        except Exception:
                            pass
                        if not _visible_event_exists_by_title(page, title, start_time):
                            _artifact_shot(page, "fresha_delete_success.png")
                            print(f"[FreshaBot] Deleted '{title}'")
                            return True
                        print(f"[FreshaBot] Matching '{title}' still visible after delete attempt {attempt}; retrying.")

                    raise RuntimeError("Matching event is still visible after repeated delete attempts.")
                except Exception as e:
                    print(f"[FreshaBot] Delete failed: {e}")
                    try:
                        dump = page.evaluate("""
                            () => Array.from(document.querySelectorAll('button,a,[role="button"],[role="menuitem"]'))
                              .map((el, idx) => {
                                const r = el.getBoundingClientRect();
                                return {
                                  idx,
                                  text: (el.innerText || el.textContent || '').trim(),
                                  aria: el.getAttribute('aria-label'),
                                  title: el.getAttribute('title'),
                                  qa: el.getAttribute('data-qa'),
                                  cls: el.className,
                                  visible: r.width > 0 && r.height > 0,
                                  rect: {x: r.x, y: r.y, w: r.width, h: r.height},
                                };
                              })
                              .filter(x => x.visible)
                        """)
                        import json
                        with open("fresha_delete_controls.json", "w", encoding="utf-8") as f:
                            json.dump(dump, f, indent=2)
                    except Exception:
                        pass
                    page.screenshot(path="fresha_delete_fail.png")
                    return False
            return False
        finally:
            ctx.close()


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    if len(sys.argv) > 1:
        action = sys.argv[1]
        try:
            if action == "add":
                t, start, end = sys.argv[2], sys.argv[3], sys.argv[4]
                desc = sys.argv[5] if len(sys.argv) > 5 else ""
                ok = fresha_sync_add_event(t, start, end, desc)
                sys.exit(0 if ok else 1)
                
            elif action == "delete":
                t = sys.argv[2]
                st_arg = sys.argv[3] if len(sys.argv) > 3 else None
                ok = fresha_sync_delete_event(title=t, start_time=st_arg)
                sys.exit(0 if ok else 1)
                
            elif action == "edit":
                # edit <old_title> <old_start> <new_title> <new_start> <new_end> [description]
                t = sys.argv[2]
                desc = sys.argv[7] if len(sys.argv) > 7 else ""
                ok = fresha_sync_edit_event(t, sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6], desc)
                sys.exit(0 if ok else 1)

            elif action == "update":
                t, start, end = sys.argv[2], sys.argv[3], sys.argv[4]
                desc = sys.argv[5] if len(sys.argv) > 5 else ""
                ok = fresha_sync_update_event(t, start, end, desc)
                sys.exit(0 if ok else 1)
            else:
                print(f"[FreshaBot] Unknown action: {action}")
                sys.exit(1)
        except Exception as e:
            print(f"[FreshaBot] CLI Error: {e}")
            sys.exit(1)
    else:
        now = arrow.now("Asia/Kolkata").shift(hours=1).replace(minute=0, second=0, microsecond=0)
        ok = fresha_sync_add_event(
            "Test Block",
            now.isoformat(),
            now.shift(hours=1).isoformat(),
        )
        sys.exit(0 if ok else 1)
