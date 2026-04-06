from datetime import datetime, timezone

from tweet2imessage.config import TARGET_MULTI_SEPARATE, TARGET_SINGLE
from tweet2imessage.state import StateDB
from tweet2imessage.twitter import Tweet
from tweet2imessage.watcher import WatchConfig, run_once


class DummyFetcher:
    def __init__(self, tweets):
        self._tweets = tweets

    def get_new_tweets(self, username, since_id, exclude_replies):
        del username, since_id, exclude_replies
        return list(self._tweets)

    def validate(self):
        return True

    @property
    def default_poll_interval(self):
        return 30


def _tweet(tweet_id: str) -> Tweet:
    return Tweet(
        id=tweet_id,
        text=f"tweet {tweet_id}",
        author="alice",
        created_at=datetime(2024, 1, int(tweet_id), tzinfo=timezone.utc),
        is_reply=False,
        url=f"https://x.com/alice/status/{tweet_id}",
    )


def test_run_once_respects_max_tweets_and_updates_cursor(tmp_path, monkeypatch):
    sent_payloads = []

    def fake_send_message(target_type, target_value, message):
        sent_payloads.append((target_type, target_value, message))
        return True

    monkeypatch.setattr("tweet2imessage.watcher.send_message", fake_send_message)

    state = StateDB(tmp_path / "state.db")
    config = WatchConfig(
        backend="snscrape",
        fetcher=DummyFetcher([_tweet("1"), _tweet("2"), _tweet("3")]),
        username="alice",
        target_type=TARGET_SINGLE,
        target_value="+15550001",
        exclude_replies=False,
        poll_interval=None,
        state=state,
    )

    sent_count = run_once(config, max_tweets=2)

    assert sent_count == 2
    assert state.get_watch_cursor("snscrape", "alice", False) == "3"
    assert [row["tweet_id"] for row in state.get_recent_sends(10)] == ["3", "2"]
    assert len(sent_payloads) == 2


def test_run_once_retries_only_failed_multi_separate_recipient(tmp_path, monkeypatch):
    state = StateDB(tmp_path / "state.db")
    target_value = ["+15550001", "+15550002"]
    for recipient in target_value:
        state.queue_delivery(
            tweet_id="99",
            tweet_text="retry me",
            author="alice",
            created_at="2024-01-01T00:00:00+00:00",
            tweet_url="https://x.com/alice/status/99",
            target_type=TARGET_MULTI_SEPARATE,
            target_value=target_value,
            recipient=recipient,
        )
    state.mark_delivery_sent("99", TARGET_MULTI_SEPARATE, target_value, recipient="+15550001")
    state.mark_delivery_failed(
        "99",
        TARGET_MULTI_SEPARATE,
        target_value,
        recipient="+15550002",
        error="send failed",
    )

    calls = []

    def fake_send_message(target_type, target_value_arg, message):
        del message
        calls.append((target_type, target_value_arg))
        return [("+15550002", True)]

    monkeypatch.setattr("tweet2imessage.watcher.send_message", fake_send_message)

    config = WatchConfig(
        backend="snscrape",
        fetcher=DummyFetcher([]),
        username="alice",
        target_type=TARGET_MULTI_SEPARATE,
        target_value=target_value,
        exclude_replies=False,
        poll_interval=None,
        state=state,
    )

    sent_count = run_once(config)

    assert sent_count == 1
    assert calls == [(TARGET_MULTI_SEPARATE, ["+15550002"])]
    assert state.get_retry_deliveries(
        author="alice",
        target_type=TARGET_MULTI_SEPARATE,
        target_value=target_value,
    ) == []
