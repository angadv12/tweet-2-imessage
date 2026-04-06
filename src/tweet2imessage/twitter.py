"""Twitter/X fetching backends for tweet2imessage.

Three backends behind a common TweetFetcher protocol:
  - snscrape: scrapes public profiles, no auth required
  - tweepy:   X API v2 with bearer token
  - ifttt:    local HTTP server receiving IFTTT webhook POSTs
"""

from __future__ import annotations

import http.server
import json
import logging
import queue
import socket
import sys
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Protocol
from urllib.parse import urlparse

from tweet2imessage.config import (
    BACKEND_IFTTT,
    BACKEND_SNSCRAPE,
    BACKEND_TWEEPY,
    DEFAULT_POLL_INTERVAL_SNSCRAPE,
    DEFAULT_POLL_INTERVAL_TWEEPY_FREE,
    DEFAULT_WEBHOOK_PORT,
)

logger = logging.getLogger(__name__)


class _ThreadingHTTPServer(http.server.ThreadingHTTPServer):
    """HTTP server with address reuse enabled."""

    allow_reuse_address = True


class _DualStackThreadingHTTPServer(_ThreadingHTTPServer):
    """Prefer IPv6 while also accepting IPv4-mapped connections when possible."""

    address_family = socket.AF_INET6

    def server_bind(self) -> None:
        if hasattr(socket, "IPV6_V6ONLY"):
            try:
                self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            except OSError:
                pass
        super().server_bind()


def _snscrape_import_error(exc: Exception) -> RuntimeError:
    message = (
        "snscrape could not be imported. "
        "The current snscrape release is not compatible with this Python runtime. "
        f"Running Python {sys.version_info.major}.{sys.version_info.minor}. "
        "Use Python 3.11-3.13 for the snscrape backend, or switch to the tweepy/ifttt backend."
    )
    raise RuntimeError(message) from exc


# ---------------------------------------------------------------------------
# Tweet dataclass
# ---------------------------------------------------------------------------

@dataclass
class Tweet:
    id: str
    text: str
    author: str        # @username  (without leading @)
    created_at: datetime
    is_reply: bool
    url: str           # https://x.com/{username}/status/{id}


# ---------------------------------------------------------------------------
# Protocol
# ---------------------------------------------------------------------------

