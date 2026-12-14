"""tg_business helper: the files it writes are the ones the plugin reads on every message."""
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import handler as h  # noqa: E402


@pytest.fixture
def state(tmp_path, monkeypatch):
    for name, attr in (("business_connections.json", "CONN"), ("business_policy.json", "POLICY"),
                       ("business_allow.json", "LEGACY_ALLOW"), ("business_chats.json", "CHATS"),
                       ("messages.db", "MSG_DB")):
        monkeypatch.setattr(h, attr, tmp_path / name)
    monkeypatch.setattr(h, "_business_capable", lambda: None)
    monkeypatch.setattr(h, "ACCESS", tmp_path / "access.json")
    (tmp_path / "access.json").write_text(json.dumps({"allowFrom": ["777"]}), encoding="utf-8")
    return tmp_path


def _conn(tmp, can_reply=True):
    (tmp / "business_connections.json").write_text(json.dumps({"C1": {
        "id": "C1", "user_id": "777", "username": "alice", "name": "Alex", "is_enabled": True,
        "can_reply": can_reply, "can_read": True, "ts": 1790000000000}}), encoding="utf-8")


def test_policy_defaults_to_nobody_and_honours_v1_allowlist(state):
    assert h.policy() == {"mode": "allowlist", "allow": [], "mute": []}
    (state / "business_allow.json").write_text('{"chat_ids": ["1000001"]}', encoding="utf-8")
    assert h.policy()["allow"] == ["1000001"]


def test_mode_and_mute_write_the_plugin_policy(state, capsys):
    assert h.main(["mode", "all"]) == 0
    assert h.main(["mute", "555"]) == 0
    assert h.main(["mute", "555"]) == 0                       # idempotent
    saved = json.loads((state / "business_policy.json").read_text(encoding="utf-8"))
    assert saved == {"mode": "all", "allow": [], "mute": ["555"]}
    assert h.main(["unmute", "555"]) == 0
    assert json.loads((state / "business_policy.json").read_text(encoding="utf-8"))["mute"] == []


def test_mute_refuses_a_name_instead_of_an_id(state, capsys):
    assert h.main(["mute", "Olena"]) == 2
    assert "find" in capsys.readouterr().out


def test_status_states(state, capsys):
    assert h.main(["status"]) == 2
    assert "STATE=not_connected" in capsys.readouterr().out
    _conn(state, can_reply=False)
    assert h.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "STATE=no_reply_right" in out and "allowlist без жодного чату" in out
    _conn(state)
    h.main(["mode", "all"])
    capsys.readouterr()
    assert h.main(["status"]) == 0
    assert "STATE=ok" in capsys.readouterr().out


def test_bot_without_business_mode_is_named(state, monkeypatch, capsys):
    monkeypatch.setattr(h, "_business_capable", lambda: False)
    assert h.main(["status"]) == 2
    assert "STATE=bot_not_business_capable" in capsys.readouterr().out


def test_find_and_chats(state, capsys):
    (state / "business_chats.json").write_text(json.dumps({
        "555": {"name": "Olena Test", "username": "olena_test", "last_in_ts": 1790000000000},
        "556": {"name": "Ivan", "last_in_ts": 1790000100000}}), encoding="utf-8")
    h.main(["mode", "all"]); h.main(["mute", "556"])
    capsys.readouterr()
    assert h.main(["find", "olena"]) == 0
    assert "555" in capsys.readouterr().out
    assert h.main(["chats"]) == 0
    out = capsys.readouterr().out
    assert out.index("556") < out.index("555") and "заглушений" in out


