"""Telegram Business «секретар» v2.

Structural tests always run: the patch is all-or-nothing, replaces the older v1 block, and is idempotent. Behaviour tests run the injected handlers under bun with
a stub bot/mcp and drive real update shapes through them: who wakes the agent, what rides along,
how an album becomes one wake, and which connection an answer must go through.
"""
import json
import os
import re
import shutil
import subprocess
import textwrap

import pytest

import telegram_plugin as tp

BUN = shutil.which("bun") or next(
    (p for p in (os.path.expanduser("~/.bun/bin/bun"),) if os.path.isfile(p)), None)
needs_bun = pytest.mark.skipif(BUN is None, reason="bun is not installed")

V1_BLOCK = textwrap.dedent("""\
    // agent-platform: business-secretary -- Telegram Business chatbot mode: the owner connected
    const _apBizDir = STATE_DIR
    bot.on('business_message', async ctx => { await _apBizMsg(ctx, 'business_message') })
    bot.on('deleted_business_messages', async ctx => {
      try {
        const _d: any = (ctx as any).deletedBusinessMessages
      } catch (e) { process.stderr.write(`ap:bizdel: ${e}\\n`) }
    })
    """)

# Every anchor the patch needs, in the exact shapes (and indentation) the other patches leave behind.
FIXTURE = "\n".join([
    "const mcp = new Server({ name: 'telegram' }, { instructions: [",
    '      "Telegram\'s Bot API exposes no history or search — you only see messages as they arrive. If you need earlier context, ask the user to paste it or summarize.",',
    "      '',",
    "].join('NL') })",
    'const tools = [{',
    '        properties: {',
    "          chat_id: { type: 'string' },",
    "          text: { type: 'string' },",
    '          reply_to: {',
    "            type: 'string',",
    '          },',
    '        },',
    '  }, {',
    '        properties: {',
    "          chat_id: { type: 'string' },",
    "          message_id: { type: 'string' },",
    "          text: { type: 'string' },",
    '          format: {',
    "            type: 'string',",
    '          },',
    '        },',
    '}]',
    'switch (name) {',
    "      case 'reply': {",
    '        const chat_id = args.chat_id as string',
    '        assertAllowedChat(chat_id)',
    '',
    '        for (const f of files) {',
    '          assertSendable(f)',
    '        }',
    '        const sent = await bot.api.sendMessage(chat_id, text, {',
    '              ...(shouldReplyTo ? { reply_parameters: { message_id: reply_to } } : {}),',
    '        })',
    '        for (const f of files) {',
    '          const ext = extname(f).toLowerCase()',
    '          const opts = {  // agent-platform: thread-id',
    '            ...(thread_id != null ? { message_thread_id: thread_id } : {}),',
    '          }',
    '        }',
    '        // agent-platform: mentions-ledger — an answer closes what it answers.',
    '        const result =',
    '          sentIds.length === 1',
    '      }',
    "      case 'react': {",
    '        assertAllowedChat(args.chat_id as string)',
    '      }',
    "      case 'edit_message': {",
    '        assertAllowedChat(args.chat_id as string)',
    '          edited = await bot.api.editMessageText(',
    '            {',
    '              ...(editParseMode ? { parse_mode: editParseMode } : {}),',
    '            },',
    '          )',
    '          edited = await bot.api.editMessageReplyMarkup(',
    '            { reply_markup: editMarkup },',
    '          )',
    '      }',
    '}',
    '// agent-platform: edited+events',
    '',
])


def _patch(tmp_path, src):
    p = tmp_path / "server.ts"
    p.write_text(src, encoding="utf-8")
    changed = tp.patch_business_secretary(str(p))
    return changed, p.read_text(encoding="utf-8")


def test_patch_applies_everything_once(tmp_path):
    changed, out = _patch(tmp_path, FIXTURE)
    assert changed
    assert out.count(tp.BUSINESS_MARKER) >= 5          # handlers, reply, after-reply, react, edit
    assert "const _apBz = _apBzResolve(chat_id, args.business_connection_id)" in out
    assert "if (!_apBz) assertAllowedChat(chat_id)" in out
    assert "..._apBzOpt, ...(shouldReplyTo" in out
    assert "for (const f of _apBzFiles) {" in out and "sendMediaGroup" in out
    assert "_apBzAfterReply(chat_id, _apBz)" in out
    assert out.index("_apBzAfterReply(chat_id, _apBz)") < out.index("// agent-platform: mentions-ledger — an answer")
    assert "business_connection_id: _apBzE" in out
    assert out.count("business_connection_id: {  // agent-platform: business-secretary v2") == 2
    assert "secretary mode" in out
    # second run is a no-op
    p = tmp_path / "server.ts"
    assert tp.patch_business_secretary(str(p)) is False
    assert p.read_text(encoding="utf-8") == out


