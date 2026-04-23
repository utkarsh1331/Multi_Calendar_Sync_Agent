import json
import os
from pathlib import Path

import arrow
import requests

from config import (
    FRESHA_API_LOCATION_ID,
    FRESHA_COOKIE_STATE_PATH,
    FRESHA_EMPLOYEE_ID,
    FRESHA_PROVIDER_ID,
)


GRAPHQL_URL = f"https://staff-working-hours-api.fresha.com/graphql?__pid={FRESHA_PROVIDER_ID}"


BLOCKED_TIME_FRAGMENT = """
fragment BlockedTimeOccurrence on BlockedTimeOccurrence {
  id
  seriesId
  employeeId
  blockedTimeGroup {
    id
    employeeIds
    __typename
  }
  locationId
  date
  scheduleEndDate
  startTime
  endTime
  title
  note
  allowOnlineBooking
  repeat {
    type
    frequency
    interval
    count
    weekDays
    __typename
  }
  blockedTimeType {
    id
    name
    emoji
    __typename
  }
  __typename
}
"""


def _state_path() -> Path:
    path = Path(FRESHA_COOKIE_STATE_PATH)
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    return path


def _session() -> requests.Session:
    path = _state_path()
    if not path.exists():
        raise RuntimeError(
            f"Fresha cookie state not found at {path}. Run scripts/export_fresha_state.py first."
        )

    state = json.loads(path.read_text(encoding="utf-8"))
    session = requests.Session()
    session.headers.update(
        {
            "accept": "application/json",
            "content-type": "application/json",
            "origin": "https://partners.fresha.com",
            "referer": "https://partners.fresha.com/",
            "user-agent": state.get("user_agent")
            or "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "Chrome/147.0.0.0 Safari/537.36",
        }
    )
    for cookie in state.get("cookies", []):
        domain = cookie.get("domain") or ".fresha.com"
        session.cookies.set(
            cookie["name"],
            cookie["value"],
            domain=domain,
            path=cookie.get("path") or "/",
        )
    return session


def _graphql(operation_name: str, query: str, variables: dict) -> dict:
    response = _session().post(
        GRAPHQL_URL,
        json={
            "operationName": operation_name,
            "query": query,
            "variables": variables,
        },
        timeout=20,
    )
    response.raise_for_status()
    data = response.json()
    if data.get("errors"):
        raise RuntimeError(f"Fresha GraphQL error: {data['errors']}")
    return data.get("data") or {}


def _date_and_time(value: str) -> tuple[str, str]:
    dt = arrow.get(value).to("Asia/Kolkata")
    return dt.format("YYYY-MM-DD"), dt.format("HH:mm:ss")


def _blocked_time_input(title: str, start_time: str, end_time: str, note: str = "") -> dict:
    start_date, start_clock = _date_and_time(start_time)
    end_date, end_clock = _date_and_time(end_time)
    return {
        "allowOnlineBooking": False,
        "blockedTimeGroup": {"employeeIds": [FRESHA_EMPLOYEE_ID]},
        "employeeId": FRESHA_EMPLOYEE_ID,
        "endDate": end_date,
        "endTime": end_clock,
        "locationId": FRESHA_API_LOCATION_ID,
        "note": note or "",
        "repeat": {"type": "NONE"},
        "startDate": start_date,
        "startTime": start_clock,
        "title": title,
    }


def create_blocked_time(title: str, start_time: str, end_time: str, note: str = "") -> str:
    query = """
    mutation createBlockedTime($input: BlockedTimeInput!) {
      createBlockedTime(input: $input) {
        id
        __typename
      }
    }
    """
    data = _graphql(
        "createBlockedTime",
        query,
        {"input": _blocked_time_input(title, start_time, end_time, note)},
    )
    return data["createBlockedTime"]["id"]


def update_blocked_time(
    blocked_time_id: str,
    title: str,
    start_time: str,
    end_time: str,
    note: str = "",
) -> str:
    query = """
    mutation updateBlockedTime($id: IID!, $input: BlockedTimeInput!) {
      updateBlockedTime(id: $id, input: $input) {
        id
        __typename
      }
    }
    """
    data = _graphql(
        "updateBlockedTime",
        query,
        {
            "id": str(blocked_time_id).split("+", 1)[0],
            "input": _blocked_time_input(title, start_time, end_time, note),
        },
    )
    return data["updateBlockedTime"]["id"]


