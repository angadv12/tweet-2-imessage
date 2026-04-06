# tweet-2-imessage

Forward tweets from any public X account to iMessage contacts or group chats on macOS.

`tweet2imessage` is a local Python CLI with two operating modes:

- Flag-driven commands for scripting and automation
- A guided interactive flow with arrow-key and checkbox prompts

It supports three tweet sources:

- `snscrape` for no-auth scraping
- `tweepy` for the X API
- `ifttt` for webhook-based delivery

## Features

- Watches any public X/Twitter username
- Sends to a single contact, multiple contacts separately, a new group chat, or an existing named group chat
- Stores scoped watch cursors per backend + username + reply mode
- Persists failed deliveries for retry
- Supports one-off recent tweet sends and long-running watch mode
- Shows config, watch state, recent deliveries, and pending retries in `status`

## Installation

### `pipx`

```bash
pipx install .
```

### `pip`

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install .
```

For development and tests:

```bash
pip install -e ".[dev]"
```

## Quick Start

1. Initialize the tool and save your defaults:

```bash
tweet2imessage init
```

2. Start watching with your saved defaults:

```bash
tweet2imessage run --watch
```

3. Check current state:

```bash
tweet2imessage status
```

## Commands

### `tweet2imessage init`

Interactive setup for:

- Backend selection
- Tweepy bearer token or IFTTT webhook port when needed
- Default X username
- Default send target
- Optional default poll interval

It also validates the selected backend, checks iMessage availability, and warns if Messages database access is missing.

### `tweet2imessage run`

Run one pass or start a long-running watch loop.

```bash
tweet2imessage run [OPTIONS]
```

Supported options:

- `--username TEXT`
- `--tweets-only`
- `--target-type [single|multi-separate|multi-group|named-group]`
- `--contacts TEXT`
- `--group TEXT`
- `--watch`
- `--poll-interval INTEGER`
- `--count INTEGER`

Behavior:

- Without `--watch`, the command sends the most recent `--count` tweets from the current fetch result.
- With `--watch`, the command runs continuously and retries failed deliveries before fetching new tweets.
- CLI flags override saved defaults from `init`.

Examples:

```bash
tweet2imessage run --watch
tweet2imessage run --username openai --tweets-only --contacts "+15550001111"
tweet2imessage run --watch --target-type named-group --group "Family"
tweet2imessage run --count 3 --target-type multi-separate --contacts "+15550001111,+15550002222"
```

### `tweet2imessage interactive`

Runs the guided terminal flow:

- Choose username
- Choose tweet mode: tweets only or tweets + replies
- Choose send mode
- Pick contacts or groups from local Messages data when available
- Choose watch mode or one-off recent send

### `tweet2imessage status`

Shows:

- Saved config with redacted secrets
- Scoped watch cursors
- Recent deliveries
- Pending retries

## Target Rules

- `single`: exactly one contact
- `multi-separate`: one or more contacts
- `multi-group`: two or more contacts
- `named-group`: one existing group name, no contacts

When passing contacts manually, use comma-separated phone numbers or email addresses.

## Backend Comparison

| Backend | Auth | Typical use | Default behavior |
| --- | --- | --- | --- |
| `snscrape` | None | Easiest local setup | Polls using fetcher default |
| `tweepy` | Bearer token | Official API access | Conservative default poll interval, overridable |
| `ifttt` | IFTTT applet | Push-style delivery | Local webhook server plus short watch loop |

## IFTTT Setup

1. Run `tweet2imessage init`.
2. Choose `ifttt` as the backend.
3. Save the webhook port you want the local server to listen on. The default is `8754`.
4. In IFTTT, create an applet that triggers on a new post by a specific X account.
5. Set the action to a webhook `POST` request to:

```text
http://<your-mac-hostname-or-lan-ip>:8754/webhook
```

6. Set the webhook body to:

```json
{
  "tweet_text": "{{Text}}",
  "username": "{{UserName}}",
  "created_at": "{{CreatedAt}}",
  "link_to_tweet": "{{LinkToTweet}}"
}
```

The backend extracts the numeric tweet ID from `link_to_tweet`. Older payloads that send `tweet_id` directly are still accepted.

7. Start the watcher:

```bash
tweet2imessage run --watch
```

Suggested screenshots to capture for your own setup docs:

- The IFTTT trigger configuration showing the watched X account
- The webhook action screen with the JSON body
- The final applet summary page

## Permissions

This project only works on macOS because it depends on:

- `Messages.app`
- AppleScript via `osascript`
- The local Messages database at `~/Library/Messages/chat.db`

Recommended permissions:

- Full Disk Access for your terminal app so contact and named group discovery can query `chat.db`
- Contacts access if you want enriched display names instead of raw handles
- Automation permission for your terminal to control `Messages.app`

If Full Disk Access is missing, the tool still works with manual phone/email entry.

## launchd Example

To keep the watcher running after login, create `~/Library/LaunchAgents/com.example.tweet2imessage.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>com.example.tweet2imessage</string>

  <key>ProgramArguments</key>
  <array>
    <string>/usr/bin/env</string>
    <string>tweet2imessage</string>
    <string>run</string>
    <string>--watch</string>
  </array>

  <key>RunAtLoad</key>
  <true/>

  <key>KeepAlive</key>
  <true/>

  <key>StandardOutPath</key>
  <string>/tmp/tweet2imessage.out</string>

  <key>StandardErrorPath</key>
  <string>/tmp/tweet2imessage.err</string>
</dict>
</plist>
```

Load it with:

```bash
launchctl load ~/Library/LaunchAgents/com.example.tweet2imessage.plist
```

Unload it with:

```bash
launchctl unload ~/Library/LaunchAgents/com.example.tweet2imessage.plist
```

## Troubleshooting

### `Messages.app not found` or AppleScript probe failure

- Confirm you are running on macOS.
- Open `Messages.app` once and make sure you are signed into iMessage.
- Grant your terminal permission to automate `Messages.app`.

### Contact or group lists are empty

- Give your terminal Full Disk Access.
- Re-run `tweet2imessage status` or `tweet2imessage interactive`.
- Use manual entry if discovery is still unavailable.

### Named group sends fail

- Confirm the group already exists in Messages and has a visible name.
- Use `tweet2imessage interactive` to pick from the discovered named groups.

### Tweepy validation fails

- Re-check the bearer token saved during `init`.
- Confirm your X developer account still has access to the needed endpoint.

### IFTTT webhook posts are ignored

- Make sure the applet posts valid JSON.
- Confirm `username` is present and `link_to_tweet` contains the full status URL.
- Verify the Mac is reachable on the network and the configured port matches the local watcher.

### Messages are retried repeatedly

- Run `tweet2imessage status` and inspect the `Pending Retries` table.
- Check the `last_error` value for the failing delivery.
- Fix the destination handle, named group, or local Messages permissions, then rerun the watcher.
