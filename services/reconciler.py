# services/reconciler.py
# Full bi-directional reconciliation engine.
#
# Detects: new events, edited events (hash change), deleted events.
# Propagates all changes to the other two platforms.
# Anti-duplicate guard: tracks sync_ids processed in the current pass
# so the same event is never pushed twice even if it appears on multiple
# platforms before the current sync run has finished.

import arrow
import asyncio
import os
import subprocess
import logging
import re

from config import SCHEDULISTA_GOOGLE_SYNC_ENABLED, SYNC_PROPAGATE_DELETES
from database.db import (
    get_all_events,
    upsert_event,
    soft_delete_event,
    update_event_fields,
    parse_sync_id,
    generate_sync_id,
    compute_event_hash,
    get_overlapping_events,
    log_conflict,
    log_sync_run,
    bot_created_id,
    bot_failed_id,
    is_real_platform_id,
)
from services.google_cal import (
    fetch_google_events,
    create_google_event,
    delete_google_event,
    update_google_event,
)
from services.fresha_api import (
    create_blocked_time as create_fresha_blocked_time,
    delete_blocked_time_by_match as delete_fresha_blocked_time_by_match,
    find_blocked_time as find_fresha_blocked_time,
    update_blocked_time as update_fresha_blocked_time,
)
from services.fresha_ical import fetch_fresha_events
from services.schedulista_ical import fetch_schedulista_events

logging.basicConfig(
    filename="agent_sync.log",
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s",
)

ALL_PLATFORMS = ["google", "fresha", "schedulista"]
PLATFORM_ID_KEYS = {
    "google": "google_id",
    "fresha": "fresha_id",
    "schedulista": "lista_id",
}


def _event_label(title: str, start: str = None, end: str = None) -> str:
    if not start:
        return repr(title)
    try:
        start_label = arrow.get(start).to("Asia/Kolkata").format("MMM D h:mm A")
        end_label = arrow.get(end).to("Asia/Kolkata").format("h:mm A") if end else ""
        return f"{title!r} ({start_label}{' - ' + end_label if end_label else ''})"
    except Exception:
        return f"{title!r} ({start} - {end})"


def _sync_log(message: str) -> None:
    line = f"[Sync] {message}"
    print(line)
    logging.info(line)


async def _to_thread(func, *args, **kwargs):
    return await asyncio.to_thread(func, *args, **kwargs)


def _clean_calendar_title(title: str) -> str:
    if not title:
        return ""
    title = re.sub(r"\[SyncID:\s*[^\]]+\]", "", title, flags=re.IGNORECASE)
    return " ".join(title.split()).strip()


def _same_event_signature(a: dict, title: str, start: str, end: str) -> bool:
    """Match live events to DB rows before doing any browser/API writes."""
    try:
        a_start = arrow.get(a["start_time"]).to("UTC")
        b_start = arrow.get(start).to("UTC")
        a_end = arrow.get(a["end_time"]).to("UTC")
        b_end = arrow.get(end).to("UTC")
    except Exception:
        return False

    same_title = _clean_calendar_title(a.get("title", "")).lower() == _clean_calendar_title(title).lower()
    same_start = abs((a_start - b_start).total_seconds()) < 300
    same_end = abs((a_end - b_end).total_seconds()) < 300
    return same_title and same_start and same_end


def _find_db_by_signature(db_events: list[dict], title: str, start: str, end: str) -> dict | None:
    for db_event in db_events:
        if _same_event_signature(db_event, title, start, end):
            return db_event
    return None


def _find_deleted_tombstone(
    deleted_events: list[dict],
    s_id: str | None,
    p_id: str | None,
    plat_id_key: str,
    title: str,
    start: str,
    end: str,
) -> dict | None:
    for db_event in deleted_events:
        if s_id and db_event.get("sync_id") == s_id:
            return db_event
        if p_id and is_real_platform_id(p_id) and db_event.get(plat_id_key) == p_id:
            return db_event
        if _same_event_signature(db_event, title, start, end):
            return db_event
    return None


