"""Forum topic ids must survive into the log the agent reads back later.

Bot API has no "list forum topics" call. message_thread_id on an inbound message is the
only way a bot ever learns a topic id, so a message that carries one and is not logged
takes that id with it. If the owner tags the bot in ~40 topics so it can
build a (topic_id -> name) map, every one of those tags would be discarded.
"""
import importlib.util
import os

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("tg_patch", os.path.join(_HERE, "telegram_plugin.py"))
tg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tg)


INSTALLED = """let botUsername = ''
const _apInboxJsonl = join(STATE_DIR, 'inbox.jsonl')
      const _rec = {
        chat_id: String(ctx.chat.id),
        user_id: _f ? String(_f.id) : '',
        message_id: _m.message_id,
        reply_to_user: _m.reply_to_message?.from?.username ?? null,
        reply_to_text: (_m.reply_to_message?.text ?? '').slice(0, 200) || null,
      }
"""


@pytest.fixture
def server(tmp_path):
    p = tmp_path / "server.ts"
    p.write_text(INSTALLED, encoding="utf-8")
    return str(p)


def test_an_already_installed_listener_still_gains_the_forum_fields(server):
    """patch_passive_listener bails on its own marker, so boxes built earlier never
    got these fields — this is the path that reaches them."""
    assert tg.patch_inbox_thread_id(server) is True
    out = open(server, encoding="utf-8").read()
    assert "message_thread_id" in out
    assert "is_topic_message" in out
    assert "topic_name" in out


def test_it_is_idempotent(server):
    assert tg.patch_inbox_thread_id(server) is True
    assert tg.patch_inbox_thread_id(server) is False
    assert open(server, encoding="utf-8").read().count("agent-platform: inbox-thread-id") == 1


def test_it_keeps_every_field_that_was_already_there(server):
    tg.patch_inbox_thread_id(server)
    out = open(server, encoding="utf-8").read()
    for field in ("chat_id", "user_id", "message_id", "reply_to_user", "reply_to_text"):
        assert field in out, field


def test_a_file_without_the_listener_is_left_alone(tmp_path):
    p = tmp_path / "server.ts"
    p.write_text("let botUsername = ''\n", encoding="utf-8")
    assert tg.patch_inbox_thread_id(str(p)) is False
    assert p.read_text(encoding="utf-8") == "let botUsername = ''\n"


def test_a_fresh_install_carries_the_fields_without_the_extra_pass():
    """New agents get them straight from PASSIVE_LISTENER, not from the repair patch."""
    assert "message_thread_id" in tg.PASSIVE_LISTENER
    assert "topic_name" in tg.PASSIVE_LISTENER


def test_the_patcher_looks_in_both_plugin_trees():
    """A copy can appear under marketplaces/ with none of the patches on it.
    Whichever tree Claude Code loads, an unpatched copy costs every patch here —
    the passive listener that feeds messages.db included."""
    import inspect
    src = inspect.getsource(tg.main)
    assert "'cache'" in src
    assert "marketplaces" in src
    assert "external_plugins" in src
