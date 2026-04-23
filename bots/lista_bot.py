"""
Schedulista Bot — navigates to /calendar/new, fills the appointment form, and saves.
Supports: add, delete, update (back-tag notes), edit (change title/time/notes).
"""
import sys
import asyncio
import re
import os
import arrow
from playwright.sync_api import sync_playwright
from playwright_stealth import stealth_sync
from config import CHROME_EXECUTABLE, BROWSER_DATA_DIR_SCHEDULISTA, SCHEDULISTA_EMAIL, SCHEDULISTA_PASS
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


def _event_time_prefix(start_time: str = None) -> str | None:
    if not start_time:
        return None
    try:
        return arrow.get(start_time).to("Asia/Kolkata").format("h:mm").lower()
    except Exception:
        return None


def _visible_event_rect(page, title: str, start_time: str = None):
    needle = _clean_calendar_title(title).lower()
    time_prefix = _event_time_prefix(start_time)
    return page.evaluate(
        """
        ({needle, timePrefix}) => {
            const els = Array.from(document.querySelectorAll('div,span,a,td'))
              .map(el => {
                const r = el.getBoundingClientRect();
                const txt = (el.innerText || el.textContent || '').trim();
                return {el, txt, r};
              })
              .filter(({txt, r}) => {
                const lower = txt.toLowerCase();
                if (!txt || !lower.includes(needle)) return false;
                if (timePrefix) {
                    const compact = lower.replace(/\\s+/g, ' ').trim();
                    const startsAtTime = compact.startsWith(timePrefix) ||
                        lower.split(/\\n+/).some(line => line.trim().startsWith(timePrefix));
                    if (!startsAtTime) return false;
                }
                if (txt.includes('"allDay"') || txt.includes('"title"')) return false;
                if (r.width <= 15 || r.height <= 10) return false;
                if (r.x < 250 || r.y < 250) return false;
                return true;
              })
              .sort((a, b) => (a.r.width * a.r.height) - (b.r.width * b.r.height));
            if (!els.length) return null;
            const r = els[0].r;
            return {
                x: Math.round(r.x + Math.min(Math.max(r.width / 2, 8), r.width - 8)),
                y: Math.round(r.y + Math.min(Math.max(r.height / 2, 8), r.height - 8)),
                left: Math.round(r.x),
                top: Math.round(r.y),
                width: Math.round(r.width),
                height: Math.round(r.height),
                text: els[0].txt,
            };
        }
        """,
        {"needle": needle, "timePrefix": time_prefix},
    )


def _visible_event_exists_by_title(page, title: str, start_time: str = None) -> bool:
    try:
        return bool(_visible_event_rect(page, title, start_time))
    except Exception:
        return False


def _wait_for_event_absent(page, title: str, start_time: str = None, timeout_ms: int = 30000) -> bool:
    deadline = arrow.now().float_timestamp + (timeout_ms / 1000)
    while arrow.now().float_timestamp < deadline:
        if not _visible_event_exists_by_title(page, title, start_time):
            return True
        page.wait_for_timeout(1000)
    return not _visible_event_exists_by_title(page, title, start_time)


def _click_visible_event_by_title(page, title: str, timeout_ms: int = 10000, start_time: str = None) -> bool:
    """Click a visible appointment block instead of hidden JSON/text cache nodes."""
    deadline = arrow.now().float_timestamp + (timeout_ms / 1000)
    while arrow.now().float_timestamp < deadline:
        try:
            clean_title = _clean_calendar_title(title)
            time_prefix = _event_time_prefix(start_time)
            blocks = page.locator("a.fc-event").filter(has_text=clean_title)
            viewport = page.viewport_size or {"width": 1280, "height": 900}
            for idx in range(blocks.count()):
                block = blocks.nth(idx)
                text = block.inner_text(timeout=1000).replace("\n", " ").strip().lower()
                if time_prefix and time_prefix not in text:
                    continue
                box = block.bounding_box()
                if not box:
                    continue
                if box["x"] + box["width"] < 0 or box["x"] > viewport["width"]:
                    continue
                if box["y"] + box["height"] < 0 or box["y"] > viewport["height"]:
                    continue
                print(f"[ListaBot] Clicking visible event block: {text[:80]}")
                block.click(force=True, position={"x": min(10, max(1, box["width"] - 2)), "y": min(10, max(1, box["height"] - 2))})
                page.wait_for_timeout(900)
                if page.locator(".ui-dialog:visible").count() > 0:
                    return True

            rect = _visible_event_rect(page, title, start_time)
            if rect:
                print(f"[ListaBot] Clicking visible event block: {rect.get('text')[:80]}")
                points = [
                    (rect["x"], rect["y"]),
                    (rect.get("left", rect["x"]) + 24, rect.get("top", rect["y"]) + 18),
                    (rect.get("left", rect["x"]) + min(120, max(24, rect.get("width", 120) - 24)), rect.get("top", rect["y"]) + 18),
                ]
                for x, y in points:
                    page.mouse.click(x, y)
                    page.wait_for_timeout(700)
                    if page.locator(".ui-dialog:visible").count() > 0:
                        return True
                    page.mouse.dblclick(x, y)
                    page.wait_for_timeout(900)
                    if page.locator(".ui-dialog:visible").count() > 0:
                        return True
                print("[ListaBot] Event block did not open a dialog after click attempts.")
                return False
        except Exception:
            pass
        page.wait_for_timeout(500)
    return False


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _ensure_logged_in(page):
    """Navigate to Schedulista and log in if the sign-in page is shown."""
    page.goto("https://www.schedulista.com/users/sign_in", timeout=60000, wait_until="domcontentloaded")
    page.wait_for_timeout(3000)
    if "sign_in" in page.url or page.locator("input#user_email").count() > 0:
        print("[ListaBot] Login page detected. Entering credentials...")
        page.locator("input#user_email").fill(SCHEDULISTA_EMAIL)
        page.locator("input#user_password").fill(SCHEDULISTA_PASS)
        page.locator("input#user_submit").click()
        page.wait_for_timeout(4000)


