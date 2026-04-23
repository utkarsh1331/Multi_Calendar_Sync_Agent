import json
import re
import logging
import arrow
from groq import Groq
from config import GROQ_API_KEY, GROQ_MODEL
from agents.mcp_tools import (
    GROQ_TOOLS,
    execute_tool,
    tool_check_conflicts,
    tool_delete_event,
    tool_edit_event,
    tool_find_free_slots,
    tool_schedule_event,
)

SYSTEM_MESSAGE = """
You are a highly capable AI Calendar Coordinator managing three platforms simultaneously:
Google Calendar, Fresha, and Schedulista.

Your job is to keep all three calendars perfectly in sync. When a user asks you to add,
edit, or delete an event, you act on ALL THREE platforms at once.

## Tools available
- **check_conflicts** — always call this FIRST for any add or edit request.
- **find_free_slots** — call when a conflict is found, to offer alternative times.
- **schedule_event** — create a NEW event on all 3 platforms.
- **edit_event** — update an EXISTING event (title, date, start time, end time, or any combination) on all 3 platforms.
  Use when user clearly refers to an existing event, e.g. "move dinner", "reschedule
  my client call", "change tea break", "rename meeting", "move meeting from April 25
  to April 26", or "update appointment".
- **delete_event** — remove an event from all 3 platforms.
  Use when user says: "cancel", "remove", "delete", "drop".

## Conflict resolution rules
1. If check_conflicts returns conflicts → do NOT schedule/edit immediately.
2. Call find_free_slots to find alternative times.
3. When calling find_free_slots, pass:
   - `duration_minutes` as an integer, never a string
   - `search_from` equal to the user's originally requested start time
4. Present the user with MULTIPLE clear options (Option A, Option B, Option C, etc.).
5. Only present options that were returned by the tool. Never invent or adjust times yourself.
6. Wait for the user to choose before proceeding.

## Important rules
- When providing ISO times, PRESERVE the exact timezone offset from Current Time
  (e.g., +05:30). DO NOT convert to UTC when calling tools.
- Interpret AM/PM literally in the user's local timezone: 7 PM is 19:00 +05:30,
  8 PM is 20:00 +05:30, and 7 AM is 07:00 +05:30.
- A single event must appear EXACTLY ONCE on each platform. Never double-book.
- When editing, always call check_conflicts with the NEW time before calling edit_event.
- Date-only edits are still edits: pass the new date as `new_start_time` and keep the
  original duration unless the user gives a new end time.
- When editing and the user gives the original date/time ("from 8 PM", "currently at 8 PM"),
  pass that value as `current_start_time` to edit_event so the correct event is selected.
- When deleting and the user gives a date/time, pass that value as `start_time` to delete_event.
- When the user says "fix my schedule on DATE at TIME for TITLE/DURATION",
  parse that as creating a new event unless they clearly mention changing an existing event.
- When the user says something like "fix my tea break at 5 PM to 5:30 PM on April 17",
  parse this as an EDIT of an existing event named "tea break".
- For alternative slot suggestions, preserve the user's requested date/time intent by searching from
  the requested start time, not from the current time.
- After completing any operation, confirm to the user which platforms were updated.
"""


def get_groq_client():
    return Groq(api_key=GROQ_API_KEY)


MONTHS = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}


def _last_user_text(messages) -> str:
    for message in reversed(messages):
        if message.get("role") == "user":
            return str(message.get("content") or "").strip()
    return ""


def _parse_date(text: str):
    match = re.search(
        r"\b(\d{1,2})(?:st|nd|rd|th)?\s+"
        r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
        r"aug(?:ust)?|sep(?:t|tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
        r"\s+(\d{4})\b",
        text,
        re.IGNORECASE,
    )
    if not match:
        return None
    day = int(match.group(1))
    month = MONTHS[match.group(2).lower()]
    year = int(match.group(3))
    return year, month, day


def _parse_time(value: str):
    if not value:
        return None
    explicit = re.search(r"\((\d{1,2}):(\d{2})\)", value)
    if explicit:
        return int(explicit.group(1)), int(explicit.group(2))

    match = re.search(r"\b(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", value, re.IGNORECASE)
    if not match:
        match = re.search(r"\b([01]?\d|2[0-3]):([0-5]\d)\b", value)
        if not match:
            return None
        return int(match.group(1)), int(match.group(2))

    hour = int(match.group(1))
    minute = int(match.group(2) or 0)
    meridiem = match.group(3).lower()
    if meridiem == "pm" and hour != 12:
        hour += 12
    if meridiem == "am" and hour == 12:
        hour = 0
    return hour, minute