class TweetFetcher(Protocol):
    def get_new_tweets(
        self,
        username: str,
        since_id: str | None,
        exclude_replies: bool,
    ) -> list[Tweet]: ...

    def validate(self) -> bool: ...

    @property
    def default_poll_interval(self) -> int | None: ...


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _relative_time(dt: datetime) -> str:
    """Return a human-readable relative time string for *dt* (must be tz-aware)."""
    now = datetime.now(tz=timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    diff = now - dt
    total_seconds = int(diff.total_seconds())

    if total_seconds < 0:
        return "just now"
    if total_seconds < 60:
        return "just now"
    if total_seconds < 120:
        return "1 minute ago"
    if total_seconds < 3600:
        minutes = total_seconds // 60
        return f"{minutes} minutes ago"
    if total_seconds < 7200:
        return "1 hour ago"
    if total_seconds < 86400:
        hours = total_seconds // 3600
        return f"{hours} hours ago"
    if total_seconds < 172800:
        return "yesterday"
    days = total_seconds // 86400
    return f"{days} days ago"


def format_tweet_message(tweet: Tweet) -> str:
    """Format a tweet for iMessage sending."""
    return tweet.url


def _extract_tweet_id_from_url(tweet_url: str) -> str:
    """Extract the numeric tweet ID from an X/Twitter status URL."""
    if not tweet_url:
        return ""

    path_parts = [part for part in urlparse(tweet_url).path.split("/") if part]
    for index, part in enumerate(path_parts):
        if part != "status" or index + 1 >= len(path_parts):
            continue
        tweet_id = path_parts[index + 1].strip()
        if tweet_id.isdigit():
            return tweet_id
    return ""


def _extract_username_from_url(tweet_url: str) -> str:
    """Extract the username from an X/Twitter status URL."""
    if not tweet_url:
        return ""

    path_parts = [part for part in urlparse(tweet_url).path.split("/") if part]
    if len(path_parts) >= 3 and path_parts[1] == "status":
        return path_parts[0].lstrip("@")
    return ""


# ---------------------------------------------------------------------------
# Backend 1: snscrape
# ---------------------------------------------------------------------------

class SnscrapeFetcher:
    """Fetch tweets by scraping public X/Twitter profiles via snscrape."""

    def get_new_tweets(
        self,
        username: str,
        since_id: str | None,
        exclude_replies: bool,
    ) -> list[Tweet]:
        try:
            import snscrape.modules.twitter as sntwitter
        except ImportError as exc:
            raise RuntimeError(
                "snscrape is not installed. Install it with: pip install snscrape"
            ) from exc
        except Exception as exc:  # noqa: BLE001
            _snscrape_import_error(exc)

        scraper = sntwitter.TwitterUserScraper(username)
        tweets: list[Tweet] = []

        for item in scraper.get_items():
            # snscrape returns newest first; stop once we've passed since_id
            if since_id is not None and int(item.id) <= int(since_id):
                break

            is_reply = bool(
                getattr(item, "inReplyToTweetId", None)
                or getattr(item, "in_reply_to", None)
                or (item.rawContent and item.rawContent.startswith("@"))
            )

            if exclude_replies and is_reply:
                continue

            created_at = item.date
            if isinstance(created_at, datetime) and created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)

            tweet_url = f"https://x.com/{username}/status/{item.id}"

            tweets.append(
                Tweet(
                    id=str(item.id),
                    text=item.rawContent,
                    author=username,
                    created_at=created_at,
                    is_reply=is_reply,
                    url=tweet_url,
                )
            )

        # Return in chronological order (oldest first)
        tweets.reverse()
        return tweets

    def validate(self) -> bool:
        try:
            import snscrape.modules.twitter as sntwitter
        except ImportError:
            logger.error(
                "snscrape is not installed. Install it with: pip install snscrape"
            )
            return False
        except Exception as exc:  # noqa: BLE001
            logger.error(
                "snscrape import failed: %s. Python %d.%d is likely unsupported by the installed snscrape version.",
                exc,
                sys.version_info.major,
                sys.version_info.minor,
            )
            return False

        try:
            scraper = sntwitter.TwitterUserScraper("twitter")
            for _ in scraper.get_items():
                return True
            return True
        except Exception as exc:
            logger.error("snscrape validation failed: %s", exc)
            return False

    @property
    def default_poll_interval(self) -> int | None:
        return DEFAULT_POLL_INTERVAL_SNSCRAPE


# ---------------------------------------------------------------------------
# Backend 2: Tweepy (X API v2)
# ---------------------------------------------------------------------------

