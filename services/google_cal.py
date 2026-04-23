# services/google_cal.py
# Handles all Google Calendar API operations.

import os
import time
import arrow
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import Request
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from config import (
    GOOGLE_CREDENTIALS_PATH,
    GOOGLE_TOKEN_PATH,
    GOOGLE_CALENDAR_ID,
    GOOGLE_SCOPES,
)


def _execute_with_retries(request, label: str, attempts: int = 3):
    last_exc = None
    for attempt in range(1, attempts + 1):
        try:
            return request.execute()
        except Exception as exc:
            last_exc = exc
            if attempt >= attempts:
                raise
            wait_seconds = 2 * attempt
            print(f"[Google] {label} failed on attempt {attempt}: {exc}. Retrying in {wait_seconds}s...")
            time.sleep(wait_seconds)
    raise last_exc


def get_google_service():
    """
    Authenticates and returns a Google Calendar API service object.
    On first run: opens browser for OAuth login and saves token.json.
    On subsequent runs: uses saved token.json automatically.
    """
    creds = None

    # Load saved token if it exists
    if os.path.exists(GOOGLE_TOKEN_PATH):
        creds = Credentials.from_authorized_user_file(GOOGLE_TOKEN_PATH, GOOGLE_SCOPES)

    # If no valid credentials, do OAuth flow
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                GOOGLE_CREDENTIALS_PATH, GOOGLE_SCOPES
            )
            creds = flow.run_local_server(port=0)

        # Save token for future runs
        with open(GOOGLE_TOKEN_PATH, "w") as token_file:
            token_file.write(creds.to_json())

    return build("calendar", "v3", credentials=creds)


def fetch_google_events(days_ahead: int = 30) -> list[dict]:
    """
    Fetches upcoming events from Google Calendar.
    Returns a list of normalized event dicts.
    """
    service = get_google_service()

    now = arrow.now().isoformat()
    future = arrow.now().shift(days=days_ahead).isoformat()

    events_result = _execute_with_retries(
        service.events().list(
            calendarId=GOOGLE_CALENDAR_ID,
            timeMin=now,
            timeMax=future,
            singleEvents=True,
            orderBy="startTime",
        ),
        "fetch events",
    )

    raw_events = events_result.get("items", [])
    normalized = []

    for evt in raw_events:
        start = evt.get("start", {})
        end = evt.get("end", {})

        # Handle all-day events (date) vs timed events (dateTime)
        start_time = start.get("dateTime") or start.get("date")
        end_time = end.get("dateTime") or end.get("date")

        normalized.append(
            {
                "google_id": evt.get("id"),
                "title": evt.get("summary", "Untitled"),
                "description": evt.get("description", ""),
                "start_time": start_time,
                "end_time": end_time,
                "source_platform": "google",
            }
        )

    return normalized


def create_google_event(
    title: str,
    start_time: str,
    end_time: str,
    description: str = "",
) -> str:
    """
    Creates a new event on Google Calendar.
    Returns the new event's Google ID.
    """
    service = get_google_service()

    event_body = {
        "summary": title,
        "description": description,
        "start": {"dateTime": start_time, "timeZone": "Asia/Kolkata"},
        "end": {"dateTime": end_time, "timeZone": "Asia/Kolkata"},
    }

    created = _execute_with_retries(
        service.events().insert(calendarId=GOOGLE_CALENDAR_ID, body=event_body),
        "create event",
    )

    print(f"[Google] Created event: {title} -> ID: {created['id']}")
    return created["id"]


def update_google_event(
    google_id: str,
    title: str,
    start_time: str,
    end_time: str,
    description: str = "",
) -> bool:
    """Updates an existing Google Calendar event. Returns True on success."""
    service = get_google_service()

    event_body = {
        "summary": title,
        "description": description,
        "start": {"dateTime": start_time, "timeZone": "Asia/Kolkata"},
        "end": {"dateTime": end_time, "timeZone": "Asia/Kolkata"},
    }

    _execute_with_retries(
        service.events().update(
            calendarId=GOOGLE_CALENDAR_ID,
            eventId=google_id,
            body=event_body,
        ),
        "update event",
    )

    print(f"[Google] Updated event ID: {google_id}")
    return True


def update_google_event_by_match(
    old_title: str,
    old_start_time: str,
    new_title: str,
    new_start_time: str,
    new_end_time: str,
    description: str = "",
) -> bool:
    """
    Updates a Google Calendar event by matching its current title and start time.
    Used when the local DB record does not yet have the Google event ID.
    """
    service = get_google_service()
    target_start = arrow.get(old_start_time).to("UTC")
    window_start = target_start.shift(hours=-12).isoformat()
    window_end = target_start.shift(hours=12).isoformat()

    events_result = _execute_with_retries(
        service.events().list(
            calendarId=GOOGLE_CALENDAR_ID,
            timeMin=window_start,
            timeMax=window_end,
            singleEvents=True,
            orderBy="startTime",
        ),
        "find event for update",
    )

    for event in events_result.get("items", []):
        event_title = event.get("summary", "")
        event_start = event.get("start", {}).get("dateTime") or event.get("start", {}).get("date")
        if not event_start:
            continue

        same_title = event_title.strip().lower() == old_title.strip().lower()
        same_start = abs((arrow.get(event_start).to("UTC") - target_start).total_seconds()) < 300
        if same_title and same_start:
            return update_google_event(
                event["id"],
                new_title,
                new_start_time,
                new_end_time,
                description,
            )

    return False


def delete_google_event(google_id: str) -> bool:
    """Deletes a Google Calendar event by its ID. Returns True on success."""
    service = get_google_service()

    try:
        _execute_with_retries(
            service.events().delete(
                calendarId=GOOGLE_CALENDAR_ID,
                eventId=google_id,
            ),
            "delete event",
        )
    except HttpError as exc:
        if exc.resp.status in (404, 410):
            print(f"[Google] Event already absent: {google_id}")
            return True
        raise

    print(f"[Google] Deleted event ID: {google_id}")
    return True


def delete_google_event_by_match(title: str, start_time: str, end_time: str = None) -> bool:
    """
    Deletes a Google Calendar event by matching title and start time.
    Used when the local DB record does not yet have the Google event ID.
    """
    service = get_google_service()
    target_start = arrow.get(start_time).to("UTC")
    window_start = target_start.shift(hours=-12).isoformat()
    window_end = target_start.shift(hours=12).isoformat()

    events_result = _execute_with_retries(
        service.events().list(
            calendarId=GOOGLE_CALENDAR_ID,
            timeMin=window_start,
            timeMax=window_end,
            singleEvents=True,
            orderBy="startTime",
        ),
        "find event for delete",
    )

    for event in events_result.get("items", []):
        event_title = event.get("summary", "")
        event_start = event.get("start", {}).get("dateTime") or event.get("start", {}).get("date")
        if not event_start:
            continue

        same_title = event_title.strip().lower() == title.strip().lower()
        same_start = abs((arrow.get(event_start).to("UTC") - target_start).total_seconds()) < 300
        if same_title and same_start:
            delete_google_event(event["id"])
            return True

    return False