def _parse_duration_minutes(text: str) -> int:
    match = re.search(r"\bfor\s+(\d+(?:\.\d+)?)\s*(hour|hours|hr|hrs|minute|minutes|min|mins)\b", text, re.IGNORECASE)
    if not match:
        return 60
    value = float(match.group(1))
    unit = match.group(2).lower()
    return max(1, int(value * 60 if unit.startswith(("hour", "hr")) else value))


def _iso_for(date_parts, time_parts) -> str:
    year, month, day = date_parts
    hour, minute = time_parts
    return arrow.get(year, month, day, hour, minute, tzinfo="Asia/Kolkata").isoformat()


def _clean_title(title: str) -> str:
    title = re.sub(r"\b(event|appointment|schedule)\b", "", title or "", flags=re.IGNORECASE)
    title = re.sub(r"\s+", " ", title)
    return title.strip(" .,:;-")


def _format_tool_response(raw: str) -> str:
    try:
        data = json.loads(raw)
    except Exception:
        return raw
    if data.get("message"):
        return data["message"]
    if data.get("status") == "conflict":
        conflicts = data.get("conflicts") or []
        names = ", ".join(c.get("title", "busy event") for c in conflicts[:3])
        return f"That time is already busy{f' with {names}' if names else ''}. I did not create a duplicate event."
    return json.dumps(data)


async def _fallback_create(title: str, start_iso: str, end_iso: str, duration_minutes: int):
    conflict_raw = await tool_check_conflicts(start_iso, end_iso)
    conflict = json.loads(conflict_raw)
    if conflict.get("status") == "conflict":
        slots_raw = await tool_find_free_slots(duration_minutes, start_iso, 3)
        slots = json.loads(slots_raw).get("free_slots", [])
        options = []
        for idx, slot in enumerate(slots, start=1):
            try:
                start_label = arrow.get(slot["start_time"]).to("Asia/Kolkata").format("MMM D, YYYY h:mm A")
                end_label = arrow.get(slot["end_time"]).to("Asia/Kolkata").format("h:mm A")
                options.append(f"Option {idx}: {start_label} - {end_label}")
            except Exception:
                pass
        suffix = "\n" + "\n".join(options) if options else ""
        return {
            "role": "assistant",
            "content": (
                f"That time is already busy, so I did not create '{title}'."
                f"{suffix}"
            ),
        }

    result = await tool_schedule_event(title, start_iso, end_iso)
    return {"role": "assistant", "content": _format_tool_response(result)}


async def _try_rule_based_calendar_command(messages):
    text = _last_user_text(messages)
    if not text:
        return None
    lowered = text.lower()
    if not any(word in lowered for word in ["create", "schedule", "fix", "move", "reschedule", "change", "edit", "delete", "cancel", "remove", "drop"]):
        return None

    date_parts = _parse_date(text)
    if not date_parts:
        return None

    duration_minutes = _parse_duration_minutes(text)

    try:
        if any(word in lowered for word in ["delete", "cancel", "remove", "drop"]):
            title_match = re.search(
                r"\b(?:delete|cancel|remove|drop)\s+(.+?)\s+(?:on|at|from)\b",
                text,
                re.IGNORECASE,
            )
            title = _clean_title(title_match.group(1) if title_match else "")
            time_parts = _parse_time(text)
            if not title:
                return None
            start_iso = _iso_for(date_parts, time_parts) if time_parts else None
            result = await tool_delete_event(event_title=title, start_time=start_iso)
            return {"role": "assistant", "content": _format_tool_response(result)}

        if any(word in lowered for word in ["move", "reschedule", "change", "edit"]):
            edit_match = re.search(
                r"\b(?:move|reschedule|change|edit)\s+(.+?)\s+on\b.*?\bfrom\s+(.+?)\s+\bto\s+(.+?)(?:\s+\bfor\b|[.?!]|$)",
                text,
                re.IGNORECASE,
            )
            if not edit_match:
                return None
            title = _clean_title(edit_match.group(1))
            old_time = _parse_time(edit_match.group(2))
            new_time = _parse_time(edit_match.group(3))
            if not title or not old_time or not new_time:
                return None
            current_start = _iso_for(date_parts, old_time)
            new_start = _iso_for(date_parts, new_time)
            new_end = arrow.get(new_start).shift(minutes=duration_minutes).isoformat()
            result = await tool_edit_event(
                event_title=title,
                new_start_time=new_start,
                new_end_time=new_end,
                current_start_time=current_start,
            )
            return {"role": "assistant", "content": _format_tool_response(result)}

        create_match = re.search(
            r"\b(?:create|schedule|fix).*?\bat\s+(.+?)\s+\bfor\s+(.+?)\s+\bfor\s+\d",
            text,
            re.IGNORECASE,
        )
        if not create_match:
            return None
        time_parts = _parse_time(create_match.group(1))
        title = _clean_title(create_match.group(2))
        if not title or not time_parts:
            return None
        start_iso = _iso_for(date_parts, time_parts)
        end_iso = arrow.get(start_iso).shift(minutes=duration_minutes).isoformat()
        return await _fallback_create(title, start_iso, end_iso, duration_minutes)
    except Exception as exc:
        logging.exception("[CoordinatorFallback] Failed to handle prompt: %s", text)
        return {
            "role": "assistant",
            "content": f"I could not complete that calendar command automatically: {exc}",
        }

    return None