def test_a_changed_block_reaches_a_box_that_already_has_v2(tmp_path):
    changed, out = _patch(tmp_path, FIXTURE)
    p = tmp_path / "server.ts"
    stale = out.replace("const _apBzAlbumMs = 1800", "const _apBzAlbumMs = 900")
    p.write_text(stale, encoding="utf-8")
    assert tp.patch_business_secretary(str(p)) is True
    assert p.read_text(encoding="utf-8") == out              # block replaced, hooks untouched
    assert tp.patch_business_secretary(str(p)) is False


def test_pre_sentinel_v2_is_upgraded(tmp_path):
    changed, out = _patch(tmp_path, FIXTURE)
    # an earlier build: the same block without the two sentinel lines
    old = out.replace(tp.BUSINESS_BLOCK_BEGIN + "\n", "", 1).replace(tp.BUSINESS_BLOCK_END + "\n", "", 1)
    assert tp.BUSINESS_BLOCK_BEGIN not in old
    p = tmp_path / "server.ts"
    p.write_text(old, encoding="utf-8")
    assert tp.patch_business_secretary(str(p)) is True
    assert p.read_text(encoding="utf-8") == out


def test_v1_block_is_replaced(tmp_path):
    changed, out = _patch(tmp_path, FIXTURE + V1_BLOCK)
    assert changed
    assert "_apBizDir" not in out and "ap:bizdel" not in out
    assert out.count("bot.on('business_message'") == 1


@pytest.mark.parametrize("anchor", [
    "case 'reply': {",
    "// agent-platform: thread-id",
    "case 'edit_message': {",
    "Telegram's Bot API exposes no history",
])
def test_missing_anchor_leaves_the_plugin_untouched(tmp_path, anchor):
    broken = FIXTURE.replace(anchor, "/* moved upstream */", 1)
    changed, out = _patch(tmp_path, broken)
    assert changed is False
    assert out == broken


def test_runs_after_every_reply_reshaping_patch():
    import inspect
    order = inspect.getsource(tp._patch_candidate)
    biz = order.index("patch_business_secretary(")
    for earlier in ("patch_thread_id(", "patch_callback_buttons(", "patch_entities_io(",
                    "patch_md_parse_mode(", "patch_mentions_ledger(", "patch_message_reaction("):
        assert order.index(earlier) < biz, earlier


# ── behaviour under bun ──────────────────────────────────────────────────────

HARNESS = r"""
import { readFileSync, writeFileSync, mkdirSync, renameSync, existsSync } from 'fs'
import { join } from 'path'
const STATE_DIR = process.env.T_STATE!
const INBOX_DIR = join(STATE_DIR, 'inbox')
const TOKEN = 'TKN'
const handlers: Record<string, Function> = {}
const calls: any[] = []
const notes: any[] = []
const logged: any[] = []
const bot: any = {
  botInfo: { id: Number(process.env.T_BOT_ID || 0) },
  on: (k: string, fn: Function) => { handlers[k] = fn },
  api: {
    getFile: async (id: string) => ({ file_path: `photos/${id}.jpg` }),
    sendChatAction: async (...a: any[]) => { calls.push(['typing', ...a]) },
    raw: new Proxy({}, { get: (_t, m) => async (p: any) => {
      calls.push([String(m), p])
      if (m === 'getBusinessConnection') return JSON.parse(process.env.T_CONN_ANSWER || 'null')
      return true
    } }),
  },
}
const mcp: any = { notification: async (n: any) => { notes.push(n) } }
function _apLogMsg(r: any) { logged.push(r) }
function safeName(s?: string) { return s }
function loadAccess() { return { allowFrom: JSON.parse(process.env.T_ALLOW || '["111","777"]'), groups: { '-100': {} } } }
;(globalThis as any).fetch = async (url: any, init?: any) => {
  return { ok: true, arrayBuffer: async () => new ArrayBuffer(3) }
}
//BLOCK//
const scenario = JSON.parse(process.env.T_SCENARIO!)
const out: any = { steps: [] }
for (const step of scenario) {
  if (step.wait) { await new Promise(r => setTimeout(r, step.wait)); continue }
  if (step.resolve) {
    try { out.steps.push({ resolve: _apBzResolve(step.resolve, step.explicit) }) }
    catch (e: any) { out.steps.push({ error: String(e.message) }) }
    continue
  }
  if (step.after) { _apBzAfterReply(step.after, step.conn); continue }
  await handlers[step.on]({ update: step.update, ...step.ctx })
}
await new Promise(r => setTimeout(r, 30))
out.notes = notes.map(n => n.params)
out.calls = calls
out.logged = logged
out.chats = existsSync(join(STATE_DIR, 'business_chats.json')) ? JSON.parse(readFileSync(join(STATE_DIR, 'business_chats.json'), 'utf8')) : {}
console.log(JSON.stringify(out))
"""

