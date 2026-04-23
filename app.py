import calendar
import html
import json
import re
from datetime import date, datetime, time, timedelta

import arrow
import pandas as pd
import requests
import streamlit as st

from config import AUTO_SYNC_INTERVAL_SECONDS, FASTAPI_BASE_URL


APP_TZ = "Asia/Kolkata"
PLATFORM_COLORS = {
    "google": "#2563eb",
    "fresha": "#059669",
    "schedulista": "#7c3aed",
    "agent": "#d97706",
}
PLATFORM_LABELS = {
    "google_id": "Google",
    "fresha_id": "Fresha",
    "lista_id": "Schedulista",
}


st.set_page_config(
    page_title="Calendar Coordinator",
    layout="wide",
)


st.markdown(
    """
<style>
    :root {
        --surface: #ffffff;
        --muted-surface: #f8fafc;
        --line: #e2e8f0;
        --text: #0f172a;
        --muted: #64748b;
        --brand: #0f766e;
        --brand-strong: #115e59;
    }

    .block-container {
        padding-top: 1.4rem;
        padding-bottom: 2rem;
        max-width: 1500px;
    }

    [data-testid="stSidebar"] {
        background: #0f172a;
    }

    [data-testid="stSidebar"] * {
        color: #e5e7eb !important;
    }

    .app-header {
        border: 1px solid var(--line);
        background: linear-gradient(135deg, #ffffff 0%, #f8fafc 58%, #ecfdf5 100%);
        border-radius: 8px;
        padding: 18px 20px;
        margin-bottom: 16px;
    }

    .app-title {
        font-size: 30px;
        font-weight: 760;
        color: var(--text);
        line-height: 1.1;
        margin: 0;
    }

    .app-subtitle {
        color: var(--muted);
        font-size: 14px;
        margin-top: 6px;
    }

    .metric-row {
        display: grid;
        grid-template-columns: repeat(4, minmax(0, 1fr));
        gap: 10px;
        margin-bottom: 16px;
    }

    .metric-card {
        border: 1px solid var(--line);
        border-radius: 8px;
        padding: 12px 14px;
        background: var(--surface);
    }

    .metric-label {
        color: var(--muted);
        font-size: 12px;
        text-transform: uppercase;
        letter-spacing: .06em;
    }

    .metric-value {
        color: var(--text);
        font-size: 24px;
        font-weight: 760;
        margin-top: 3px;
    }

    .section-shell {
        border: 1px solid var(--line);
        border-radius: 8px;
        background: var(--surface);
        padding: 14px;
    }

    .calendar-head {
        display: grid;
        grid-template-columns: repeat(7, minmax(0, 1fr));
        gap: 6px;
        margin-bottom: 6px;
    }

    .weekday {
        color: var(--muted);
        font-size: 12px;
        font-weight: 700;
        text-transform: uppercase;
        text-align: center;
    }

    .month-grid {
        display: grid;
        grid-template-columns: repeat(7, minmax(0, 1fr));
        gap: 6px;
    }

    .day-cell {
        min-height: 112px;
        border: 1px solid var(--line);
        border-radius: 8px;
        background: #ffffff;
        padding: 8px;
        overflow: hidden;
    }

    .day-cell.muted {
        background: #f8fafc;
        color: #94a3b8;
    }

    .day-cell.today {
        border-color: var(--brand);
        box-shadow: inset 0 0 0 1px var(--brand);
    }

    .day-number {
        color: var(--text);
        font-size: 13px;
        font-weight: 760;
        margin-bottom: 6px;
    }

    .event-pill {
        border-left: 4px solid #64748b;
        border-radius: 6px;
        background: #f8fafc;
        color: #0f172a;
        font-size: 11px;
        line-height: 1.25;
        padding: 4px 5px;
        margin-top: 4px;
        white-space: nowrap;
        overflow: hidden;
        text-overflow: ellipsis;
    }

    .agenda-item {
        border: 1px solid var(--line);
        border-left: 5px solid #64748b;
        border-radius: 8px;
        background: #ffffff;
        padding: 10px 12px;
        margin-bottom: 8px;
    }

    .agenda-title {
        color: var(--text);
        font-weight: 740;
        margin-bottom: 4px;
    }

    .agenda-meta {
        color: var(--muted);
        font-size: 13px;
    }

    .sync-strip {
        display: flex;
        gap: 6px;
        flex-wrap: wrap;
        margin-top: 8px;
    }

    .sync-chip {
        border: 1px solid var(--line);
        border-radius: 5px;
        padding: 2px 7px;
        font-size: 11px;
        font-weight: 700;
        color: #334155;
        background: #f8fafc;
    }

    .sync-chip.ok {
        color: #065f46;
        border-color: #bbf7d0;
        background: #ecfdf5;
    }

    .sync-chip.pending {
        color: #92400e;
        border-color: #fde68a;
        background: #fffbeb;
    }

    .platform-badge {
        display: inline-block;
        border-radius: 5px;
        padding: 2px 7px;
        font-size: 11px;
        font-weight: 700;
        color: #ffffff;
        margin-left: 6px;
    }

    div[data-testid="stMetric"] {
        border: 1px solid var(--line);
        border-radius: 8px;
        padding: 10px 12px;
        background: #ffffff;
    }
</style>
""",
    unsafe_allow_html=True,
)


