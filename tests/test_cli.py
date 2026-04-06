from typer.testing import CliRunner

from tweet2imessage import cli
from tweet2imessage.config import BACKEND_SNSCRAPE, TARGET_SINGLE
from tweet2imessage.state import StateDB

runner = CliRunner()


def _patch_temp_state(monkeypatch, db_path):
    class TempStateDB(StateDB):
        def __init__(self):
            super().__init__(db_path)

    monkeypatch.setattr(cli, "StateDB", TempStateDB)


def test_run_rejects_invalid_target_matrix(tmp_path, monkeypatch):
    db_path = tmp_path / "state.db"
    state = StateDB(db_path)
    state.set_config("backend", BACKEND_SNSCRAPE)
    state.set_config("default_username", "alice")
    state.close()
    _patch_temp_state(monkeypatch, db_path)

    result = runner.invoke(
        cli.app,
        ["run", "--target-type", "named-group", "--contacts", "+15550001"],
    )

    assert result.exit_code == 1
    assert "requires `--group`" in result.stdout


def test_run_uses_saved_defaults(tmp_path, monkeypatch):
    db_path = tmp_path / "state.db"
    state = StateDB(db_path)
    state.set_config("backend", BACKEND_SNSCRAPE)
    state.set_config("default_username", "alice")
    state.set_config("default_target_type", TARGET_SINGLE)
    state.set_config("default_target_value", "+15550001")
    state.close()
    _patch_temp_state(monkeypatch, db_path)

    captured = {}

    def fake_execute_pipeline(_state, config):
        captured["config"] = config
        return 1

    monkeypatch.setattr(cli, "execute_pipeline", fake_execute_pipeline)

    result = runner.invoke(cli.app, ["run"])

    assert result.exit_code == 0
    assert captured["config"].backend == BACKEND_SNSCRAPE
    assert captured["config"].username == "alice"
    assert captured["config"].target_type == TARGET_SINGLE
    assert captured["config"].target_value == "+15550001"


def test_status_masks_bearer_token(tmp_path, monkeypatch):
    db_path = tmp_path / "state.db"
    state = StateDB(db_path)
    state.set_config("backend", "tweepy")
    state.set_config("bearer_token", "abcdefghijklmnop")
    state.set_config("default_username", "alice")
    state.set_watch_cursor("tweepy", "alice", True, "123")
    state.queue_delivery(
        tweet_id="123",
        tweet_text="hello",
        author="alice",
        created_at="2024-01-01T00:00:00+00:00",
        tweet_url="https://x.com/alice/status/123",
        target_type=TARGET_SINGLE,
        target_value="+15550001",
    )
    state.mark_delivery_failed("123", TARGET_SINGLE, "+15550001", error="send failed")
    state.close()
    _patch_temp_state(monkeypatch, db_path)

    result = runner.invoke(cli.app, ["status"])

    assert result.exit_code == 0
    assert "abcd...mnop" in result.stdout
    assert "abcdefghijklmnop" not in result.stdout
    assert "Pending Retries" in result.stdout
