"""ack-default: one receipt emoji for everybody, set in persona/ack_reactions.json.

The owner asked for ❤ instead of 👀 on everything; the common ackReaction sits in a file the agent
may not edit.
"""
import telegram_plugin as tp
from test_telegram_ack_per_chat import _run
from test_telegram_ack_per_user import SRC


def _patched(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    for patch in (tp.patch_ack_on_tag, tp.patch_ack_per_user, tp.patch_ack_per_chat, tp.patch_ack_default):
        assert patch(str(f)) is True
    assert tp.patch_ack_default(str(f)) is False            # idempotent
    return f.read_text(encoding="utf-8")


def test_file_default_replaces_the_common_receipt(tmp_path):
    src = _patched(tmp_path)
    cfg = {"default": "❤", "users": {"100001": "🫡"}, "chats": {"-2000000002": "👌"}}
    assert _run(src, tmp_path, 100002, -2000000003, cfg) == ["❤"]                    # client chat
    assert _run(src, tmp_path, 100003, 100003, cfg, chat_type="private") == ["❤"]  # DM
    assert _run(src, tmp_path, 100001, -2000000001, cfg) == ["🫡"]                 # person beats default
    assert _run(src, tmp_path, 100001, -2000000002, cfg) == ["👌"]                    # chat beats all


def test_empty_default_turns_receipts_off(tmp_path):
    assert _run(_patched(tmp_path), tmp_path, 1, -1, {"default": ""}) == []


def test_no_default_keeps_the_common_receipt(tmp_path):
    assert _run(_patched(tmp_path), tmp_path, 1, -1, {"users": {"2": "🫡"}}) == ["👀"]


def test_untagged_group_message_still_gets_nothing(tmp_path):
    assert _run(_patched(tmp_path), tmp_path, 1, -1, {"default": "❤"}, tagged=False) == []


def test_without_ack_per_chat_nothing_changes(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    tp.patch_ack_on_tag(str(f))
    tp.patch_ack_per_user(str(f))
    before = f.read_text(encoding="utf-8")
    assert tp.patch_ack_default(str(f)) is False
    assert f.read_text(encoding="utf-8") == before
