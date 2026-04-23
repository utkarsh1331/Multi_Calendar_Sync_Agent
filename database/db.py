# database/db.py
# Handles all SQLite read/write operations using aiosqlite (async).

import aiosqlite
import arrow
import re
import uuid
import hashlib
from typing import Optional
from config import DB_PATH
from database.models import (
    CREATE_UNIFIED_EVENTS_TABLE,
    CREATE_CONFLICT_LOG_TABLE,
    CREATE_SYNC_LOG_TABLE,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def generate_sync_id() -> str:
    """Generate a short unique ID for discovery tracking."""
    return f"SID-{uuid.uuid4().hex[:8]}"


def parse_sync_id(description: str) -> Optional[str]:
    """Extract [SyncID: SID-...] from a description string."""
    if not description:
        return None
    match = re.search(r"\[SyncID:\s*(SID-[a-f0-9]+)\]", description)
    if match:
        return match.group(1)
    return None


def compute_event_hash(title: str, start_time: str, end_time: str) -> str:
    """
    Returns an MD5 fingerprint of the event's key fields.
    Used to detect title/time edits between syncs.
    Normalises inputs to UTC before hashing so timezone representation
    differences don't trigger false-positive edits.
    """
    try:
        s = arrow.get(start_time).to("UTC").format("YYYY-MM-DDTHH:mm:ss")
        e = arrow.get(end_time).to("UTC").format("YYYY-MM-DDTHH:mm:ss")
    except Exception:
        s, e = start_time, end_time
    raw = f"{title.strip().lower()}|{s}|{e}"
    return hashlib.md5(raw.encode()).hexdigest()


def _to_utc_iso(dt_str: str) -> str:
    """Normalise any ISO string to UTC with offset, e.g. '2026-04-17T08:30:00+00:00'."""
    try:
        return arrow.get(dt_str).to("UTC").isoformat()
    except Exception:
        return dt_str


def is_placeholder_platform_id(value: Optional[str]) -> bool:
    """Return True for local placeholders that are not real external calendar IDs."""
    if not value:
        return False
    value = str(value)
    return (
        value == "success"
        or value.startswith("bot-created:")
        or value.startswith("bot-failed:")
        or value.startswith("google_fail_")
        or value.startswith("fresha_fail_")
        or value.startswith("lista_fail_")
    )


def is_real_platform_id(value: Optional[str]) -> bool:
    return bool(value) and not is_placeholder_platform_id(value)


def bot_created_id(platform: str, sync_id: str) -> str:
    return f"bot-created:{platform}:{sync_id}"


def bot_failed_id(platform: str, sync_id: str) -> str:
    return f"bot-failed:{platform}:{sync_id}"


def _merge_platform_id(new_value: Optional[str], existing_value: Optional[str]) -> Optional[str]:
    """Prefer real IDs over placeholders, otherwise keep the newest non-empty value."""
    if is_real_platform_id(new_value):
        return new_value
    if is_real_platform_id(existing_value):
        return existing_value
    return new_value or existing_value


# ---------------------------------------------------------------------------
# Initialisation
# ---------------------------------------------------------------------------

async def init_db():
    """Creates all tables and runs migrations. Call this on app startup."""
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(CREATE_UNIFIED_EVENTS_TABLE)
        await db.execute(CREATE_CONFLICT_LOG_TABLE)
        await db.execute(CREATE_SYNC_LOG_TABLE)

        # Migration: add columns that may not exist in older DBs
        for col_sql in [
            "ALTER TABLE unified_events ADD COLUMN sync_id TEXT",
            "ALTER TABLE unified_events ADD COLUMN last_hash TEXT",
            "ALTER TABLE conflict_log ADD COLUMN source_platform TEXT",
        ]:
            try:
                await db.execute(col_sql)
            except aiosqlite.OperationalError:
                pass  # Column already exists

        await db.execute(
            """
            UPDATE unified_events
            SET fresha_id = 'bot-created:fresha:' || sync_id
            WHERE fresha_id = 'success' AND sync_id IS NOT NULL
            """
        )
        await db.execute(
            """
            UPDATE unified_events
            SET lista_id = 'bot-created:schedulista:' || sync_id
            WHERE lista_id = 'success' AND sync_id IS NOT NULL
            """
        )

        await db.commit()
    print("[DB] Database initialised successfully.")


# ---------------------------------------------------------------------------
# Read operations
# ---------------------------------------------------------------------------

async def get_all_events(include_deleted: bool = False) -> list[dict]:
    """Fetch all events from the unified table."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        if include_deleted:
            cursor = await db.execute(
                "SELECT * FROM unified_events ORDER BY start_time ASC"
            )
        else:
            cursor = await db.execute(
                "SELECT * FROM unified_events WHERE is_deleted = 0 ORDER BY start_time ASC"
            )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def get_event_by_id(event_id: int) -> Optional[dict]:
    """Fetch a single event by its DB primary key."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM unified_events WHERE id = ?", (event_id,)
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def get_event_by_sync_id(sync_id: str) -> Optional[dict]:
    """Fetch a single active event by its sync_id."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM unified_events WHERE sync_id = ? AND is_deleted = 0",
            (sync_id,),
        )
        row = await cursor.fetchone()
        return dict(row) if row else None


async def get_events_for_day(date_str: str) -> list[dict]:
    """
    Fetch all events for a specific date.
    date_str format: "YYYY-MM-DD"
    """
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            """
            SELECT * FROM unified_events
            WHERE DATE(start_time) = ? AND is_deleted = 0
            ORDER BY start_time ASC
            """,
            (date_str,),
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def get_overlapping_events(
    start_time: str,
    end_time: str,
    exclude_id: Optional[int] = None,
) -> list[dict]:
    """
    Find all active events that overlap with the given time range.
    Overlap condition: existing.start < new.end AND existing.end > new.start
    Pass exclude_id to ignore an event (useful when editing that same event).
    """
    # Normalise to UTC for reliable comparison
    s = _to_utc_iso(start_time)
    e = _to_utc_iso(end_time)

    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        if exclude_id:
            cursor = await db.execute(
                """
                SELECT * FROM unified_events
                WHERE is_deleted = 0
                  AND id != ?
                  AND start_time < ?
                  AND end_time > ?
                ORDER BY start_time ASC
                """,
                (exclude_id, e, s),
            )
        else:
            cursor = await db.execute(
                """
                SELECT * FROM unified_events
                WHERE is_deleted = 0
                  AND start_time < ?
                  AND end_time > ?
                ORDER BY start_time ASC
                """,
                (e, s),
            )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


async def get_unresolved_conflicts() -> list[dict]:
    """Return all conflict log entries that are still pending."""
    async with aiosqlite.connect(DB_PATH) as db:
        db.row_factory = aiosqlite.Row
        cursor = await db.execute(
            "SELECT * FROM conflict_log WHERE resolution = 'pending' ORDER BY detected_at DESC"
        )
        rows = await cursor.fetchall()
        return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Write operations
# ---------------------------------------------------------------------------

async def upsert_event(
    title: str,
    start_time: str,
    end_time: str,
    google_id: Optional[str] = None,
    fresha_id: Optional[str] = None,
    lista_id: Optional[str] = None,
    sync_id: Optional[str] = None,
    description: Optional[str] = None,
    source_platform: str = "agent",
) -> int:
    """
    Insert a new event or update an existing one.
    Matching logic (priority):
    1. sync_id
    2. Platform IDs (google_id, fresha_id, lista_id)
    3. Fuzzy Match — title + start within 5 minutes
    Returns the row ID of the upserted event.
    """
    now = arrow.now().isoformat()
    # Store times in UTC so comparisons are timezone-agnostic
    s_fmt = _to_utc_iso(start_time)
    e_fmt = _to_utc_iso(end_time)
    h = compute_event_hash(title, s_fmt, e_fmt)

    async with aiosqlite.connect(DB_PATH) as db:
        existing_id = None

        # 1. Match by sync_id
        if sync_id:
            cursor = await db.execute(
                "SELECT id FROM unified_events WHERE sync_id = ?", (sync_id,)
            )
            row = await cursor.fetchone()
            if row:
                existing_id = row[0]

        # 2. Match by platform IDs
        if not existing_id:
            for col, val in [
                ("google_id", google_id),
                ("fresha_id", fresha_id),
                ("lista_id", lista_id),
            ]:
                if is_real_platform_id(val):
                    cursor = await db.execute(
                        f"SELECT id FROM unified_events WHERE {col} = ?", (val,)
                    )
                    row = await cursor.fetchone()
                    if row:
                        existing_id = row[0]
                        break

        # 3. Fuzzy match — same title within ±5 min of start
        if not existing_id:
            cursor = await db.execute(
                """
                SELECT id FROM unified_events
                WHERE title = ?
                  AND is_deleted = 0
                  AND ABS(
                    CAST(strftime('%s', start_time) AS INTEGER) -
                    CAST(strftime('%s', ?) AS INTEGER)
                  ) < 300
                """,
                (title, s_fmt),
            )
            row = await cursor.fetchone()
            if row:
                existing_id = row[0]

        if existing_id:
            cursor = await db.execute(
                "SELECT google_id, fresha_id, lista_id FROM unified_events WHERE id = ?",
                (existing_id,),
            )
            current_ids = await cursor.fetchone()
            merged_google_id = _merge_platform_id(google_id, current_ids[0] if current_ids else None)
            merged_fresha_id = _merge_platform_id(fresha_id, current_ids[1] if current_ids else None)
            merged_lista_id = _merge_platform_id(lista_id, current_ids[2] if current_ids else None)

            # Update existing record and replace temporary placeholders with real platform IDs.
            await db.execute(
                """
                UPDATE unified_events
                SET title=?, start_time=?, end_time=?, description=?,
                    google_id=?,
                    fresha_id=?,
                    lista_id=?,
                    sync_id=COALESCE(?, sync_id),
                    last_hash=?,
                    last_modified=?, is_deleted=0
                WHERE id=?
                """,
                (
                    title, s_fmt, e_fmt, description,
                    merged_google_id, merged_fresha_id, merged_lista_id, sync_id,
                    h, now, existing_id,
                ),
            )
            await db.commit()
            return existing_id
        else:
            # Insert new record
            cursor = await db.execute(
                """
                INSERT INTO unified_events
                    (title, start_time, end_time, description,
                     google_id, fresha_id, lista_id, sync_id,
                     source_platform, last_modified, last_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    title, s_fmt, e_fmt, description,
                    google_id, fresha_id, lista_id, sync_id,
                    source_platform, now, h,
                ),
            )
            await db.commit()
            return cursor.lastrowid


