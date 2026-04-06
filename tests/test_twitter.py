import io
import queue
from datetime import datetime, timezone
from types import SimpleNamespace

from tweet2imessage import twitter
from tweet2imessage.twitter import IFTTTWebhookFetcher, Tweet, _WebhookHandler


def test_webhook_rejects_malformed_payload_without_queueing():
    body = b'{"tweet_id": "abc", "username": ""}'
    status = {}
    handler = object.__new__(_WebhookHandler)
    handler.path = "/webhook"
    handler.headers = {"Content-Length": str(len(body))}
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.server = SimpleNamespace(tweet_queue=queue.Queue())
    handler.send_response = lambda code: status.setdefault("code", code)
    handler.send_header = lambda *_args, **_kwargs: None
    handler.end_headers = lambda: None

    _WebhookHandler.do_POST(handler)

    assert status["code"] == 400
    assert handler.server.tweet_queue.empty()


def test_webhook_accepts_link_to_tweet_payload_and_extracts_id():
    body = (
        b'{"tweet_text":"hello","username":"@alice","created_at":"2024-01-01T12:00:00+00:00",'
        b'"link_to_tweet":"https://x.com/alice/status/1234567890"}'
    )
    status = {}
    handler = object.__new__(_WebhookHandler)
    handler.path = "/webhook"
    handler.headers = {"Content-Length": str(len(body))}
    handler.rfile = io.BytesIO(body)
    handler.wfile = io.BytesIO()
    handler.server = SimpleNamespace(tweet_queue=queue.Queue())
    handler.send_response = lambda code: status.setdefault("code", code)
    handler.send_header = lambda *_args, **_kwargs: None
    handler.end_headers = lambda: None

    _WebhookHandler.do_POST(handler)

    assert status["code"] == 200
    queued = handler.server.tweet_queue.get_nowait()
    assert queued.id == "1234567890"
    assert queued.author == "alice"
    assert queued.url == "https://x.com/alice/status/1234567890"


def test_format_tweet_message_returns_only_tweet_url():
    tweet = Tweet(
        id="1234567890",
        text="hello",
        author="alice",
        created_at=datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc),
        is_reply=False,
        url="https://x.com/alice/status/1234567890",
    )

    assert twitter.format_tweet_message(tweet) == "https://x.com/alice/status/1234567890"


def test_ifttt_fetcher_drains_queue_in_chronological_order():
    fetcher = IFTTTWebhookFetcher(port=9999)
    fetcher._queue.put(
        Tweet(
            id="2",
            text="second",
            author="alice",
            created_at=datetime(2024, 1, 2, tzinfo=timezone.utc),
            is_reply=False,
            url="https://x.com/alice/status/2",
        )
    )
    fetcher._queue.put(
        Tweet(
            id="1",
            text="first",
            author="alice",
            created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
            is_reply=False,
            url="https://x.com/alice/status/1",
        )
    )

    tweets = fetcher.get_new_tweets("alice", since_id=None, exclude_replies=False)

    assert [tweet.id for tweet in tweets] == ["1", "2"]
    assert fetcher.get_new_tweets("alice", since_id=None, exclude_replies=False) == []


def test_ifttt_fetcher_prefers_dual_stack_server(monkeypatch):
    fetcher = IFTTTWebhookFetcher(port=9999)
    calls = []

    class FakeDualServer:
        def __init__(self, address, handler):
            calls.append(("dual", address, handler))

    class FakeIPv4Server:
        def __init__(self, address, handler):
            calls.append(("ipv4", address, handler))

    monkeypatch.setattr(twitter.socket, "has_ipv6", True)
    monkeypatch.setattr(twitter, "_DualStackThreadingHTTPServer", FakeDualServer)
    monkeypatch.setattr(twitter, "_ThreadingHTTPServer", FakeIPv4Server)

    server = fetcher._create_http_server(_WebhookHandler)

    assert isinstance(server, FakeDualServer)
    assert calls == [("dual", ("::", 9999), _WebhookHandler)]


def test_ifttt_fetcher_falls_back_to_ipv4_if_dual_stack_bind_fails(monkeypatch):
    fetcher = IFTTTWebhookFetcher(port=9999)
    calls = []

    class FakeIPv4Server:
        def __init__(self, address, handler):
            calls.append(("ipv4", address, handler))

    def fake_dual_server(address, handler):
        calls.append(("dual", address, handler))
        raise OSError("ipv6 unavailable")

    monkeypatch.setattr(twitter.socket, "has_ipv6", True)
    monkeypatch.setattr(twitter, "_DualStackThreadingHTTPServer", fake_dual_server)
    monkeypatch.setattr(twitter, "_ThreadingHTTPServer", FakeIPv4Server)

    server = fetcher._create_http_server(_WebhookHandler)

    assert isinstance(server, FakeIPv4Server)
    assert calls == [
        ("dual", ("::", 9999), _WebhookHandler),
        ("ipv4", ("0.0.0.0", 9999), _WebhookHandler),
    ]
