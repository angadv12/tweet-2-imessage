"""Constants, paths, and defaults for tweet2imessage."""

from pathlib import Path

# Data directory
DATA_DIR = Path.home() / ".tweet2imessage"
DB_PATH = DATA_DIR / "state.db"

# macOS Messages database (requires Full Disk Access)
MESSAGES_DB_PATH = Path.home() / "Library" / "Messages" / "chat.db"

# Tweet fetch backends
BACKEND_SNSCRAPE = "snscrape"
BACKEND_TWEEPY = "tweepy"
BACKEND_IFTTT = "ifttt"
VALID_BACKENDS = (BACKEND_SNSCRAPE, BACKEND_TWEEPY, BACKEND_IFTTT)

# Send target types
TARGET_SINGLE = "single"
TARGET_MULTI_SEPARATE = "multi-separate"
TARGET_MULTI_GROUP = "multi-group"
TARGET_NAMED_GROUP = "named-group"
VALID_TARGETS = (TARGET_SINGLE, TARGET_MULTI_SEPARATE, TARGET_MULTI_GROUP, TARGET_NAMED_GROUP)

# Polling defaults (seconds)
DEFAULT_POLL_INTERVAL_SNSCRAPE = 30
DEFAULT_POLL_INTERVAL_TWEEPY_FREE = 900  # 15 minutes
DEFAULT_POLL_INTERVAL_TWEEPY_BASIC = 30
DEFAULT_POLL_INTERVAL_IFTTT = None  # push-based, no polling

# IFTTT webhook defaults
DEFAULT_WEBHOOK_PORT = 8754

# Retry settings
MAX_SEND_ATTEMPTS = 3

# macOS epoch offset (2001-01-01 in Unix timestamp)
MACOS_EPOCH_OFFSET = 978307200


def ensure_data_dir() -> Path:
    """Create the data directory if it doesn't exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    return DATA_DIR
