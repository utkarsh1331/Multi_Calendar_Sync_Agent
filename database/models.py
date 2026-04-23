# database/models.py
# Defines the SQL schema for our unified events table.

CREATE_UNIFIED_EVENTS_TABLE = """
CREATE TABLE IF NOT EXISTS unified_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    title           TEXT NOT NULL,
    description     TEXT,
    start_time      TEXT NOT NULL,   -- ISO 8601 format stored as UTC: "2024-06-15T08:30:00+00:00"
    end_time        TEXT NOT NULL,   -- ISO 8601 format stored as UTC
    google_id       TEXT,            -- Event ID from Google Calendar API
    fresha_id       TEXT,            -- Event UID from Fresha iCal feed
    lista_id        TEXT,            -- Event UID from Schedulista iCal feed
    sync_id         TEXT,            -- Custom cross-platform unique ID [SyncID: SID-xxxxxxxx]
    source_platform TEXT,            -- "google" | "fresha" | "schedulista" | "agent"
    last_modified   TEXT NOT NULL,   -- ISO 8601 timestamp of last known modification
    last_hash       TEXT,            -- MD5 of (title+start_time+end_time) for edit detection
    is_deleted      INTEGER DEFAULT 0  -- Soft delete flag: 0=active, 1=deleted
);
"""

CREATE_CONFLICT_LOG_TABLE = """
CREATE TABLE IF NOT EXISTS conflict_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    detected_at     TEXT NOT NULL,
    event_a_id      INTEGER,         -- Existing DB event that conflicts
    event_b_title   TEXT,            -- Incoming event title
    event_b_start   TEXT,
    event_b_end     TEXT,
    source_platform TEXT,            -- Which platform sent the conflicting event
    resolution      TEXT,            -- "option_a" | "option_b" | "option_c" | "pending" | "skipped"
    resolved_at     TEXT
);
"""

CREATE_SYNC_LOG_TABLE = """
CREATE TABLE IF NOT EXISTS sync_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    synced_at       TEXT NOT NULL,
    events_added    INTEGER DEFAULT 0,
    events_edited   INTEGER DEFAULT 0,
    events_deleted  INTEGER DEFAULT 0,
    conflicts_found INTEGER DEFAULT 0,
    errors          TEXT             -- JSON list of error messages
);
"""