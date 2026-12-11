"""
YatraVaani Storage Layer — SQLite initially, PostgreSQL-ready interface.

Stores:
  - Verified knowledge base mirror (synced from data/verified_kb.json)
  - Real-time Toll-Free IVR call sessions & spoken turns
  - Channel diagnostics (WebSocket / Exotel / Twilio / WhatsApp)
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent
DB_PATH = Path("/tmp/yatravaani.db") if os.environ.get("VERCEL") == "1" else (ROOT_DIR / "data" / "yatravaani.db")

_DB_LOCK = threading.Lock()
_CONN: sqlite3.Connection | None = None


def get_storage_config() -> dict[str, str]:
    db_url = os.environ.get("DATABASE_URL", "").strip()
    if db_url.startswith("postgres"):
        return {"engine": "postgresql", "target": db_url.split("@")[-1]}
    if os.environ.get("YATRA_NO_PERSIST") == "1":
        return {"engine": "sqlite-memory", "target": ":memory:"}
    return {"engine": "sqlite", "target": str(DB_PATH)}


def _get_conn() -> sqlite3.Connection:
    global _CONN
    if _CONN is not None:
        return _CONN
    with _DB_LOCK:
        if _CONN is None:
            if os.environ.get("YATRA_NO_PERSIST") == "1":
                _CONN = sqlite3.connect(":memory:", check_same_thread=False)
            else:
                DB_PATH.parent.mkdir(parents=True, exist_ok=True)
                _CONN = sqlite3.connect(str(DB_PATH), check_same_thread=False)
            _CONN.row_factory = sqlite3.Row
            _create_schema(_CONN)
    return _CONN


def _create_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS kb_entries (
            id TEXT PRIMARY KEY,
            icon TEXT,
            source TEXT,
            approved_by TEXT,
            expires_at TEXT,
            payload_json TEXT NOT NULL,
            synced_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ivr_calls (
            call_id TEXT PRIMARY KEY,
            channel TEXT NOT NULL,
            caller_number TEXT,
            selected_lang TEXT NOT NULL,
            location_id TEXT NOT NULL,
            status TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT,
            turn_count INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS ivr_turns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            call_id TEXT NOT NULL,
            created_at TEXT NOT NULL,
            input_mode TEXT NOT NULL,
            user_text TEXT NOT NULL,
            detected_lang TEXT NOT NULL,
            answer_text TEXT NOT NULL,
            action TEXT NOT NULL,
            latency_ms REAL NOT NULL DEFAULT 0,
            FOREIGN KEY (call_id) REFERENCES ivr_calls(call_id)
        );
        """
    )
    conn.commit()


def init_db(kb: dict[str, Any]) -> None:
    conn = _get_conn()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _DB_LOCK:
        for entry in kb.get("entries", []):
            meta = entry.get("verified_meta", {})
            conn.execute(
                """
                INSERT INTO kb_entries (id, icon, source, approved_by, expires_at, payload_json, synced_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    icon=excluded.icon,
                    source=excluded.source,
                    approved_by=excluded.approved_by,
                    expires_at=excluded.expires_at,
                    payload_json=excluded.payload_json,
                    synced_at=excluded.synced_at
                """,
                (
                    entry.get("id", ""),
                    entry.get("icon", ""),
                    meta.get("source", ""),
                    meta.get("approved_by", ""),
                    meta.get("expires_at", ""),
                    json.dumps(entry, ensure_ascii=False),
                    now,
                ),
            )
        conn.commit()


def start_call_session(
    call_id: str,
    channel: str = "WebSocket IVR",
    location_id: str = "ghat_gate_2",
    caller_number: str = "1800-425-2027",
    selected_lang: str = "en",
) -> None:
    conn = _get_conn()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _DB_LOCK:
        conn.execute(
            """
            INSERT INTO ivr_calls (call_id, channel, caller_number, selected_lang, location_id, status, started_at, turn_count)
            VALUES (?, ?, ?, ?, ?, 'active', ?, 0)
            ON CONFLICT(call_id) DO UPDATE SET
                selected_lang=excluded.selected_lang,
                location_id=excluded.location_id,
                status='active'
            """,
            (call_id, channel, caller_number, selected_lang, location_id, now),
        )
        conn.commit()


def update_call_session(
    call_id: str,
    selected_lang: str | None = None,
    location_id: str | None = None,
    status: str | None = None,
) -> None:
    conn = _get_conn()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _DB_LOCK:
        if selected_lang is not None:
            conn.execute("UPDATE ivr_calls SET selected_lang=? WHERE call_id=?", (selected_lang, call_id))
        if location_id is not None:
            conn.execute("UPDATE ivr_calls SET location_id=? WHERE call_id=?", (location_id, call_id))
        if status is not None:
            ended = now if status in ("ended", "completed", "transferred") else None
            if ended:
                conn.execute("UPDATE ivr_calls SET status=?, ended_at=? WHERE call_id=?", (status, ended, call_id))
            else:
                conn.execute("UPDATE ivr_calls SET status=? WHERE call_id=?", (status, call_id))
        conn.commit()


def log_ivr_turn(
    call_id: str,
    input_mode: str,
    user_text: str,
    detected_lang: str,
    answer_text: str,
    action: str,
    latency_ms: float = 0.0,
) -> None:
    conn = _get_conn()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with _DB_LOCK:
        conn.execute(
            """
            INSERT INTO ivr_turns (call_id, created_at, input_mode, user_text, detected_lang, answer_text, action, latency_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (call_id, now, input_mode, user_text, detected_lang, answer_text, action, round(latency_ms, 2)),
        )
        conn.execute(
            "UPDATE ivr_calls SET turn_count = turn_count + 1, selected_lang = ? WHERE call_id = ?",
            (detected_lang, call_id),
        )
        conn.commit()


def get_recent_ivr_calls(limit: int = 20) -> dict[str, Any]:
    conn = _get_conn()
    with _DB_LOCK:
        call_rows = conn.execute(
            """
            SELECT call_id, channel, caller_number, selected_lang, location_id, status, started_at, ended_at, turn_count
            FROM ivr_calls
            ORDER BY started_at DESC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
        turn_rows = conn.execute(
            """
            SELECT id, call_id, created_at, input_mode, user_text, detected_lang, answer_text, action, latency_ms
            FROM ivr_turns
            ORDER BY id DESC
            LIMIT ?
            """,
            (limit * 2,),
        ).fetchall()
        kb_count = conn.execute("SELECT COUNT(*) AS c FROM kb_entries").fetchone()["c"]
    return {
        "storage": get_storage_config(),
        "kb_entries_synced": kb_count,
        "calls": [dict(r) for r in call_rows],
        "recent_turns": [dict(r) for r in turn_rows],
    }
