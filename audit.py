"""
audit.py — SQLite audit log for Provenance Guard.

Tables:
  decisions — one row per /submit call
  appeals   — one row per /appeal call, linked to decisions by content_id

Both tables are created on first import if they don't already exist.
"""

import sqlite3
import json
from datetime import datetime, timezone

DB_PATH = "provenance.db"


def _get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    """Create tables if they don't exist. Called once at app startup."""
    conn = _get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS decisions (
            content_id   TEXT PRIMARY KEY,
            creator_id   TEXT NOT NULL,
            timestamp    TEXT NOT NULL,
            text_snippet TEXT NOT NULL,
            word_count   INTEGER NOT NULL,
            llm_score    REAL,
            llm_label    TEXT,
            llm_rationale TEXT,
            style_score  REAL,
            combined_score REAL,
            result       TEXT NOT NULL,
            label_shown  TEXT NOT NULL,
            status       TEXT NOT NULL DEFAULT 'classified',
            short_text_warning INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS appeals (
            appeal_id    TEXT PRIMARY KEY,
            content_id   TEXT NOT NULL,
            reason       TEXT NOT NULL,
            appealed_at  TEXT NOT NULL,
            appeal_status TEXT NOT NULL DEFAULT 'pending',
            FOREIGN KEY (content_id) REFERENCES decisions(content_id)
        );
    """)
    conn.commit()
    conn.close()


def log_decision(
    content_id,
    creator_id,
    text,
    word_count,
    llm_score,
    llm_label,
    llm_rationale,
    style_score,
    combined_score,
    result,
    label_shown,
    short_text_warning=False,
):
    """Insert a classification decision into the decisions table."""
    conn = _get_conn()
    # Store only first 200 chars of text as a snippet for the reviewer
    snippet = text[:200] + ("…" if len(text) > 200 else "")
    timestamp = datetime.now(timezone.utc).isoformat()

    conn.execute(
        """
        INSERT INTO decisions (
            content_id, creator_id, timestamp, text_snippet, word_count,
            llm_score, llm_label, llm_rationale,
            style_score, combined_score, result, label_shown,
            status, short_text_warning
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'classified', ?)
        """,
        (
            content_id, creator_id, timestamp, snippet, word_count,
            llm_score, llm_label, llm_rationale,
            style_score, combined_score, result, label_shown,
            int(short_text_warning),
        ),
    )
    conn.commit()
    conn.close()


def log_appeal(appeal_id: str, content_id: str, reason: str):
    """Insert an appeal and flip the parent decision's status to under_review."""
    conn = _get_conn()
    appealed_at = datetime.now(timezone.utc).isoformat()

    conn.execute(
        """
        INSERT INTO appeals (appeal_id, content_id, reason, appealed_at, appeal_status)
        VALUES (?, ?, ?, ?, 'pending')
        """,
        (appeal_id, content_id, reason, appealed_at),
    )
    conn.execute(
        "UPDATE decisions SET status = 'under_review' WHERE content_id = ?",
        (content_id,),
    )
    conn.commit()
    conn.close()


def get_decision(content_id: str):
    """Return a single decision row as a dict, or None if not found."""
    conn = _get_conn()
    row = conn.execute(
        "SELECT * FROM decisions WHERE content_id = ?", (content_id,)
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def get_log(limit: int = 50):
    """
    Return the most recent `limit` decisions, each with its linked appeal
    (if any) nested under an "appeal" key.
    """
    conn = _get_conn()

    decisions = conn.execute(
        "SELECT * FROM decisions ORDER BY timestamp DESC LIMIT ?", (limit,)
    ).fetchall()

    result = []
    for row in decisions:
        entry = dict(row)
        entry["short_text_warning"] = bool(entry["short_text_warning"])

        appeal = conn.execute(
            "SELECT * FROM appeals WHERE content_id = ? ORDER BY appealed_at DESC LIMIT 1",
            (entry["content_id"],),
        ).fetchone()
        entry["appeal"] = dict(appeal) if appeal else None

        result.append(entry)

    conn.close()
    return result