class TweepyFetcher:
    """Fetch tweets via the X API v2 using a bearer token."""

    def __init__(self, bearer_token: str) -> None:
        try:
            import tweepy  # noqa: F401
        except ImportError:
            raise ImportError(
                "tweepy is not installed. Install it with: pip install tweepy"
            )
        self._bearer_token = bearer_token
        self._client: object | None = None
        self._user_id_cache: dict[str, str] = {}

    def _get_client(self):
        if self._client is None:
            try:
                import tweepy
            except ImportError:
                raise ImportError(
                    "tweepy is not installed. Install it with: pip install tweepy"
                )
            self._client = tweepy.Client(bearer_token=self._bearer_token)
        return self._client

    def _resolve_user_id(self, username: str) -> str:
        if username in self._user_id_cache:
            return self._user_id_cache[username]

        client = self._get_client()
        try:
            response = client.get_user(username=username)
        except Exception as exc:
            _handle_tweepy_error(exc)
            raise

        if response.data is None:
            raise ValueError(f"No user found for username: {username!r}")

        user_id = str(response.data.id)
        self._user_id_cache[username] = user_id
        return user_id

    def get_new_tweets(
        self,
        username: str,
        since_id: str | None,
        exclude_replies: bool,
    ) -> list[Tweet]:
        client = self._get_client()
        user_id = self._resolve_user_id(username)

        kwargs: dict = {
            "tweet_fields": ["created_at", "in_reply_to_user_id", "author_id"],
        }
        if since_id:
            kwargs["since_id"] = since_id
        if exclude_replies:
            kwargs["exclude"] = ["replies"]

        try:
            response = client.get_users_tweets(user_id, **kwargs)
        except Exception as exc:
            _handle_tweepy_error(exc)
            raise

        if not response.data:
            return []

        tweets: list[Tweet] = []
        for item in response.data:
            is_reply = item.in_reply_to_user_id is not None

            created_at = item.created_at
            if isinstance(created_at, datetime) and created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)

            tweet_url = f"https://x.com/{username}/status/{item.id}"

            tweets.append(
                Tweet(
                    id=str(item.id),
                    text=item.text,
                    author=username,
                    created_at=created_at,
                    is_reply=is_reply,
                    url=tweet_url,
                )
            )

        # Tweepy returns newest-first; reverse to chronological order
        tweets.reverse()
        return tweets

    def validate(self) -> bool:
        try:
            client = self._get_client()
            response = client.get_me()
            return response.data is not None
        except Exception as exc:
            _handle_tweepy_error(exc)
            return False

    @property
    def default_poll_interval(self) -> int | None:
        return DEFAULT_POLL_INTERVAL_TWEEPY_FREE


def _handle_tweepy_error(exc: Exception) -> None:
    """Log a helpful message for common tweepy errors."""
    exc_str = str(exc)
    try:
        import tweepy

        if isinstance(exc, tweepy.Unauthorized):
            logger.error(
                "Twitter API authentication failed (401). "
                "Check your bearer token is correct and has not expired."
            )
        elif isinstance(exc, tweepy.Forbidden):
            logger.error(
                "Twitter API access forbidden (403). "
                "Your API access level may not support this endpoint. "
                "Check your developer app permissions."
            )
        else:
            logger.error("Twitter API error: %s", exc_str)
    except ImportError:
        logger.error("Twitter API error: %s", exc_str)


# ---------------------------------------------------------------------------
# Backend 3: IFTTT webhook
# ---------------------------------------------------------------------------

class _WebhookHandler(http.server.BaseHTTPRequestHandler):
    """HTTP request handler that accepts POST /webhook with JSON payload."""

    tweet_queue: queue.Queue[Tweet]  # set by IFTTTWebhookFetcher

    def do_POST(self) -> None:  # noqa: N802
        if self.path != "/webhook":
            self.send_response(404)
            self.end_headers()
            return

        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)

        try:
            data = json.loads(body)
        except json.JSONDecodeError:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b'{"error": "invalid JSON"}')
            return

        link_to_tweet = str(
            data.get("link_to_tweet")
            or data.get("tweet_url")
            or ""
        ).strip()
        tweet_id = str(data.get("tweet_id", "")).strip()
        tweet_text = str(data.get("tweet_text", ""))
        username = str(data.get("username", "")).strip().lstrip("@")
        created_at_str = str(data.get("created_at", ""))
        if not tweet_id:
            tweet_id = _extract_tweet_id_from_url(link_to_tweet)
        if not username:
            username = _extract_username_from_url(link_to_tweet)

        if not tweet_id.isdigit() or not username:
            self.send_response(400)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(
                b'{"error": "username and either tweet_id or link_to_tweet are required"}'
            )
            return

        try:
            created_at = datetime.fromisoformat(created_at_str)
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
        except (ValueError, TypeError):
            created_at = datetime.now(tz=timezone.utc)

        is_reply = tweet_text.startswith("@")
        tweet_url = link_to_tweet or f"https://x.com/{username}/status/{tweet_id}"

        tweet = Tweet(
            id=tweet_id,
            text=tweet_text,
            author=username,
            created_at=created_at,
            is_reply=is_reply,
            url=tweet_url,
        )

        self.server.tweet_queue.put(tweet)  # type: ignore[attr-defined]

        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"status": "ok"}')

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        logger.debug("IFTTT webhook: " + format, *args)