def _platform_present(db_rec: dict, platform: str) -> bool:
    value = db_rec.get(PLATFORM_ID_KEYS[platform])
    return bool(value) or platform == db_rec.get("source_platform")


def _python_exec():
    venv_python = os.path.join("venv", "Scripts", "python.exe")
    return venv_python if os.path.exists(venv_python) else "python"


def _bot_env() -> dict:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    return env


def _run_bot(cmd: list[str], timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        env=_bot_env(),
    )


def _delete_status_from_bot(res: subprocess.CompletedProcess) -> str:
    detail = ((res.stdout or "") + " " + (res.stderr or "")).lower()
    absent = any(
        marker in detail
        for marker in [
            "already absent",
            "not-found",
            "not found",
            "could not find visible event",
            "could not find event title candidates",
        ]
    )
    still_present = any(
        marker in detail
        for marker in [
            "still visible",
            "did not remove",
            "delete action was not found",
            "drawer did not open",
            "event block did not open",
        ]
    )
    if res.returncode == 0:
        return "success"
    if absent and not still_present:
        return "already absent"
    return "failed"


# ---------------------------------------------------------------------------
# Bot dispatch helpers
# ---------------------------------------------------------------------------

def _bot_add(platform: str, title: str, start: str, end: str, sync_id: str):
    """Dispatch a Playwright bot to add an event."""
    desc = f"[SyncID: {sync_id}]"
    start_ist = arrow.get(start).to("Asia/Kolkata").isoformat()
    end_ist   = arrow.get(end).to("Asia/Kolkata").isoformat()

    if platform == "fresha":
        logging.info(f"[Reconciler] API ADD -> Fresha: '{title}'")
        try:
            return create_fresha_blocked_time(title, start_ist, end_ist, desc)
        except Exception as api_error:
            logging.warning("[Reconciler] Fresha API add failed; falling back to bot: %s", api_error)
            res = _run_bot(
                [_python_exec(), "-m", "bots.fresha_bot", "add", title, start_ist, end_ist, desc],
            )
            if res.returncode == 0:
                return bot_created_id("fresha", sync_id)
            logging.error(f"[Reconciler] Fresha add failed: {res.stdout[:500]} {res.stderr[:500]}")
            return bot_failed_id("fresha", sync_id)
    elif platform == "schedulista":
        _sync_log(f"Schedulista create skipped; waiting for Google sync: {_event_label(title, start_ist, end_ist)}")
        return bot_created_id("schedulista", sync_id)
    elif platform == "google":
        logging.info(f"[Reconciler] API ADD -> Google: '{title}'")
        try:
            return create_google_event(title, start_ist, end_ist, description=desc)
        except Exception as e:
            logging.error(f"[Reconciler] Google add failed: {e}")
            return bot_failed_id("google", sync_id)
    return None