def _active_dialog(page):
    """Return the most recently visible appointment dialog."""
    dialogs = page.locator(".ui-dialog:visible")
    count = dialogs.count()
    if count == 0:
        raise RuntimeError("No visible Schedulista dialog found")
    return dialogs.nth(count - 1)


def _active_form(page):
    """Return the visible dialog content that owns the active appointment fields."""
    dialog = _active_dialog(page)
    contents = dialog.locator(".ui-dialog-content:visible")
    if contents.count() > 0:
        return contents.nth(contents.count() - 1)
    return dialog


def _confirmation_dialog(page):
    """Return the topmost create/reschedule/cancel confirmation popup when it appears."""
    try:
        change_dialog = page.locator("#change-confirmation-dialog:visible")
        if change_dialog.count() > 0:
            return change_dialog.first
    except Exception:
        pass

    markers = [
        "Create Appointment",
        "Reschedule Appointment",
        "Cancel Appointment",
        "Rescheduling",
        "Cancelling",
    ]
    dialogs = page.locator(".ui-dialog:visible")
    for idx in range(dialogs.count() - 1, -1, -1):
        dialog = dialogs.nth(idx)
        try:
            text = dialog.inner_text(timeout=1000)
            lower = text.lower()
            is_appointment_form = "edit appointment" in lower or "new appointment" in lower
            is_confirmation = (
                "reschedule appointment" in lower
                or "create appointment" in lower
                or "rescheduling" in lower
                or "cancelling" in lower
                or ("cancel appointment" in lower and not is_appointment_form)
            )
            if is_confirmation:
                return dialog
        except Exception:
            pass
    return None


def _confirmation_save_button(page):
    """Return the Save button for the active confirmation step."""
    confirm_dialog = _confirmation_dialog(page)
    if not confirm_dialog:
        return None

    confirm_btn = confirm_dialog.locator("button.green-button")
    if confirm_btn.count() > 0:
        return confirm_btn.first
    confirm_btn = confirm_dialog.get_by_role("button", name="Save")
    if confirm_btn.count() > 0:
        return confirm_btn.first
    return None


def _confirmation_visible(page) -> bool:
    try:
        return bool(page.evaluate(
            """
            () => {
                const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                const visible = (el) => {
                    if (!el) return false;
                    const style = window.getComputedStyle(el);
                    const rect = el.getBoundingClientRect();
                    return style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0;
                };
                const explicit = document.querySelector('#change-confirmation-dialog');
                if (visible(explicit)) return true;
                return Array.from(document.querySelectorAll('.ui-dialog, [role="dialog"]')).some((el) => {
                    if (!visible(el)) return false;
                    const text = norm(el.innerText || el.textContent || '');
                    const isForm = text.includes('edit appointment') || text.includes('new appointment');
                    return (
                        text.includes('reschedule appointment') ||
                        text.includes('create appointment') ||
                        text.includes('rescheduling') ||
                        text.includes('cancelling') ||
                        (text.includes('cancel appointment') && !isForm)
                    );
                });
            }
            """
        ))
    except Exception:
        return False


def _click_change_confirmation_save(page) -> bool:
    """Click the Save button in Schedulista's create/reschedule/cancel confirmation modal."""
    try:
        target = page.evaluate(
            """
            () => {
                const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                const visible = (el) => {
                    if (!el) return false;
                    const style = window.getComputedStyle(el);
                    const rect = el.getBoundingClientRect();
                    return (
                        style.visibility !== 'hidden' &&
                        style.display !== 'none' &&
                        rect.width > 0 &&
                        rect.height > 0
                    );
                };
                const dialogRoots = [];
                const explicit = document.querySelector('#change-confirmation-dialog');
                if (visible(explicit)) dialogRoots.push(explicit.closest('.ui-dialog') || explicit);

                for (const el of Array.from(document.querySelectorAll('.ui-dialog, [role="dialog"]'))) {
                    if (!visible(el)) continue;
                    const text = norm(el.innerText || el.textContent || '');
                    const isForm = text.includes('edit appointment') || text.includes('new appointment');
                    if (
                        text.includes('reschedule appointment') ||
                        text.includes('create appointment') ||
                        text.includes('cancel appointment') ||
                        text.includes('rescheduling') ||
                        text.includes('cancelling')
                    ) {
                        if (!isForm || text.includes('reschedule appointment') || text.includes('create appointment') || text.includes('rescheduling') || text.includes('cancelling')) {
                            dialogRoots.push(el);
                        }
                    }
                }

                const uniqueRoots = Array.from(new Set(dialogRoots))
                    .sort((a, b) => {
                        const ar = a.getBoundingClientRect();
                        const br = b.getBoundingClientRect();
                        return (ar.width * ar.height) - (br.width * br.height);
                    });

                for (const root of uniqueRoots) {
                    const controls = Array.from(root.querySelectorAll('button,a,input,[role="button"],[onclick]'))
                        .map((el) => ({
                            el,
                            rect: el.getBoundingClientRect(),
                            label: norm(
                                (el.innerText || el.textContent || el.value || '') + ' ' +
                                (el.getAttribute('aria-label') || '') + ' ' +
                                (el.getAttribute('title') || '')
                            ),
                            cls: norm(el.className || ''),
                        }))
                        .filter((item) =>
                            item.rect.width > 0 &&
                            item.rect.height > 0 &&
                            (
                                item.label === 'save' ||
                                item.label.includes(' save') ||
                                item.label.includes('save ') ||
                                item.cls.includes('green-button')
                            ) &&
                            !item.label.includes('cancel')
                        );
                    if (!controls.length) continue;
                    controls.sort((a, b) => {
                        const agreen = a.cls.includes('green-button') ? 0 : 1;
                        const bgreen = b.cls.includes('green-button') ? 0 : 1;
                        if (agreen !== bgreen) return agreen - bgreen;
                        return b.rect.top - a.rect.top;
                    });
                    const item = controls[0];
                    return {
                        x: Math.round(item.rect.left + item.rect.width / 2),
                        y: Math.round(item.rect.top + item.rect.height / 2),
                        label: item.label,
                        cls: item.cls,
                    };
                }
                return null;
            }
            """
        )
        if not target:
            return False
        print(
            "[ListaBot] Clicking confirmation Save at "
            f"({target.get('x')}, {target.get('y')}) label='{target.get('label')}'"
        )
        page.mouse.click(target["x"], target["y"])
        page.wait_for_timeout(1000)
        return True
    except Exception as e:
        print(f"[ListaBot] Confirmation Save click failed: {e}")
        return False