def api_get(path: str, timeout: int = 10):
    return requests.get(f"{FASTAPI_BASE_URL}{path}", timeout=timeout)


def api_post(path: str, payload: dict | None = None, timeout: int = 300):
    return requests.post(f"{FASTAPI_BASE_URL}{path}", json=payload, timeout=timeout)


def api_put(path: str, payload: dict, timeout: int = 300):
    return requests.put(f"{FASTAPI_BASE_URL}{path}", json=payload, timeout=timeout)


def api_delete(path: str, timeout: int = 300):
    return requests.delete(f"{FASTAPI_BASE_URL}{path}", timeout=timeout)


def parse_api_result(response: requests.Response) -> tuple[bool, str]:
    if response.status_code >= 400:
        return False, f"Request failed with HTTP {response.status_code}: {response.text[:240]}"

    try:
        data = response.json()
    except ValueError:
        return False, response.text[:240]

    raw_result = data.get("result")
    if isinstance(raw_result, str):
        try:
            parsed = json.loads(raw_result)
            status = parsed.get("status", "success")
            message = parsed.get("message", raw_result)
            if parsed.get("errors"):
                message = f"{message}\n\nErrors: {'; '.join(str(err) for err in parsed['errors'])}"
            return status == "success", str(message)
        except ValueError:
            return True, str(raw_result)

    status = data.get("status", "success")
    return status == "success", str(data.get("message", status))


def show_operation_result(ok: bool, message) -> None:
    text = str(message)
    if ok:
        st.success(text)
    else:
        st.error(text)


def to_local(event: dict, field: str) -> arrow.Arrow | None:
    try:
        return arrow.get(event[field]).to(APP_TZ)
    except Exception:
        return None


def event_date(event: dict) -> date | None:
    start = to_local(event, "start_time")
    return start.date() if start else None


def event_time_range(event: dict) -> str:
    start = to_local(event, "start_time")
    end = to_local(event, "end_time")
    if not start or not end:
        return "Time unavailable"
    return f"{start.format('h:mm A')} - {end.format('h:mm A')}"


def event_label(event: dict) -> str:
    start = to_local(event, "start_time")
    prefix = start.format("MMM D, h:mm A") if start else "No time"
    return f"{display_title(event)} | {prefix} | ID {event.get('id')}"


def display_title(event: dict) -> str:
    title = event.get("title", "Untitled") or "Untitled"
    title = re.sub(r"\[SyncID:\s*[^\]]+\]", "", title, flags=re.IGNORECASE)
    return " ".join(title.split()).strip() or "Untitled"


def platform_color(platform: str | None) -> str:
    return PLATFORM_COLORS.get((platform or "agent").lower(), "#64748b")


def platform_badge(platform: str | None) -> str:
    name = (platform or "agent").capitalize()
    color = platform_color(platform)
    return f'<span class="platform-badge" style="background:{color};">{html.escape(name)}</span>'


def is_synced_value(value: str | None) -> bool:
    if not value:
        return False
    value = str(value)
    return not (
        value == "success"
        or value.startswith("bot-created:")
        or value.startswith("bot-failed:")
        or value.startswith("google_fail_")
        or value.startswith("fresha_fail_")
        or value.startswith("lista_fail_")
    )


def sync_strip(event: dict) -> str:
    chips = []
    for key, label in PLATFORM_LABELS.items():
        value = event.get(key)
        state = "ok" if is_synced_value(value) else "pending"
        text = label if state == "ok" else f"{label} pending"
        chips.append(f'<span class="sync-chip {state}">{html.escape(text)}</span>')
    return '<div class="sync-strip">' + "".join(chips) + "</div>"


def combine_local(day: date, value: time) -> str:
    return arrow.get(datetime.combine(day, value), APP_TZ).isoformat()


