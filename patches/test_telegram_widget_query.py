"""widget-query: a tap in an HTML widget (Bot API 10.4 sendWidget) reaches the agent.

A form sent as a widget. Without this patch the update never
arrives (allowed_updates is exhaustive) and the widget ends in TIMEOUT after 15 s.
"""
import json
import os
import shutil
import subprocess

import pytest

import telegram_plugin as tp

SRC = ("let botUsername = ''\n"
       "const _apAllowedUpdates = [\n  'message',\n  'message_reaction',\n] as const\n"
       "// agent-platform: edited+events\n"
       "// agent-platform: message-reaction -- a reader put a reaction on (or took one off) a message.\n"
       "bot.on('message_reaction', async ctx => {})\n")


def _patched(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    assert tp.patch_widget_query(str(f)) is True
    assert tp.patch_widget_query(str(f)) is False          # idempotent
    return f.read_text(encoding="utf-8")


def _run(src, tmp_path, update, access):
    bun = shutil.which("bun") or shutil.which(os.path.expanduser("~/.bun/bin/bun"))
    if not bun:
        pytest.skip("bun is not installed")             # the block is TypeScript, as on the box
    start = src.index("bot.use(async (ctx, next) => {")
    block = src[start:src.index("\n})\n", start) + 4]
    js = tmp_path / "run.ts"
    js.write_text(
        "const answers = [], notes = [], rows = []; let passed = false\n"
        "const loadAccess = () => (" + json.dumps(access) + ")\n"
        "const _apLogMsg = r => rows.push(r), _apDash = () => {}\n"
        "const mcp = { notification: n => { notes.push(n.params.meta); return Promise.resolve() } }\n"
        "let h\nconst bot = { use: fn => { h = fn }, api: { raw: { answerWidgetQuery: p => { answers.push(p); return Promise.resolve(true) } } } }\n"
        + block +
        f"await h({{ update: {json.dumps(update)} }}, async () => {{ passed = true }})\n"
        "console.log(JSON.stringify({ answers, notes, rows, passed }))\n", encoding="utf-8")
    res = subprocess.run([bun, str(js)], capture_output=True, text=True,
                         encoding="utf-8", check=True)
    return json.loads(res.stdout)


WQ = {"widget_query": {"id": "q1", "from": {"id": 123456, "username": "alice"},
                       "chat": {"id": 123456, "type": "private"}, "message_id": 42,
                       "chat_instance": "x", "type": {"type": "data"}, "data": "n1:lose,f,30,165,70,light"}}


def test_allowed_list_gets_widget_query(tmp_path):
    src = _patched(tmp_path)
    assert "  'widget_query',  // agent-platform: widget-query\n] as const" in src


def test_owner_tap_is_answered_and_forwarded(tmp_path):
    out = _run(_patched(tmp_path), tmp_path, WQ, {"allowFrom": ["123456"], "groups": {}})
    assert out["answers"] == [{"widget_query_id": "q1", "data": "ok"}]
    assert out["notes"][0]["event"] == "widget_query"
    assert out["notes"][0]["data"] == "n1:lose,f,30,165,70,light"
    assert out["notes"][0]["message_id"] == "42"
    assert out["rows"][0]["text"] == "[widget] n1:lose,f,30,165,70,light"
    assert out["passed"] is False


def test_stranger_is_refused_and_agent_not_woken(tmp_path):
    out = _run(_patched(tmp_path), tmp_path, WQ, {"allowFrom": ["1"], "groups": {}})
    assert out["answers"] == [{"widget_query_id": "q1", "data": "denied"}]
    assert out["notes"] == [] and out["rows"] == []


def test_other_updates_pass_through(tmp_path):
    out = _run(_patched(tmp_path), tmp_path, {"message": {"text": "hi"}}, {"allowFrom": [], "groups": {}})
    assert out["passed"] is True and out["answers"] == []


def test_without_message_reaction_nothing_changes(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text("let botUsername = ''\n", encoding="utf-8")
    assert tp.patch_widget_query(str(f)) is False