async def handle_user_chat(messages, current_time_context: str):
    fallback_response = await _try_rule_based_calendar_command(messages)
    if fallback_response:
        logging.info("[CoordinatorFallback] Handled calendar command without LLM.")
        return fallback_response

    client = get_groq_client()

    system_ctx = {
        "role": "system",
        "content": SYSTEM_MESSAGE + f"\n\nCurrent Time: {current_time_context}",
    }
    conversation = [system_ctx] + messages

    for _ in range(8):  # Allow up to 8 reasoning steps
        try:
            response = client.chat.completions.create(
                model=GROQ_MODEL,
                messages=conversation,
                tools=GROQ_TOOLS,
                tool_choice="auto",
            )
            response_message = response.choices[0].message
            content    = response_message.content or ""
            tool_calls = getattr(response_message, "tool_calls", None)

        except Exception as e:
            err_str = str(e)
            # Groq sometimes returns a partial generation in the error payload
            if "failed_generation" in err_str:
                match = re.search(r"'failed_generation':\s*'(.*?)'}", err_str)
                if match:
                    content = match.group(1).replace("\\'", "'")

                    class DummyMsg:
                        def __init__(self, c):
                            self.content = c
                            self.role = "assistant"

                    response_message = DummyMsg(content)
                    tool_calls = None
                else:
                    return {"role": "assistant", "content": f"Groq API Error: {err_str}"}
            else:
                return {"role": "assistant", "content": f"Groq API Error: {err_str}"}

        # Append assistant turn to conversation
        if hasattr(response_message, "model_dump"):
            conversation.append(response_message)
        else:
            conversation.append({"role": "assistant", "content": response_message.content})

        # Handle Llama 3 function-call leakage: <function=X>{json}</function>
        if not tool_calls and "<function=" in content:
            matches = re.finditer(r"<function=(\w+)[=>]?(.*?)</function>", content, re.DOTALL)
            mock_calls = []

            class MockCall:
                def __init__(self, name, args):
                    if args.startswith("="):
                        args = args[1:]
                    self.id = f"call_{name}"
                    self.function = self.Func(name, args)

                class Func:
                    def __init__(self, name, args):
                        self.name = name
                        self.arguments = args

            for m in matches:
                mock_calls.append(MockCall(m.group(1), m.group(2)))

            if mock_calls:
                tool_calls = mock_calls

        if tool_calls:
            for tool_call in tool_calls:
                print(f"[Coordinator] LLM called tool: {tool_call.function.name}")
                tool_result = await execute_tool(tool_call)
                conversation.append(
                    {
                        "tool_call_id": tool_call.id,
                        "role": "tool",
                        "name": tool_call.function.name,
                        "content": tool_result,
                    }
                )
            continue  # Let the LLM evaluate the tool result

        # No tool calls — return the final text response
        return {"role": "assistant", "content": response_message.content}

    return {
        "role": "assistant",
        "content": "I've reached the maximum reasoning steps. Please try rephrasing your request.",
    }
