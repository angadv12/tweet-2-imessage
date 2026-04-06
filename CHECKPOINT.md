# tweet-2-imessage: Codex Agent Checkpoint

## What This Project Is

A locally-hosted Python CLI tool that forwards tweets from **any public X/Twitter account** to iMessage contacts or groupchats. Runs on macOS. Two execution modes: flag-based single command, and interactive CLI with arrow-key/spacebar/enter navigation.

## Repository

- **Repo**: `angadv12/tweet-2-imessage`
- **Branch**: `claude/tweet-groupchat-tool-3Jhkf`
- **Working directory**: `/home/user/tweet-2-imessage`

## What's DONE (files already written and complete)

### 1. `pyproject.toml` — Project metadata, deps, entry point
- Entry point: `tweet2imessage = "tweet2imessage.cli:app"`
- Dependencies: tweepy, snscrape, typer, InquirerPy, rich
- Python 3.11+, setuptools build

### 2. `src/tweet2imessage/__init__.py` — Package init, version string

### 3. `src/tweet2imessage/config.py` — Constants and paths
- `DATA_DIR = ~/.tweet2imessage/`, `DB_PATH`, `MESSAGES_DB_PATH`
- Backend constants: `BACKEND_SNSCRAPE`, `BACKEND_TWEEPY`, `BACKEND_IFTTT`
- Target constants: `TARGET_SINGLE`, `TARGET_MULTI_SEPARATE`, `TARGET_MULTI_GROUP`, `TARGET_NAMED_GROUP`
- Poll interval defaults, webhook port, retry settings, macOS epoch offset
- `ensure_data_dir()` helper

### 4. `src/tweet2imessage/state.py` — SQLite state management (COMPLETE)
- `StateDB` class with WAL journal mode
- Tables: `config` (key/value), `sent_tweets` (tweet_id PK, tweet_text, author, sent_at, target_type, target_value, status, attempts, last_error)
- Methods: `get_config`, `set_config`, `get_all_config`, `get_last_tweet_id`, `set_last_tweet_id`, `is_already_sent`, `record_sent`, `get_failed_sends`, `increment_attempt`, `get_recent_sends`, `close`

### 5. `src/tweet2imessage/twitter.py` — Tweet fetching with 3 backends (COMPLETE)
- `Tweet` dataclass: `id, text, author, created_at, is_reply, url`
- `TweetFetcher` protocol: `get_new_tweets(username, since_id, exclude_replies)`, `validate()`, `default_poll_interval`
- `SnscrapeFetcher` — scrapes via snscrape, no auth, 30s poll
- `TweepyFetcher` — X API v2 with bearer token, caches user_id resolution, 900s default poll
- `IFTTTWebhookFetcher` — runs local HTTP server on configurable port, push-based (no polling), queue-based tweet delivery
- `create_fetcher(backend, **kwargs)` factory function
- `format_tweet_message(tweet)` — formats tweet text + attribution + link for iMessage
- All backends return tweets in chronological order (oldest first)

### 6. `src/tweet2imessage/imessage.py` — iMessage sending via AppleScript (COMPLETE)
- `_escape_applescript(text)` — escapes quotes, backslashes, newlines
- `_run_applescript(script)` — runs osascript with 30s timeout, returns (success, stderr)
- `check_imessage_available()` — 3-stage check: platform, Messages.app path, AppleScript probe
- `send_to_single(contact, message) -> bool`
- `send_to_multi_separate(contacts, message) -> list[tuple[str, bool]]`
- `send_to_multi_group(contacts, message) -> bool` — creates new group chat
- `send_to_named_group(group_name, message) -> bool` — finds existing named group
- `send_message(target_type, target_value, message)` — dispatcher routing to above functions

### 7. `src/tweet2imessage/contacts.py` — iMessage contact discovery (COMPLETE)
- `Contact` dataclass: `handle, display_name, last_message_date, message_count`
- `GroupChat` dataclass: `name, chat_identifier, participant_count, last_message_date`
- `get_imessage_contacts()` — queries `~/Library/Messages/chat.db` read-only for verified iMessage handles, enriches with Contacts.app names via AppleScript
- `get_named_groupchats()` — queries chat.db for named iMessage groups
- `check_contacts_access()` — checks Full Disk Access
- `format_contact_choice(contact)`, `format_group_choice(group)` — formatted strings for interactive selector
- `_get_contact_name(handle)` — AppleScript lookup with module-level cache
- `_relative_time(dt)` — human-readable time strings

---

## What STILL NEEDS TO BE BUILT (3 files + README)

### 8. `src/tweet2imessage/watcher.py` — Watch mode / poll loop

Must implement:

```python
@dataclass
class WatchConfig:
    fetcher: TweetFetcher      # from twitter.py
    username: str              # X account to watch (any public account)
    target_type: str           # from config.py TARGET_* constants
    target_value: str | list[str]  # contact(s) or group name
    exclude_replies: bool
    poll_interval: int | None  # None = auto-detect from fetcher
    state: StateDB             # from state.py
```

