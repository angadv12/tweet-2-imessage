"""Watch loop and single-pass execution for tweet2imessage."""

from __future__ import annotations

import signal
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import groupby

from rich.console import Console

from tweet2imessage.config import TARGET_MULTI_SEPARATE
from tweet2imessage.imessage import send_message
from tweet2imessage.state import StateDB
from tweet2imessage.twitter import Tweet, TweetFetcher, format_tweet_message

console = Console()


@dataclass
class WatchConfig:
    backend: str
    fetcher: TweetFetcher
    username: str
    target_type: str
    target_value: str | list[str]
    exclude_replies: bool
    poll_interval: int | None
    state: StateDB


def _tweet_created_at_iso(tweet: Tweet) -> str:
    created_at = tweet.created_at
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return created_at.isoformat()


def _tweet_from_delivery(delivery: dict) -> Tweet:
    created_at = datetime.fromisoformat(delivery["created_at"])
    if created_at.tzinfo is None:
        created_at = created_at.replace(tzinfo=timezone.utc)
    return Tweet(
        id=delivery["tweet_id"],
        text=delivery["tweet_text"],
        author=delivery["author"],
        created_at=created_at,
        is_reply=False,
        url=delivery["tweet_url"],
    )


def _queue_deliveries(tweet: Tweet, config: WatchConfig) -> list[dict]:
    payload = {
        "tweet_id": tweet.id,
        "tweet_text": tweet.text,
        "author": tweet.author,
        "created_at": _tweet_created_at_iso(tweet),
        "tweet_url": tweet.url,
        "target_type": config.target_type,
        "target_value": config.target_value,
    }

    if config.target_type == TARGET_MULTI_SEPARATE:
        assert isinstance(config.target_value, list)
        return [
            config.state.queue_delivery(**payload, recipient=recipient)
            for recipient in config.target_value
        ]

    return [config.state.queue_delivery(**payload)]


def _mark_result(
    *,
    success: bool,
    tweet_id: str,
    target_type: str,
    target_value: str | list[str],
    recipient: str = "",
    error: str | None = None,
    state: StateDB,
) -> None:
    if success:
        state.mark_delivery_sent(tweet_id, target_type, target_value, recipient=recipient)
        return
    state.mark_delivery_failed(
        tweet_id,
        target_type,
        target_value,
        recipient=recipient,
        error=error or "send failed",
    )


def _retry_failed_deliveries(config: WatchConfig) -> int:
    deliveries = config.state.get_retry_deliveries(
        author=config.username,
        target_type=config.target_type,
        target_value=config.target_value,
    )
    if not deliveries:
        return 0

    retried_tweets = 0
    deliveries.sort(
        key=lambda row: (
            row["tweet_id"],
            row["target_type"],
            row["target_value"],
            row["recipient"],
        )
    )
    for _, batch in groupby(
        deliveries,
        key=lambda row: (row["tweet_id"], row["target_type"], row["target_value"]),
    ):
        group = list(batch)
        tweet = _tweet_from_delivery(group[0])
        message = format_tweet_message(tweet)

        if group[0]["target_type"] == TARGET_MULTI_SEPARATE:
            recipients = [row["recipient"] for row in group]
            try:
                results = send_message(TARGET_MULTI_SEPARATE, recipients, message)
            except Exception:  # noqa: BLE001
                results = [(recipient, False) for recipient in recipients]
            assert isinstance(results, list)
            success_map = dict(results)
            for recipient in recipients:
                _mark_result(
                    success=success_map.get(recipient, False),
                    tweet_id=tweet.id,
                    target_type=TARGET_MULTI_SEPARATE,
                    target_value=config.target_value,
                    recipient=recipient,
                    error=None if success_map.get(recipient, False) else "send failed",
                    state=config.state,
                )
            if all(success_map.get(recipient, False) for recipient in recipients):
                retried_tweets += 1
            continue

        parsed_target = config.state.parse_target_value(group[0]["target_value"])
        try:
            success = bool(send_message(group[0]["target_type"], parsed_target, message))
        except Exception:  # noqa: BLE001
            success = False
        _mark_result(
            success=success,
            tweet_id=tweet.id,
            target_type=group[0]["target_type"],
            target_value=parsed_target,
            error=None if success else "send failed",
            state=config.state,
        )
        if success:
            retried_tweets += 1

    return retried_tweets


def send_and_record(tweet: Tweet, config: WatchConfig) -> bool:
    """Format, send, and persist a single tweet delivery."""
    deliveries = _queue_deliveries(tweet, config)
    pending = [row for row in deliveries if row["status"] == "pending"]
    if not pending:
        return all(row["status"] == "sent" for row in deliveries)

    message = format_tweet_message(tweet)
    if config.target_type == TARGET_MULTI_SEPARATE:
        recipients = [row["recipient"] for row in pending]
        try:
            results = send_message(TARGET_MULTI_SEPARATE, recipients, message)
        except Exception:  # noqa: BLE001
            results = [(recipient, False) for recipient in recipients]
        assert isinstance(results, list)
        success_map = dict(results)
        for recipient in recipients:
            _mark_result(
                success=success_map.get(recipient, False),
                tweet_id=tweet.id,
                target_type=TARGET_MULTI_SEPARATE,
                target_value=config.target_value,
                recipient=recipient,
                error=None if success_map.get(recipient, False) else "send failed",
                state=config.state,
            )
        return all(success_map.get(recipient, False) for recipient in recipients)

    try:
        success = bool(send_message(config.target_type, config.target_value, message))
    except Exception:  # noqa: BLE001
        success = False
    _mark_result(
        success=success,
        tweet_id=tweet.id,
        target_type=config.target_type,
        target_value=config.target_value,
        error=None if success else "send failed",
        state=config.state,
    )
    return success


def run_once(config: WatchConfig, max_tweets: int | None = None) -> int:
    """Run one retry, fetch, send, and record cycle."""
    sent_count = _retry_failed_deliveries(config)
    since_id = config.state.get_watch_cursor(
        config.backend,
        config.username,
        config.exclude_replies,
    )
    tweets = config.fetcher.get_new_tweets(
        config.username,
        since_id,
        config.exclude_replies,
    )
    if max_tweets is not None:
        tweets = tweets[-max_tweets:]
    if not tweets:
        return sent_count

    for tweet in tweets:
        success = send_and_record(tweet, config)
        if success:
            sent_count += 1
            console.print(f"[green]Sent[/green] {tweet.url}")
        else:
            console.print(f"[yellow]Queued retry[/yellow] {tweet.url}")

    latest_tweet_id = max(tweets, key=lambda tweet: int(tweet.id)).id
    config.state.set_watch_cursor(
        config.backend,
        config.username,
        config.exclude_replies,
        latest_tweet_id,
    )
    return sent_count


def watch(config: WatchConfig) -> None:
    """Watch for new tweets until interrupted."""
    check_interval = config.poll_interval
    if check_interval is None:
        check_interval = config.fetcher.default_poll_interval or 2

    running = True
    total_sent = 0

    def _handle_sigint(signum: int, frame: object) -> None:
        del signum, frame
        nonlocal running
        running = False

    previous_handler = signal.signal(signal.SIGINT, _handle_sigint)
    console.print(
        f"[cyan]Watching @{config.username}[/cyan] every {check_interval}s "
        f"({config.target_type})"
    )
    try:
        while running:
            total_sent += run_once(config)
            if running:
                time.sleep(check_interval)
    finally:
        signal.signal(signal.SIGINT, previous_handler)
        console.print(f"[bold]Stopped.[/bold] Sent {total_sent} tweet(s).")
