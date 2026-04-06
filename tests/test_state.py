from tweet2imessage.config import TARGET_MULTI_SEPARATE
from tweet2imessage.state import StateDB


def test_watch_cursor_is_scoped_by_backend_and_reply_filter(tmp_path):
    state = StateDB(tmp_path / "state.db")

    state.set_watch_cursor("snscrape", "alice", True, "101")
    state.set_watch_cursor("snscrape", "alice", False, "202")
    state.set_watch_cursor("tweepy", "alice", True, "303")

    assert state.get_watch_cursor("snscrape", "alice", True) == "101"
    assert state.get_watch_cursor("snscrape", "alice", False) == "202"
    assert state.get_watch_cursor("tweepy", "alice", True) == "303"


def test_multi_separate_retries_only_failed_recipients(tmp_path):
    state = StateDB(tmp_path / "state.db")
    target_value = ["+15550001", "+15550002"]

    for recipient in target_value:
        state.queue_delivery(
            tweet_id="123",
            tweet_text="hello",
            author="alice",
            created_at="2024-01-01T00:00:00+00:00",
            tweet_url="https://x.com/alice/status/123",
            target_type=TARGET_MULTI_SEPARATE,
            target_value=target_value,
            recipient=recipient,
        )

    state.mark_delivery_sent("123", TARGET_MULTI_SEPARATE, target_value, recipient="+15550001")
    state.mark_delivery_failed(
        "123",
        TARGET_MULTI_SEPARATE,
        target_value,
        recipient="+15550002",
        error="send failed",
    )

    retries = state.get_retry_deliveries(
        author="alice",
        target_type=TARGET_MULTI_SEPARATE,
        target_value=target_value,
    )

    assert [row["recipient"] for row in retries] == ["+15550002"]