Functions needed:
- `run_once(config: WatchConfig) -> int` — single fetch+send+record cycle. Fetches new tweets, skips already-sent (via state.is_already_sent), formats with format_tweet_message, sends with send_message, records in state. Also retries failed sends from previous cycles. Returns count of successfully sent tweets.
- `watch(config: WatchConfig) -> None` — infinite loop calling run_once + sleep. Auto-detect poll interval from fetcher.default_poll_interval. For IFTTT (None interval), use 2s check interval. Handle SIGINT gracefully with summary printout.
- `send_and_record(tweet: Tweet, config: WatchConfig) -> bool` — helper to format, send, and record a single tweet. Handle TARGET_MULTI_SEPARATE special case (returns list[tuple]).

Use `rich.console.Console` for output. Use `signal` for SIGINT. Use `time.sleep`.

### 9. `src/tweet2imessage/interactive.py` — InquirerPy interactive mode

Must implement the full interactive prompt flow using InquirerPy:

1. **"Which X account to watch?"** → text input for username
2. **"Tweets only, or tweets + replies?"** → list select with 2 options
3. **"How to send?"** → list select: single contact / multiple contacts separate / multiple contacts group / named groupchat
4. **Contact selection** (depends on step 3):
   - For single: list of contacts from `get_imessage_contacts()` formatted with `format_contact_choice()`, plus "[Enter manually...]" option at bottom. If manual selected, text input for phone/email.
   - For multi-separate / multi-group: checkbox multi-select of contacts, plus manual entry option
   - For named-group: list of groups from `get_named_groupchats()` formatted with `format_group_choice()`, plus manual entry
   - If contacts list is empty (no Full Disk Access), fall back to manual entry only with a warning
5. **"Watch for new tweets, or send recent?"** → list select
6. If "send recent": **"How many recent tweets?"** → number input, default 1

The function should return a dict or dataclass with all gathered parameters that cli.py can pass to execute_pipeline or WatchConfig.

```python
def run_interactive() -> dict:
    """Run the full interactive prompt flow. Returns config dict."""
```

### 10. `src/tweet2imessage/cli.py` — Typer CLI entry point (THE MAIN FILE)

This is the most important remaining file. It ties everything together.

Must implement a Typer app with these commands:

**`tweet2imessage init`**
- Prompt for backend choice (snscrape/tweepy/ifttt) using InquirerPy
- If tweepy: prompt for bearer token
- If ifttt: prompt for webhook port (default 8754)
- Prompt for default X username to watch
- Validate the backend (fetcher.validate())
- Check iMessage availability (check_imessage_available())
- Check contacts access (check_contacts_access()) — warn if no Full Disk Access but don't block
- Save all config to StateDB
- Print success summary

**`tweet2imessage run [OPTIONS]`**
Options:
- `--username` (str, required if not set in init)
- `--tweets-only` (bool flag, default False)
- `--target-type` (choice: single/multi-separate/multi-group/named-group)
- `--contacts` (str, comma-separated phone/email)
- `--group` (str, named groupchat name)
- `--watch` (bool flag)
- `--poll-interval` (int, optional)
- `--count` (int, default 1, for non-watch mode)

Logic:
- Load config from StateDB, merge with CLI flags (flags override)
- Create fetcher via create_fetcher()
- If --watch: build WatchConfig and call watch()
- If not --watch: call run_once() with --count limiting tweets

**`tweet2imessage interactive`**
- Call run_interactive() to gather params
- Route to watch() or run_once() based on user's choice

**`tweet2imessage status`**
- Show current config (backend, username, etc.)
- Show last processed tweet ID
- Show recent sends (last 10) in a Rich table
- Show any pending failed retries

**Shared `execute_pipeline` function:**
Both `run` and `interactive` should converge on the same execution path. Build a WatchConfig and call run_once or watch.

### 11. `README.md` — Full documentation

Replace the current minimal README with:
- Project description and features
- Installation: `pipx install .` or `pip install .`
- Quick start (3-command setup)
- Detailed usage for each command (init, run, interactive, status)
- All CLI flags documented
- IFTTT setup guide (step-by-step with screenshots description)
- Backend comparison table
- Permissions guide (Full Disk Access, Contacts, Automation)
- launchd plist template for background/login persistence
- Troubleshooting section

---

## Key Design Constraints

1. **Any public X account**: The `username` parameter specifies which account to scrape. NOT limited to the user's own account.
2. **Fast round trip**: Minimize tweet→iMessage latency. snscrape: ~30s, IFTTT Pro: ~5min, tweepy Basic: ~30s.
3. **No skipped tweets**: `since_id` persisted in SQLite, failed sends tracked and retried (max 3x).
4. **Ease of use**: Interactive mode requires zero flag knowledge. init → run is 2 commands.
5. **Two execution modes**: Flag-based (`run --watch --group "Family"`) and interactive (arrow keys/spacebar/enter).

## Module Dependency Graph

```
cli.py ──────────┐
interactive.py ──┤
                 ├──→ watcher.py ──→ twitter.py
                 │                ──→ imessage.py
                 │                ──→ state.py
                 ├──→ contacts.py
                 └──→ config.py
```

## How to Continue

1. Write `watcher.py` first (no other unwritten file depends on it except cli.py)
2. Write `interactive.py` next (depends on contacts.py which is done)
3. Write `cli.py` last (depends on all other modules)
4. Update `README.md`
5. `git add` all files, commit, and push to branch `claude/tweet-groupchat-tool-3Jhkf`

Push command: `git push -u origin claude/tweet-groupchat-tool-3Jhkf`
