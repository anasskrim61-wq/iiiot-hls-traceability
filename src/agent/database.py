#!/usr/bin/env python3
"""
database.py
===========
Local SQLite database module for the IIoT HLS Traceability Agent.

Provides an offline-first persistence layer that:
  - Stores production cycle records locally (append-only)
  - Maintains a sync queue for records pending upload to the production API
  - Records operator login sessions
  - Enforces data integrity via foreign keys and schema version checks
  - Never deletes records (regulatory audit trail requirement per IATF 16949)

Author: Anass Krim — LEAR Corporation Internship 2025
"""

import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Current schema version; increment when schema changes require migration
SCHEMA_VERSION = 1

# ---------------------------------------------------------------------------
# SQL — Schema definitions
# ---------------------------------------------------------------------------

CREATE_METADATA_TABLE = """
CREATE TABLE IF NOT EXISTS schema_metadata (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

CREATE_OPERATOR_SESSIONS_TABLE = """
CREATE TABLE IF NOT EXISTS operator_sessions (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    badge_id         TEXT    NOT NULL,
    operator_name    TEXT    NOT NULL,
    shift            TEXT    NOT NULL,
    workstation_id   TEXT    NOT NULL,
    login_time       TEXT    NOT NULL,
    logout_time      TEXT,
    cycle_count      INTEGER NOT NULL DEFAULT 0
);
"""

CREATE_PRODUCTION_CYCLES_TABLE = """
CREATE TABLE IF NOT EXISTS production_cycles (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    workstation_id          TEXT    NOT NULL,
    operator_id             TEXT    NOT NULL,
    operator_name           TEXT    NOT NULL,
    shift                   TEXT    NOT NULL,
    serial_number           TEXT,
    start_time              TEXT    NOT NULL,
    end_time                TEXT,
    cycle_duration_seconds  REAL,
    takt_exceeded           INTEGER NOT NULL DEFAULT 0,
    synced                  INTEGER NOT NULL DEFAULT 0,
    created_at              TEXT    NOT NULL DEFAULT (datetime('now', 'utc'))
);
"""

CREATE_SYNC_LOG_TABLE = """
CREATE TABLE IF NOT EXISTS sync_log (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id    INTEGER NOT NULL REFERENCES production_cycles(id),
    attempt_at  TEXT    NOT NULL,
    success     INTEGER NOT NULL DEFAULT 0,
    http_status INTEGER,
    error_msg   TEXT
);
"""

CREATE_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_cycles_synced ON production_cycles(synced);",
    "CREATE INDEX IF NOT EXISTS idx_cycles_operator ON production_cycles(operator_id);",
    "CREATE INDEX IF NOT EXISTS idx_cycles_serial ON production_cycles(serial_number);",
    "CREATE INDEX IF NOT EXISTS idx_sessions_badge ON operator_sessions(badge_id);",
]


# ---------------------------------------------------------------------------
# TraceabilityDatabase
# ---------------------------------------------------------------------------


class TraceabilityDatabase:
    """
    SQLite-backed persistence layer for the traceability agent.

    Thread safety: Each public method opens and closes a connection using
    a context manager. SQLite's WAL mode allows concurrent readers and a
    single writer safely across threads.
    """

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._ensure_directory()
        logger.info("TraceabilityDatabase initialised — path=%s", db_path)

    # ------------------------------------------------------------------
    # Setup
    # ------------------------------------------------------------------

    def _ensure_directory(self) -> None:
        db_dir = os.path.dirname(self.db_path)
        if db_dir:
            os.makedirs(db_dir, exist_ok=True)

    def initialise(self) -> None:
        """Create tables, indexes, and validate schema version."""
        logger.info("Initialising database schema (version %d)", SCHEMA_VERSION)
        with self._connect() as conn:
            # Enable WAL mode for better concurrent access
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA foreign_keys=ON;")

            # Create tables
            conn.execute(CREATE_METADATA_TABLE)
            conn.execute(CREATE_OPERATOR_SESSIONS_TABLE)
            conn.execute(CREATE_PRODUCTION_CYCLES_TABLE)
            conn.execute(CREATE_SYNC_LOG_TABLE)

            # Create indexes
            for idx_sql in CREATE_INDEXES:
                conn.execute(idx_sql)

            # Store / validate schema version
            conn.execute(
                "INSERT OR IGNORE INTO schema_metadata (key, value) VALUES (?, ?)",
                ("schema_version", str(SCHEMA_VERSION)),
            )
            conn.commit()

        self._validate_schema_version()
        logger.info("Database initialisation complete")

    def _validate_schema_version(self) -> None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT value FROM schema_metadata WHERE key = 'schema_version'"
            ).fetchone()
            if row:
                stored = int(row[0])
                if stored != SCHEMA_VERSION:
                    raise RuntimeError(
                        f"Schema version mismatch: DB has v{stored}, "
                        f"agent expects v{SCHEMA_VERSION}. Migration required."
                    )

    # ------------------------------------------------------------------
    # Operator sessions
    # ------------------------------------------------------------------

    def create_operator_session(
        self,
        badge_id: str,
        operator_name: str,
        shift: str,
        workstation_id: str,
    ) -> int:
        """
        Record a new operator login session.

        Returns:
            The row ID of the newly created session record.
        """
        now = _utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO operator_sessions
                    (badge_id, operator_name, shift, workstation_id, login_time)
                VALUES (?, ?, ?, ?, ?)
                """,
                (badge_id, operator_name, shift, workstation_id, now),
            )
            conn.commit()
            session_id = cur.lastrowid
        logger.debug(
            "Operator session created: id=%d badge=%s", session_id, badge_id
        )
        return session_id

    def close_operator_session(self, session_id: int, cycle_count: int) -> None:
        """Record the logout timestamp and final cycle count for a session."""
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE operator_sessions
                SET logout_time = ?, cycle_count = ?
                WHERE id = ?
                """,
                (now, cycle_count, session_id),
            )
            conn.commit()
        logger.debug("Operator session closed: id=%d cycles=%d", session_id, cycle_count)

    # ------------------------------------------------------------------
    # Production cycle CRUD
    # ------------------------------------------------------------------

    def insert_cycle(self, cycle_data: dict) -> int:
        """
        Insert a new production cycle record (synced=0 by default).

        Args:
            cycle_data: Dict from ProductionCycle.to_dict()

        Returns:
            The row ID of the newly inserted cycle record.
        """
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO production_cycles
                    (workstation_id, operator_id, operator_name, shift,
                     serial_number, start_time, end_time,
                     cycle_duration_seconds, takt_exceeded, synced)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    cycle_data.get("workstation_id"),
                    cycle_data.get("operator_id"),
                    cycle_data.get("operator_name"),
                    cycle_data.get("shift"),
                    cycle_data.get("serial_number"),
                    cycle_data.get("start_time"),
                    cycle_data.get("end_time"),
                    cycle_data.get("cycle_duration_seconds"),
                    1 if cycle_data.get("takt_exceeded") else 0,
                ),
            )
            conn.commit()
            record_id = cur.lastrowid
        logger.debug(
            "Cycle inserted: id=%d serial=%s", record_id, cycle_data.get("serial_number")
        )
        return record_id

    def get_cycle_by_id(self, cycle_id: int) -> Optional[dict]:
        """Retrieve a single cycle record by its primary key."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM production_cycles WHERE id = ?", (cycle_id,)
            ).fetchone()
        return dict(row) if row else None

    def get_pending_cycles(self, limit: int = 50) -> List[dict]:
        """
        Return up to `limit` unsynced cycle records, oldest first.

        Each returned dict has keys: 'id' and 'payload' (the cycle data dict).
        """
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT id, workstation_id, operator_id, operator_name, shift,
                       serial_number, start_time, end_time,
                       cycle_duration_seconds, takt_exceeded
                FROM production_cycles
                WHERE synced = 0
                ORDER BY id ASC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        result = []
        for row in rows:
            d = dict(row)
            record_id = d.pop("id")
            d["takt_exceeded"] = bool(d["takt_exceeded"])
            result.append({"id": record_id, "payload": d})
        return result

    def mark_cycles_synced(self, record_ids: List[int]) -> None:
        """Mark a list of cycle records as successfully synced to the API."""
        if not record_ids:
            return
        placeholders = ",".join("?" * len(record_ids))
        with self._connect() as conn:
            conn.execute(
                f"UPDATE production_cycles SET synced = 1 WHERE id IN ({placeholders})",
                record_ids,
            )
            conn.commit()
        logger.debug("Marked %d cycle(s) as synced: %s", len(record_ids), record_ids)

    def count_pending_cycles(self) -> int:
        """Return the number of unsynced cycle records in the local buffer."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM production_cycles WHERE synced = 0"
            ).fetchone()
        return row[0] if row else 0

    def get_cycles_by_operator(self, badge_id: str, limit: int = 100) -> List[dict]:
        """Return the most recent cycles for a specific operator."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM production_cycles
                WHERE operator_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (badge_id, limit),
            ).fetchall()
        return [dict(r) for r in rows]

    def get_cycle_by_serial(self, serial_number: str) -> Optional[dict]:
        """Look up the cycle record associated with a harness serial number."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM production_cycles WHERE serial_number = ?",
                (serial_number,),
            ).fetchone()
        return dict(row) if row else None

    # ------------------------------------------------------------------
    # Sync log
    # ------------------------------------------------------------------

    def log_sync_attempt(
        self,
        cycle_id: int,
        success: bool,
        http_status: Optional[int] = None,
        error_msg: Optional[str] = None,
    ) -> None:
        """Record a sync attempt result for auditing and diagnostics."""
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO sync_log (cycle_id, attempt_at, success, http_status, error_msg)
                VALUES (?, ?, ?, ?, ?)
                """,
                (cycle_id, _utc_now(), 1 if success else 0, http_status, error_msg),
            )
            conn.commit()

    # ------------------------------------------------------------------
    # Diagnostics
    # ------------------------------------------------------------------

    def get_statistics(self) -> dict:
        """Return aggregate statistics for monitoring and dashboard display."""
        with self._connect() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM production_cycles"
            ).fetchone()[0]
            synced = conn.execute(
                "SELECT COUNT(*) FROM production_cycles WHERE synced = 1"
            ).fetchone()[0]
            takt_exceeded = conn.execute(
                "SELECT COUNT(*) FROM production_cycles WHERE takt_exceeded = 1"
            ).fetchone()[0]
            sessions = conn.execute(
                "SELECT COUNT(*) FROM operator_sessions"
            ).fetchone()[0]

        return {
            "total_cycles": total,
            "synced_cycles": synced,
            "pending_cycles": total - synced,
            "takt_exceeded_cycles": takt_exceeded,
            "operator_sessions": sessions,
        }

    # ------------------------------------------------------------------
    # Connection context manager
    # ------------------------------------------------------------------

    @contextmanager
    def _connect(self):
        """Yield a SQLite connection with row factory and auto-close."""
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON;")
        try:
            yield conn
        finally:
            conn.close()

    def close(self) -> None:
        """No persistent connection to close; included for API symmetry."""
        logger.debug("Database module closed")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _utc_now() -> str:
    """Return current UTC time as ISO-8601 string."""
    return datetime.now(timezone.utc).isoformat()