def _bot_edit(platform: str, old_title: str, old_start: str,
              new_title: str, new_start: str, new_end: str,
              sync_id: str, google_id: str = None):
    """Dispatch a Playwright bot (or Google API) to edit an existing event."""
    desc = f"[SyncID: {sync_id}]"
    new_start_ist = arrow.get(new_start).to("Asia/Kolkata").isoformat()
    new_end_ist   = arrow.get(new_end).to("Asia/Kolkata").isoformat()
    old_start_ist = arrow.get(old_start).to("Asia/Kolkata").isoformat()

    if platform == "fresha":
        logging.info(f"[Reconciler] API EDIT -> Fresha: '{old_title}' -> '{new_title}'")
        try:
            occurrence = find_fresha_blocked_time(old_title, old_start_ist)
            if occurrence:
                update_fresha_blocked_time(
                    occurrence["seriesId"], new_title, new_start_ist, new_end_ist, desc
                )
            else:
                create_fresha_blocked_time(new_title, new_start_ist, new_end_ist, desc)
            logging.info("[ReconcilerAction] action=edit platform=fresha title=%r status=success", old_title)
        except Exception as api_error:
            logging.warning("[Reconciler] Fresha API edit failed; falling back to bot: %s", api_error)
            res = _run_bot(
                [_python_exec(), "-m", "bots.fresha_bot",
                 "edit", old_title, old_start_ist, new_title, new_start_ist, new_end_ist, desc],
            )
            if res.returncode != 0:
                logging.info("[Reconciler] Fresha edit failed; trying delete + add fallback.")
                delete_res = _run_bot([_python_exec(), "-m", "bots.fresha_bot", "delete", old_title, old_start_ist])
                delete_status = _delete_status_from_bot(delete_res)
                if delete_res.returncode == 0 or delete_status == "already absent":
                    res = _run_bot(
                        [_python_exec(), "-m", "bots.fresha_bot", "add", new_title, new_start_ist, new_end_ist, desc],
                    )
            logging.info("[ReconcilerAction] action=edit platform=fresha title=%r status=%s detail=%s",
                         old_title, "success" if res.returncode == 0 else "failed", (res.stdout or res.stderr)[:500])
    elif platform == "schedulista":
        _sync_log(f"Schedulista edit skipped; waiting for Google sync: {_event_label(new_title, new_start_ist, new_end_ist)}")
    elif platform == "google" and google_id:
        logging.info(f"[Reconciler] API EDIT -> Google: '{new_title}'")
        try:
            update_google_event(google_id, new_title, new_start_ist, new_end_ist, desc)
            logging.info("[ReconcilerAction] action=edit platform=google title=%r status=success", old_title)
        except Exception as e:
            logging.error(f"[Reconciler] Google edit failed: {e}")
            logging.info("[ReconcilerAction] action=edit platform=google title=%r status=failed detail=%s", old_title, e)


def _bot_delete(platform: str, title: str, start: str, google_id: str = None):
    """Dispatch a Playwright bot (or Google API) to delete an event."""
    start_ist = arrow.get(start).to("Asia/Kolkata").isoformat()

    if platform == "fresha":
        logging.info(f"[Reconciler] API DELETE -> Fresha: '{title}'")
        try:
            deleted = delete_fresha_blocked_time_by_match(title, start_ist)
            status = "already absent" if deleted == "already_absent" else "success"
            logging.info("[ReconcilerAction] action=delete platform=fresha title=%r status=%s", title, status)
        except Exception as api_error:
            logging.warning("[Reconciler] Fresha API delete failed; falling back to bot: %s", api_error)
            res = _run_bot(
                [_python_exec(), "-m", "bots.fresha_bot", "delete", title, start_ist],
            )
            logging.info("[ReconcilerAction] action=delete platform=fresha title=%r status=%s detail=%s",
                         title, _delete_status_from_bot(res), (res.stdout or res.stderr)[:500])
    elif platform == "schedulista":
        _sync_log(f"Schedulista delete skipped; waiting for Google sync: {_event_label(title, start_ist)}")
    elif platform == "google" and google_id:
        logging.info(f"[Reconciler] API DELETE -> Google ID: {google_id}")
        try:
            delete_google_event(google_id)
            logging.info("[ReconcilerAction] action=delete platform=google title=%r status=success", title)
        except Exception as e:
            logging.error(f"[Reconciler] Google delete failed: {e}")
            logging.info("[ReconcilerAction] action=delete platform=google title=%r status=failed detail=%s", title, e)