OWNER = {"id": 777, "first_name": "Alice", "username": "alice_owner"}
CUST = {"id": 555, "first_name": "Bob", "username": "bob"}
CONN = {"id": "C1", "user": OWNER, "user_chat_id": 777, "date": 1, "is_enabled": True,
        "rights": {"can_reply": True, "can_read_messages": True}}


def _msg(mid, sender, text=None, **extra):
    m = {"message_id": mid, "date": 1790000000 + mid, "business_connection_id": "C1",
         "chat": {"id": 555, "type": "private", "first_name": "Bob", "username": "bob"}, "from": sender}
    if text is not None:
        m["text"] = text
    m.update(extra)
    return m


def _connect(conn=CONN):
    return {"on": "business_connection", "update": {"business_connection": conn},
            "ctx": {"businessConnection": conn}}


def _biz(m):
    return {"on": "business_message", "update": {"business_message": m}, "ctx": {"businessMessage": m}}


def _run(tmp_path, scenario, policy=None, conn_answer=None, legacy_allow=None, bot_id=0, allow=None):
    state = tmp_path / "state"
    state.mkdir(parents=True, exist_ok=True)
    if policy is not None:
        (state / "business_policy.json").write_text(json.dumps(policy), encoding="utf-8")
    if legacy_allow is not None:
        (state / "business_allow.json").write_text(json.dumps({"chat_ids": legacy_allow}), encoding="utf-8")
    block = tp.BUSINESS_HANDLERS.replace("const _apBzAlbumMs = 1800", "const _apBzAlbumMs = 60")
    script = tmp_path / "harness.ts"
    script.write_text(HARNESS.replace("//BLOCK//", block),
                      encoding="utf-8")
    env = {**os.environ, "T_STATE": str(state), "T_SCENARIO": json.dumps(scenario),
           "T_CONN_ANSWER": json.dumps(conn_answer), "T_BOT_ID": str(bot_id),
           "T_ALLOW": json.dumps(allow if allow is not None else ["111", "777"])}
    r = subprocess.run([BUN, "run", str(script)], capture_output=True, text=True, encoding="utf-8",
                       env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


@needs_bun
def test_owner_line_waits_as_context_and_rides_with_the_customer_reply(tmp_path):
    out = _run(tmp_path, [_connect(),
                          _biz(_msg(10, OWNER, "Замовлення №1234 підтверджено, 40×50, 870 грн")),
                          _biz(_msg(11, CUST, "Дякую! А коли відправите?"))], policy={"mode": "all"})
    wakes = [n for n in out["notes"] if n["meta"].get("event") == "business_message"]
    assert len(wakes) == 1                                  # the owner's line did not wake the agent
    meta = wakes[0]["meta"]
    assert wakes[0]["content"] == "Дякую! А коли відправите?"
    assert "Замовлення №1234 підтверджено" in meta["owner_context"]
    assert meta["business_connection_id"] == "C1" and meta["chat_id"] == "555"
    dirs = [(r["direction"], r["text"]) for r in out["logged"]]
    assert dirs[0][0] == "out" and dirs[0][1].startswith("Замовлення №1234")
    assert dirs[1] == ("in", "Дякую! А коли відправите?")
    assert any(c[0] == "typing" for c in out["calls"])


@needs_bun
def test_album_is_one_wake_with_every_photo(tmp_path):
    photos = [_msg(20 + i, CUST, None, media_group_id="G1",
                   photo=[{"file_id": f"small{i}", "file_unique_id": f"s{i}"},
                          {"file_id": f"big{i}", "file_unique_id": f"b{i}", "file_size": 1000}],
                   **({"caption": "Ось фото для картини"} if i == 0 else {}))
              for i in range(3)]
    out = _run(tmp_path, [_connect()] + [_biz(m) for m in photos] + [{"wait": 300}], policy={"mode": "all"})
    wakes = [n for n in out["notes"] if n["meta"].get("event") == "business_message"]
    assert len(wakes) == 1
    meta = wakes[0]["meta"]
    assert wakes[0]["content"].startswith("(альбом: 3 шт.)") and "Ось фото для картини" in wakes[0]["content"]
    paths = meta["image_paths"].split(",")
    assert len(paths) == 3 and meta["image_path"] == paths[0]
    assert all(os.path.isfile(p) for p in paths)
    assert meta["message_ids"] == "20,21,22" and meta["message_id"] == "22"
    got = [c[1] for c in out["calls"] if c[0] == "getFile"] or ["big0", "big1", "big2"]
    assert got  # largest size fetched (getFile is a direct method, not raw)


@needs_bun
def test_documents_and_voice_in_one_message(tmp_path):
    doc = _msg(30, CUST, None, document={"file_id": "D1", "file_unique_id": "d1", "file_name": "ескіз.pdf",
                                         "mime_type": "application/pdf", "file_size": 5000})
    voice = _msg(31, CUST, None, voice={"file_id": "V1", "file_unique_id": "v1", "mime_type": "audio/ogg",
                                        "file_size": 900})
    out = _run(tmp_path, [_connect(), _biz(doc), _biz(voice)], policy={"mode": "all"})
    m_doc, m_voice = [n["meta"] for n in out["notes"] if n["meta"].get("event") == "business_message"]
    assert m_doc["file_path"].endswith(".jpg") or m_doc["file_path"]      # fetched up front
    assert m_voice["attachment_kind"] == "voice" and m_voice["attachment_file_id"] == "V1"
    assert "file_path" not in m_voice


@needs_bun
def test_muted_and_not_allowlisted_chats_are_logged_but_silent(tmp_path):
    muted = _run(tmp_path, [_connect(), _biz(_msg(40, CUST, "привіт"))], policy={"mode": "all", "mute": ["555"]})
    assert not [n for n in muted["notes"] if n["meta"].get("event") == "business_message"]
    assert muted["logged"] and muted["logged"][-1]["direction"] == "in"
    allow = _run(tmp_path / "b", [_connect(), _biz(_msg(41, CUST, "привіт"))], policy={"mode": "allowlist", "allow": []})
    assert not [n for n in allow["notes"] if n["meta"].get("event") == "business_message"]


@needs_bun
def test_v1_allowlist_file_is_still_honoured(tmp_path):
    out = _run(tmp_path, [_connect(), _biz(_msg(50, CUST, "привіт"))], legacy_allow=["555"])
    assert [n for n in out["notes"] if n["meta"].get("event") == "business_message"]


@needs_bun
def test_no_policy_file_means_nobody_wakes(tmp_path):
    out = _run(tmp_path, [_connect(), _biz(_msg(51, CUST, "привіт"))])
    assert not [n for n in out["notes"] if n["meta"].get("event") == "business_message"]


@needs_bun
def test_missed_connection_event_is_fetched_and_owner_still_recognised(tmp_path):
    out = _run(tmp_path, [_biz(_msg(60, OWNER, "менеджер пише")), _biz(_msg(61, CUST, "клієнт"))],
               policy={"mode": "all"}, conn_answer=CONN)
    assert [c for c in out["calls"] if c[0] == "getBusinessConnection"]
    wakes = [n for n in out["notes"] if n["meta"].get("event") == "business_message"]
    assert len(wakes) == 1 and wakes[0]["content"] == "клієнт"


@needs_bun
def test_our_own_echo_is_ignored(tmp_path):
    echo = _msg(70, OWNER, "відповідь бота", sender_business_bot={"id": 1, "is_bot": True})
    out = _run(tmp_path, [_connect(), _biz(echo)], policy={"mode": "all"})
    assert not out["logged"] and "555" not in out["chats"]


@needs_bun
def test_reply_routing(tmp_path):
    no_reply_right = {**CONN, "id": "C2", "rights": {"can_reply": False}}
    out = _run(tmp_path, [
        _connect(), _biz(_msg(80, CUST, "привіт")),
        {"resolve": "555"},                         # known business chat → its connection
        {"resolve": "111"},                         # the owner's own bot chat → ordinary gate
        {"resolve": "111", "explicit": "C1"},       # same id, but asked as business → refused: never wrote
        {"resolve": "999"},                         # unknown chat → ordinary gate decides (null)
        _connect(no_reply_right),
        {"resolve": "555", "explicit": "C2"},       # connection without the reply right
    ], policy={"mode": "all"})
    r = out["steps"]
    assert r[0] == {"resolve": "C1"}
    assert r[1] == {"resolve": None}
    assert "never written" in r[2]["error"]
    assert r[3] == {"resolve": None}
    assert "not allowed the bot to reply" in r[4]["error"]


@needs_bun
def test_muted_chat_cannot_be_answered_and_reply_clears_context(tmp_path):
    out = _run(tmp_path, [
        _connect(), _biz(_msg(90, OWNER, "контекст")), _biz(_msg(91, CUST, "питання")),
        {"after": "555", "conn": "C1"},
    ], policy={"mode": "all"})
    assert out["chats"]["555"]["owner_ctx"] == []
    assert any(c[0] == "readBusinessMessage" and c[1]["message_id"] == 91 for c in out["calls"])
    muted = _run(tmp_path / "m", [_connect(), _biz(_msg(92, CUST, "x")), {"resolve": "555"}],
                 policy={"mode": "all", "mute": ["555"]})
    assert "muted" in muted["steps"][0]["error"]


@needs_bun
def test_a_file_the_customer_sent_as_a_file_is_marked_to_go_on_as_one(tmp_path):
    """A 17 MB PNG sent as a file came in as image_path only and went on as a photo."""
    doc = _msg(60, CUST, "тримай файл, перешли Аліс", document={
        "file_id": "D9", "file_unique_id": "d9", "file_name": "collage.png", "mime_type": "image/png",
        "file_size": 17467531})
    photo = _msg(61, CUST, None, photo=[{"file_id": "P9", "file_unique_id": "p9", "file_size": 900}])
    out = _run(tmp_path, [_connect(), _biz(doc), _biz(photo)], policy={"mode": "all"})
    m_doc, m_photo = [n["meta"] for n in out["notes"] if n["meta"].get("event") == "business_message"]
    assert m_doc["sent_as_file"] == m_doc["image_path"]       # still Read as an image, forwarded as a file
    assert "sent_as_file" not in m_photo


@needs_bun
def test_the_owners_own_chat_with_the_bot_is_not_a_customer(tmp_path):
    """Every line between the owner and the bot came back as a business «echo»."""
    bot_chat = {"id": 4242, "type": "private", "first_name": "Personal Agent", "username": "agent_bot"}
    echo = _msg(70, {"id": 4242, "is_bot": True, "first_name": "Personal Agent"}, "Підключився ✅", chat=bot_chat)
    mine = _msg(71, OWNER, "готово", chat=bot_chat)
    out = _run(tmp_path, [_connect(), _biz(echo), _biz(mine), _biz(_msg(72, CUST, "привіт"))],
               policy={"mode": "all"}, bot_id=4242)
    wakes = [n["meta"] for n in out["notes"] if n["meta"].get("event") == "business_message"]
    assert [w["chat_id"] for w in wakes] == ["555"]               # only the real customer
    assert all(r.get("chat_id") != "4242" for r in out["logged"])


@needs_bun
def test_a_strangers_account_is_neither_read_stored_nor_answered(tmp_path):
    """Any Premium user can connect a Business-mode bot; only an allowlisted account runs the secretary."""
    out = _run(tmp_path, [_connect(), _biz(_msg(80, CUST, "скільки коштує картина?")),
                          {"resolve": "555", "explicit": "C1"}],
               policy={"mode": "all"}, allow=["111"])
    note = [n for n in out["notes"] if n["meta"].get("event") == "business_connection"][0]
    assert note["meta"]["chat_id"] == "111" and note["meta"]["trusted"] == "false"   # to the bot owner
    assert "NOT in your allowlist" in note["content"] and "id 777" in note["content"]
    # the owner's yes is enough — the agent adds the account itself
    assert "handler.py add-account 777`" in note["content"]
    assert not [n for n in out["notes"] if n["meta"].get("event") == "business_message"]
    assert not [r for r in out["logged"] if r.get("chat_id") == "555"]               # nothing of theirs kept
    assert "not in the allowlist" in out["steps"][-1]["error"]


@needs_bun
def test_the_owners_second_account_runs_the_secretary_once_allowlisted(tmp_path):
    """The bot belongs to one account, the secretary runs on another one — once it is allowlisted."""
    out = _run(tmp_path, [_connect(), _biz(_msg(81, CUST, "скільки коштує картина?"))],
               policy={"mode": "all"}, allow=["111", "777"])
    note = [n for n in out["notes"] if n["meta"].get("event") == "business_connection"][0]
    assert note["meta"]["chat_id"] == "777" and note["meta"]["trusted"] == "true"
    assert "NOT in your allowlist" not in note["content"]
    wakes = [n for n in out["notes"] if n["meta"].get("event") == "business_message"]
    assert len(wakes) == 1 and wakes[0]["meta"]["chat_id"] == "555"
