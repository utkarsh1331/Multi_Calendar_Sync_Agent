import arrow
import json
import asyncio
import logging
import os
import re
import subprocess

# Setup File Logging
logging.basicConfig(
    filename="agent_sync.log",
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)
from services.reconciler import find_free_slot
from database.db import (
    get_overlapping_events,
    upsert_event,
    get_all_events,
    get_event_by_id,
    get_event_by_sync_id,
    soft_delete_event,
    update_event_fields,
    generate_sync_id,
    compute_event_hash,
    bot_created_id,
    is_real_platform_id,
)
from services.google_cal import (
    create_google_event,
    delete_google_event_by_match,
    delete_google_event,
    update_google_event_by_match,
    update_google_event,
)
from services.fresha_api import (
    create_blocked_time as create_fresha_blocked_time,
    delete_blocked_time as delete_fresha_blocked_time,
    delete_blocked_time_by_match as delete_fresha_blocked_time_by_match,
    find_blocked_time as find_fresha_blocked_time,
    update_blocked_time as update_fresha_blocked_time,
)


def _python_exec():
    venv_python = os.path.join("venv", "Scripts", "python.exe")
    return venv_python if os.path.exists(venv_python) else "python"


def _subprocess_error_details(res: subprocess.CompletedProcess) -> str:
    parts = []
    if res.stdout and res.stdout.strip():
        parts.append(f"stdout={res.stdout.strip()}")
    if res.stderr and res.stderr.strip():
        parts.append(f"stderr={res.stderr.strip()}")
    return " | ".join(parts) if parts else "no subprocess output"


def _delete_already_absent(details: str) -> bool:
    text = (details or "").lower()
    absent_markers = [
        "already absent",
        "not-found",
        "not found",
        "could not find visible event",
        "could not find event title candidates",
    ]
    still_present_markers = [
        "still visible",
        "did not remove",
        "delete action was not found",
        "drawer did not open",
        "event block did not open",
    ]
    return any(marker in text for marker in absent_markers) and not any(
        marker in text for marker in still_present_markers
    )


def _log_platform_action(action: str, title: str, statuses: dict, errors: list[str]) -> None:
    logging.info(
        "[CalendarAction] action=%s title=%r google=%s fresha=%s schedulista=%s status=%s errors=%s",
        action,
        title,
        statuses.get("google", "n/a"),
        statuses.get("fresha", "n/a"),
        statuses.get("schedulista", "n/a"),
        "success" if not errors else "partial",
        errors,
    )


def _clean_calendar_title(title: str) -> str:
    if not title:
        return ""
    title = re.sub(r"\[SyncID:\s*[^\]]+\]", "", title, flags=re.IGNORECASE)
    return " ".join(title.split()).strip()


def _bot_env() -> dict:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _log_bot_result(platform: str, action: str, res: subprocess.CompletedProcess) -> None:
    detail = _subprocess_error_details(res)
    logging.info(
        "[BotResult] platform=%s action=%s status=%s returncode=%s detail=%s",
        platform,
        action,
        "success" if res.returncode == 0 else "failed",
        res.returncode,
        detail[:1000],
    )


def _run_bot_sync(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=_bot_env(),
    )


