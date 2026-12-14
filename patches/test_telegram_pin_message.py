"""pin_message: агент закріплює й відкріплює повідомлення. Щоранку — новий закріплений список
задач, учорашній відкріплюється. Чужий пін (власника) інструмент не чіпає, якщо йому не дали його message_id.
Структурні тести на латку, поведінкові — на сам case під bun з підробленим bot.api.
"""
import json
import os
import shutil
import subprocess

import pytest

import telegram_plugin as tp

BUN = shutil.which("bun") or next(
    (p for p in (os.path.expanduser("~/.bun/bin/bun"),) if os.path.isfile(p)), None)
needs_bun = pytest.mark.skipif(BUN is None, reason="bun is not installed")

# The tool list and the CallTool switch as callback-buttons leaves them.
FIXTURE = (
    "const tools = [\n"
    + tp.PIN_TOOL_ANCHOR +
    "      inputSchema: {},\n"
    "    },\n"
    "]\n"
    "switch (req.params.name) {\n"
    + tp.PIN_CASE_ANCHOR +
    "        return { content: [{ type: 'text', text: 'acknowledged' }] }\n"
    "      }\n"
    "}\n")


def _patch(tmp_path, src=FIXTURE):
    p = tmp_path / "server.ts"
    p.write_text(src, encoding="utf-8")
    return tp.patch_pin_message(str(p)), p.read_text(encoding="utf-8")


def test_tool_and_case_go_in_before_answer_callback_query(tmp_path):
    changed, out = _patch(tmp_path)
    assert changed
    assert out.index("name: 'pin_message'") < out.index("name: 'answer_callback_query'")
    assert out.index("case 'pin_message'") < out.index("case 'answer_callback_query'")
    assert "assertAllowedChat(pinChat)" in out
    p = tmp_path / "server.ts"
    assert tp.patch_pin_message(str(p)) is False                      # idempotent
    assert p.read_text(encoding="utf-8") == out


def test_without_callback_buttons_the_file_is_left_alone(tmp_path):
    src = FIXTURE.replace("  // agent-platform: callback-buttons", "")
    changed, out = _patch(tmp_path, src)
    assert changed is False and out == src


HARNESS = r'''
import { readFileSync, writeFileSync, mkdtempSync } from 'fs'
import { join } from 'path'
import { tmpdir } from 'os'
const STATE_DIR = mkdtempSync(join(tmpdir(), 'pin-'))
const calls: any[] = []
const bot = { api: {
  pinChatMessage: async (c: string, m: number, o: any) => { calls.push(['pin', c, m, o]) },
  unpinChatMessage: async (c: string, m?: number) => { if (m === 404) throw new Error('message to unpin not found'); calls.push(['unpin', c, m]) },
} }
function assertAllowedChat(c: string) { if (c !== '42') throw new Error('chat not allowed') }
async function call(args: any): Promise<string> {
  const r: any = await callRaw(args)
  return typeof r === 'string' ? r : r.content[0].text
}
async function callRaw(args: any): Promise<any> {
  try {
    switch ('pin_message') {
__CASE__
    }
  } catch (e) { return 'ERR ' + (e instanceof Error ? e.message : String(e)) }
  return 'none'
}
const out: any = {}
out.first = await call({ chat_id: '42', message_id: '10', replace_previous: true })
out.second = await call({ chat_id: '42', message_id: '11', replace_previous: true })
out.unpinLast = await call({ chat_id: '42', action: 'unpin' })
out.unpinNothing = await call({ chat_id: '42', action: 'unpin' })
out.foreign = await call({ chat_id: '7', message_id: '1' })
writeFileSync(join(STATE_DIR, 'pinned.json'), JSON.stringify({ '42': 404 }))
out.stalePrev = await call({ chat_id: '42', message_id: '12', replace_previous: true, notify: true })
out.calls = calls
console.log(JSON.stringify(out))
'''


@needs_bun
def test_daily_pin_replaces_yesterdays_and_never_guesses(tmp_path):
    case = tp.PIN_CASE.replace("      case 'pin_message'", "      case 'pin_message' as any")
    f = tmp_path / "h.ts"
    f.write_text(HARNESS.replace("__CASE__", case), encoding="utf-8")
    r = json.loads(subprocess.run([BUN, str(f)], capture_output=True, text=True, check=True).stdout)
    assert r["first"] == "pinned (id: 10)"
    assert r["second"] == "pinned (id: 11); unpinned previous (id: 10)"
    assert r["unpinLast"] == "unpinned (id: 11)"
    assert r["unpinNothing"].startswith("ERR pin_message: nothing to unpin")   # never a bare unpinChatMessage
    assert r["foreign"] == "ERR chat not allowed"
    assert r["stalePrev"].startswith("pinned (id: 12); previous (id: 404) not unpinned")
    assert r["calls"] == [
        ["pin", "42", 10, {"disable_notification": True}],
        ["unpin", "42", 10], ["pin", "42", 11, {"disable_notification": True}],
        ["unpin", "42", 11],
        ["pin", "42", 12, {"disable_notification": False}],
    ]
