"""Send messages via iMessage using AppleScript on macOS."""

from __future__ import annotations

import platform
import subprocess
from pathlib import Path

from rich.console import Console

from tweet2imessage.config import (
    TARGET_MULTI_GROUP,
    TARGET_MULTI_SEPARATE,
    TARGET_NAMED_GROUP,
    TARGET_SINGLE,
)

_console = Console(stderr=True)

_MESSAGES_APP_PATHS = (
    Path("/Applications/Messages.app"),
    Path("/System/Applications/Messages.app"),
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _escape_applescript(text: str) -> str:
    """Escape a string for safe embedding inside an AppleScript string literal.

    AppleScript string literals are delimited by straight double-quotes.
    Characters that must be escaped:
      - backslash  → \\
      - double-quote → \"
      - newline → a literal backslash-n sequence that AppleScript renders as LF
    """
    text = text.replace("\\", "\\\\")
    text = text.replace('"', '\\"')
    text = text.replace("\n", "\\n")
    return text


def _run_applescript(script: str) -> tuple[bool, str]:
    """Execute AppleScript via osascript.

    Returns:
        (success, stderr) where *success* is True when the exit code is 0.
    """
    try:
        result = subprocess.run(
            ["osascript", "-e", script],
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result.returncode == 0, result.stderr.strip()
    except FileNotFoundError:
        return False, "osascript not found — this tool requires macOS"
    except subprocess.TimeoutExpired:
        return False, "osascript timed out after 30 seconds"
    except Exception as exc:  # noqa: BLE001
        return False, str(exc)


# ---------------------------------------------------------------------------
# Platform / availability check
# ---------------------------------------------------------------------------


def check_imessage_available() -> tuple[bool, str]:
    """Check whether iMessage is available on this machine.

    Performs three checks in order:
    1. The current platform is macOS (darwin).
    2. Messages.app exists at one of the known paths.
    3. A benign AppleScript can communicate with Messages without error.

    Returns:
        (available, reason) where *reason* is empty on success or contains a
        human-readable explanation of why iMessage is unavailable.
    """
    if platform.system() != "Darwin":
        return False, f"iMessage requires macOS; current platform is {platform.system()!r}"

    if not any(p.exists() for p in _MESSAGES_APP_PATHS):
        searched = ", ".join(str(p) for p in _MESSAGES_APP_PATHS)
        return False, f"Messages.app not found at: {searched}"

    probe_script = (
        'tell application "Messages"\n'
        "    set targetService to 1st service whose service type = iMessage\n"
        "    get id of targetService\n"
        "end tell"
    )
    success, stderr = _run_applescript(probe_script)
    if not success:
        return False, f"AppleScript probe failed: {stderr}"

    return True, ""


# ---------------------------------------------------------------------------
# Per-target send functions
# ---------------------------------------------------------------------------


def send_to_single(contact: str, message: str) -> bool:
    """Send *message* to a single iMessage *contact*.

    Args:
        contact: The iMessage address (phone number or Apple ID email).
        message: The text to send.

    Returns:
        True on success, False on failure.
    """
    escaped_contact = _escape_applescript(contact)
    escaped_message = _escape_applescript(message)

    script = (
        'tell application "Messages"\n'
        "    set targetService to 1st service whose service type = iMessage\n"
        f'    set targetBuddy to buddy "{escaped_contact}" of targetService\n'
        f'    send "{escaped_message}" to targetBuddy\n'
        "end tell"
    )

    success, stderr = _run_applescript(script)
    if not success:
        _console.print(
            f"[red]Failed to send iMessage to {contact!r}:[/red] {stderr}"
        )
    return success


def send_to_multi_separate(
    contacts: list[str], message: str
) -> list[tuple[str, bool]]:
    """Send *message* to each contact in *contacts* as individual messages.

    Args:
        contacts: List of iMessage addresses.
        message: The text to send to each contact.

    Returns:
        A list of (contact, success) tuples in the same order as *contacts*.
    """
    results: list[tuple[str, bool]] = []
    for contact in contacts:
        success = send_to_single(contact, message)
        results.append((contact, success))
    return results


def send_to_multi_group(contacts: list[str], message: str) -> bool:
    """Create a new group chat with *contacts* and send *message*.

    Args:
        contacts: List of iMessage addresses to include in the group.
        message: The text to send to the group.

    Returns:
        True on success, False on failure.
    """
    if not contacts:
        _console.print("[red]send_to_multi_group: contacts list is empty[/red]")
        return False

    escaped_message = _escape_applescript(message)

    # Build the participant list: buddy "x" of targetService, buddy "y" of targetService, …
    participant_parts = ", ".join(
        f'buddy "{_escape_applescript(c)}" of targetService' for c in contacts
    )

    script = (
        'tell application "Messages"\n'
        "    set targetService to 1st service whose service type = iMessage\n"
        f"    set theChat to make new text chat with properties {{participants:{{{participant_parts}}}}}\n"
        f'    send "{escaped_message}" to theChat\n'
        "end tell"
    )

    success, stderr = _run_applescript(script)
    if not success:
        _console.print(
            f"[red]Failed to send iMessage to group chat:[/red] {stderr}"
        )
    return success


def send_to_named_group(group_name: str, message: str) -> bool:
    """Send *message* to an existing named group chat.

    Args:
        group_name: The display name of the existing iMessage group.
        message: The text to send.

    Returns:
        True on success, False on failure.
    """
    escaped_group = _escape_applescript(group_name)
    escaped_message = _escape_applescript(message)

    script = (
        'tell application "Messages"\n'
        f'    set theChats to every chat whose name is "{escaped_group}"\n'
        "    if (count of theChats) > 0 then\n"
        "        set targetChat to item 1 of theChats\n"
        f'        send "{escaped_message}" to targetChat\n'
        "        return \"sent\"\n"
        "    else\n"
        "        error \"named group not found\"\n"
        "    end if\n"
        "end tell"
    )

    success, stderr = _run_applescript(script)
    if not success:
        _console.print(
            f"[red]Failed to send iMessage to named group {group_name!r}:[/red] {stderr}"
        )
    return success


# ---------------------------------------------------------------------------
# Dispatcher
# ---------------------------------------------------------------------------


def send_message(
    target_type: str,
    target_value: str | list[str],
    message: str,
) -> bool | list[tuple[str, bool]]:
    """Route to the correct send function based on *target_type*.

    Args:
        target_type: One of the ``TARGET_*`` constants from ``config``.
        target_value: A single address string for ``TARGET_SINGLE`` and
            ``TARGET_NAMED_GROUP``, or a list of addresses for
            ``TARGET_MULTI_SEPARATE`` and ``TARGET_MULTI_GROUP``.
        message: The text to send.

    Returns:
        - ``bool`` for single / group targets.
        - ``list[tuple[str, bool]]`` for ``TARGET_MULTI_SEPARATE``.

    Raises:
        ValueError: If *target_type* is not a recognised target constant.
    """
    if target_type == TARGET_SINGLE:
        if not isinstance(target_value, str):
            _console.print(
                "[red]send_message: target_value must be a str for TARGET_SINGLE[/red]"
            )
            return False
        return send_to_single(target_value, message)

    if target_type == TARGET_MULTI_SEPARATE:
        if isinstance(target_value, str):
            target_value = [target_value]
        return send_to_multi_separate(target_value, message)

    if target_type == TARGET_MULTI_GROUP:
        if isinstance(target_value, str):
            target_value = [target_value]
        return send_to_multi_group(target_value, message)

    if target_type == TARGET_NAMED_GROUP:
        if not isinstance(target_value, str):
            _console.print(
                "[red]send_message: target_value must be a str for TARGET_NAMED_GROUP[/red]"
            )
            return False
        return send_to_named_group(target_value, message)

    raise ValueError(
        f"Unknown target_type {target_type!r}. "
        f"Expected one of: {TARGET_SINGLE!r}, {TARGET_MULTI_SEPARATE!r}, "
        f"{TARGET_MULTI_GROUP!r}, {TARGET_NAMED_GROUP!r}"
    )
