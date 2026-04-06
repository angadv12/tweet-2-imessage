"""SQLite state management for tweet2imessage.

Handles config persistence, tweet dedup tracking, and send retry state.
All persistent state lives in a single SQLite database at ~/.tweet2imessage/state.db.
"""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from tweet2imessage.config import DB_PATH, ensure_data_dir


_SCHEMA = """
CREATE TABLE IF NOT EXISTS config (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sent_tweets (
    tweet_id     TEXT PRIMARY KEY,
    tweet_text   TEXT NOT NULL,
    author       TEXT NOT NULL,
    sent_at      TEXT NOT NULL,
    target_type  TEXT NOT NULL,
    target_value TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'sent',
    attempts     INTEGER NOT NULL DEFAULT 1,
    last_error   TEXT
);
"""


class StateDB:
    """Thin wrapper around SQLite for tweet2imessage state."""

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path or DB_PATH
        ensure_data_dir()
        self._conn = sqlite3.connect(str(self._db_path))
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(_SCHEMA)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.commit()

    # ── Config helpers ──────────────────────────────────────────────

    def get_config(self, key: str) -> str | None:
        row = self._conn.execute(
            "SELECT value FROM config WHERE key = ?", (key,)
        ).fetchone()
        return row["value"] if row else None

    def set_config(self, key: str, value: str) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO config (key, value) VALUES (?, ?)",
            (key, value),
        )
        self._conn.commit()

    def get_all_config(self) -> dict[str, str]:
        rows = self._conn.execute("SELECT key, value FROM config").fetchall()
        return {row["key"]: row["value"] for row in rows}

    # ── Tweet tracking ──────────────────────────────────────────────

    def get_last_tweet_id(self) -> str | None:
        return self.get_config("last_tweet_id")

    def set_last_tweet_id(self, tweet_id: str) -> None:
        self.set_config("last_tweet_id", tweet_id)

    def is_already_sent(self, tweet_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM sent_tweets WHERE tweet_id = ?", (tweet_id,)
        ).fetchone()
        return row is not None

    def record_sent(
        self,
        tweet_id: str,
        tweet_text: str,
        author: str,
        target_type: str,
        target_value: str | list[str],
        status: str = "sent",
        error: str | None = None,
    ) -> None:
        tv = json.dumps(target_value) if isinstance(target_value, list) else target_value
        self._conn.execute(
            """INSERT OR REPLACE INTO sent_tweets
               (tweet_id, tweet_text, author, sent_at, target_type, target_value, status, attempts, last_error)
               VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?)""",
            (
                tweet_id,
                tweet_text,
                author,
                datetime.now(timezone.utc).isoformat(),
                target_type,
                tv,
                status,
                error,
            ),
        )
        self._conn.commit()

    def get_failed_sends(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM sent_tweets WHERE status = 'failed' AND attempts < 3"
        ).fetchall()
        return [dict(row) for row in rows]

    def increment_attempt(self, tweet_id: str, status: str, error: str | None = None) -> None:
        self._conn.execute(
            """UPDATE sent_tweets
               SET attempts = attempts + 1, status = ?, last_error = ?
               WHERE tweet_id = ?""",
            (status, error, tweet_id),
        )
        self._conn.commit()

    def get_recent_sends(self, limit: int = 10) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM sent_tweets ORDER BY sent_at DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(row) for row in rows]

    def close(self) -> None:
        self._conn.close()
