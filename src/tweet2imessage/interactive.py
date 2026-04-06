"""Interactive prompt flow for tweet2imessage."""

from __future__ import annotations

from dataclasses import dataclass

from InquirerPy import inquirer
from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn, TimeElapsedColumn

from tweet2imessage.config import (
    TARGET_MULTI_GROUP,
    TARGET_MULTI_SEPARATE,
    TARGET_NAMED_GROUP,
    TARGET_SINGLE,
)
from tweet2imessage.contacts import (
    check_contacts_access,
    format_contact_choice,
    format_group_choice,
    get_imessage_contacts,
    get_named_groupchats,
)

console = Console(stderr=True)

_MANUAL_OPTION = "__manual__"


@dataclass
class InteractiveConfig:
    username: str
    exclude_replies: bool
    target_type: str
    target_value: str | list[str]
    watch: bool
    count: int


def _text(message: str, default: str = "") -> str:
    return str(inquirer.text(message=message, default=default).execute()).strip()


def _number(message: str, default: int) -> int:
    return int(
        inquirer.number(message=message, default=default, min_allowed=1).execute()
    )


def _select(message: str, choices: list[dict], default: str | None = None) -> str:
    kwargs: dict[str, object] = {"message": message, "choices": choices}
    if default is not None:
        kwargs["default"] = default
    return str(inquirer.select(**kwargs).execute())


def _checkbox(message: str, choices: list[dict]) -> list[str]:
    return [str(value) for value in inquirer.checkbox(message=message, choices=choices).execute()]


def normalize_csv_handles(raw: str) -> list[str]:
    handles: list[str] = []
    seen: set[str] = set()
    for item in raw.split(","):
        handle = item.strip()
        if not handle or handle in seen:
            continue
        seen.add(handle)
        handles.append(handle)
    return handles


def validate_target_value(target_type: str, target_value: str | list[str]) -> None:
    if target_type == TARGET_SINGLE:
        if not isinstance(target_value, str) or not target_value.strip():
            raise ValueError("single target requires exactly one contact")
        return

    if target_type == TARGET_NAMED_GROUP:
        if not isinstance(target_value, str) or not target_value.strip():
            raise ValueError("named-group target requires a group name")
        return

    if not isinstance(target_value, list):
        raise ValueError(f"{target_type} target requires contact list")
    if target_type == TARGET_MULTI_SEPARATE and len(target_value) < 1:
        raise ValueError("multi-separate target requires at least one contact")
    if target_type == TARGET_MULTI_GROUP and len(target_value) < 2:
        raise ValueError("multi-group target requires at least two contacts")


def prompt_target_type(default: str | None = None) -> str:
    return _select(
        "How to send?",
        [
            {"name": "Single contact", "value": TARGET_SINGLE},
            {"name": "Multiple contacts separately", "value": TARGET_MULTI_SEPARATE},
            {"name": "New group chat", "value": TARGET_MULTI_GROUP},
            {"name": "Existing named group chat", "value": TARGET_NAMED_GROUP},
        ],
        default=default,
    )


def _load_contacts() -> list:
    has_access, reason = check_contacts_access()
    if not has_access:
        if reason:
            console.print(f"[yellow]{reason}[/yellow]")
        return []

    progress = Progress(
        TextColumn("[cyan]Loading iMessage contacts[/cyan]"),
        BarColumn(),
        TextColumn("{task.completed}/{task.total}"),
        TimeElapsedColumn(),
        console=console,
        transient=True,
    )
    with progress:
        task_id = progress.add_task("contacts", total=1)

        def _on_progress(current: int, total: int) -> None:
            if progress.tasks[task_id].total != total:
                progress.update(task_id, total=total)
            progress.update(task_id, completed=current)

        contacts = get_imessage_contacts(progress_callback=_on_progress)

    if not contacts:
        console.print("[yellow]No iMessage contacts were found. Falling back to manual entry.[/yellow]")
    return contacts


def _load_groups() -> list:
    has_access, reason = check_contacts_access()
    if not has_access:
        if reason:
            console.print(f"[yellow]{reason}[/yellow]")
        return []

    with console.status("[cyan]Loading named iMessage group chats...[/cyan]", spinner="dots"):
        groups = get_named_groupchats()
    if not groups:
        console.print("[yellow]No named iMessage groups were found. Falling back to manual entry.[/yellow]")
    return groups


