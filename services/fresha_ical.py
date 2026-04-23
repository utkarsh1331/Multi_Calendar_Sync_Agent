# services/fresha_ical.py
# Reads Fresha's iCal feed and returns normalized events.

import requests
import arrow
from icalendar import Calendar
from config import FRESHA_SYNC_URL, ICAL_FETCH_TIMEOUT_SECONDS
from services.fresha_api import list_blocked_time_occurrences_range


def fetch_fresha_events() -> list[dict]:
    """
    Downloads and parses the Fresha iCal feed.
    Returns a list of normalized event dicts.
    """
    try:
        start = arrow.now("Asia/Kolkata").shift(days=-7).format("YYYY-MM-DD")
        end = arrow.now("Asia/Kolkata").shift(days=45).format("YYYY-MM-DD")
        occurrences = list_blocked_time_occurrences_range(start, end)
        events = []
        for occurrence in occurrences:
            date = occurrence["date"]
            events.append(
                {
                    "fresha_id": occurrence.get("seriesId") or str(occurrence.get("id", "")).split("+", 1)[0],
                    "title": occurrence.get("title") or "Untitled",
                    "description": occurrence.get("note") or "",
                    "start_time": arrow.get(f"{date}T{occurrence['startTime']}+05:30").isoformat(),
                    "end_time": arrow.get(f"{date}T{occurrence['endTime']}+05:30").isoformat(),
                    "source_platform": "fresha",
                }
            )
        print(f"[Fresha] Fetched {len(events)} events from live API.")
        return events
    except Exception as api_error:
        print(f"[Fresha] Live API fetch failed; falling back to iCal feed: {api_error}")

    if not FRESHA_SYNC_URL:
        raise RuntimeError("No FRESHA_SYNC_URL set.")

    try:
        response = requests.get(FRESHA_SYNC_URL, timeout=ICAL_FETCH_TIMEOUT_SECONDS)
        response.raise_for_status()
    except Exception as e:
        raise RuntimeError(f"Failed to fetch Fresha iCal feed: {e}") from e

    cal = Calendar.from_ical(response.content)
    events = []

    for component in cal.walk():
        if component.name != "VEVENT":
            continue

        uid = str(component.get("UID", ""))
        summary = str(component.get("SUMMARY", "Untitled"))
        description = str(component.get("DESCRIPTION", ""))

        dtstart = component.get("DTSTART")
        dtend = component.get("DTEND")

        if not dtstart or not dtend:
            continue

        # Convert to ISO string — handle both date and datetime
        try:
            start_dt = arrow.get(dtstart.dt).isoformat()
            end_dt = arrow.get(dtend.dt).isoformat()
        except Exception:
            continue

        events.append(
            {
                "fresha_id": uid,
                "title": summary,
                "description": description,
                "start_time": start_dt,
                "end_time": end_dt,
                "source_platform": "fresha",
            }
        )

    print(f"[Fresha] Fetched {len(events)} events from iCal feed.")
    return events
