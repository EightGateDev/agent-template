"""reaction-store: every reaction must land in messages.db.

The store block sits ABOVE the handler's own `const _name`; if it read `_name` that would be a TDZ
ReferenceError in JS: every ADDED reaction would fall into the store's catch and never be written,
while the agent still got the live event. The block must not read `_name`.
"""
import json
import re
import shutil
import subprocess

import pytest

import telegram_plugin as tp

# The reaction handler as patch_message_reaction leaves it (types stripped so node can run it).
HANDLER = """bot.on('message_reaction', async ctx => {
  try {
    const _r = ctx.messageReaction
    if (!_r || !ctx.chat) return
    const _who = _r.user
    if (_who?.is_bot) return
    const _chatId = String(ctx.chat.id)
    const _senderId = _who ? String(_who.id) : ''
    const _old = (_r.old_reaction ?? []).map(x => x.emoji)
    const _new = (_r.new_reaction ?? []).map(x => x.emoji)
    const _added = _new.filter(e => !_old.includes(e))
    const _removed = _old.filter(e => !_new.includes(e))
    if (_added.length === 0 && _removed.length === 0) return
    const _name = _who ? (_who.username ?? _who.first_name ?? _senderId)
      : String(_r.actor_chat?.title ?? 'anonymous')
    void notify(_name)
  } catch (e) { process.stderr.write(`ap:reaction: ${e}\\n`) }
})
"""
SRC = ("const ALLOWED = [\n  'message',\n  'message_reaction',\n] as const\n"
       "function _apLogMsg() {}\n" + HANDLER)
ANCHOR = "    if (_added.length === 0 && _removed.length === 0) return\n"
def _store_block(src):
    start = src.index("// agent-platform: reaction-store — the Bot API")
    return src[start:src.index("ap:reaction-store:", start)]


def _run(src, tmp_path, old, new):
    """Run the patched handler under node on one reaction update; return its store calls + stderr."""
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    handler = src[src.index("bot.on('message_reaction'"):]
    handler = handler[:handler.index("\n})\n") + 4]
    js = tmp_path / "run.mjs"
    js.write_text(
        "const calls = [], errs = []\n"
        "const _apRxAdd = { run: (...a) => calls.push(['add', ...a.slice(0, 5)]) }\n"
        "const _apRxDel = { run: (...a) => calls.push(['del', ...a]) }\n"
        "const notify = () => {}\n"
        "process.stderr.write = s => { errs.push(String(s)); return true }\n"
        "let h\nconst bot = { on: (_ev, fn) => { h = fn } }\n"
        + handler +
        "await h({ chat: { id: -100 }, messageReaction: { user: { id: 7, username: 'alice' }, message_id: 5,"
        f" old_reaction: {json.dumps(old)}, new_reaction: {json.dumps(new)} }} }})\n"
        "console.log(JSON.stringify({ calls, errs }))\n", encoding="utf-8")
    res = subprocess.run([node, str(js)], capture_output=True, text=True, encoding="utf-8", check=True)
    return json.loads(res.stdout)


THUMB = [{"type": "emoji", "emoji": "👍"}]


def test_fresh_patch_stores_without_touching_name(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    assert tp.patch_reaction_store(str(f)) is True
    out = f.read_text(encoding="utf-8")
    block = _store_block(out)
    assert out.index(block) < out.index("const _name =")      # the store runs above the declaration
    assert not re.search(r"\b_name\b", block)                 # ...so it must not read it
    assert tp.patch_reaction_store(str(f)) is False           # idempotent


def test_fresh_patch_really_stores_an_added_reaction(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    tp.patch_reaction_store(str(f))
    out = _run(f.read_text(encoding="utf-8"), tmp_path, old=[], new=THUMB)
    assert out == {"calls": [["add", "-100", 5, "7", "alice", "👍"]], "errs": []}


def test_fresh_patch_stores_a_removed_reaction(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    tp.patch_reaction_store(str(f))
    out = _run(f.read_text(encoding="utf-8"), tmp_path, old=THUMB, new=[])
    assert out == {"calls": [["del", "-100", 5, "7", "👍"]], "errs": []}