async def _run_bot(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return await asyncio.to_thread(_run_bot_sync, cmd, timeout)


async def _find_event_for_action(
    event_title: str = None,
    event_id: int = None,
    start_time: str = None,
) -> dict | None:
    if event_id is not None:
        return await get_event_by_id(event_id)

    all_events = await get_all_events(include_deleted=False)
    if event_title and start_time:
        try:
            target_start = arrow.get(start_time).to("UTC")
            for event in all_events:
                if event_title.lower().strip() in event["title"].lower():
                    event_start = arrow.get(event["start_time"]).to("UTC")
                    if abs((event_start - target_start).total_seconds()) < 300:
                        return event
        except Exception:
            pass

    for event in all_events:
        if event_title and event_title.lower().strip() in event["title"].lower():
            return event
    return None


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------

async def tool_check_conflicts(start_time: str, end_time: str, exclude_id: int = None):
    """
    Checks if there are any conflicting events between start_time and end_time.
    Returns a JSON string of conflicts.
    """
    conflicts = await get_overlapping_events(start_time, end_time, exclude_id=exclude_id)
    if not conflicts:
        return json.dumps({"status": "clear", "conflicts": []})

    formatted = [
        {
            "id": c["id"],
            "title": c["title"],
            "start": c["start_time"],
            "end": c["end_time"],
            "platform": c["source_platform"],
        }
        for c in conflicts
    ]
    return json.dumps({"status": "conflict", "conflicts": formatted})


async def tool_find_free_slots(duration_minutes: int, search_from: str = None, limit: int = 3):
    """
    Finds up to 'limit' free slots. Loops find_free_slot iteratively.
    """
    try:
        duration_minutes = int(duration_minutes)
    except (TypeError, ValueError):
        return json.dumps({
            "status": "error",
            "message": f"Invalid duration_minutes: {duration_minutes!r}",
        })

    try:
        limit = int(limit)
    except (TypeError, ValueError):
        limit = 3

    if duration_minutes <= 0:
        return json.dumps({
            "status": "error",
            "message": "duration_minutes must be a positive integer.",
        })

    if limit <= 0:
        limit = 3

    slots = []
    current_search_from = search_from
    for _ in range(limit):
        slot = await find_free_slot(
            duration_minutes=duration_minutes, search_from=current_search_from
        )
        if not slot:
            break
        slots.append(slot)
        current_search_from = slot["end_time"]

    return json.dumps({
        "status": "success",
        "duration_minutes": duration_minutes,
        "search_from": search_from,
        "free_slots": slots,
    })


async def tool_schedule_event(title: str, start_time: str, end_time: str):
    """
    Schedules a NEW event across Google, Fresha, and Schedulista and updates the local DB.
    """
    logging.info(
        f"[schedule_event] title='{title}', start='{start_time}', end='{end_time}'"
    )
    try:
        # Normalise to IST
        try:
            start_iso = arrow.get(start_time).to("Asia/Kolkata").isoformat()
            end_iso   = arrow.get(end_time).to("Asia/Kolkata").isoformat()
        except Exception:
            start_iso, end_iso = start_time, end_time

        # ---- Intelligent Duplicate/Retry Check ----
        all_events = await get_all_events(include_deleted=False)
        input_start_utc = arrow.get(start_iso).to("UTC").isoformat()
        existing_event = None
        for e in all_events:
            db_start_utc = arrow.get(e["start_time"]).to("UTC").isoformat()
            if e["title"].lower().strip() == title.lower().strip() and db_start_utc == input_start_utc:
                existing_event = e
                break

        if existing_event:
            sync_id = existing_event["sync_id"]
            msg = f"Event '{title}' at {start_iso} already exists (SyncID: {sync_id}). checking missing syncs."
            logging.info(f"[schedule_event] {msg}")
            
            # Identify what needs syncing
            to_google = not is_real_platform_id(existing_event.get("google_id"))
            existing_fresha_id = str(existing_event.get("fresha_id") or "")
            existing_lista_id = str(existing_event.get("lista_id") or "")
            to_fresha = not existing_fresha_id or existing_fresha_id == "success" or existing_fresha_id.startswith("fresha_fail_")
            to_lista = not existing_lista_id or existing_lista_id == "success" or existing_lista_id.startswith("lista_fail_")
            
            if not (to_google or to_fresha or to_lista):
                return json.dumps({"status": "success", "message": f"Event '{title}' already fully synced.", "sync_id": sync_id})
        else:
            sync_id = generate_sync_id()
            to_google, to_fresha, to_lista = True, True, True

        conflicts = await get_overlapping_events(start_iso, end_iso)
        conflicts = [
            event for event in conflicts
            if not (
                existing_event
                and event.get("id") == existing_event.get("id")
            )
        ]
        if conflicts and not existing_event:
            conflict_list = [
                {"title": c["title"], "start": c["start_time"], "end": c["end_time"]}
                for c in conflicts
            ]
            return json.dumps({
                "status": "conflict",
                "message": f"Cannot create '{title}'. The requested time overlaps {len(conflicts)} existing event(s).",
                "conflicts": conflict_list,
            })

        description = f"[SyncID: {sync_id}]"
        logging.info(f"[schedule_event] ID: {sync_id}. Planning: Google={to_google}, Fresha={to_fresha}, Lista={to_lista}")

        g_id = existing_event["google_id"] if existing_event else None
        f_id = existing_event["fresha_id"] if existing_event else None
        l_id = existing_event["lista_id"]  if existing_event else None
        errors = []

        async def create_google_task():
            try:
                created_id = await asyncio.to_thread(
                    create_google_event, title, start_iso, end_iso, description
                )
                logging.info(f"[Google] Created: {created_id}")
                return "google", created_id, None
            except Exception as e:
                logging.error(f"[Google] Error: {e}")
                return "google", f"google_fail_{arrow.now().timestamp()}", f"Google: {str(e)}"

        async def create_fresha_task():
            try:
                fresha_id = await asyncio.to_thread(
                    create_fresha_blocked_time, title, start_iso, end_iso, description
                )
                logging.info("[Fresha API] Added blocked time: %s", fresha_id)
                return "fresha", fresha_id, None
            except Exception as api_error:
                logging.warning("[Fresha API] Create failed; falling back to bot: %s", api_error)
            try:
                res = await _run_bot(
                    [_python_exec(), "-m", "bots.fresha_bot", "add", title, start_iso, end_iso, description],
                    timeout=180,
                )
                _log_bot_result("fresha", "create", res)
                if res.returncode == 0:
                    logging.info("[Fresha] Added successfully")
                    return "fresha", bot_created_id("fresha", sync_id), None
                logging.error(f"[Fresha] Error: {_subprocess_error_details(res)}")
                return "fresha", f_id, f"Fresha failed (code {res.returncode})"
            except Exception as e:
                logging.error(f"[Fresha] Error: {e}")
                return "fresha", f_id, f"Fresha: {str(e)}"

        async def create_lista_task():
            logging.info("[Schedulista] Skipping bot create; Google Calendar sync is authoritative.")
            return "schedulista", l_id or bot_created_id("schedulista", sync_id), None

        create_tasks = []
        if to_google:
            create_tasks.append(create_google_task())
        if to_fresha:
            create_tasks.append(create_fresha_task())
        if to_lista:
            create_tasks.append(create_lista_task())

        for platform, value, error in await asyncio.gather(*create_tasks):
            if platform == "google":
                g_id = value
            elif platform == "fresha":
                f_id = value
            elif platform == "schedulista":
                l_id = value
            if error:
                errors.append(error)

        # Update or Insert DB via upsert_event
        db_id = await upsert_event(
            title       = title,
            start_time  = start_iso,
            end_time    = end_iso,
            description = description,
            sync_id     = sync_id,
            google_id   = g_id,
            fresha_id   = f_id,
            lista_id    = l_id,
            source_platform="agent"
        )

        status = "success" if not errors else "partial"
        _log_platform_action(
            "create",
            title,
            {
                "google": "success" if is_real_platform_id(g_id) else ("skipped" if not to_google else "failed"),
                "fresha": "success" if f_id and "fail" not in str(f_id) else ("skipped" if not to_fresha else "failed"),
                "schedulista": "success" if l_id and "fail" not in str(l_id) else ("skipped" if not to_lista else "failed"),
            },
            errors,
        )
        msg_parts = []
        if is_real_platform_id(g_id): msg_parts.append("Google")
        if to_fresha and not any(str(err).startswith("Fresha") for err in errors): msg_parts.append("Fresha")
        if to_lista and not any(str(err).startswith("Schedulista") for err in errors): msg_parts.append("Schedulista")
        
        msg_out = f"Event '{title}' processed (SyncID: {sync_id}). Synced: {msg_parts}. Errors: {errors if errors else 'None'}"
        
        return json.dumps({"status": status, "message": msg_out, "sync_id": sync_id, "db_id": db_id})

        msg = (
            f"Event '{title}' created (SyncID: {sync_id}). "
            f"Google: {g_id[:8]}…, Fresha: {fresha_status}, Schedulista: {lista_status}."
        )
        logging.info(f"[schedule_event] {msg}")
        return json.dumps({"status": "success", "message": msg})

    except Exception as e:
        logging.error(f"[schedule_event] Fatal: {e}")
        return json.dumps({"status": "error", "message": str(e)})


async def tool_edit_event(
    event_title: str,
    new_title: str = None,
    new_start_time: str = None,
    new_end_time: str = None,
    event_id: int = None,
    current_start_time: str = None,
):
    """
    Edits an existing event across all three platforms.
    Finds the event in the DB by title (fuzzy), then updates Google + bots.
    """
    logging.info(
        f"[edit_event] Searching for '{event_title}', "
        f"new_title='{new_title}', new_start='{new_start_time}', new_end='{new_end_time}'"
    )
    try:
        db_evt = await _find_event_for_action(
            event_title=event_title,
            event_id=event_id,
            start_time=current_start_time,
        )

        if not db_evt or db_evt.get("is_deleted"):
            return json.dumps({
                "status": "error",
                "message": f"No active event found matching '{event_title or event_id}'.",
            })

        # Resolve final values. If only the start/date changes, preserve the
        # original duration so partial edits do not leave the old end behind.
        old_start_arrow = arrow.get(db_evt["start_time"]).to("Asia/Kolkata")
        old_end_arrow = arrow.get(db_evt["end_time"]).to("Asia/Kolkata")
        original_duration = old_end_arrow - old_start_arrow

        final_title = new_title.strip() if isinstance(new_title, str) and new_title.strip() else db_evt["title"]
        final_start_arrow = (
            arrow.get(new_start_time).to("Asia/Kolkata")
            if new_start_time
            else old_start_arrow
        )
        final_end_arrow = (
            arrow.get(new_end_time).to("Asia/Kolkata")
            if new_end_time
            else final_start_arrow + original_duration
        )

        if final_end_arrow <= final_start_arrow:
            return json.dumps({
                "status": "error",
                "message": "End time must be after start time.",
            })

        final_start = final_start_arrow.isoformat()
        final_end = final_end_arrow.isoformat()

        # Conflict check for the new time (excluding the event itself)
        conflicts = await get_overlapping_events(final_start, final_end, exclude_id=db_evt["id"])
        if conflicts:
            conflict_list = [
                {"title": c["title"], "start": c["start_time"], "end": c["end_time"]}
                for c in conflicts
            ]
            return json.dumps({
                "status": "conflict",
                "message": f"The new time slot conflicts with {len(conflicts)} existing event(s).",
                "conflicts": conflict_list,
            })

        sync_id     = db_evt.get("sync_id") or generate_sync_id()
        description = f"[SyncID: {sync_id}]"
        old_title   = db_evt["title"]
        old_bot_title = _clean_calendar_title(old_title)
        final_bot_title = _clean_calendar_title(final_title)
        old_start   = db_evt["start_time"]
        errors = []

        google_status = "skipped"
        fresha_status = "skipped"
        lista_status = "skipped"

        async def edit_google_task():
            try:
                if is_real_platform_id(db_evt.get("google_id")):
                    await asyncio.to_thread(
                        update_google_event,
                        db_evt["google_id"],
                        final_title,
                        final_start,
                        final_end,
                        description,
                    )
                    return "google", "success", None

                updated = await asyncio.to_thread(
                    update_google_event_by_match,
                    old_title,
                    old_start,
                    final_title,
                    final_start,
                    final_end,
                    description,
                )
                if updated:
                    return "google", "success", None
                return "google", "not found", "Google: matching event not found"
            except Exception as e:
                logging.error(f"[Google Edit] {e}")
                return "google", f"failed: {e}", f"Google: {e}"

        async def edit_fresha_task():
            try:
                fresha_id = db_evt.get("fresha_id")
                if not is_real_platform_id(fresha_id):
                    occurrence = await asyncio.to_thread(
                        find_fresha_blocked_time, old_bot_title, old_start
                    )
                    fresha_id = occurrence.get("seriesId") if occurrence else None
                if fresha_id:
                    await asyncio.to_thread(
                        update_fresha_blocked_time,
                        fresha_id,
                        final_bot_title,
                        final_start,
                        final_end,
                        description,
                    )
                    return "fresha", "success", None
                created_id = await asyncio.to_thread(
                    create_fresha_blocked_time,
                    final_bot_title,
                    final_start,
                    final_end,
                    description,
                )
                logging.info("[Fresha API] Edit target not found; created replacement: %s", created_id)
                return "fresha", "success (replace)", None
            except Exception as api_error:
                logging.warning("[Fresha API] Edit failed; falling back to bot: %s", api_error)
            try:
                res = await _run_bot(
                    [_python_exec(), "-m", "bots.fresha_bot",
                     "edit", old_bot_title, old_start, final_bot_title, final_start, final_end, description],
                )
                _log_bot_result("fresha", "edit", res)
                if res.returncode == 0:
                    return "fresha", "success", None
                logging.info("[Fresha Edit] Direct edit failed; trying delete + add fallback.")
                delete_res = await _run_bot(
                    [_python_exec(), "-m", "bots.fresha_bot", "delete", old_bot_title, old_start],
                )
                _log_bot_result("fresha", "edit-fallback-delete", delete_res)
                delete_details = _subprocess_error_details(delete_res)
                if delete_res.returncode != 0 and not _delete_already_absent(delete_details):
                    return "fresha", f"failed: {delete_details[:160]}", f"Fresha: {delete_details[:220]}"
                add_res = await _run_bot(
                    [_python_exec(), "-m", "bots.fresha_bot", "add", final_bot_title, final_start, final_end, description],
                )
                _log_bot_result("fresha", "edit-fallback-add", add_res)
                if add_res.returncode == 0:
                    return "fresha", "success (replace)", None
                add_details = _subprocess_error_details(add_res)
                return "fresha", f"failed: {add_details[:160]}", f"Fresha: {add_details[:220]}"
                details = _subprocess_error_details(res)
                return "fresha", f"failed: {details[:160]}", f"Fresha: {details[:220]}"
            except Exception as e:
                return "fresha", f"failed: {e}", f"Fresha: {e}"

        async def edit_lista_task():
            logging.info("[Schedulista] Skipping bot edit; Google Calendar sync is authoritative.")
            return "schedulista", "google sync", None

        for platform, status_text, error in await asyncio.gather(
            edit_google_task(),
            edit_fresha_task(),
            edit_lista_task(),
        ):
            if platform == "google":
                google_status = status_text
            elif platform == "fresha":
                fresha_status = status_text
            elif platform == "schedulista":
                lista_status = status_text
            if error:
                errors.append(error)

        # ---- Update DB ----
        if not errors:
            await update_event_fields(
                db_evt["id"],
                final_title,
                final_start,
                final_end,
                description,
                sync_id=sync_id,
            )
            status = "success"
        else:
            status = "partial"

        msg = (
            f"Event '{old_title}' updated to '{final_title}' "
            f"({final_start} - {final_end}). "
            f"Google: {google_status}, Fresha: {fresha_status}, Schedulista: {lista_status}."
        )
        _log_platform_action(
            "edit",
            old_title,
            {"google": google_status, "fresha": fresha_status, "schedulista": lista_status},
            errors,
        )
        logging.info(f"[edit_event] {msg}")
        return json.dumps({"status": status, "message": msg, "errors": errors})

    except Exception as e:
        logging.error(f"[edit_event] Fatal: {e}")
        return json.dumps({"status": "error", "message": str(e)})


async def tool_delete_event(
    event_title: str = None,
    event_id: int = None,
    start_time: str = None,
):
    """
    Deletes an existing event from all three platforms and soft-deletes from DB.
    """
    logging.info(f"[delete_event] Searching for title='{event_title}', id='{event_id}'")
    try:
        db_evt = await _find_event_for_action(
            event_title=event_title,
            event_id=event_id,
            start_time=start_time,
        )

        if not db_evt or db_evt.get("is_deleted"):
            return json.dumps({
                "status": "error",
                "message": f"No active event found matching '{event_title or event_id}'.",
            })

        title = db_evt["title"]
        bot_title = _clean_calendar_title(title)
        start = db_evt["start_time"]
        end = db_evt["end_time"]
        errors = []

        google_status = "skipped"
        fresha_status = "skipped"
        lista_status = "skipped"

        async def delete_google_task():
            try:
                if is_real_platform_id(db_evt.get("google_id")):
                    await asyncio.to_thread(delete_google_event, db_evt["google_id"])
                    return "google", "success", None
                deleted = await asyncio.to_thread(delete_google_event_by_match, title, start, end)
                return "google", "success" if deleted else "already absent", None
            except Exception as e:
                logging.error(f"[Google Delete] {e}")
                return "google", f"failed: {e}", f"Google: {e}"

        async def delete_fresha_task():
            try:
                fresha_id = db_evt.get("fresha_id")
                if is_real_platform_id(fresha_id):
                    await asyncio.to_thread(
                        delete_fresha_blocked_time,
                        fresha_id,
                        arrow.get(start).to("Asia/Kolkata").format("YYYY-MM-DD"),
                    )
                    return "fresha", "success", None
                deleted_id = await asyncio.to_thread(
                    delete_fresha_blocked_time_by_match, bot_title, start
                )
                return "fresha", "already absent" if deleted_id == "already_absent" else "success", None
            except Exception as api_error:
                logging.warning("[Fresha API] Delete failed; falling back to bot: %s", api_error)
            try:
                res = await _run_bot(
                    [_python_exec(), "-m", "bots.fresha_bot", "delete", bot_title, start],
                )
                _log_bot_result("fresha", "delete", res)
                details = _subprocess_error_details(res)
                if res.returncode == 0:
                    return "fresha", "success", None
                if _delete_already_absent(details):
                    return "fresha", "already absent", None
                return "fresha", f"failed: {details[:160]}", f"Fresha: {details[:220]}"
            except Exception as e:
                return "fresha", f"failed: {e}", f"Fresha: {e}"

        async def delete_lista_task():
            logging.info("[Schedulista] Skipping bot delete; Google Calendar sync is authoritative.")
            return "schedulista", "google sync", None

        for platform, status_text, error in await asyncio.gather(
            delete_google_task(),
            delete_fresha_task(),
            delete_lista_task(),
        ):
            if platform == "google":
                google_status = status_text
            elif platform == "fresha":
                fresha_status = status_text
            elif platform == "schedulista":
                lista_status = status_text
            if error:
                errors.append(error)

        # ---- Soft-delete in DB ----
        if not errors:
            await soft_delete_event(db_evt["id"])
            status = "success"
        else:
            status = "partial"

        msg = (
            f"Event '{title}' deleted. "
            f"Google: {google_status}, Fresha: {fresha_status}, Schedulista: {lista_status}."
        )
        _log_platform_action(
            "delete",
            title,
            {"google": google_status, "fresha": fresha_status, "schedulista": lista_status},
            errors,
        )
        logging.info(f"[delete_event] {msg}")
        return json.dumps({"status": status, "message": msg, "errors": errors})

    except Exception as e:
        logging.error(f"[delete_event] Fatal: {e}")
        return json.dumps({"status": "error", "message": str(e)})


# ---------------------------------------------------------------------------
# Groq Tool Schema definitions
# ---------------------------------------------------------------------------

GROQ_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "check_conflicts",
            "description": (
                "Check if a time slot conflicts with any existing events on the calendar. "
                "Always call this BEFORE scheduling or editing an event."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_time": {
                        "type": "string",
                        "description": "ISO 8601 start time, e.g. 2026-04-17T17:00:00+05:30",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "ISO 8601 end time, e.g. 2026-04-17T17:30:00+05:30",
                    },
                },
                "required": ["start_time", "end_time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "find_free_slots",
            "description": "Find upcoming free time slots on the calendar.",
            "parameters": {
                "type": "object",
                "properties": {
                    "duration_minutes": {
                        "type": "integer",
                        "description": "Duration of the event in minutes, e.g. 60",
                    },
                    "search_from": {
                        "type": "string",
                        "description": "Optional ISO 8601 time to start looking from. Default is now.",
                    },
                    "limit": {
                        "type": "integer",
                        "description": "How many free slots to return. Default 3.",
                    },
                },
                "required": ["duration_minutes"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "schedule_event",
            "description": (
                "Create a NEW event on Google Calendar, Fresha, and Schedulista simultaneously. "
                "Only call this after check_conflicts returns 'clear' and the user confirms."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Title of the event"},
                    "start_time": {
                        "type": "string",
                        "description": "ISO 8601 start time, e.g. 2026-04-17T17:00:00+05:30",
                    },
                    "end_time": {
                        "type": "string",
                        "description": "ISO 8601 end time, e.g. 2026-04-17T17:30:00+05:30",
                    },
                },
                "required": ["title", "start_time", "end_time"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "edit_event",
            "description": (
                "Edit (update) an existing event title, date, start time, end time, or any combination on all three platforms. "
                "Use this for date-only moves as well as time changes, for example moving an event from April 25 to April 26. "
                "Use when the user says 'fix', 'move', 'reschedule', 'change', 'rename', or 'update'. "
                "Always call check_conflicts first with the NEW time slot before editing."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "event_title": {
                        "type": "string",
                        "description": "Current title of the event to find (partial match allowed)",
                    },
                    "new_title": {
                        "type": "string",
                        "description": "New title for the event (omit to keep existing title)",
                    },
                    "new_start_time": {
                        "type": "string",
                        "description": "New ISO 8601 start date/time. Use this for changing the date, start time, or both. Omit to keep existing start.",
                    },
                    "new_end_time": {
                        "type": "string",
                        "description": "New ISO 8601 end date/time. Omit to preserve the existing duration when the start changes.",
                    },
                    "current_start_time": {
                        "type": "string",
                        "description": "Current/original ISO 8601 start time of the event, if the user gave it.",
                    },
                },
                "required": ["event_title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "delete_event",
            "description": (
                "Delete an existing event from all three platforms. "
                "Use when the user says 'cancel', 'remove', 'delete', or 'drop' an event."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "event_title": {
                        "type": "string",
                        "description": "Title of the event to delete (partial match allowed)",
                    },
                    "start_time": {
                        "type": "string",
                        "description": "ISO 8601 start time of the event to delete, if the user gave a date/time.",
                    },
                },
                "required": ["event_title"],
            },
        },
    },
]


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


def _normalise_tool_args(name: str, raw_args: str):
    try:
        args = json.loads(raw_args or "{}")
    except json.JSONDecodeError:
        return None, "Invalid JSON in tool arguments"

    if isinstance(args, dict):
        return args, None

    if isinstance(args, list):
        if len(args) == 1 and isinstance(args[0], dict):
            return args[0], None

        positional_keys = {
            "check_conflicts": ["start_time", "end_time", "exclude_id"],
            "find_free_slots": ["duration_minutes", "search_from", "limit"],
            "schedule_event": ["title", "start_time", "end_time"],
            "edit_event": [
                "event_title",
                "new_title",
                "new_start_time",
                "new_end_time",
                "current_start_time",
            ],
            "delete_event": ["event_title", "start_time"],
        }.get(name)

        if positional_keys:
            return {
                key: value
                for key, value in zip(positional_keys, args)
                if value not in (None, "")
            }, None

    return None, f"Tool arguments for {name} must be a JSON object"


async def execute_tool(tool_call):
    name = tool_call.function.name
    args, error = _normalise_tool_args(name, tool_call.function.arguments)
    if error:
        logging.error("[execute_tool] %s: %s raw=%r", name, error, tool_call.function.arguments)
        return json.dumps({"status": "error", "message": error})

    required_args = {
        "check_conflicts": ["start_time", "end_time"],
        "find_free_slots": ["duration_minutes"],
        "schedule_event": ["title", "start_time", "end_time"],
        "edit_event": ["event_title"],
        "delete_event": ["event_title"],
    }.get(name, [])
    missing = [key for key in required_args if key not in args]
    if missing:
        message = f"Missing required argument(s) for {name}: {', '.join(missing)}"
        logging.error("[execute_tool] %s raw=%r", message, tool_call.function.arguments)
        return json.dumps({"status": "error", "message": message})

    if name == "check_conflicts":
        return await tool_check_conflicts(
            args["start_time"],
            args["end_time"],
            exclude_id=args.get("exclude_id"),
        )
    elif name == "find_free_slots":
        return await tool_find_free_slots(
            args["duration_minutes"],
            args.get("search_from"),
            args.get("limit", 3),
        )
    elif name == "schedule_event":
        return await tool_schedule_event(
            args["title"], args["start_time"], args["end_time"]
        )
    elif name == "edit_event":
        return await tool_edit_event(
            event_title=args["event_title"],
            new_title=args.get("new_title"),
            new_start_time=args.get("new_start_time"),
            new_end_time=args.get("new_end_time"),
            current_start_time=args.get("current_start_time") or args.get("old_start_time"),
        )
    elif name == "delete_event":
        return await tool_delete_event(
            event_title=args["event_title"],
            start_time=args.get("start_time"),
        )

    return json.dumps({"error": f"Unknown tool: {name}"})
