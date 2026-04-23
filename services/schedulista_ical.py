# services/schedulista_ical.py
# Reads Schedulista's iCal feed and returns normalized events.

import requests
import arrow
from icalendar import Calendar
from config import SCHEDULISTA_SYNC_URL, ICAL_FETCH_TIMEOUT_SECONDS


def fetch_schedulista_events() -> list[dict]:
    """
    Downloads and parses the Schedulista iCal feed.
    Returns a list of normalized event dicts.
    """
    if not SCHEDULISTA_SYNC_URL:
        raise RuntimeError("No SCHEDULISTA_SYNC_URL set.")

    try:
        response = requests.get(SCHEDULISTA_SYNC_URL, timeout=ICAL_FETCH_TIMEOUT_SECONDS)
        response.raise_for_status()
    except Exception as e:
        raise RuntimeError(f"Failed to fetch Schedulista iCal feed: {e}") from e

    cal = Calendar.from_ical(response.content)
    events = []

    for component in cal.walk():
        if component.name != "VEVENT":
            continue

        uid = str(component.get("UID", ""))
        summary = str(component.get("SUMMARY", "Untitled"))
        description = str(component.get("DESCRIPTION", ""))

        # Extraction logic: If summary is generic "Personal", try to find a better title in Description
        real_title = summary
        if summary.lower() in ["personal", "untitled", "appointment"]:
            # Our bot saves 'Title\n\nNotes' -> take first non-empty line that isn't just a SyncID
            lines = [l.strip() for l in description.split("\n") if l.strip()]
            if lines:
                candidate = lines[0]
                # If the first line is exactly a SyncID, skip it and look at second line
                if candidate.startswith("[SyncID:") and len(lines) > 1:
                    candidate = lines[1]
                
                # Only overwrite summary if we found something that doesn't look like a lone SyncID
                if not candidate.startswith("[SyncID:"):
                    real_title = candidate

        dtstart = component.get("DTSTART")
        dtend = component.get("DTEND")

        if not dtstart or not dtend:
            continue

        try:
            start_dt = arrow.get(dtstart.dt).isoformat()
            end_dt = arrow.get(dtend.dt).isoformat()
        except Exception:
            continue

        events.append(
            {
                "lista_id": uid,
                "title": real_title,
                "description": description,
                "start_time": start_dt,
                "end_time": end_dt,
                "source_platform": "schedulista",
            }
        )

    print(f"[Schedulista] Fetched {len(events)} events from iCal feed.")
    return events