def _bot_back_tag(platform: str, title: str, start: str, end: str, sync_id: str, google_id: str = None):
    """Tag the source platform event with a SyncID so future syncs recognise it."""
    desc = f"[SyncID: {sync_id}]"
    start_ist = arrow.get(start).to("Asia/Kolkata").isoformat()
    end_ist   = arrow.get(end).to("Asia/Kolkata").isoformat()

    if platform == "google" and google_id:
        try:
            update_google_event(google_id, title, start_ist, end_ist, desc)
        except Exception as e:
            logging.error(f"[Reconciler] Google back-tag failed: {e}")
    elif platform == "fresha":
        try:
            occurrence = find_fresha_blocked_time(title, start_ist)
            if occurrence:
                update_fresha_blocked_time(occurrence["seriesId"], title, start_ist, end_ist, desc)
        except Exception as api_error:
            logging.warning("[Reconciler] Fresha API back-tag failed; falling back to bot: %s", api_error)
            _run_bot(
                [_python_exec(), "-m", "bots.fresha_bot", "update", title, start_ist, end_ist, desc],
            )
    elif platform == "schedulista":
        logging.info("[Reconciler] SKIP BACK-TAG -> Schedulista; Google Calendar sync is authoritative.")


# ---------------------------------------------------------------------------
# Main reconciliation function
# ---------------------------------------------------------------------------