class IFTTTWebhookFetcher:
    """Receive tweets via IFTTT webhooks posted to a local HTTP server."""

    def __init__(self, port: int = DEFAULT_WEBHOOK_PORT) -> None:
        self._port = port
        self._queue: queue.Queue[Tweet] = queue.Queue()
        self._server: http.server.HTTPServer | None = None
        self._started = False

    def start_server(self) -> None:
        """Start the webhook HTTP server in a daemon thread."""
        if self._started:
            return

        # Attach the queue to a custom handler class so each request can access it
        tweet_queue = self._queue

        class BoundHandler(_WebhookHandler):
            pass

        BoundHandler.tweet_queue = tweet_queue  # type: ignore[attr-defined]

        try:
            server = self._create_http_server(BoundHandler)
            server.tweet_queue = self._queue  # type: ignore[attr-defined]
        except OSError as exc:
            logger.error(
                "IFTTT webhook server failed to bind on port %d: %s", self._port, exc
            )
            raise

        self._server = server
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self._started = True
        logger.info("IFTTT webhook server listening on port %d", self._port)

    def _create_http_server(
        self,
        handler_cls: type[http.server.BaseHTTPRequestHandler],
    ) -> http.server.HTTPServer:
        errors: list[OSError] = []
        if socket.has_ipv6:
            try:
                return _DualStackThreadingHTTPServer(("::", self._port), handler_cls)
            except OSError as exc:
                errors.append(exc)

        try:
            return _ThreadingHTTPServer(("0.0.0.0", self._port), handler_cls)
        except OSError as exc:
            errors.append(exc)
            if len(errors) == 1:
                raise
            raise OSError(
                f"IPv6 bind failed: {errors[0]}; IPv4 bind failed: {errors[-1]}"
            ) from exc

    def get_new_tweets(
        self,
        username: str,
        since_id: str | None,
        exclude_replies: bool,
    ) -> list[Tweet]:
        """Drain the queue, applying since_id and exclude_replies filters."""
        pending: list[Tweet] = []
        while True:
            try:
                pending.append(self._queue.get_nowait())
            except queue.Empty:
                break

        results: list[Tweet] = []
        for tweet in pending:
            if since_id is not None and int(tweet.id) <= int(since_id):
                continue
            if username and tweet.author.lower() != username.lower():
                continue
            if exclude_replies and tweet.is_reply:
                continue
            results.append(tweet)

        # Ensure chronological order
        results.sort(key=lambda t: t.created_at)
        return results

    def validate(self) -> bool:
        if not self._started:
            try:
                self.start_server()
            except OSError:
                return False
        return self._started and self._server is not None

    @property
    def default_poll_interval(self) -> int | None:
        return None  # push-based


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def create_fetcher(backend: str, **kwargs) -> TweetFetcher:
    """Create the appropriate fetcher based on backend name.

    Keyword arguments for each backend:
      snscrape: (none)
      tweepy:   bearer_token (str, required)
      ifttt:    port (int, optional, default DEFAULT_WEBHOOK_PORT)
    """
    if backend == BACKEND_SNSCRAPE:
        return SnscrapeFetcher()

    if backend == BACKEND_TWEEPY:
        bearer_token = kwargs.get("bearer_token")
        if not bearer_token:
            raise ValueError(
                "bearer_token is required for the tweepy backend. "
                "Obtain one from https://developer.twitter.com"
            )
        return TweepyFetcher(bearer_token=bearer_token)

    if backend == BACKEND_IFTTT:
        port = kwargs.get("port", DEFAULT_WEBHOOK_PORT)
        fetcher = IFTTTWebhookFetcher(port=port)
        fetcher.start_server()
        return fetcher

    raise ValueError(
        f"Unknown backend: {backend!r}. "
        f"Valid options are: {BACKEND_SNSCRAPE!r}, {BACKEND_TWEEPY!r}, {BACKEND_IFTTT!r}"
    )