def fetch_events() -> list[dict]:
    try:
        res = api_get("/events", timeout=20)
        if res.status_code != 200:
            st.error(f"Could not fetch events: HTTP {res.status_code}")
            return []
        events = res.json().get("events", [])
        return sorted(events, key=lambda item: item.get("start_time", ""))
    except Exception as exc:
        st.error(f"Backend is not responding at {FASTAPI_BASE_URL}. Start or restart the backend, then refresh this page.")
        return []


def fetch_conflicts() -> list[dict]:
    try:
        res = api_get("/conflicts", timeout=20)
        if res.status_code == 200:
            return res.json().get("conflicts", [])
    except Exception:
        pass
    return []


def events_for_day(events: list[dict], selected_day: date) -> list[dict]:
    return [event for event in events if event_date(event) == selected_day]


def render_metric_cards(events: list[dict], conflicts: list[dict]):
    today = arrow.now(APP_TZ).date()
    week_end = today + timedelta(days=7)
    today_count = len(events_for_day(events, today))
    week_count = sum(1 for event in events if event_date(event) and today <= event_date(event) < week_end)
    next_event = next((event for event in events if to_local(event, "start_time") and to_local(event, "start_time") >= arrow.now(APP_TZ)), None)
    next_label = event_time_range(next_event) if next_event else "Clear"

    st.markdown(
        f"""
<div class="metric-row">
    <div class="metric-card"><div class="metric-label">Total events</div><div class="metric-value">{len(events)}</div></div>
    <div class="metric-card"><div class="metric-label">Today</div><div class="metric-value">{today_count}</div></div>
    <div class="metric-card"><div class="metric-label">Next 7 days</div><div class="metric-value">{week_count}</div></div>
    <div class="metric-card"><div class="metric-label">Conflicts</div><div class="metric-value">{len(conflicts)}</div></div>
</div>
<div class="app-subtitle">Next event: {html.escape(next_label)}</div>
""",
        unsafe_allow_html=True,
    )


