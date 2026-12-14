import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mentions  # noqa: E402


def test_set_show_and_reset(tmp_path):
    f, acc = tmp_path / "ack_reactions.json", tmp_path / "access.json"
    acc.write_text(json.dumps({"ackReaction": "👀"}), encoding="utf-8")
    assert "🫡" in mentions.ack_set("1000001", "🫡", path=f)
    assert json.loads(f.read_text(encoding="utf-8")) == {"users": {"1000001": "🫡"}}
    out = mentions.ack_show(path=f, access=acc)
    assert "👀" in out and "1000001: 🫡" in out
    mentions.ack_set("7", none=True, path=f)
    assert json.loads(f.read_text(encoding="utf-8"))["users"]["7"] == ""
    mentions.ack_set("1000001", default=True, path=f)
    assert json.loads(f.read_text(encoding="utf-8")) == {"users": {"7": ""}}


def test_variation_selector_is_dropped(tmp_path):
    f = tmp_path / "a.json"
    mentions.ack_set("1", "❤️", path=f)
    assert json.loads(f.read_text(encoding="utf-8"))["users"]["1"] == "❤"


def test_emoji_telegram_refuses_is_rejected(tmp_path):
    f = tmp_path / "a.json"
    with pytest.raises(ValueError):
        mentions.ack_set("1", "🫶", path=f)
    with pytest.raises(ValueError):
        mentions.ack_set("@den", "👌", path=f)
    assert not f.exists()


def test_chat_and_class(tmp_path):
    f, prio = tmp_path / "a.json", tmp_path / "prio.json"
    prio.write_text(json.dumps({"classes": {"work": {"chats": ["-100", "-200"]},
                                            "mgmt_dm": {"users": ["5"]}}}), encoding="utf-8")
    assert "(2)" in mentions.ack_set(cls="work", emoji="❤", path=f, prio=prio)
    mentions.ack_set(chat="-300", none=True, path=f)
    mentions.ack_set("5", "🫡", path=f)
    assert json.loads(f.read_text(encoding="utf-8")) == {
        "users": {"5": "🫡"}, "chats": {"-300": ""}, "classes": {"work": "❤"}}
    out = mentions.ack_show(path=f, access=tmp_path / "none.json")
    assert "клас чатів work: ❤" in out and "чат -300: без квитанції" in out
    mentions.ack_set(cls="work", default=True, path=f, prio=prio)
    mentions.ack_set(chat="-300", default=True, path=f)
    assert json.loads(f.read_text(encoding="utf-8")) == {"users": {"5": "🫡"}}


def test_unknown_class_and_bad_chat_are_rejected(tmp_path):
    f, prio = tmp_path / "a.json", tmp_path / "prio.json"
    prio.write_text(json.dumps({"classes": {"work": {"chats": ["-100"]}}}), encoding="utf-8")
    with pytest.raises(ValueError):
        mentions.ack_set(cls="робочі", emoji="❤", path=f, prio=prio)
    with pytest.raises(ValueError):
        mentions.ack_set(chat="техчат", emoji="❤", path=f)
    assert not f.exists()