def list_blocked_time_occurrences(date: str) -> list[dict]:
    query = (
        """
        query blockedTimeOccurrences($dateFrom: Date!, $dateTo: Date!, $locationId: IID!, $employeeIds: [IID!]!) {
          blockedTimeOccurrences(
            employeeIds: $employeeIds
            locationId: $locationId
            fromDate: $dateFrom
            toDate: $dateTo
          ) {
            ...BlockedTimeOccurrence
            __typename
          }
        }
        """
        + BLOCKED_TIME_FRAGMENT
    )
    data = _graphql(
        "blockedTimeOccurrences",
        query,
        {
            "dateFrom": date,
            "dateTo": date,
            "locationId": FRESHA_API_LOCATION_ID,
            "employeeIds": [FRESHA_EMPLOYEE_ID],
        },
    )
    return data.get("blockedTimeOccurrences") or []


def list_blocked_time_occurrences_range(date_from: str, date_to: str) -> list[dict]:
    query = (
        """
        query blockedTimeOccurrences($dateFrom: Date!, $dateTo: Date!, $locationId: IID!, $employeeIds: [IID!]!) {
          blockedTimeOccurrences(
            employeeIds: $employeeIds
            locationId: $locationId
            fromDate: $dateFrom
            toDate: $dateTo
          ) {
            ...BlockedTimeOccurrence
            __typename
          }
        }
        """
        + BLOCKED_TIME_FRAGMENT
    )
    data = _graphql(
        "blockedTimeOccurrences",
        query,
        {
            "dateFrom": date_from,
            "dateTo": date_to,
            "locationId": FRESHA_API_LOCATION_ID,
            "employeeIds": [FRESHA_EMPLOYEE_ID],
        },
    )
    return data.get("blockedTimeOccurrences") or []


def find_blocked_time(title: str, start_time: str | None = None) -> dict | None:
    target_date = arrow.get(start_time).to("Asia/Kolkata").format("YYYY-MM-DD") if start_time else arrow.now("Asia/Kolkata").format("YYYY-MM-DD")
    target_clock = arrow.get(start_time).to("Asia/Kolkata").format("HH:mm:ss") if start_time else None
    needle = " ".join((title or "").lower().split())
    for occurrence in list_blocked_time_occurrences(target_date):
        occ_title = " ".join((occurrence.get("title") or "").lower().split())
        if needle and needle not in occ_title:
            continue
        if target_clock and occurrence.get("startTime") != target_clock:
            continue
        return occurrence
    return None


def find_blocked_times(title: str, start_time: str | None = None) -> list[dict]:
    target_date = arrow.get(start_time).to("Asia/Kolkata").format("YYYY-MM-DD") if start_time else arrow.now("Asia/Kolkata").format("YYYY-MM-DD")
    target_clock = arrow.get(start_time).to("Asia/Kolkata").format("HH:mm:ss") if start_time else None
    needle = " ".join((title or "").lower().split())
    matches = []
    for occurrence in list_blocked_time_occurrences(target_date):
        occ_title = " ".join((occurrence.get("title") or "").lower().split())
        if needle and needle not in occ_title:
            continue
        if target_clock and occurrence.get("startTime") != target_clock:
            continue
        matches.append(occurrence)
    return matches


def delete_blocked_time(blocked_time_id: str, date: str | None = None) -> str:
    series_id = str(blocked_time_id).split("+", 1)[0]
    candidates = [
        (
            "deleteBlockedTime",
            """
            mutation deleteBlockedTime($id: IID!, $deleteOption: DeleteBlockedTimeOption) {
              deleteBlockedTime(id: $id, deleteOption: $deleteOption) {
                id
                __typename
              }
            }
            """,
            {"id": series_id, "deleteOption": "SINGLE"},
        ),
        (
            "deleteBlockedTime",
            """
            mutation deleteBlockedTime($id: IID!, $date: Date!) {
              deleteBlockedTime(id: $id, date: $date) {
                id
                __typename
              }
            }
            """,
            {"id": series_id, "date": date},
        ),
        (
            "deleteBlockedTime",
            """
            mutation deleteBlockedTime($id: IID!) {
              deleteBlockedTime(id: $id) {
                id
                __typename
              }
            }
            """,
            {"id": series_id},
        ),
    ]
    errors = []
    for operation_name, query, variables in candidates:
        if any(value is None for value in variables.values()):
            continue
        try:
            _graphql(operation_name, query, variables)
            return series_id
        except Exception as exc:
            errors.append(str(exc))
    raise RuntimeError("Fresha deleteBlockedTime failed: " + " | ".join(errors))


def delete_blocked_time_by_match(title: str, start_time: str) -> str:
    occurrence = find_blocked_time(title, start_time)
    if not occurrence:
        return "already_absent"
    return delete_blocked_time(occurrence["seriesId"], occurrence["date"])


def delete_all_blocked_times_by_match(title: str, start_time: str) -> list[str]:
    deleted = []
    for occurrence in find_blocked_times(title, start_time):
        deleted.append(delete_blocked_time(occurrence["seriesId"], occurrence["date"]))
    return deleted