def render_month_calendar(events: list[dict], active_month: date):
    month_events: dict[date, list[dict]] = {}
    for event in events:
        day = event_date(event)
        if day:
            month_events.setdefault(day, []).append(event)

    cal = calendar.Calendar(firstweekday=0)
    weeks = cal.monthdatescalendar(active_month.year, active_month.month)
    today = arrow.now(APP_TZ).date()
    month_label = active_month.strftime("%B %Y")

    st.markdown(f"#### {month_label}")
    st.markdown(
        '<div class="calendar-head">'
        + "".join(f'<div class="weekday">{name}</div>' for name in ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"])
        + "</div>",
        unsafe_allow_html=True,
    )

    cells = []
    for week in weeks:
        for day in week:
            classes = ["day-cell"]
            if day.month != active_month.month:
                classes.append("muted")
            if day == today:
                classes.append("today")

            pills = []
            for event in month_events.get(day, [])[:3]:
                title = html.escape(display_title(event))
                color = platform_color(event.get("source_platform"))
                pills.append(
                    f'<div class="event-pill" style="border-left-color:{color};">'
                    f'{html.escape(event_time_range(event).split(" - ")[0])} {title}'
                    f"</div>"
                )
            extra = len(month_events.get(day, [])) - 3
            if extra > 0:
                pills.append(f'<div class="event-pill">+{extra} more</div>')

            cells.append(
                f'<div class="{" ".join(classes)}">'
                f'<div class="day-number">{day.day}</div>'
                + "".join(pills)
                + "</div>"
            )

    st.markdown(f'<div class="month-grid">{"".join(cells)}</div>', unsafe_allow_html=True)


def render_agenda(day_events: list[dict], selected_day: date):
    st.markdown(f"#### {selected_day.strftime('%A, %B %d')}")
    if not day_events:
        st.info("No events scheduled for this day.")
        return

    for event in day_events:
        color = platform_color(event.get("source_platform"))
        title = html.escape(display_title(event))
        meta = f"{event_time_range(event)} | SyncID: {event.get('sync_id') or 'not tagged'}"
        st.markdown(
            f"""
<div class="agenda-item" style="border-left-color:{color};">
    <div class="agenda-title">{title}{platform_badge(event.get("source_platform"))}</div>
    <div class="agenda-meta">{html.escape(meta)}</div>
    {sync_strip(event)}
</div>
""",
            unsafe_allow_html=True,
        )


def render_create_form(default_day: date, key_prefix: str):
    with st.form(f"{key_prefix}_create_event_form", clear_on_submit=False):
        st.subheader("Create Event")
        title = st.text_input("Title", placeholder="Client consultation", key=f"{key_prefix}_create_title")
        col1, col2, col3 = st.columns(3)
        event_day = col1.date_input("Date", value=default_day, key=f"{key_prefix}_create_day")
        start_value = col2.time_input("Start", value=time(10, 0), step=timedelta(minutes=15), key=f"{key_prefix}_create_start")
        end_value = col3.time_input("End", value=time(10, 30), step=timedelta(minutes=15), key=f"{key_prefix}_create_end")
        submitted = st.form_submit_button("Create across calendars", type="primary", use_container_width=True)

    if submitted:
        if not title.strip():
            st.error("Title is required.")
            return
        start_iso = combine_local(event_day, start_value)
        end_iso = combine_local(event_day, end_value)
        if arrow.get(end_iso) <= arrow.get(start_iso):
            st.error("End time must be after start time.")
            return
        with st.spinner("Creating event across calendars..."):
            ok, message = parse_api_result(api_post("/events", {
                "title": title.strip(),
                "start_time": start_iso,
                "end_time": end_iso,
            }))
        show_operation_result(ok, message)
        if ok:
            st.rerun()


def render_edit_delete_forms(events: list[dict], key_prefix: str = "manage"):
    st.subheader("Edit or Delete Event")
    if not events:
        st.info("No events available to edit.")
        return

    options = {event_label(event): event for event in events}
    selected_label = st.selectbox("Choose event", list(options.keys()), key=f"{key_prefix}_edit_select")
    selected = options[selected_label]

    selected_start = to_local(selected, "start_time") or arrow.now(APP_TZ)
    selected_end = to_local(selected, "end_time") or selected_start.shift(minutes=30)

    with st.form(f"{key_prefix}_edit_event_form"):
        title = st.text_input("Title", value=display_title(selected), key=f"{key_prefix}_edit_title")
        col1, col2, col3 = st.columns(3)
        event_day = col1.date_input("Date", value=selected_start.date(), key=f"{key_prefix}_edit_day")
        start_value = col2.time_input("Start", value=selected_start.time().replace(second=0, microsecond=0), step=timedelta(minutes=15), key=f"{key_prefix}_edit_start")
        end_value = col3.time_input("End", value=selected_end.time().replace(second=0, microsecond=0), step=timedelta(minutes=15), key=f"{key_prefix}_edit_end")
        save = st.form_submit_button("Save changes", type="primary", use_container_width=True)

    if save:
        start_iso = combine_local(event_day, start_value)
        end_iso = combine_local(event_day, end_value)
        if not title.strip():
            st.error("Title is required.")
            return
        if arrow.get(end_iso) <= arrow.get(start_iso):
            st.error("End time must be after start time.")
            return
        with st.spinner("Updating event across calendars..."):
            ok, message = parse_api_result(api_put(f"/events/{selected['id']}", {
                "title": title.strip(),
                "start_time": start_iso,
                "end_time": end_iso,
            }))
        show_operation_result(ok, message)
        if ok:
            st.rerun()

    with st.expander("Delete selected event"):
        st.warning("This removes the event from Google, Fresha, Schedulista, and the local database.")
        confirm = st.checkbox("I understand this will delete the selected event.", key=f"{key_prefix}_delete_confirm")
        if st.button("Delete event", type="secondary", use_container_width=True, disabled=not confirm, key=f"{key_prefix}_delete_button"):
            with st.spinner("Deleting event across calendars..."):
                ok, message = parse_api_result(api_delete(f"/events/{selected['id']}", timeout=420))
            show_operation_result(ok, message)
            if ok:
                st.rerun()


def render_schedule_table(events: list[dict]):
    rows = []
    for event in events:
        start = to_local(event, "start_time")
        end = to_local(event, "end_time")
        rows.append({
            "Date": start.format("YYYY-MM-DD") if start else "",
            "Start": start.format("h:mm A") if start else "",
            "End": end.format("h:mm A") if end else "",
            "Title": display_title(event),
            "Platform": event.get("source_platform", "agent"),
            "Google": "Ready" if is_synced_value(event.get("google_id")) else "Pending",
            "Fresha": "Ready" if is_synced_value(event.get("fresha_id")) else "Pending",
            "Schedulista": "Ready" if is_synced_value(event.get("lista_id")) else "Pending",
            "SyncID": event.get("sync_id", ""),
        })

    st.dataframe(
        pd.DataFrame(rows),
        use_container_width=True,
        hide_index=True,
        height=360,
    )


if "messages" not in st.session_state:
    st.session_state.messages = []
if "last_sync_summary" not in st.session_state:
    st.session_state.last_sync_summary = None


events = fetch_events()
conflicts = fetch_conflicts()


with st.sidebar:
    st.title("Calendar Coordinator")
    sync_label = (
        f"{AUTO_SYNC_INTERVAL_SECONDS} seconds"
        if AUTO_SYNC_INTERVAL_SECONDS < 60
        else f"{AUTO_SYNC_INTERVAL_SECONDS // 60} minutes"
    )
    st.caption(f"Auto-sync every {sync_label}")

    if st.button("Sync now", use_container_width=True, type="primary"):
        with st.spinner("Syncing calendars..."):
            try:
                res = api_post("/sync", timeout=300)
                data = res.json()
                st.session_state.last_sync_summary = data.get("summary", {})
                if data.get("status") == "Sync Complete":
                    st.success("Sync complete.")
                    st.rerun()
                else:
                    st.warning(data.get("message", "Sync did not run."))
            except Exception as exc:
                st.error(f"Backend not reachable: {exc}")

    if st.session_state.last_sync_summary:
        summary = st.session_state.last_sync_summary
        st.divider()
        st.markdown("Last Sync")
        st.metric("Added", summary.get("events_added", 0))
        st.metric("Edited", summary.get("events_edited", 0))
        st.metric("Deleted", summary.get("events_deleted", 0))
        if summary.get("errors"):
            with st.expander("Errors"):
                for error in summary["errors"]:
                    st.code(error)

    st.divider()
    st.markdown("Upcoming")
    upcoming = [
        event for event in events
        if to_local(event, "start_time") and to_local(event, "start_time") >= arrow.now(APP_TZ)
    ][:8]
    if not upcoming:
        st.caption("No upcoming events.")
    for event in upcoming:
        st.markdown(f"**{display_title(event)}**")
        st.caption(event_time_range(event))


st.markdown(
    """
<div class="app-header">
    <p class="app-title">Calendar Operations</p>
    <div class="app-subtitle">Unified schedule, live sync controls, and direct event management for Google, Fresha, and Schedulista.</div>
</div>
""",
    unsafe_allow_html=True,
)

render_metric_cards(events, conflicts)

calendar_tab, manage_tab, assistant_tab = st.tabs(["Calendar", "Manage Events", "AI Assistant"])

with calendar_tab:
    control_cols = st.columns([1, 1, 2])
    selected_day = control_cols[0].date_input("Selected day", value=arrow.now(APP_TZ).date())
    month_anchor = control_cols[1].date_input("Calendar month", value=selected_day.replace(day=1))
    search = control_cols[2].text_input("Filter schedule", placeholder="Search by title or platform")

    filtered_events = events
    if search.strip():
        needle = search.strip().lower()
        filtered_events = [
            event for event in events
            if needle in event.get("title", "").lower()
            or needle in event.get("source_platform", "").lower()
        ]

    left, right = st.columns([1.7, 1])
    with left:
        render_month_calendar(filtered_events, month_anchor)
    with right:
        selected_day_events = events_for_day(filtered_events, selected_day)
        render_agenda(selected_day_events, selected_day)
        with st.expander("Create event on this day", expanded=False):
            render_create_form(selected_day, "calendar")
        if selected_day_events:
            st.divider()
            render_edit_delete_forms(selected_day_events, "calendar_day")

with manage_tab:
    form_col, table_col = st.columns([1, 1.35])
    with form_col:
        render_create_form(arrow.now(APP_TZ).date(), "manage")
        st.divider()
        render_edit_delete_forms(events, "manage")
    with table_col:
        st.subheader("Full Schedule")
        render_schedule_table(events)

with assistant_tab:
    st.subheader("AI Calendar Assistant")
    st.caption("Use natural language for complex scheduling, conflict checks, or changes.")

    for msg in st.session_state.messages:
        if msg["role"] in ("user", "assistant") and msg.get("content"):
            with st.chat_message(msg["role"]):
                st.markdown(msg["content"])

    if prompt := st.chat_input("Example: Move my client call tomorrow to 4 PM"):
        st.session_state.messages.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("Thinking..."):
                try:
                    res = api_post(
                        "/chat",
                        {"messages": st.session_state.messages},
                        timeout=300,
                    )
                    if res.status_code == 200:
                        data = res.json()
                        bot_msg = data.get("message", {})
                        st.markdown(bot_msg.get("content", ""))
                        st.session_state.messages.append(bot_msg)
                    else:
                        st.error(f"Error {res.status_code}: {res.text[:240]}")
                except Exception as exc:
                    st.error(f"Connection error: {exc}")