def _click_active_appointment_save(page) -> bool:
    """Click Save on the visible New/Edit Appointment form, excluding confirmation popups."""
    try:
        target = page.evaluate(
            """
            () => {
                const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                const visible = (el) => {
                    if (!el) return false;
                    const style = window.getComputedStyle(el);
                    const rect = el.getBoundingClientRect();
                    return style.visibility !== 'hidden' && style.display !== 'none' && rect.width > 0 && rect.height > 0;
                };
                const forms = Array.from(document.querySelectorAll('.ui-dialog, [role="dialog"]'))
                    .filter(visible)
                    .map((el) => {
                        const rect = el.getBoundingClientRect();
                        return {el, rect, text: norm(el.innerText || el.textContent || '')};
                    })
                    .filter((item) =>
                        item.text.includes('edit appointment') ||
                        item.text.includes('new appointment')
                    )
                    .sort((a, b) => (b.rect.width * b.rect.height) - (a.rect.width * a.rect.height));
                if (!forms.length) return null;
                const controls = Array.from(forms[0].el.querySelectorAll('button,a,input,[role="button"],[onclick]'))
                    .map((el) => ({
                        el,
                        rect: el.getBoundingClientRect(),
                        label: norm(
                            (el.innerText || el.textContent || el.value || '') + ' ' +
                            (el.getAttribute('aria-label') || '') + ' ' +
                            (el.getAttribute('title') || '')
                        ),
                        cls: norm(el.className || ''),
                    }))
                    .filter((item) =>
                        item.rect.width > 0 &&
                        item.rect.height > 0 &&
                        (
                            item.label === 'save' ||
                            item.label.includes(' save') ||
                            item.label.includes('save ') ||
                            item.cls.includes('green-button')
                        ) &&
                        !item.label.includes('cancel')
                    )
                    .sort((a, b) => b.rect.top - a.rect.top);
                if (!controls.length) return null;
                const item = controls[0];
                return {
                    x: Math.round(item.rect.left + item.rect.width / 2),
                    y: Math.round(item.rect.top + item.rect.height / 2),
                    label: item.label,
                    cls: item.cls,
                };
            }
            """
        )
        if not target:
            return False
        print(
            "[ListaBot] Clicking appointment form Save at "
            f"({target.get('x')}, {target.get('y')}) label='{target.get('label')}'"
        )
        page.mouse.click(target["x"], target["y"])
        page.wait_for_timeout(1500)
        return True
    except Exception as e:
        print(f"[ListaBot] Appointment Save click failed: {e}")
        return False


