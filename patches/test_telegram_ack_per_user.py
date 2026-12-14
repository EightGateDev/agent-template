"""ack-per-user: one person gets his own receipt emoji.

ackReaction is one emoji for everybody and sits in a file the agent cannot edit. A co-owner asked
for 🫡 instead of 👀 on his messages. persona/ack_reactions.json now overrides it per sender.
"""
import json
import shutil
import subprocess

import pytest

import telegram_plugin as tp

ACK = """  // Ack reaction — lets the user know we're processing. Fire-and-forget.
  if (access.ackReaction && msgId != null) {
    void bot.api
      .setMessageReaction(chat_id, msgId, [
        { type: 'emoji', emoji: access.ackReaction as ReactionTypeEmoji['emoji'] },
      ])
      .catch(() => {})
  }
"""
SRC = "function _apLogMsg() {}\nasync function handleInbound(ctx, access, msgId, chat_id) {\n" + ACK + "}\n"


def _patched(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    assert tp.patch_ack_on_tag(str(f)) is True
    assert tp.patch_ack_per_user(str(f)) is True
    assert tp.patch_ack_per_user(str(f)) is False          # idempotent
    return f.read_text(encoding="utf-8")


def _run(src, tmp_path, sender, chat_type="private", cfg=None, common="👀"):
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    home = tmp_path / "home"
    (home / "persona").mkdir(parents=True, exist_ok=True)
    if cfg is not None:
        (home / "persona" / "ack_reactions.json").write_text(json.dumps(cfg), encoding="utf-8")
    body = src.replace(" as ReactionTypeEmoji['emoji']", "").replace(
        "function _apAckFor(userId: string, dflt: string | undefined): string | undefined {",
        "function _apAckFor(userId, dflt) {")
    js = tmp_path / "run.mjs"
    js.write_text(
        "import { readFileSync } from 'fs'\nimport { join } from 'path'\n"
        "const sent = []\n"
        "const bot = { api: { setMessageReaction: async (c, m, r) => { sent.push(r[0].emoji) } } }\n"
        "const isMentioned = () => false\n"
        + body +
        f"await handleInbound({{ chat: {{ type: {json.dumps(chat_type)} }}, from: {{ id: {sender} }} }},"
        f" {{ ackReaction: {json.dumps(common)} }}, 5, '1')\n"
        "console.log(JSON.stringify(sent))\n", encoding="utf-8")
    res = subprocess.run([node, str(js)], capture_output=True, text=True, encoding="utf-8", check=True,
                         env={"HOME": str(home), "PATH": "/usr/bin:/bin"})
    return json.loads(res.stdout)


def test_person_with_override_gets_his_emoji(tmp_path):
    src = _patched(tmp_path)
    cfg = {"users": {"100001": "🫡"}}
    assert _run(src, tmp_path, 100001, cfg=cfg) == ["🫡"]
    assert _run(src, tmp_path, 100003, cfg=cfg) == ["👀"]          # everyone else unchanged


def test_no_file_keeps_the_common_receipt(tmp_path):
    assert _run(_patched(tmp_path), tmp_path, 1) == ["👀"]


def test_empty_override_means_no_receipt(tmp_path):
    assert _run(_patched(tmp_path), tmp_path, 7, cfg={"users": {"7": ""}}) == []


def test_override_works_without_a_common_receipt(tmp_path):
    assert _run(_patched(tmp_path), tmp_path, 7, cfg={"users": {"7": "👌"}}, common=None) == ["👌"]


def test_group_without_tag_still_gets_nothing(tmp_path):
    assert _run(_patched(tmp_path), tmp_path, 7, chat_type="supergroup", cfg={"users": {"7": "🫡"}}) == []


def test_broken_file_keeps_the_common_receipt(tmp_path):
    src = _patched(tmp_path)
    (tmp_path / "home" / "persona").mkdir(parents=True)
    (tmp_path / "home" / "persona" / "ack_reactions.json").write_text("{not json", encoding="utf-8")
    assert _run(src, tmp_path, 7) == ["👀"]


def test_without_ack_on_tag_nothing_changes(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    assert tp.patch_ack_per_user(str(f)) is False
    assert f.read_text(encoding="utf-8") == SRC
