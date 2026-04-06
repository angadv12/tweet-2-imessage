"""SQLite state management for tweet2imessage.

Handles config persistence, scoped watch cursors, durable delivery tracking,
and retry state. All persistent state lives in a single SQLite database at
``~/.tweet2imessage/state.db``.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tweet2imessage.config import DB_PATH, MAX_SEND_ATTEMPTS, ensure_data_dir


_SCHEMA = """
CREATE TABLE IF NOT EXISTS config (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS watch_cursors (
    profile_key      TEXT PRIMARY KEY,
    backend          TEXT NOT NULL,
    username         TEXT NOT NULL,
    exclude_replies  INTEGER NOT NULL,
    last_tweet_id    TEXT,
    updated_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS deliveries (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    tweet_id     TEXT NOT NULL,
    tweet_text   TEXT NOT NULL,
    author       TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    tweet_url    TEXT NOT NULL,
    target_type  TEXT NOT NULL,
    target_value TEXT NOT NULL,
    recipient    TEXT NOT NULL DEFAULT '',
    status       TEXT NOT NULL DEFAULT 'pending',
    attempts     INTEGER NOT NULL DEFAULT 0,
    sent_at      TEXT,
    last_error   TEXT,
    created_ts   TEXT NOT NULL,
    updated_ts   TEXT NOT NULL,
    UNIQUE(tweet_id, target_type, target_value, recipient)
);

CREATE INDEX IF NOT EXISTS idx_deliveries_retry
ON deliveries (author, target_type, target_value, status, attempts, updated_ts);

CREATE INDEX IF NOT EXISTS idx_deliveries_recent
ON deliveries (updated_ts DESC);
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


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

    # -- Config helpers -------------------------------------------------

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

    # -- Cursor helpers -------------------------------------------------

    @staticmethod
    def make_watch_key(backend: str, username: str, exclude_replies: bool) -> str:
        return f"{backend}:{username.strip().lower()}:{int(exclude_replies)}"

    def get_watch_cursor(
        self,
        backend: str,
        username: str,
        exclude_replies: bool,
    ) -> str | None:
        profile_key = self.make_watch_key(backend, username, exclude_replies)
        row = self._conn.execute(
            "SELECT last_tweet_id FROM watch_cursors WHERE profile_key = ?",
            (profile_key,),
        ).fetchone()
        return row["last_tweet_id"] if row else None

    def set_watch_cursor(
        self,
        backend: str,
        username: str,
        exclude_replies: bool,
        tweet_id: str | None,
    ) -> None:
        profile_key = self.make_watch_key(backend, username, exclude_replies)
        self._conn.execute(
            """INSERT INTO watch_cursors
               (profile_key, backend, username, exclude_replies, last_tweet_id, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(profile_key) DO UPDATE SET
                   last_tweet_id = excluded.last_tweet_id,
                   updated_at = excluded.updated_at""",
            (
                profile_key,
                backend,
                username.strip().lower(),
                int(exclude_replies),
                tweet_id,
                _utc_now_iso(),
            ),
        )
        self._conn.commit()

    def get_watch_cursors(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """SELECT backend, username, exclude_replies, last_tweet_id, updated_at
               FROM watch_cursors
               ORDER BY updated_at DESC"""
        ).fetchall()
        return [dict(row) for row in rows]

    # -- Delivery helpers -----------------------------------------------

    @staticmethod
    def normalize_target_value(target_value: str | list[str]) -> str:
        if isinstance(target_value, str):
            return target_value
        unique_values = sorted({value.strip() for value in target_value if value.strip()})
        return json.dumps(unique_values, separators=(",", ":"))

    @staticmethod
    def parse_target_value(target_value: str) -> str | list[str]:
        if not target_value.startswith("["):
            return target_value
        try:
            parsed = json.loads(target_value)
        except json.JSONDecodeError:
            return target_value
        return parsed if isinstance(parsed, list) else target_value

    def get_delivery(
        self,
        tweet_id: str,
        target_type: str,
        target_value: str | list[str],
        recipient: str = "",
    ) -> dict[str, Any] | None:
        normalized_target = self.normalize_target_value(target_value)
        row = self._conn.execute(
            """SELECT * FROM deliveries
               WHERE tweet_id = ? AND target_type = ? AND target_value = ? AND recipient = ?""",
            (tweet_id, target_type, normalized_target, recipient),
        ).fetchone()
        return dict(row) if row else None

    def queue_delivery(
        self,
        *,
        tweet_id: str,
        tweet_text: str,
        author: str,
        created_at: str,
        tweet_url: str,
        target_type: str,
        target_value: str | list[str],
        recipient: str = "",
    ) -> dict[str, Any]:
        normalized_target = self.normalize_target_value(target_value)
        now = _utc_now_iso()
        self._conn.execute(
            """INSERT OR IGNORE INTO deliveries
               (tweet_id, tweet_text, author, created_at, tweet_url, target_type, target_value,
                recipient, status, attempts, sent_at, last_error, created_ts, updated_ts)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, NULL, NULL, ?, ?)""",
            (
                tweet_id,
                tweet_text,
                author,
                created_at,
                tweet_url,
                target_type,
                normalized_target,
                recipient,
                now,
                now,
            ),
        )
        self._conn.commit()
        row = self.get_delivery(tweet_id, target_type, normalized_target, recipient)
        if row is None:
            raise RuntimeError("Failed to queue delivery")
        return row

    def mark_delivery_sent(
        self,
        tweet_id: str,
        target_type: str,
        target_value: str | list[str],
        recipient: str = "",
    ) -> None:
        normalized_target = self.normalize_target_value(target_value)
        now = _utc_now_iso()
        self._conn.execute(
            """UPDATE deliveries
               SET status = 'sent',
                   attempts = attempts + 1,
                   sent_at = ?,
                   last_error = NULL,
                   updated_ts = ?
               WHERE tweet_id = ? AND target_type = ? AND target_value = ? AND recipient = ?""",
            (now, now, tweet_id, target_type, normalized_target, recipient),
        )
        self._conn.commit()

    def mark_delivery_failed(
        self,
        tweet_id: str,
        target_type: str,
        target_value: str | list[str],
        *,
        error: str | None = None,
        recipient: str = "",
    ) -> None:
        normalized_target = self.normalize_target_value(target_value)
        self._conn.execute(
            """UPDATE deliveries
               SET status = 'failed',
                   attempts = attempts + 1,
                   last_error = ?,
                   updated_ts = ?
               WHERE tweet_id = ? AND target_type = ? AND target_value = ? AND recipient = ?""",
            (error, _utc_now_iso(), tweet_id, target_type, normalized_target, recipient),
        )
        self._conn.commit()

    def get_retry_deliveries(
        self,
        *,
        author: str | None = None,
        target_type: str | None = None,
        target_value: str | list[str] | None = None,
    ) -> list[dict[str, Any]]:
        query = [
            "SELECT * FROM deliveries WHERE status IN ('pending', 'failed') AND attempts < ?"
        ]
        params: list[Any] = [MAX_SEND_ATTEMPTS]

        if author is not None:
            query.append("AND author = ?")
            params.append(author)
        if target_type is not None:
            query.append("AND target_type = ?")
            params.append(target_type)
        if target_value is not None:
            query.append("AND target_value = ?")
            params.append(self.normalize_target_value(target_value))

        query.append("ORDER BY created_at ASC, id ASC")
        rows = self._conn.execute(" ".join(query), tuple(params)).fetchall()
        return [dict(row) for row in rows]

    def get_failed_sends(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """SELECT * FROM deliveries
               WHERE status = 'failed' AND attempts < ?
               ORDER BY updated_ts DESC""",
            (MAX_SEND_ATTEMPTS,),
        ).fetchall()
        return [dict(row) for row in rows]

    def get_recent_sends(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """SELECT * FROM deliveries
               ORDER BY COALESCE(sent_at, updated_ts) DESC
               LIMIT ?""",
            (limit,),
        ).fetchall()
        return [dict(row) for row in rows]

    # -- Legacy compatibility helpers -----------------------------------

    def get_last_tweet_id(self) -> str | None:
        return self.get_config("last_tweet_id")

    def set_last_tweet_id(self, tweet_id: str) -> None:
        self.set_config("last_tweet_id", tweet_id)

    def is_already_sent(self, tweet_id: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM deliveries WHERE tweet_id = ? AND status = 'sent'",
            (tweet_id,),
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
        created_at = _utc_now_iso()
        tweet_url = f"https://x.com/{author}/status/{tweet_id}"
        self.queue_delivery(
            tweet_id=tweet_id,
            tweet_text=tweet_text,
            author=author,
            created_at=created_at,
            tweet_url=tweet_url,
            target_type=target_type,
            target_value=target_value,
        )
        if status == "sent":
            self.mark_delivery_sent(tweet_id, target_type, target_value)
        else:
            self.mark_delivery_failed(
                tweet_id,
                target_type,
                target_value,
                error=error,
            )

    def increment_attempt(self, tweet_id: str, status: str, error: str | None = None) -> None:
        rows = self._conn.execute(
            "SELECT target_type, target_value, recipient FROM deliveries WHERE tweet_id = ?",
            (tweet_id,),
        ).fetchall()
        for row in rows:
            if status == "sent":
                self.mark_delivery_sent(
                    tweet_id,
                    row["target_type"],
                    row["target_value"],
                    recipient=row["recipient"],
                )
            else:
                self.mark_delivery_failed(
                    tweet_id,
                    row["target_type"],
                    row["target_value"],
                    error=error,
                    recipient=row["recipient"],
                )

    # -- Lifecycle -------------------------------------------------------

    def close(self) -> None:
        self._conn.close()