def _prompt_single_contact() -> str:
    contacts = _load_contacts()
    if not contacts:
        console.print("[yellow]Enter a phone number or email manually.[/yellow]")
        while True:
            handle = _text("Phone number or email")
            if handle:
                return handle

    choices = [
        {"name": format_contact_choice(contact), "value": contact.handle}
        for contact in contacts
    ]
    choices.append({"name": "[Enter manually...]", "value": _MANUAL_OPTION})
    selection = _select("Select a contact", choices)
    if selection != _MANUAL_OPTION:
        return selection

    while True:
        handle = _text("Phone number or email")
        if handle:
            return handle


def _prompt_multi_contacts(target_type: str) -> list[str]:
    contacts = _load_contacts()
    if not contacts:
        console.print("[yellow]Enter comma-separated phone numbers or emails manually.[/yellow]")
        while True:
            handles = normalize_csv_handles(_text("Phone numbers or emails"))
            try:
                validate_target_value(target_type, handles)
            except ValueError as exc:
                console.print(f"[red]{exc}[/red]")
                continue
            return handles

    choices = [
        {"name": format_contact_choice(contact), "value": contact.handle}
        for contact in contacts
    ]
    choices.append({"name": "[Enter manually...]", "value": _MANUAL_OPTION})
    while True:
        selected = _checkbox("Select contact(s)", choices)
        manual_handles: list[str] = []
        if _MANUAL_OPTION in selected:
            selected = [value for value in selected if value != _MANUAL_OPTION]
            manual_handles = normalize_csv_handles(
                _text("Additional phone numbers or emails (comma-separated)")
            )
        merged = normalize_csv_handles(",".join([*selected, *manual_handles]))
        try:
            validate_target_value(target_type, merged)
        except ValueError as exc:
            console.print(f"[red]{exc}[/red]")
            continue
        return merged


def _prompt_named_group() -> str:
    groups = _load_groups()
    if not groups:
        console.print("[yellow]Named group chats unavailable. Enter a group name manually.[/yellow]")
        while True:
            name = _text("Group chat name")
            if name:
                return name

    choices = [
        {"name": format_group_choice(group), "value": group.name}
        for group in groups
    ]
    choices.append({"name": "[Enter manually...]", "value": _MANUAL_OPTION})
    selection = _select("Select a named group chat", choices)
    if selection != _MANUAL_OPTION:
        return selection

    while True:
        name = _text("Group chat name")
        if name:
            return name


def prompt_target_value(target_type: str) -> str | list[str]:
    if target_type == TARGET_SINGLE:
        return _prompt_single_contact()
    if target_type in (TARGET_MULTI_SEPARATE, TARGET_MULTI_GROUP):
        return _prompt_multi_contacts(target_type)
    return _prompt_named_group()


def prompt_target_selection(default_target_type: str | None = None) -> tuple[str, str | list[str]]:
    target_type = prompt_target_type(default=default_target_type)
    target_value = prompt_target_value(target_type)
    validate_target_value(target_type, target_value)
    return target_type, target_value


def run_interactive() -> InteractiveConfig:
    """Run the full interactive prompt flow."""
    username = _text("Which X account to watch?").lstrip("@")
    exclude_replies = (
        _select(
            "Tweets only, or tweets + replies?",
            [
                {"name": "Tweets only", "value": "tweets-only"},
                {"name": "Tweets + replies", "value": "tweets-and-replies"},
            ],
            default="tweets-and-replies",
        )
        == "tweets-only"
    )
    target_type, target_value = prompt_target_selection()
    mode = _select(
        "Watch for new tweets, or send recent?",
        [
            {"name": "Watch for new tweets", "value": "watch"},
            {"name": "Send recent tweets now", "value": "recent"},
        ],
        default="watch",
    )
    watch = mode == "watch"
    count = 1 if watch else _number("How many recent tweets?", 1)
    return InteractiveConfig(
        username=username,
        exclude_replies=exclude_replies,
        target_type=target_type,
        target_value=target_value,
        watch=watch,
        count=count,
    )