def _dump_confirmation_debug(page, filename: str):
    try:
        os.makedirs(ARTIFACT_DIR, exist_ok=True)
        data = page.evaluate(
            """
            () => {
                const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim();
                const visible = (el) => {
                    const style = window.getComputedStyle(el);
                    const r = el.getBoundingClientRect();
                    return style.visibility !== 'hidden' && style.display !== 'none' && r.width > 0 && r.height > 0;
                };
                return Array.from(document.querySelectorAll('.ui-dialog, [role="dialog"], #change-confirmation-dialog'))
                    .filter(visible)
                    .map((el, idx) => {
                        const r = el.getBoundingClientRect();
                        return {
                            idx,
                            id: el.id || '',
                            className: String(el.className || ''),
                            rect: {x: r.x, y: r.y, width: r.width, height: r.height},
                            text: norm(el.innerText || el.textContent || '').slice(0, 800),
                            controls: Array.from(el.querySelectorAll('button,a,input,[role="button"],[onclick]'))
                                .filter(visible)
                                .map((btn, btnIdx) => {
                                    const br = btn.getBoundingClientRect();
                                    return {
                                        btnIdx,
                                        tag: btn.tagName,
                                        text: norm(btn.innerText || btn.textContent || btn.value || ''),
                                        aria: btn.getAttribute('aria-label') || '',
                                        title: btn.getAttribute('title') || '',
                                        className: String(btn.className || ''),
                                        disabled: Boolean(btn.disabled),
                                        rect: {x: br.x, y: br.y, width: br.width, height: br.height},
                                    };
                                }),
                        };
                    });
            }
            """
        )
        import json
        with open(os.path.join(ARTIFACT_DIR, filename), "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
    except Exception:
        pass


def _click_button_robust(locator, label: str):
    """Try normal click first, then DOM click fallback."""
    btn = locator.first
    try:
        btn.click(force=True)
        return True
    except Exception as e:
        print(f"[ListaBot] Standard click failed for {label}: {e}")
    try:
        handle = btn.element_handle()
        if handle:
            handle.evaluate(
                """el => {
                    el.scrollIntoView({ block: 'center' });
                    el.dispatchEvent(new MouseEvent('mousedown', { bubbles: true }));
                    el.dispatchEvent(new MouseEvent('mouseup', { bubbles: true }));
                    el.click();
                }"""
            )
            print(f"[ListaBot] JS-clicked {label}")
            return True
    except Exception as e:
        print(f"[ListaBot] JS click failed for {label}: {e}")
    return False


def _navigate_calendar_to_date(page, target_st):
    """Navigate the Schedulista full calendar UI to the target date using the mini-calendar."""
    try:
        target_my = target_st.format("MMMM YYYY")
        for _ in range(12):
            title_el = page.locator(".ui-datepicker-title").first
            if title_el.count() == 0:
                break
            
            current_title = title_el.inner_text().strip()
            current_title = current_title.replace('\xa0', ' ')
            
            if target_my in current_title or current_title == target_my:
                break
                
            curr_st = arrow.get(current_title, "MMMM YYYY")
            if (target_st.year, target_st.month) > (curr_st.year, curr_st.month):
                page.locator(".ui-datepicker-next").first.click()
            elif (target_st.year, target_st.month) < (curr_st.year, curr_st.month):
                page.locator(".ui-datepicker-prev").first.click()
            page.wait_for_timeout(1000)
            
        # Only click if it's NOT an "other-month" day
        day_link = page.locator(f".ui-datepicker-calendar td:not(.ui-datepicker-other-month) a:text-is('{target_st.day}')").first
        if day_link.count() > 0:
            day_link.click()
            page.wait_for_timeout(2000)
        else:
            print(f"[ListaBot] Warning: Could not find day {target_st.day} in currently visible month.")
    except Exception as e:
        print(f"[ListaBot] Error navigating mini-calendar: {e}")


def _fill_appointment_form(page, title, date_str, start_hhmm, end_hhmm, description=""):
    """
    Fill the appointment form following a strict UI-first flow.
    """
    target_dt = arrow.get(f"{date_str} {start_hhmm}", "YYYY-MM-DD HH:mm")
    end_dt = arrow.get(f"{date_str} {end_hhmm}", "YYYY-MM-DD HH:mm")
    if end_dt <= target_dt:
        end_dt = end_dt.shift(days=1)
    start_12h = target_dt.format("h:mm a")
    end_12h = end_dt.format("h:mm a")

    # --- Service ---
    try:
        form = _active_form(page)
        service_select = form.locator("select#service")
        service_select.wait_for(state="visible", timeout=10000)
        service_select.first.select_option(value="0") # Default to Personal
        print("[ListaBot] Selected service 'Personal'")
    except Exception as e:
        print(f"[ListaBot] Error selecting service: {e}")

    # --- Date (Mini Calendar Flow) ---
    print(f"[ListaBot] Selecting date {date_str} via mini-calendar...")
    try:
        form = _active_form(page)
        date_trigger = form.locator(".app-date, .editable-label").filter(has_text=str(arrow.now().year)).first
        if date_trigger.count() > 0:
            date_trigger.click()
            # Wait for the specific jQuery UI datepicker div to become visible
            page.wait_for_selector("#ui-datepicker-div:visible", timeout=5000)
            
            target_m = target_dt.month - 1
            target_y = target_dt.year
            target_d = target_dt.day
            target_month_iso = target_dt.format("YYYY-MM")
            
            # 2. Navigate month/year within the modal datepicker
            for _ in range(24): # Allow 2 years of navigation
                picker = page.locator("#ui-datepicker-div:visible")
                cur_month_txt = picker.locator(".ui-datepicker-month").first.inner_text().strip()
                cur_year_txt = picker.locator(".ui-datepicker-year").first.inner_text().strip()
                cur_dt = arrow.get(f"{cur_month_txt} {cur_year_txt}", "MMMM YYYY")
                
                if cur_dt.format("YYYY-MM") == target_month_iso:
                    # Found month, click the day inside the scoped picker
                    day_selector = f"td[data-month='{target_m}'][data-year='{target_y}'] a"
                    days = picker.locator(day_selector)
                    for i in range(days.count()):
                        if days.nth(i).inner_text().strip() == str(target_d):
                            days.nth(i).click()
                            print(f"[ListaBot] Clicked day {target_d} in scoped mini-calendar")
                            break
                    break
                elif cur_dt < target_dt:
                    picker.locator(".ui-datepicker-next").click()
                else:
                    picker.locator(".ui-datepicker-prev").click()
                page.wait_for_timeout(300)
        else:
            print("[ListaBot] Could not find date trigger element")
    except Exception as e:
        print(f"[ListaBot] Error navigating mini-calendar: {e}")

    try:
        form = _active_form(page)
        page.evaluate(
            """
            ({formEl, dateValue, dateLabel, startChooser, startIso, endIso, endLabel, durationValue}) => {
                const fire = (el) => {
                    if (!el) return;
                    el.dispatchEvent(new Event("input", { bubbles: true }));
                    el.dispatchEvent(new Event("change", { bubbles: true }));
                };

                const dateField = formEl.querySelector("input[name='date']");
                if (dateField) {
                    dateField.value = dateValue;
                    fire(dateField);
                }

                const dateText = formEl.querySelector(".app-date");
                if (dateText) {
                    dateText.textContent = dateLabel;
                }

                const chooser = formEl.querySelector("#start_time_chooser");
                if (chooser) {
                    chooser.value = startChooser;
                    fire(chooser);
                }

                const startHidden = formEl.querySelector("#start_time");
                if (startHidden) {
                    startHidden.value = startIso;
                    fire(startHidden);
                }

                const endHidden = formEl.querySelector("#end_time");
                if (endHidden) {
                    endHidden.value = endIso;
                    fire(endHidden);
                }

                const endLabelNode = formEl.querySelector("#endTimeLabel");
                if (endLabelNode) {
                    endLabelNode.textContent = endLabel;
                }

                const durationSelect = formEl.querySelector("select#duration");
                if (durationSelect) {
                    durationSelect.value = durationValue;
                    fire(durationSelect);
                }
            }
            """,
            {
                "formEl": form.element_handle(),
                "dateValue": target_dt.format("YYYYMMDD"),
                "dateLabel": target_dt.format("dddd, MMM D YYYY"),
                "startChooser": start_12h,
                "startIso": target_dt.format("YYYY-MM-DDTHH:mm:ss"),
                "endIso": end_dt.format("YYYY-MM-DDTHH:mm:ss"),
                "endLabel": end_12h,
                "durationValue": str(int((end_dt - target_dt).total_seconds() / 60)),
            },
        )
        print(
            f"[ListaBot] Synced hidden schedule fields: "
            f"{target_dt.format('YYYY-MM-DD HH:mm')} -> {end_dt.format('YYYY-MM-DD HH:mm')}"
        )
    except Exception as e:
        print(f"[ListaBot] Error syncing hidden schedule fields: {e}")

    # --- Time (using start_time_chooser) ---
    try:
        form = _active_form(page)
        chooser = form.locator("input#start_time_chooser").first
        if chooser.count() > 0:
            chooser.click()
            chooser.fill(start_12h)
            chooser.press("Enter")
            print(f"[ListaBot] Set start time to {start_12h} via chooser")
            page.wait_for_timeout(300)
    except Exception as e:
         print(f"[ListaBot] Error setting time via chooser: {e}")

    # --- Duration ---
    try:
        form = _active_form(page)
        s_time = arrow.get(start_hhmm, "HH:mm")
        e_time = arrow.get(end_hhmm, "HH:mm")
        diff_mins = int((e_time - s_time).total_seconds() / 60)
        if diff_mins <= 0: diff_mins = 60
        
        # Calculate label
        h = diff_mins // 60
        m = diff_mins % 60
        if h > 0:
            lbl = f"{h} hour" + ("s" if h > 1 else "")
            if m > 0: lbl += f" {m} minute" + ("s" if m > 1 else "")
        else:
            lbl = f"{m} minute" + ("s" if m > 1 else "")
        
        form.locator("select#duration").first.select_option(label=lbl)
        print(f"[ListaBot] Selected duration '{lbl}'")
    except Exception as e:
        print(f"[ListaBot] Error selecting duration: {e}")

    # --- Notes ---
    try:
        form = _active_form(page)
        notes_area = form.locator("textarea#appointment_notes").first
        if notes_area.count() > 0:
            notes_text = f"{title}\n\n{description}"
            notes_area.fill(notes_text)
            print("[ListaBot] Filled appointment notes")
    except Exception as e:
        print(f"[ListaBot] Error filling notes: {e}")


def _submit_form(page) -> bool:
    """Click the save button(s). Returns True on success."""
    def success_state() -> bool:
        try:
            created_toast = page.get_by_text("Appointment Created", exact=False)
            if created_toast.count() > 0 and created_toast.first.is_visible():
                print("[ListaBot] Success toast detected.")
                return True
        except Exception:
            pass

        try:
            if page.locator(".ui-dialog:visible").count() == 0 and "/calendar" in page.url:
                save_buttons = page.locator(".ui-dialog:visible").get_by_role("button", name="Save")
                if save_buttons.count() == 0:
                    print("[ListaBot] Confirmation dialog closed and calendar is visible.")
                    return True
        except Exception:
            pass

        return False

    try:
        def wait_for_success(timeout_ms: int = 15000) -> bool:
            deadline = page.evaluate("Date.now()") + timeout_ms
            while page.evaluate("Date.now()") < deadline:
                if success_state():
                    return True
                if page.locator(".ui-dialog:visible").count() == 0:
                    return True
                page.wait_for_timeout(500)
            return success_state()

        form = _active_dialog(page)
        save_btn = form.get_by_role("button", name="Save")
        if save_btn.count() > 0 and save_btn.first.is_visible():
            print("[ListaBot] Clicking first 'Save'...")
            page.screenshot(path="before-save-1.png")
            if not _click_button_robust(save_btn, "initial save"):
                return False
            page.wait_for_timeout(5000)

            for attempt in range(1, 8):
                if wait_for_success(1500):
                    print("[ListaBot] Save completed.")
                    return True

                if _confirmation_visible(page):
                    print(f"[ListaBot] Clicking confirmation Save (step {attempt})...")
                    page.screenshot(path=f"before-confirm-save-{attempt}.png")
                    if _click_change_confirmation_save(page):
                        page.wait_for_timeout(2500)
                        continue

                    confirm_btn = _confirmation_save_button(page)
                    if confirm_btn and confirm_btn.is_visible():
                        if _click_button_robust(confirm_btn, f"confirmation save {attempt}"):
                            page.wait_for_timeout(2500)
                            continue

                print(f"[ListaBot] Clicking appointment form Save (step {attempt})...")
                page.screenshot(path=f"before-form-save-{attempt}.png")
                if _click_active_appointment_save(page):
                    page.wait_for_timeout(3500)
                    continue

                final_dialogs = page.locator(".ui-dialog:visible")
                if final_dialogs.count() > 0:
                    final_btn = final_dialogs.nth(final_dialogs.count() - 1).get_by_role("button", name="Save")
                    if final_btn.count() > 0 and final_btn.first.is_visible():
                        if _click_button_robust(final_btn, f"final save retry {attempt}"):
                            page.wait_for_timeout(2500)
                            continue
                break

            result = (
                page.locator(".ui-dialog:visible").count() == 0
                or ("/calendar" in page.url and "/calendar/new" not in page.url)
                or success_state()
            )
            if not result:
                _dump_confirmation_debug(page, "schedulista_submit_failed_controls.json")
                page.screenshot(path="lista_submit_failed.png")
            return result
    except Exception as e:
        print(f"[ListaBot] Error during submission: {e}")
    
    return False


def _open_browser(p):
    """Launch a persistent Chromium context."""
    return p.chromium.launch_persistent_context(
        user_data_dir=BROWSER_DATA_DIR_SCHEDULISTA,
        executable_path=CHROME_EXECUTABLE,
        headless=True,
        no_viewport=True,
        args=["--disable-blink-features=AutomationControlled"],
    )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def lista_sync_add_event(title: str, start_time: str, end_time: str, description: str = ""):
    """Navigate to Schedulista New Appointment page and auto-fill the form."""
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

    date_str   = st.format("YYYY-MM-DD")
    start_hhmm = st.format("HH:mm")
    end_hhmm   = et.format("HH:mm")
    start_12h  = st.format("h:mm A")
    end_12h    = et.format("h:mm A")

    print(f"[ListaBot] ADD '{title}' on {date_str} {start_12h}-{end_12h}")

    with browser_bot_lock("schedulista"), sync_playwright() as p:
        ctx = _open_browser(p)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            stealth_sync(page)
            _ensure_logged_in(page)

            target_date_iso = st.format("YYYY-MM-DD")
            url = f"https://www.schedulista.com/calendar?date={target_date_iso}"
            print(f"[ListaBot] Navigating directly to target date: {url}")
            page.goto(url, timeout=60000, wait_until="domcontentloaded")
            
            # Wait for Schedulista's hash-based routing to settle to the correct date
            page.wait_for_timeout(3000)

            if "/calendar/new" not in page.url:
                print("[ListaBot] Clicking 'New Appointment' button...")
                page.get_by_text("New Appointment").first.click(force=True)
                page.wait_for_timeout(3000)
            else:
                print("[ListaBot] Already on the new appointment screen.")

            _fill_appointment_form(page, title, date_str, start_hhmm, end_hhmm, description)
            result = _submit_form(page)
            if result:
                _artifact_shot(page, "schedulista_create_success.png")
            print(f"[ListaBot] ADD done: '{title}' on {date_str}, success={result}")
            return result
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def lista_sync_edit_event(
    old_title: str,
    old_start_time: str,
    new_title: str,
    new_start_time: str,
    new_end_time: str,
    description: str = "",
):
    """
    Find an existing Schedulista appointment by old_title, open it,
    and update title, date, times, and notes.
    """
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    old_st  = arrow.get(old_start_time).to("Asia/Kolkata")
    new_st  = arrow.get(new_start_time).to("Asia/Kolkata")
    new_et  = arrow.get(new_end_time).to("Asia/Kolkata")
    
    if old_st.date() != new_st.date():
        print(f"[ListaBot] Date changed from {old_st.date()} to {new_st.date()}. Delegating to Delete + Add.")
        deleted = lista_sync_delete_event(title=old_title, start_time=old_start_time)
        added = lista_sync_add_event(new_title, new_start_time, new_end_time, description) if deleted else False
        if not deleted or not added:
            print(f"[ListaBot] Date-change edit failed: deleted={deleted}, added={added}")
        return bool(deleted and added)

    date_str   = new_st.format("YYYY-MM-DD")
    start_hhmm = new_st.format("HH:mm")
    end_hhmm   = new_et.format("HH:mm")

    print(f"[ListaBot] EDIT '{old_title}' -> '{new_title}' {start_hhmm}-{end_hhmm}")

    with browser_bot_lock("schedulista"), sync_playwright() as p:
        ctx = _open_browser(p)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            stealth_sync(page)
            _ensure_logged_in(page)

            page.goto("https://www.schedulista.com/calendar", timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)

            _navigate_calendar_to_date(page, old_st)

            try:
                if not _click_visible_event_by_title(page, old_title, timeout_ms=10000, start_time=old_start_time):
                    raise RuntimeError(f"Visible event block not found for '{old_title}'")
            except Exception as e:
                print(f"[ListaBot] EDIT: Could not find '{old_title}': {e}")
                page.screenshot(path="schedulista_edit_fail.png")
                return False

            # Look for an Edit button in the detail popup
            for lbl in ["Edit", "Edit appointment", "Modify"]:
                try:
                    btn = page.get_by_role("button", name=lbl, exact=False)
                    if btn.count() > 0:
                        btn.first.click()
                        page.wait_for_timeout(2000)
                        break
                except Exception:
                    pass

            _fill_appointment_form(page, new_title, date_str, start_hhmm, end_hhmm, description)
            result = _submit_form(page)
            if result:
                _navigate_calendar_to_date(page, new_st)
                page.wait_for_timeout(2000)
                new_visible = _visible_event_exists_by_title(page, new_title, new_start_time)
                old_visible = (
                    old_st.format("HH:mm") != new_st.format("HH:mm")
                    and _visible_event_exists_by_title(page, old_title, old_start_time)
                )
                if not new_visible or old_visible:
                    print(
                        "[ListaBot] EDIT verification failed: "
                        f"new_visible={new_visible}, old_visible={old_visible}"
                    )
                    page.screenshot(path="schedulista_edit_verify_fail.png")
                    return False
                _artifact_shot(page, "schedulista_edit_success.png")
            print(f"[ListaBot] EDIT done: '{old_title}' -> '{new_title}'")
            return result
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def lista_sync_update_event(title: str, start_time: str, end_time: str, description: str):
    """
    Finds an existing Schedulista appointment by title and updates its Notes only.
    Used for back-tagging manual events with a SyncID.
    """
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    print(f"[ListaBot] UPDATE (back-tag) Notes for '{title}'...")

    with browser_bot_lock("schedulista"), sync_playwright() as p:
        ctx = _open_browser(p)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            stealth_sync(page)
            _ensure_logged_in(page)

            page.goto("https://www.schedulista.com/calendar", timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)
            
            st_target = arrow.get(start_time).to("Asia/Kolkata")
            _navigate_calendar_to_date(page, st_target)

            try:
                page.get_by_text(title).first.click(timeout=8000)
                page.wait_for_timeout(1000)

                updated = False
                for label in ["Notes", "Description", "Additional information", "Comments"]:
                    try:
                        el = page.get_by_label(label, exact=False)
                        if el.count() > 0:
                            el.first.fill(description)
                            updated = True
                            print(f"[ListaBot] Updated '{label}' with SyncID")
                            break
                    except Exception:
                        pass
                if not updated:
                    try:
                        area = page.locator("textarea").first
                        if area.count() > 0:
                            area.fill(description)
                            updated = True
                            print("[ListaBot] Updated first textarea with SyncID")
                    except Exception:
                        pass

                if updated:
                    _submit_form(page)
                else:
                    print("[ListaBot] Could not find Notes field to update.")
            except Exception as e:
                print(f"[ListaBot] ERROR: Failed to update event: {e}")
        finally:
            try:
                ctx.close()
            except Exception:
                pass


def lista_sync_delete_event(event_id: str = "", title: str = None, start_time: str = None):
    """Delete a Schedulista event by navigating to the calendar and clicking the event."""
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    print(f"[ListaBot] DELETE: {title or event_id}")

    with browser_bot_lock("schedulista"), sync_playwright() as p:
        ctx = _open_browser(p)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            stealth_sync(page)
            _ensure_logged_in(page)

            page.goto("https://www.schedulista.com/calendar", timeout=60000, wait_until="domcontentloaded")
            page.wait_for_timeout(3000)

            if start_time:
                st_target = arrow.get(start_time).to("Asia/Kolkata")
                _navigate_calendar_to_date(page, st_target)
                
            if title:
                try:
                    candidates = []
                    clean_title = _clean_calendar_title(title)
                    for candidate in [clean_title, title]:
                        if candidate and candidate not in candidates:
                            candidates.append(candidate)

                    event_clicked = False
                    last_error = None
                    for candidate in candidates:
                        try:
                            if not _click_visible_event_by_title(page, candidate, timeout_ms=5000, start_time=start_time):
                                raise RuntimeError("Visible event block not found")
                            event_clicked = True
                            break
                        except Exception as e:
                            last_error = e

                    if not event_clicked:
                        raise RuntimeError(f"Could not find event title candidates {candidates}: {last_error}")

                    page.wait_for_timeout(1000)

                    def click_delete_action() -> bool:
                        labels = [
                            "Cancel appointment", "Cancel Appointment",
                            "Delete appointment", "Delete Appointment",
                            "Delete", "Remove",
                        ]
                        for lbl in labels:
                            try:
                                locators = [
                                    page.get_by_role("button", name=lbl, exact=False),
                                    page.get_by_role("link", name=lbl, exact=False),
                                    page.get_by_text(lbl, exact=False),
                                ]
                                for loc in locators:
                                    for idx in range(min(loc.count(), 5)):
                                        item = loc.nth(idx)
                                        if item.is_visible():
                                            item.click(timeout=3000, force=True)
                                            return True
                            except Exception:
                                pass

                        # Open icon/dropdown controls in the event detail panel and retry text actions.
                        icon_selectors = [
                            "[aria-label*='More' i]", "[aria-label*='Actions' i]",
                            "[aria-label*='Menu' i]", "[title*='More' i]",
                            "[title*='Actions' i]", ".dropdown-toggle",
                            "button:has-text('...')", "button:has-text('⋮')",
                            "button:has-text('⚙')",
                        ]
                        for selector in icon_selectors:
                            try:
                                buttons = page.locator(selector)
                                for idx in range(min(buttons.count(), 8)):
                                    btn = buttons.nth(idx)
                                    if btn.is_visible():
                                        btn.click(timeout=3000, force=True)
                                        page.wait_for_timeout(700)
                                        for lbl in labels:
                                            action = page.get_by_text(lbl, exact=False)
                                            for j in range(min(action.count(), 5)):
                                                item = action.nth(j)
                                                if item.is_visible():
                                                    item.click(timeout=3000, force=True)
                                                    return True
                            except Exception:
                                pass

                        # Last resort: inspect all visible buttons/links and click the first destructive one.
                        try:
                            clicked = page.evaluate("""
                                () => {
                                    const words = ['cancel appointment', 'delete appointment', 'delete', 'remove'];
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
                            if clicked:
                                return True
                        except Exception:
                            pass
                        return False

                    deleted = click_delete_action()
                    if deleted:
                        confirmed = False
                        for _ in range(20):
                            page.wait_for_timeout(500)
                            try:
                                confirmed = bool(page.evaluate("""
                                    () => {
                                        const norm = (value) => (value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                                        const dialogs = Array.from(document.querySelectorAll('.ui-dialog, [role="dialog"], div'))
                                            .map((el) => {
                                                const r = el.getBoundingClientRect();
                                                return {el, r, text: norm(el.innerText || el.textContent || '')};
                                            })
                                            .filter((item) =>
                                                item.r.width > 250 &&
                                                item.r.height > 120 &&
                                                item.text.includes('cancelling') &&
                                                item.text.includes('save')
                                            )
                                            .sort((a, b) => (a.r.width * a.r.height) - (b.r.width * b.r.height));
                                        if (!dialogs.length) return false;
                                        const buttons = Array.from(dialogs[0].el.querySelectorAll('button,[role="button"],input[type="submit"]'));
                                        for (const btn of buttons) {
                                            const r = btn.getBoundingClientRect();
                                            const label = norm((btn.innerText || btn.textContent || btn.value || '') + ' ' + (btn.getAttribute('aria-label') || ''));
                                            if (r.width > 0 && r.height > 0 && label.includes('save')) {
                                                btn.click();
                                                return true;
                                            }
                                        }
                                        return false;
                                    }
                                """))
                            except Exception:
                                confirmed = False
                            if confirmed:
                                page.wait_for_timeout(3000)
                                break
                        if not confirmed:
                            raise RuntimeError("Cancellation confirmation button was not found.")
                        if not _wait_for_event_absent(page, title, start_time, timeout_ms=35000):
                            if start_time:
                                st_target = arrow.get(start_time).to("Asia/Kolkata")
                                page.reload(timeout=60000, wait_until="domcontentloaded")
                                page.wait_for_timeout(3000)
                                _navigate_calendar_to_date(page, st_target)
                                page.wait_for_timeout(2000)
                        if not _wait_for_event_absent(page, title, start_time, timeout_ms=10000):
                            raise RuntimeError("Matching event is still visible after cancellation confirmation.")
                        print(f"[ListaBot] Deleted '{title}'")
                    if not deleted:
                        raise RuntimeError("Delete action was not found after opening the event.")
                    _artifact_shot(page, "schedulista_delete_success.png")
                    print("[ListaBot] Delete event finished.")
                    return True
                except Exception as e:
                    print(f"[ListaBot] Could not delete automatically: {e}")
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
                                  cls: el.className,
                                  visible: r.width > 0 && r.height > 0,
                                  rect: {x: r.x, y: r.y, w: r.width, h: r.height},
                                };
                              })
                              .filter(x => x.visible)
                        """)
                        import json
                        with open("schedulista_delete_controls.json", "w", encoding="utf-8") as f:
                            json.dump(dump, f, indent=2)
                    except Exception:
                        pass
                    page.screenshot(path="schedulista_delete_fail.png")
                    return False

            print("[ListaBot] Delete event finished.")
            return False
        finally:
            try:
                ctx.close()
            except Exception:
                pass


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
                ok = lista_sync_add_event(t, start, end, desc)
                sys.exit(0 if ok else 1)
                
            elif action == "delete":
                t = sys.argv[2]
                st_arg = sys.argv[3] if len(sys.argv) > 3 else None
                ok = lista_sync_delete_event(title=t, start_time=st_arg)
                sys.exit(0 if ok else 1)
                
            elif action == "edit":
                # edit <old_title> <old_start> <new_title> <new_start> <new_end> [description]
                t = sys.argv[2]
                desc = sys.argv[7] if len(sys.argv) > 7 else ""
                ok = lista_sync_edit_event(t, sys.argv[3], sys.argv[4], sys.argv[5], sys.argv[6], desc)
                sys.exit(0 if ok else 1)
            elif action == "update":
                t, start, end = sys.argv[2], sys.argv[3], sys.argv[4]
                desc = sys.argv[5] if len(sys.argv) > 5 else ""
                ok = lista_sync_update_event(t, start, end, desc)
                sys.exit(0 if ok else 1)
            else:
                print(f"[ListaBot] Unknown action: {action}")
                sys.exit(1)
        except Exception as e:
            print(f"[ListaBot] CLI Error: {e}")
            sys.exit(1)
    else:
        lista_sync_add_event("Test Appointment", "2026-04-17T21:00:00", "2026-04-17T22:00:00")