async def run_reconciliation() -> dict:
    """
    Master sync function.

    Steps:
    1. Fetch live events from all 3 platforms.
    2. Build lookup tables from the DB.
    3. NEW EVENT detection — push to the other 2 platforms if no conflict.
    4. EDIT detection — propagate title/time changes to the other 2 platforms.
    5. DELETE detection — propagate removals to the other 2 platforms.
    6. Write summary to sync_log table.
    """
    started_at = arrow.now("Asia/Kolkata")
    _sync_log(f"Starting reconciliation at {started_at.format('h:mm:ss A')} IST")

    stats = {"added": 0, "edited": 0, "deleted": 0, "conflicts": 0, "errors": []}

    # ------------------------------------------------------------------
    # Step 1: Fetch live events from all platforms
    # ------------------------------------------------------------------
    google_events      = []
    fresha_events      = []
    schedulista_events = []
    fetched_platforms = set()

    async def fetch_platform(platform: str, fetcher):
        try:
            events = await _to_thread(fetcher)
            return platform, events, None
        except Exception as e:
            return platform, [], f"{platform.capitalize()} fetch failed: {e}"

    for platform, events, error in await asyncio.gather(
        fetch_platform("google", fetch_google_events),
        fetch_platform("fresha", fetch_fresha_events),
        fetch_platform("schedulista", fetch_schedulista_events),
    ):
        if error:
            _sync_log(error)
            stats["errors"].append(error)
            continue
        fetched_platforms.add(platform)
        if platform == "google":
            google_events = events
            _sync_log(f"Fetched Google: {len(events)} events")
        elif platform == "fresha":
            fresha_events = events
            _sync_log(f"Fetched Fresha: {len(events)} events")
        elif platform == "schedulista":
            schedulista_events = events
            _sync_log(f"Fetched Schedulista feed: {len(events)} events")

    # ------------------------------------------------------------------
    # Step 2: Build DB lookup tables
    # ------------------------------------------------------------------
    db_events_all = await get_all_events(include_deleted=True)
    db_events = [event for event in db_events_all if not event.get("is_deleted")]
    deleted_db_events = [event for event in db_events_all if event.get("is_deleted")]

    # Index DB events by every available ID type for fast lookup
    db_by_sync_id    = {e["sync_id"]: e for e in db_events if e.get("sync_id")}
    db_by_google_id  = {e["google_id"]: e for e in db_events if is_real_platform_id(e.get("google_id"))}
    db_by_fresha_id  = {e["fresha_id"]: e for e in db_events if is_real_platform_id(e.get("fresha_id"))}
    db_by_lista_id   = {e["lista_id"]: e for e in db_events if is_real_platform_id(e.get("lista_id"))}

    # Track sync_ids processed in THIS pass to prevent double-push
    processed_sync_ids = set(db_by_sync_id.keys())
    processed_edit_sync_ids = set()
    protected_from_delete_ids = set()
    tombstone_cleanup_signatures = set()
    tombstone_cleanup_sync_ids = set()

    # Build live ID sets for deletion detection later
    live_google_ids = {e["google_id"] for e in google_events if is_real_platform_id(e.get("google_id"))}
    live_fresha_ids = {e["fresha_id"] for e in fresha_events if is_real_platform_id(e.get("fresha_id"))}
    live_lista_ids  = {e["lista_id"] for e in schedulista_events if is_real_platform_id(e.get("lista_id"))}

    platforms_data = [
        ("google",      google_events,      "google_id",  db_by_google_id),
        ("fresha",      fresha_events,      "fresha_id",  db_by_fresha_id),
    ]
    if not SCHEDULISTA_GOOGLE_SYNC_ENABLED:
        platforms_data.append(
            ("schedulista", schedulista_events, "lista_id", db_by_lista_id)
        )

    # ------------------------------------------------------------------
    # Step 3 & 4: NEW EVENT and EDIT detection — per-event, per-platform
    # ------------------------------------------------------------------
    for plat_name, events, plat_id_key, db_by_plat_id in platforms_data:
        for evt in events:
            p_id     = evt.get(plat_id_key) or evt.get("google_id")
            s_id     = parse_sync_id(evt.get("description", ""))
            title    = _clean_calendar_title(evt["title"])
            start    = evt["start_time"]
            end      = evt["end_time"]
            live_hash = compute_event_hash(title, start, end)

            tombstone = _find_deleted_tombstone(
                deleted_db_events, s_id, p_id, plat_id_key, title, start, end
            )
            if tombstone:
                _sync_log(
                    f"Ignoring old local tombstone; live {plat_name} still has "
                    f"{_event_label(title, start, end)}"
                )

            # --- Resolve which DB record this maps to ---
            db_rec = None
            if s_id and s_id in db_by_sync_id:
                db_rec = db_by_sync_id[s_id]
            elif p_id and p_id in db_by_plat_id:
                db_rec = db_by_plat_id[p_id]
            else:
                db_rec = _find_db_by_signature(db_events, title, start, end)
                if db_rec:
                    s_id = s_id or db_rec.get("sync_id")

            # ---- CASE A: Event already known ----
            if db_rec:
                stored_hash = db_rec.get("last_hash", "")

                # ---- CASE A-1: EDIT detected (hash changed) ----
                if stored_hash and live_hash != stored_hash:
                    sid = db_rec.get("sync_id") or generate_sync_id()
                    if sid in processed_edit_sync_ids:
                        continue
                    old_title = db_rec["title"]
                    old_start = db_rec["start_time"]
                    old_end   = db_rec["end_time"]

                    # Check conflicts for the new time (excluding self)
                    conflicts = await get_overlapping_events(
                        start, end, exclude_id=db_rec["id"]
                    )
                    if conflicts:
                        logging.warning(
                            f"[Reconciler] EDIT CONFLICT: '{title}' on {plat_name} "
                            f"-> skipping edit propagation."
                        )
                        stats["conflicts"] += 1
                        for c in conflicts:
                            await log_conflict(c["id"], title, start, end, plat_name)
                    else:
                        _sync_log(
                            f"Manual edit detected on {plat_name}: "
                            f"{_event_label(old_title, old_start, old_end)} -> {_event_label(title, start, end)}"
                        )
                        # Propagate edit to the other platforms in parallel.
                        await asyncio.gather(*[
                            _to_thread(
                                _bot_edit,
                                target,
                                _clean_calendar_title(old_title),
                                old_start,
                                _clean_calendar_title(title),
                                start,
                                end,
                                sid,
                                google_id=db_rec.get("google_id"),
                            )
                            for target in ALL_PLATFORMS
                            if target != plat_name
                        ])
                        # Update DB record
                        await update_event_fields(db_rec["id"], title, start, end)
                        protected_from_delete_ids.add(db_rec["id"])
                        processed_edit_sync_ids.add(sid)
                        stats["edited"] += 1

                else:
                    # No change — just ensure all IDs are up to date in DB
                    db_id = await upsert_event(
                        title=title, start_time=start, end_time=end,
                        google_id=evt.get("google_id") if plat_name == "google" else None,
                        fresha_id=evt.get("fresha_id") if plat_name == "fresha" else None,
                        lista_id=evt.get("lista_id") if plat_name == "schedulista" else None,
                        sync_id=s_id or db_rec.get("sync_id"),
                        description=evt.get("description"),
                        source_platform=plat_name,
                    )
                    refreshed_events = await get_all_events(include_deleted=False)
                    refreshed_rec = next((e for e in refreshed_events if e["id"] == db_id), db_rec)
                    missing_targets = [
                        target for target in ALL_PLATFORMS
                        if target != plat_name and not _platform_present(refreshed_rec, target)
                    ]
                    if missing_targets:
                        sid = s_id or refreshed_rec.get("sync_id") or generate_sync_id()
                        target_ids = {
                            "google_id": refreshed_rec.get("google_id"),
                            "fresha_id": refreshed_rec.get("fresha_id"),
                            "lista_id": refreshed_rec.get("lista_id"),
                        }
                        add_results = await asyncio.gather(*[
                            _to_thread(_bot_add, target, title, start, end, sid)
                            for target in missing_targets
                        ])
                        for target, created_id in zip(missing_targets, add_results):
                            if created_id:
                                target_ids[PLATFORM_ID_KEYS[target]] = created_id
                        await upsert_event(
                            title=title,
                            start_time=start,
                            end_time=end,
                            google_id=target_ids["google_id"],
                            fresha_id=target_ids["fresha_id"],
                            lista_id=target_ids["lista_id"],
                            sync_id=sid,
                            description=evt.get("description"),
                            source_platform=refreshed_rec.get("source_platform") or plat_name,
                        )
                        protected_from_delete_ids.add(db_id)

            # ---- CASE B: Brand-new event discovered on this platform ----
            else:
                # Guard: have we already handled this event in this pass?
                if s_id and s_id in processed_sync_ids:
                    # This copy was already propagated from another platform in
                    # the same sync pass — just record its platform ID in the DB.
                    db_id = await upsert_event(
                        title=title, start_time=start, end_time=end,
                        google_id=evt.get("google_id") if plat_name == "google" else None,
                        fresha_id=evt.get("fresha_id") if plat_name == "fresha" else None,
                        lista_id=evt.get("lista_id") if plat_name == "schedulista" else None,
                        sync_id=s_id,
                        description=evt.get("description"),
                        source_platform=plat_name,
                    )
                    continue

                _sync_log(f"Manual create detected on {plat_name}: {_event_label(title, start, end)}")

                # Check for conflicts before propagating
                conflicts = await get_overlapping_events(start, end)
                if conflicts:
                    logging.warning(
                        f"[Reconciler] CONFLICT: '{title}' on {plat_name} "
                        f"overlaps existing events — skipping push."
                    )
                    stats["conflicts"] += 1
                    for c in conflicts:
                        await log_conflict(c["id"], title, start, end, plat_name)
                    # Still upsert to DB so user can see it
                    db_id = await upsert_event(
                        title=title, start_time=start, end_time=end,
                        google_id=evt.get("google_id") if plat_name == "google" else None,
                        fresha_id=evt.get("fresha_id") if plat_name == "fresha" else None,
                        lista_id=evt.get("lista_id") if plat_name == "schedulista" else None,
                        sync_id=s_id,
                        description=evt.get("description"),
                        source_platform=plat_name,
                    )
                    continue

                # Assign a SyncID. Back-tagging can run alongside propagation
                # because each browser platform has an independent lock.
                back_tag_task = None
                if not s_id:
                    s_id = generate_sync_id()
                    back_tag_task = _to_thread(
                        _bot_back_tag,
                        plat_name,
                        title,
                        start,
                        end,
                        s_id,
                        google_id=evt.get("google_id"),
                    )

                # Mark as processed to prevent double-push in this pass
                processed_sync_ids.add(s_id)

                # Push to the other two platforms
                target_ids = {
                    "google_id": evt.get("google_id") if plat_name == "google" else None,
                    "fresha_id": evt.get("fresha_id") if plat_name == "fresha" else None,
                    "lista_id": evt.get("lista_id") if plat_name == "schedulista" else None,
                }
                targets = [p for p in ALL_PLATFORMS if p != plat_name]
                add_tasks = [
                    _to_thread(_bot_add, target, title, start, end, s_id)
                    for target in targets
                ]
                all_tasks = add_tasks + ([back_tag_task] if back_tag_task else [])
                all_results = await asyncio.gather(*all_tasks)
                add_results = all_results[:len(add_tasks)]
                for target, created_id in zip(targets, add_results):
                    if target == "google":
                        target_ids["google_id"] = created_id
                    elif target == "fresha":
                        target_ids["fresha_id"] = created_id
                    elif target == "schedulista":
                        target_ids["lista_id"] = created_id

                # Record in DB
                db_id = await upsert_event(
                    title=title, start_time=start, end_time=end,
                    google_id=target_ids["google_id"],
                    fresha_id=target_ids["fresha_id"],
                    lista_id=target_ids["lista_id"],
                    sync_id=s_id,
                    description=evt.get("description"),
                    source_platform=plat_name,
                )
                protected_from_delete_ids.add(db_id)
                stats["added"] += 1

    # ------------------------------------------------------------------
    # Step 5: DELETE detection
    # ------------------------------------------------------------------
    if not SYNC_PROPAGATE_DELETES:
        stats["deleted"] = 0
        await log_sync_run(
            events_added=stats["added"],
            events_edited=stats["edited"],
            events_deleted=0,
            conflicts_found=stats["conflicts"],
            errors=stats["errors"],
        )
        summary = {
            "google": len(google_events),
            "fresha": len(fresha_events),
            "schedulista": len(schedulista_events),
            "events_added": stats["added"],
            "events_edited": stats["edited"],
            "events_deleted": 0,
            "conflicts": stats["conflicts"],
            "errors": stats["errors"],
        }
        print("[Reconciler] Summary:", summary)
        logging.info(f"[Reconciler] Summary: {summary}")
        return summary

    # Re-fetch DB state (may have been updated above)
    db_events_fresh = await get_all_events(include_deleted=False)

    for db_evt in db_events_fresh:
        if db_evt["id"] in protected_from_delete_ids:
            continue
        db_sig = compute_event_hash(db_evt["title"], db_evt["start_time"], db_evt["end_time"])
        if db_sig in tombstone_cleanup_signatures or db_evt.get("sync_id") in tombstone_cleanup_sync_ids:
            continue
        deleted_from = []

        if "google" in fetched_platforms and is_real_platform_id(db_evt.get("google_id")) and db_evt["google_id"] not in live_google_ids:
            deleted_from.append("google")
        if "fresha" in fetched_platforms and is_real_platform_id(db_evt.get("fresha_id")) and db_evt["fresha_id"] not in live_fresha_ids:
            deleted_from.append("fresha")
        if (
            not SCHEDULISTA_GOOGLE_SYNC_ENABLED
            and "schedulista" in fetched_platforms
            and is_real_platform_id(db_evt.get("lista_id"))
            and db_evt["lista_id"] not in live_lista_ids
        ):
            deleted_from.append("schedulista")

        # Only treat as deleted if at least one platform that HAS an ID is missing it.
        # Avoid false positives for events that were never pushed to a platform.
        known_platforms = sum([
            1 if is_real_platform_id(db_evt.get("google_id")) else 0,
            1 if is_real_platform_id(db_evt.get("fresha_id")) else 0,
            1 if is_real_platform_id(db_evt.get("lista_id")) else 0,
        ])
        if not deleted_from or known_platforms == 0:
            continue

        title = db_evt["title"]
        bot_title = _clean_calendar_title(title)
        start = db_evt["start_time"]
        _sync_log(
            f"Manual delete detected on {', '.join(deleted_from)}: "
            f"{_event_label(title, db_evt['start_time'], db_evt['end_time'])}"
        )
        print(
            f"[Reconciler] DELETE: '{title}' vanished from "
            f"{deleted_from} — propagating."
        )
        logging.info(
            f"[Reconciler] DELETE: '{title}' deleted from {deleted_from}"
        )

        # Soft-delete in local DB
        await soft_delete_event(db_evt["id"])

        # Propagate deletion to the remaining platforms
        remaining = [p for p in ALL_PLATFORMS if p not in deleted_from]
        await asyncio.gather(*[
            _to_thread(
                _bot_delete,
                target,
                bot_title,
                start,
                google_id=db_evt.get("google_id"),
            )
            for target in remaining
        ])

        stats["deleted"] += 1

    # ------------------------------------------------------------------
    # Step 6: Log summary
    # ------------------------------------------------------------------
    await log_sync_run(
        events_added=stats["added"],
        events_edited=stats["edited"],
        events_deleted=stats["deleted"],
        conflicts_found=stats["conflicts"],
        errors=stats["errors"],
    )

    summary = {
        "google":        len(google_events),
        "fresha":        len(fresha_events),
        "schedulista":   len(schedulista_events),
        "events_added":  stats["added"],
        "events_edited": stats["edited"],
        "events_deleted": stats["deleted"],
        "conflicts":     stats["conflicts"],
        "errors":        stats["errors"],
    }

    print(
        f"[Reconciler] Done — "
        f"Added: {stats['added']}, Edited: {stats['edited']}, "
        f"Deleted: {stats['deleted']}, Conflicts: {stats['conflicts']}"
    )
    print("[Reconciler] ========== Reconciliation Complete ==========\n")
    logging.info(f"[Reconciler] Summary: {summary}")
    elapsed = (arrow.now("Asia/Kolkata") - started_at).total_seconds()
    _sync_log(
        f"Complete in {elapsed:.1f}s | added={stats['added']} edited={stats['edited']} "
        f"deleted={stats['deleted']} conflicts={stats['conflicts']}"
    )
    return summary


