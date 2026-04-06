"""Discover iMessage-reachable contacts by querying macOS databases."""

from __future__ import annotations

import logging
import sqlite3
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Callable

from tweet2imessage.config import MACOS_EPOCH_OFFSET, MESSAGES_DB_PATH

logger = logging.getLogger(__name__)

# Module-level cache for AppleScript contact lookups
_contact_name_cache: dict[str, str] = {}


@dataclass
class Contact:
    handle: str           # Phone number or email (e.g., "+15551234567", "jane@icloud.com")
    display_name: str     # Enriched name from Contacts.app, or handle if unknown
    last_message_date: datetime | None
    message_count: int


@dataclass
class GroupChat:
    name: str             # Display name of the group
    chat_identifier: str  # Internal identifier
    participant_count: int
    last_message_date: datetime | None


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _macos_ts_to_datetime(ts: int | float | None) -> datetime | None:
    """Convert a macOS Core Data timestamp to a UTC-aware datetime."""
    if ts is None:
        return None
    try:
        unix_ts = (ts / 1e9) + MACOS_EPOCH_OFFSET
        return datetime.fromtimestamp(unix_ts, tz=timezone.utc)
    except (OSError, OverflowError, ValueError):
        return None


def _relative_time(dt: datetime) -> str:
    """Return a human-readable relative time string for *dt* (e.g., '2 hours ago')."""
    now = datetime.now(tz=timezone.utc)
    # Ensure dt is timezone-aware
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    delta = now - dt

    if delta < timedelta(seconds=60):
        return "just now"
    if delta < timedelta(minutes=60):
        mins = int(delta.total_seconds() // 60)
        return f"{mins} minute{'s' if mins != 1 else ''} ago"
    if delta < timedelta(hours=24):
        hours = int(delta.total_seconds() // 3600)
        return f"{hours} hour{'s' if hours != 1 else ''} ago"
    if delta < timedelta(days=2):
        return "yesterday"
    if delta < timedelta(days=7):
        days = int(delta.days)
        return f"{days} days ago"
    if delta < timedelta(days=30):
        weeks = int(delta.days // 7)
        return f"{weeks} week{'s' if weeks != 1 else ''} ago"
    if delta < timedelta(days=365):
        months = int(delta.days // 30)
        return f"{months} month{'s' if months != 1 else ''} ago"
    years = int(delta.days // 365)
    return f"{years} year{'s' if years != 1 else ''} ago"


def _get_contact_name(handle: str) -> str:
    """Query Contacts.app via AppleScript for the display name of *handle*.

    Results are cached in *_contact_name_cache* to avoid repeated subprocess
    calls for the same handle.
    """
    if handle in _contact_name_cache:
        return _contact_name_cache[handle]

    # Determine whether this looks like an email address
    is_email = "@" in handle and not handle.startswith("+")

    if is_email:
        script = (
            f'tell application "Contacts" to get name of every person '
            f'whose value of emails contains "{handle}"'
        )
    else:
        script = (
            f'tell application "Contacts" to get name of every person '
            f'whose value of phones contains "{handle}"'
        )

    name = handle  # default: fall back to the raw handle
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=5,
        )
        raw = result.stdout.strip()
        if raw and raw != "{}":
            # AppleScript returns a comma-separated list like: "Jane Smith, John Doe"
            # or a single name without braces.
            parts = [p.strip() for p in raw.split(",") if p.strip()]
            if parts:
                name = parts[0]
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        # osascript not available (non-macOS) or timed out — use raw handle
        pass
    except Exception:
        logger.debug("Unexpected error looking up contact name for %s", handle, exc_info=True)

    _contact_name_cache[handle] = name
    return name


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def check_contacts_access() -> tuple[bool, str]:
    """Check whether chat.db is accessible (requires Full Disk Access on macOS).

    Returns:
        (True, "") on success.
        (False, <error message>) if the database cannot be opened.
    """
    try:
        conn = sqlite3.connect(
            f"file:{MESSAGES_DB_PATH}?mode=ro",
            uri=True,
            timeout=5,
        )
        conn.close()
        return True, ""
    except sqlite3.OperationalError:
        return (
            False,
            (
                "Full Disk Access is required. Go to System Settings → Privacy & Security → "
                "Full Disk Access and add your terminal app."
            ),
        )
    except Exception as exc:
        return False, str(exc)


def get_imessage_contacts(
    progress_callback: Callable[[int, int], None] | None = None,
) -> list[Contact]:
    """Return iMessage contacts sorted by most-recent message first.

    Queries ``~/Library/Messages/chat.db``.  Returns an empty list and logs a
    warning if the database is inaccessible.
    """
    if sys.platform != "darwin":
        logger.debug("Not running on macOS — skipping iMessage contact discovery.")
        return []

    sql = (
        "SELECT DISTINCT h.id, MAX(m.date) AS last_contact, COUNT(m.ROWID) AS msg_count "
        "FROM message m "
        "JOIN handle h ON m.handle_id = h.ROWID "
        "WHERE m.service = 'iMessage' "
        "GROUP BY h.id "
        "ORDER BY last_contact DESC"
    )

    try:
        conn = sqlite3.connect(
            f"file:{MESSAGES_DB_PATH}?mode=ro",
            uri=True,
            timeout=5,
        )
        try:
            cursor = conn.execute(sql)
            rows = cursor.fetchall()
        finally:
            conn.close()
    except sqlite3.OperationalError as exc:
        logger.warning(
            "Could not read %s: %s\n"
            "Make sure your terminal has Full Disk Access in "
            "System Settings → Privacy & Security → Full Disk Access.",
            MESSAGES_DB_PATH,
            exc,
        )
        return []
    except Exception as exc:
        logger.warning("Unexpected error reading iMessage contacts: %s", exc)
        return []

    contacts: list[Contact] = []
    total_rows = len(rows)
    for index, (handle_id, last_ts, msg_count) in enumerate(rows, start=1):
        display_name = _get_contact_name(handle_id)
        contacts.append(
            Contact(
                handle=handle_id,
                display_name=display_name,
                last_message_date=_macos_ts_to_datetime(last_ts),
                message_count=msg_count,
            )
        )
        if progress_callback is not None:
            progress_callback(index, total_rows)
    return contacts


def get_named_groupchats() -> list[GroupChat]:
    """Return named iMessage group chats sorted by most-recent message first.

    Returns an empty list if chat.db is inaccessible or the platform is not macOS.
    """
    if sys.platform != "darwin":
        logger.debug("Not running on macOS — skipping iMessage group chat discovery.")
        return []

    sql = (
        "SELECT c.display_name, c.chat_identifier, "
        "COUNT(DISTINCT cm.handle_id) AS participant_count, "
        "MAX(m.date) AS last_msg "
        "FROM chat c "
        "LEFT JOIN chat_message_join cmj ON c.ROWID = cmj.chat_id "
        "LEFT JOIN message m ON cmj.message_id = m.ROWID "
        "LEFT JOIN chat_handle_join cm ON c.ROWID = cm.chat_id "
        "WHERE c.display_name IS NOT NULL AND c.display_name != '' "
        "AND c.service_name = 'iMessage' "
        "GROUP BY c.ROWID "
        "ORDER BY last_msg DESC"
    )

    try:
        conn = sqlite3.connect(
            f"file:{MESSAGES_DB_PATH}?mode=ro",
            uri=True,
            timeout=5,
        )
        try:
            cursor = conn.execute(sql)
            rows = cursor.fetchall()
        finally:
            conn.close()
    except sqlite3.OperationalError as exc:
        logger.warning(
            "Could not read %s: %s\n"
            "Make sure your terminal has Full Disk Access in "
            "System Settings → Privacy & Security → Full Disk Access.",
            MESSAGES_DB_PATH,
            exc,
        )
        return []
    except Exception as exc:
        logger.warning("Unexpected error reading iMessage group chats: %s", exc)
        return []

    groups: list[GroupChat] = []
    for display_name, chat_identifier, participant_count, last_ts in rows:
        groups.append(
            GroupChat(
                name=display_name,
                chat_identifier=chat_identifier,
                participant_count=participant_count or 0,
                last_message_date=_macos_ts_to_datetime(last_ts),
            )
        )
    return groups


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

_NAME_COL_WIDTH = 40  # characters reserved for "Name (handle)" portion


def format_contact_choice(contact: Contact) -> str:
    """Format a Contact for display in an interactive selector.

    Example output::

        John Smith (+15551234567)            — 2 hours ago
    """
    if contact.display_name != contact.handle:
        label = f"{contact.display_name} ({contact.handle})"
    else:
        label = contact.handle

    if contact.last_message_date is not None:
        time_str = _relative_time(contact.last_message_date)
        suffix = f"— {time_str}"
    else:
        suffix = ""

    return f"{label:<{_NAME_COL_WIDTH}}{suffix}".rstrip()


def format_group_choice(group: GroupChat) -> str:
    """Format a GroupChat for display in an interactive selector.

    Example output::

        Family Chat (4 members)              — yesterday
    """
    members = f"{group.participant_count} member{'s' if group.participant_count != 1 else ''}"
    label = f"{group.name} ({members})"

    if group.last_message_date is not None:
        time_str = _relative_time(group.last_message_date)
        suffix = f"— {time_str}"
    else:
        suffix = ""

    return f"{label:<{_NAME_COL_WIDTH}}{suffix}".rstrip()
