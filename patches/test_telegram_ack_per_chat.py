"""ack-per-chat: the receipt emoji per chat and per chat class.

The owner wanted ❤ for everybody in the work chats; per-person emoji could not say that.
persona/ack_reactions.json now takes "chats" and "classes" (classes = persona/mention_priority.json).
"""
import json
import os
import shutil
import subprocess

import pytest

import telegram_plugin as tp
from test_telegram_ack_per_user import SRC

PRIO = {"classes": {"client": {"chats": ["-2000000003"]},
                    "work": {"chats": ["-2000000001", "-2000000002"]},
                    "mgmt_dm": {"users": ["100003", "100001"]}}}


def _patched(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    assert tp.patch_ack_on_tag(str(f)) is True
    assert tp.patch_ack_per_user(str(f)) is True
    assert tp.patch_ack_per_chat(str(f)) is True
    assert tp.patch_ack_per_chat(str(f)) is False          # idempotent
    return f.read_text(encoding="utf-8")


def _run(src, tmp_path, sender, chat_id, cfg, chat_type="supergroup", tagged=True, prio=PRIO):
    bun = shutil.which("bun") or (os.path.expanduser("~/.bun/bin/bun")
                                  if os.path.exists(os.path.expanduser("~/.bun/bin/bun")) else None)
    if not bun:
        pytest.skip("bun is not installed (the helper is TypeScript)")
    home = tmp_path / "home"
    (home / "persona").mkdir(parents=True, exist_ok=True)
    (home / "persona" / "ack_reactions.json").write_text(json.dumps(cfg), encoding="utf-8")
    if prio is not None:
        (home / "persona" / "mention_priority.json").write_text(json.dumps(prio), encoding="utf-8")
    js = tmp_path / "run.ts"
    js.write_text(
        "import { readFileSync } from 'fs'\nimport { join } from 'path'\n"
        "type ReactionTypeEmoji = { emoji: string }\n"
        "const sent: string[] = []\n"
        "const bot = { api: { setMessageReaction: async (c: any, m: any, r: any) => { sent.push(r[0].emoji) } } }\n"
        f"const isMentioned = (..._a: any[]) => {json.dumps(tagged)}\n"
        + src +
        f"await handleInbound({{ chat: {{ type: {json.dumps(chat_type)}, id: {chat_id} }}, from: {{ id: {sender} }} }},"
        " { ackReaction: '👀' }, 5, '1')\n"
        "console.log(JSON.stringify(sent))\n", encoding="utf-8")
    res = subprocess.run([bun, str(js)], capture_output=True, text=True, encoding="utf-8", check=True,
                         env={"HOME": str(home), "PATH": "/usr/bin:/bin"})
    return json.loads(res.stdout)


CFG = {"users": {"100001": "🫡", "100003": "❤"}, "classes": {"work": "❤"}}


def test_work_chat_gets_the_class_emoji_for_everybody(tmp_path):
    src = _patched(tmp_path)
    assert _run(src, tmp_path, 100002, -2000000001, CFG) == ["❤"]   # a manager
    assert _run(src, tmp_path, 100001, -2000000002, CFG) == ["❤"]      # class beats person


def test_person_emoji_outside_work_chats(tmp_path):
    src = _patched(tmp_path)
    assert _run(src, tmp_path, 100001, 100001, CFG, chat_type="private") == ["🫡"]
    assert _run(src, tmp_path, 100001, -2000000003, CFG) == ["🫡"]      # client chat: no class entry
    assert _run(src, tmp_path, 100002, -2000000003, CFG) == ["👀"]


def test_dm_is_not_matched_by_a_class_users_list(tmp_path):
    cfg = {"classes": {"mgmt_dm": "🔥"}}
    assert _run(_patched(tmp_path), tmp_path, 100003, 100003, cfg, chat_type="private") == ["👀"]


def test_chat_beats_class_and_empty_means_none(tmp_path):
    src = _patched(tmp_path)
    cfg = {**CFG, "chats": {"-2000000002": "👌", "-2000000001": ""}}
    assert _run(src, tmp_path, 1, -2000000002, cfg) == ["👌"]
    assert _run(src, tmp_path, 1, -2000000001, cfg) == []


def test_untagged_group_message_still_gets_nothing(tmp_path):
    assert _run(_patched(tmp_path), tmp_path, 1, -2000000001, CFG, tagged=False) == []


def test_missing_priority_file_falls_back_to_person(tmp_path):
    assert _run(_patched(tmp_path), tmp_path, 100001, -2000000001, CFG, prio=None) == ["🫡"]


def test_without_ack_per_user_nothing_changes(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    assert tp.patch_ack_on_tag(str(f)) is True
    before = f.read_text(encoding="utf-8")
    assert tp.patch_ack_per_chat(str(f)) is False
    assert f.read_text(encoding="utf-8") == before