# ---------------------------------------------------------------------------
# Free-slot finder (used by LLM tools)
# ---------------------------------------------------------------------------

async def find_free_slot(
    duration_minutes: int = 60,
    search_from: str = None,
    search_days: int = 7,
) -> dict | None:
    """
    Scans the unified DB to find the next free time slot
    of the given duration within the next search_days.
    Returns a dict with 'start_time' and 'end_time' or None.
    """
    try:
        duration_minutes = int(duration_minutes)
    except (TypeError, ValueError):
        raise ValueError(f"duration_minutes must be an integer, got {duration_minutes!r}")

    if duration_minutes <= 0:
        raise ValueError("duration_minutes must be greater than zero")

    start_search = arrow.get(search_from) if search_from else arrow.now("Asia/Kolkata")
    output_tz = start_search.tzinfo
    # Round up to next full 30-minute mark
    mins = start_search.minute
    round_up = (30 - mins % 30) % 30
    start_search = start_search.shift(minutes=round_up).replace(second=0, microsecond=0)

    end_search = start_search.shift(days=search_days)

    current = start_search
    while current < end_search:
        candidate_start = current.isoformat()
        candidate_end   = current.shift(minutes=duration_minutes).isoformat()

        overlaps = await get_overlapping_events(candidate_start, candidate_end)
        if not overlaps:
            return {"start_time": candidate_start, "end_time": candidate_end}

        # Jump past the last overlapping event
        latest_end = max(arrow.get(o["end_time"]) for o in overlaps).to(output_tz)
        mins = latest_end.minute
        round_up = (30 - mins % 30) % 30
        current = latest_end.shift(minutes=round_up).replace(second=0, microsecond=0)

    return None  # No free slot found in the search window