def test_guide_sends_premium_check_then_four_steps_each_with_its_screenshot(monkeypatch, capsys):
    """The secretary step comes with screenshots, in this order (the permissions step is text only)."""
    monkeypatch.setattr(h, "_bot_username", lambda: "my_agent_bot")
    assert h.main(["guide"]) == 0
    out = capsys.readouterr().out
    msgs = h.guide_messages("my_agent_bot")
    assert "Premium" in msgs[0][0] and msgs[0][1] is None
    assert "з компʼютера (Telegram Desktop)" in msgs[0][0]  # the mobile app glitches here 
    assert [pic for _, pic in msgs[1:]] == ["1_menu.png", "2_chatbots.png", "3_bot.png", None]
    for _, pic in msgs[1:]:
        if pic:
            assert (h.GUIDE_DIR / pic).is_file() and str(h.GUIDE_DIR / pic) in out
    assert "@my_agent_bot" in msgs[3][0]
    # the last step is the permissions, «Відповідати» first among them 
    assert "Відповідати — обовʼязково" in msgs[4][0] and "Позначати як прочитане" in msgs[4][0]
    assert "Готово?" in msgs[4][0]
    assert all(len(text) <= 500 for text, _ in msgs)       # each passes brevity_guard as is
    marks = [out.index(f"[{i}/5]") for i in range(1, 6)]
    assert marks == sorted(marks)
    assert "ПО ЧЕРЗІ" in out


def test_guide_refuses_without_its_screenshots(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(h, "_bot_username", lambda: "bot")
    monkeypatch.setattr(h, "GUIDE_DIR", tmp_path)
    assert h.main(["guide"]) == 1
    assert "Немає скріншотів" in capsys.readouterr().out


def test_not_connected_points_to_the_guide(state, capsys):
    assert h.main(["status"]) == 2
    out = capsys.readouterr().out
    assert "STATE=not_connected" in out and "handler.py guide" in out


def test_a_connection_from_an_account_outside_the_allowlist_is_named(state, capsys):
    """The secretary runs on the owner's second account — it must be allowlisted first."""
    (state / "access.json").write_text(json.dumps({"allowFrom": ["1000002"]}), encoding="utf-8")
    _conn(state)
    assert h.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "STATE=not_allowlisted" in out and "STATE=ok" not in out


def test_the_agent_adds_the_account_itself_once_the_owner_confirms(state, capsys):
    """The owner connected a team account and said so in his chat: his word is enough — the agent adds it."""
    (state / "access.json").write_text(json.dumps(
        {"dmPolicy": "allowlist", "allowFrom": ["1000003"], "groups": {"-100": {"requireMention": True}}}),
        encoding="utf-8")
    (state / "access.json").chmod(0o600)
    _conn(state)
    h.main(["mode", "all"])
    capsys.readouterr()
    assert h.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "STATE=not_allowlisted" in out and "add-account 777" in out
    assert "feature_request" not in out
    assert h.main(["add-account", "777"]) == 0
    acc = json.loads((state / "access.json").read_text(encoding="utf-8"))
    assert acc == {"dmPolicy": "allowlist", "allowFrom": ["1000003", "777"],
                   "groups": {"-100": {"requireMention": True}}}
    if sys.platform != "win32":
        assert (state / "access.json").stat().st_mode & 0o777 == 0o600   # still private on a shared box
    assert h.main(["add-account", "777"]) == 0                            # idempotent
    assert json.loads((state / "access.json").read_text(encoding="utf-8"))["allowFrom"] == ["1000003", "777"]
    capsys.readouterr()
    assert h.main(["status"]) == 0
    assert "STATE=ok" in capsys.readouterr().out


def test_add_account_takes_only_an_account_that_connected_the_bot(state, capsys):
    """An id typed in a chat proves nothing; only the connection event from Telegram does."""
    (state / "access.json").write_text(json.dumps({"allowFrom": ["1000003"]}), encoding="utf-8")
    _conn(state)
    before = (state / "access.json").read_text(encoding="utf-8")
    assert h.main(["add-account", "123456"]) == 2
    assert "не підключав" in capsys.readouterr().out
    conns = json.loads((state / "business_connections.json").read_text(encoding="utf-8"))
    conns["C1"]["is_enabled"] = False
    (state / "business_connections.json").write_text(json.dumps(conns), encoding="utf-8")
    assert h.main(["add-account", "777"]) == 2                           # disconnected since
    assert (state / "access.json").read_text(encoding="utf-8") == before
