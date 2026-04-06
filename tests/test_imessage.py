from tweet2imessage import imessage


def test_check_imessage_available_uses_service_probe(monkeypatch):
    monkeypatch.setattr(imessage.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(
        imessage,
        "_MESSAGES_APP_PATHS",
        (type("FakePath", (), {"exists": lambda self: True})(),),
    )
    captured = {}

    def fake_run_applescript(script: str):
        captured["script"] = script
        return True, ""

    monkeypatch.setattr(imessage, "_run_applescript", fake_run_applescript)

    available, reason = imessage.check_imessage_available()

    assert available is True
    assert reason == ""
    assert "1st service whose service type = iMessage" in captured["script"]
    assert "get id of targetService" in captured["script"]
    assert "name of every service" not in captured["script"]


def test_send_to_named_group_fails_when_group_is_missing(monkeypatch):
    captured = {}

    def fake_run_applescript(script: str):
        captured["script"] = script
        return False, "named group not found"

    monkeypatch.setattr(imessage, "_run_applescript", fake_run_applescript)

    assert imessage.send_to_named_group("Family", "hello") is False
    assert 'error "named group not found"' in captured["script"]
    assert 'every chat whose name is "Family"' in captured["script"]
    assert "set targetChat to item 1 of theChats" in captured["script"]
    assert 'send "hello" to targetChat' in captured["script"]