async def update_event_fields(
    event_id: int,
    title: str,
    start_time: str,
    end_time: str,
    description: Optional[str] = None,
    sync_id: Optional[str] = None,
) -> None:
    """Directly update a known DB event's core fields and recompute hash."""
    now = arrow.now().isoformat()
    s_fmt = _to_utc_iso(start_time)
    e_fmt = _to_utc_iso(end_time)
    h = compute_event_hash(title, s_fmt, e_fmt)
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            UPDATE unified_events
            SET title=?, start_time=?, end_time=?,
                description=COALESCE(?, description),
                sync_id=COALESCE(?, sync_id),
                last_hash=?, last_modified=?
            WHERE id=?
            """,
            (title, s_fmt, e_fmt, description, sync_id, h, now, event_id),
        )
        await db.commit()


async def soft_delete_event(event_id: int):
    """Mark an event as deleted without removing it from the DB."""
    now = arrow.now().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            "UPDATE unified_events SET is_deleted=1, last_modified=? WHERE id=?",
            (now, event_id),
        )
        await db.commit()


async def log_conflict(
    event_a_id: int,
    event_b_title: str,
    event_b_start: str,
    event_b_end: str,
    source_platform: str = "unknown",
) -> int:
    """Log a detected conflict for tracking purposes."""
    now = arrow.now().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO conflict_log
                (detected_at, event_a_id, event_b_title, event_b_start,
                 event_b_end, source_platform, resolution)
            VALUES (?, ?, ?, ?, ?, ?, 'pending')
            """,
            (now, event_a_id, event_b_title, event_b_start, event_b_end, source_platform),
        )
        await db.commit()
        return cursor.lastrowid


async def resolve_conflict_log(conflict_id: int, resolution: str):
    """Update the conflict log with the user's chosen resolution."""
    now = arrow.now().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute(
            """
            UPDATE conflict_log
            SET resolution=?, resolved_at=?
            WHERE id=?
            """,
            (resolution, now, conflict_id),
        )
        await db.commit()


async def log_sync_run(
    events_added: int,
    events_edited: int,
    events_deleted: int,
    conflicts_found: int,
    errors: list,
) -> int:
    """Record the results of a reconciliation run."""
    import json
    now = arrow.now().isoformat()
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute(
            """
            INSERT INTO sync_log
                (synced_at, events_added, events_edited,
                 events_deleted, conflicts_found, errors)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (now, events_added, events_edited, events_deleted, conflicts_found,
             json.dumps(errors)),
        )
        await db.commit()
        return cursor.lastrowid
