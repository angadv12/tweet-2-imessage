"""Typer CLI entry point for tweet2imessage."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import typer
from InquirerPy import inquirer
from rich.console import Console
from rich.table import Table

from tweet2imessage.config import (
    BACKEND_IFTTT,
    BACKEND_SNSCRAPE,
    BACKEND_TWEEPY,
    DEFAULT_WEBHOOK_PORT,
    TARGET_MULTI_GROUP,
    TARGET_MULTI_SEPARATE,
    TARGET_NAMED_GROUP,
    TARGET_SINGLE,
    VALID_BACKENDS,
    VALID_TARGETS,
)
from tweet2imessage.contacts import check_contacts_access
from tweet2imessage.imessage import check_imessage_available
from tweet2imessage.interactive import (
    InteractiveConfig,
    normalize_csv_handles,
    prompt_target_selection,
    validate_target_value,
    run_interactive,
)
from tweet2imessage.state import StateDB
from tweet2imessage.twitter import create_fetcher
from tweet2imessage.watcher import WatchConfig, run_once, watch

app = typer.Typer(
    add_completion=False,
    help="Forward tweets from public X accounts to iMessage contacts and group chats.",
)
console = Console()


@dataclass
class ExecutionConfig:
    backend: str
    username: str
    exclude_replies: bool
    target_type: str
    target_value: str | list[str]
    watch_mode: bool
    count: int
    poll_interval: int | None


def _mask_secret(value: str | None) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"


def _serialize_target_value(value: str | list[str]) -> str:
    return json.dumps(value) if isinstance(value, list) else value


def _load_backend(state: StateDB) -> str:
    return state.get_config("backend") or BACKEND_SNSCRAPE


def _parse_saved_poll_interval(state: StateDB) -> int | None:
    raw_value = state.get_config("default_poll_interval")
    if not raw_value:
        return None
    return int(raw_value)


def _validate_target_args(
    target_type: str | None,
    contacts: str | None,
    group: str | None,
) -> None:
    if contacts and group:
        console.print("[red]Use either `--contacts` or `--group`, not both.[/red]")
        raise typer.Exit(code=1)
    if target_type and target_type not in VALID_TARGETS:
        console.print(f"[red]Invalid target type: {target_type}[/red]")
        raise typer.Exit(code=1)

    has_contacts = contacts is not None
    has_group = group is not None
    if target_type == TARGET_SINGLE and has_group:
        console.print("[red]`--target-type single` cannot be used with `--group`.[/red]")
        raise typer.Exit(code=1)
    if target_type in {TARGET_MULTI_SEPARATE, TARGET_MULTI_GROUP} and has_group:
        console.print("[red]Multi-contact targets require `--contacts`, not `--group`.[/red]")
        raise typer.Exit(code=1)
    if target_type == TARGET_NAMED_GROUP and has_contacts:
        console.print("[red]`--target-type named-group` requires `--group`, not `--contacts`.[/red]")
        raise typer.Exit(code=1)


def _resolve_target(
    *,
    state: StateDB,
    target_type: str | None,
    contacts: str | None,
    group: str | None,
) -> tuple[str, str | list[str]]:
    _validate_target_args(target_type, contacts, group)

    if contacts is not None:
        parsed_contacts = normalize_csv_handles(contacts)
        inferred_type = TARGET_SINGLE if len(parsed_contacts) == 1 else TARGET_MULTI_SEPARATE
        resolved_target_type = target_type or inferred_type
        target_value: str | list[str]
        if resolved_target_type == TARGET_SINGLE:
            target_value = parsed_contacts[0] if parsed_contacts else ""
        else:
            target_value = parsed_contacts
    elif group is not None:
        resolved_target_type = target_type or TARGET_NAMED_GROUP
        target_value = group.strip()
    else:
        resolved_target_type = target_type or state.get_config("default_target_type")
        saved_target_value = state.get_config("default_target_value")
        if not resolved_target_type or saved_target_value is None:
            console.print("[red]No target configured. Run `tweet2imessage init` or pass target flags.[/red]")
            raise typer.Exit(code=1)
        target_value = StateDB.parse_target_value(saved_target_value)

    try:
        validate_target_value(resolved_target_type, target_value)
    except ValueError as exc:
        console.print(f"[red]{exc}[/red]")
        raise typer.Exit(code=1) from exc
    return resolved_target_type, target_value


def _build_fetcher(state: StateDB, backend: str) -> Any:
    kwargs: dict[str, Any] = {}
    if backend == BACKEND_TWEEPY:
        bearer_token = state.get_config("bearer_token")
        if not bearer_token:
            console.print("[red]Missing Tweepy bearer token. Run `tweet2imessage init`.[/red]")
            raise typer.Exit(code=1)
        kwargs["bearer_token"] = bearer_token
    elif backend == BACKEND_IFTTT:
        kwargs["port"] = int(state.get_config("webhook_port") or DEFAULT_WEBHOOK_PORT)
    return create_fetcher(backend, **kwargs)


def _build_execution_config(
    *,
    state: StateDB,
    username: str | None,
    tweets_only: bool,
    target_type: str | None,
    contacts: str | None,
    group: str | None,
    watch_mode: bool,
    poll_interval: int | None,
    count: int,
) -> ExecutionConfig:
    backend = _load_backend(state)
    resolved_username = (username or state.get_config("default_username") or "").strip().lstrip("@")
    if not resolved_username:
        console.print("[red]No username configured. Run `tweet2imessage init` or pass `--username`.[/red]")
        raise typer.Exit(code=1)
    resolved_target_type, resolved_target_value = _resolve_target(
        state=state,
        target_type=target_type,
        contacts=contacts,
        group=group,
    )
    if count < 1:
        console.print("[red]`--count` must be at least 1.[/red]")
        raise typer.Exit(code=1)
    return ExecutionConfig(
        backend=backend,
        username=resolved_username,
        exclude_replies=tweets_only,
        target_type=resolved_target_type,
        target_value=resolved_target_value,
        watch_mode=watch_mode,
        count=count,
        poll_interval=poll_interval if poll_interval is not None else _parse_saved_poll_interval(state),
    )


def execute_pipeline(state: StateDB, config: ExecutionConfig) -> int:
    fetcher = _build_fetcher(state, config.backend)
    watch_config = WatchConfig(
        backend=config.backend,
        fetcher=fetcher,
        username=config.username,
        target_type=config.target_type,
        target_value=config.target_value,
        exclude_replies=config.exclude_replies,
        poll_interval=config.poll_interval,
        state=state,
    )
    if config.watch_mode:
        watch(watch_config)
        return 0
    return run_once(watch_config, max_tweets=config.count)


@app.command()
def init() -> None:
    """Configure backend, defaults, and validate local access."""
    state = StateDB()
    try:
        backend = str(
            inquirer.select(
                message="Choose a backend",
                choices=[{"name": backend, "value": backend} for backend in VALID_BACKENDS],
            ).execute()
        )
        state.set_config("backend", backend)

        if backend == BACKEND_TWEEPY:
            bearer_token = str(
                inquirer.secret(
                    message="Bearer token:",
                    validate=lambda value: bool(str(value).strip()),
                    invalid_message="Enter a bearer token.",
                ).execute()
            ).strip()
            state.set_config("bearer_token", bearer_token)
        elif backend == BACKEND_IFTTT:
            port = int(
                inquirer.number(
                    message="Webhook port:",
                    default=DEFAULT_WEBHOOK_PORT,
                    min_allowed=1,
                ).execute()
            )
            state.set_config("webhook_port", str(port))

        default_username = _prompt_username("Default X username to watch:")
        state.set_config("default_username", default_username)

        target_type, target_value = prompt_target_selection()
        state.set_config("default_target_type", target_type)
        state.set_config("default_target_value", _serialize_target_value(target_value))

        poll_interval = str(
            inquirer.text(
                message="Default poll interval in seconds (leave blank for backend default):",
                default="",
            ).execute()
        ).strip()
        state.set_config("default_poll_interval", poll_interval)

        fetcher = _build_fetcher(state, backend)
        if not fetcher.validate():
            console.print("[red]Backend validation failed.[/red]")
            raise typer.Exit(code=1)

        available, reason = check_imessage_available()
        if not available:
            console.print(f"[red]{reason}[/red]")
            raise typer.Exit(code=1)

        contacts_ok, contacts_reason = check_contacts_access()
        if not contacts_ok:
            console.print(f"[yellow]{contacts_reason}[/yellow]")

        console.print("[green]Initialization complete.[/green]")
    finally:
        state.close()


def _prompt_username(message: str) -> str:
    return str(
        inquirer.text(
            message=message,
            validate=lambda value: bool(str(value).strip().lstrip("@")),
            invalid_message="Enter a username.",
        ).execute()
    ).strip().lstrip("@")


@app.command()
def run(
    username: str | None = typer.Option(None, "--username"),
    tweets_only: bool = typer.Option(False, "--tweets-only"),
    target_type: str | None = typer.Option(None, "--target-type"),
    contacts: str | None = typer.Option(None, "--contacts"),
    group: str | None = typer.Option(None, "--group"),
    watch_mode: bool = typer.Option(False, "--watch"),
    poll_interval: int | None = typer.Option(None, "--poll-interval"),
    count: int = typer.Option(1, "--count"),
) -> None:
    """Run once or watch continuously."""
    state = StateDB()
    try:
        config = _build_execution_config(
            state=state,
            username=username,
            tweets_only=tweets_only,
            target_type=target_type,
            contacts=contacts,
            group=group,
            watch_mode=watch_mode,
            poll_interval=poll_interval,
            count=count,
        )
        sent_count = execute_pipeline(state, config)
        if not watch_mode:
            console.print(f"[green]Sent {sent_count} tweet(s).[/green]")
    finally:
        state.close()


@app.command(name="interactive")
def interactive_command() -> None:
    """Run the guided interactive flow."""
    state = StateDB()
    try:
        interactive_config: InteractiveConfig = run_interactive()
        config = ExecutionConfig(
            backend=_load_backend(state),
            username=interactive_config.username,
            exclude_replies=interactive_config.exclude_replies,
            target_type=interactive_config.target_type,
            target_value=interactive_config.target_value,
            watch_mode=interactive_config.watch,
            count=interactive_config.count,
            poll_interval=_parse_saved_poll_interval(state),
        )
        sent_count = execute_pipeline(state, config)
        if not interactive_config.watch:
            console.print(f"[green]Sent {sent_count} tweet(s).[/green]")
    finally:
        state.close()


@app.command()
def status() -> None:
    """Show current config, scoped cursors, recent deliveries, and retries."""
    state = StateDB()
    try:
        config = state.get_all_config()
        if not config:
            console.print("[yellow]No configuration found. Run `tweet2imessage init` first.[/yellow]")
            return

        config_table = Table(title="Configuration")
        config_table.add_column("Key")
        config_table.add_column("Value")
        for key in sorted(config):
            value = config[key]
            if key == "bearer_token":
                value = _mask_secret(value)
            elif key == "default_poll_interval" and not value:
                value = "(backend default)"
            config_table.add_row(key, value)
        console.print(config_table)

        cursor_table = Table(title="Watch Profiles")
        cursor_table.add_column("Backend")
        cursor_table.add_column("Username")
        cursor_table.add_column("Tweets Only")
        cursor_table.add_column("Last Tweet ID")
        cursor_table.add_column("Updated")
        for row in state.get_watch_cursors():
            cursor_table.add_row(
                row["backend"],
                row["username"],
                "yes" if row["exclude_replies"] else "no",
                row["last_tweet_id"] or "-",
                row["updated_at"],
            )
        console.print(cursor_table)

        recent_table = Table(title="Recent Deliveries")
        recent_table.add_column("Tweet ID")
        recent_table.add_column("Target")
        recent_table.add_column("Recipient")
        recent_table.add_column("Status")
        recent_table.add_column("Attempts")
        for row in state.get_recent_sends(limit=10):
            recent_table.add_row(
                row["tweet_id"],
                row["target_type"],
                row["recipient"] or "-",
                row["status"],
                str(row["attempts"]),
            )
        console.print(recent_table)

        retry_table = Table(title="Pending Retries")
        retry_table.add_column("Tweet ID")
        retry_table.add_column("Target")
        retry_table.add_column("Recipient")
        retry_table.add_column("Status")
        retry_table.add_column("Attempts")
        retry_table.add_column("Last Error")
        for row in state.get_retry_deliveries():
            retry_table.add_row(
                row["tweet_id"],
                row["target_type"],
                row["recipient"] or "-",
                row["status"],
                str(row["attempts"]),
                row["last_error"] or "",
            )
        console.print(retry_table)
    finally:
        state.close()


if __name__ == "__main__":
    app()
