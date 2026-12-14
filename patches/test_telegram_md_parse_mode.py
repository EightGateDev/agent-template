"""format:'markdownv2' replies lost their bold.

The agent switched the reply tool to format='markdownv2': _italic_ rendered, *bold* came out as
plain text. strip-markdown runs every outbound text through _apStripMd, which turns *x* into x,
and entities-io kept that on the reply send line for every text sent without entities, MarkdownV2
included. Telegram received the bold with its asterisks already gone.

The fixture is the official plugin (0.0.7) trimmed to what the patch chain anchors on. The real
patch functions run on it: the whole chain as a new box gets it, and the chain as it stood before
this fix, which is what live boxes run. The JS tests execute the patched helpers and the patched
send expression under bun (JavaScriptCore, as on the boxes), or node when bun is missing; without
either they are skipped, the structural tests always run.

Every text here is synthetic: this file ships with the archive.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("tg_md_parse_mode", os.path.join(_HERE, "telegram_plugin.py"))
tg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tg)

BUN = shutil.which("bun") or next(
    (p for p in (os.path.expanduser("~/.bun/bin/bun"),) if os.path.isfile(p)), None)
NODE = shutil.which("node")
needs_js = pytest.mark.skipif(BUN is None and NODE is None, reason="neither bun nor node is installed")


@pytest.fixture(autouse=True)
def _no_md_bold(monkeypatch):
    """md-bold rewrites this send line again after md-parse-mode; its own tests are in test_telegram_md_bold."""
    monkeypatch.setattr(tg, "patch_md_bold", lambda path: False)

V2 = "MarkdownV2"
ENTITIES = [{"type": "bold", "offset": 0, "length": 2}]

# The reply send line as an already patched plugin has it (cache/0.0.7/server.ts).
LIVE_SEND_LINE = ("            const sent = await bot.api.sendMessage(chat_id, (entities && chunks.length === 1 ? "
                  "chunks[i] : _apStripMd(chunks[i])), {  // agent-platform: entities-io")
FIXED_SEND_LINE = ("            const sent = await bot.api.sendMessage(chat_id, (entities && chunks.length === 1 ? "
                   "chunks[i] : parseMode ? _apMdV2(chunks[i]) : _apStripMd(chunks[i])), {  // agent-platform: entities-io")

# Upstream shapes (telegram 0.0.7): the reply and edit_message tools verbatim, handleInbound around
# the gate and the meta object, the bot init. Enough for the whole chain and for main()'s checks.
FIXTURE = r"""
const STATE_DIR = process.env.TELEGRAM_STATE_DIR ?? join(homedir(), '.claude', 'channels', 'telegram')
const TOKEN = process.env.TELEGRAM_BOT_TOKEN
const PID_FILE = join(STATE_DIR, 'bot.pid')

const bot = new Bot(TOKEN)
let botUsername = ''

function gate(ctx: Context): GateResult {
  const access = loadAccess()
  if (access.dmPolicy === 'disabled') return { action: 'drop' }
  return { action: 'deliver', access }
}

const mcp = new Server(
  { name: 'telegram', version: '1.0.0' },
  {
    capabilities: { tools: {}, experimental: { 'claude/channel': {} } },
    instructions: [
      'Messages from Telegram arrive as <channel source="telegram" chat_id="..." message_id="..." user="..." ts="...">. If the tag has attachment_file_id, call download_attachment with that file_id to fetch the file, then Read the returned path. Reply with the reply tool — pass chat_id back. Use reply_to (set to a message_id) only when replying to an earlier message; the latest message doesn\'t need a quote-reply, omit reply_to for normal responses.',
    ].join('\n'),
  },
)

mcp.setRequestHandler(ListToolsRequestSchema, async () => ({
  tools: [
    {
      name: 'reply',
      description:
        'Reply on Telegram. Pass chat_id from the inbound message. Optionally pass reply_to (message_id) for threading, and files (absolute paths) to attach images or documents.',
      inputSchema: {
        type: 'object',
        properties: {
          chat_id: { type: 'string' },
          text: { type: 'string' },
          reply_to: {
            type: 'string',
            description: 'Message ID to thread under. Use message_id from the inbound <channel> block.',
          },
          files: {
            type: 'array',
            items: { type: 'string' },
            description: 'Absolute file paths to attach. Images send as photos (inline preview); other types as documents. Max 50MB each.',
          },
          format: {
            type: 'string',
            enum: ['text', 'markdownv2'],
            description: "Rendering mode. 'markdownv2' enables Telegram formatting (bold, italic, code, links). Caller must escape special chars per MarkdownV2 rules. Default: 'text' (plain, no escaping needed).",
          },
        },
        required: ['chat_id', 'text'],
      },
    },
    {
      name: 'edit_message',
      description: 'Edit a message the bot previously sent. Useful for interim progress updates. Edits don\'t trigger push notifications — send a new reply when a long task completes so the user\'s device pings.',
      inputSchema: {
        type: 'object',
        properties: {
          chat_id: { type: 'string' },
          message_id: { type: 'string' },
          text: { type: 'string' },
          format: {
            type: 'string',
            enum: ['text', 'markdownv2'],
            description: "Rendering mode. 'markdownv2' enables Telegram formatting (bold, italic, code, links). Caller must escape special chars per MarkdownV2 rules. Default: 'text' (plain, no escaping needed).",
          },
        },
        required: ['chat_id', 'message_id', 'text'],
      },
    },
  ],
}))

mcp.setRequestHandler(CallToolRequestSchema, async req => {
  const args = (req.params.arguments ?? {}) as Record<string, unknown>
  try {
    switch (req.params.name) {
      case 'reply': {
        const chat_id = args.chat_id as string
        const text = args.text as string
        const reply_to = args.reply_to != null ? Number(args.reply_to) : undefined
        const files = (args.files as string[] | undefined) ?? []
        const format = (args.format as string | undefined) ?? 'text'
        const parseMode = format === 'markdownv2' ? 'MarkdownV2' as const : undefined

        assertAllowedChat(chat_id)

        for (const f of files) {
          assertSendable(f)
          const st = statSync(f)
          if (st.size > MAX_ATTACHMENT_BYTES) {
            throw new Error(`file too large: ${f} (${(st.size / 1024 / 1024).toFixed(1)}MB, max 50MB)`)
          }
        }

        const access = loadAccess()
        const limit = Math.max(1, Math.min(access.textChunkLimit ?? MAX_CHUNK_LIMIT, MAX_CHUNK_LIMIT))
        const mode = access.chunkMode ?? 'length'
        const replyMode = access.replyToMode ?? 'first'
        const chunks = chunk(text, limit, mode)
        const sentIds: number[] = []

        try {
          for (let i = 0; i < chunks.length; i++) {
            const shouldReplyTo =
              reply_to != null &&
              replyMode !== 'off' &&
              (replyMode === 'all' || i === 0)
            const sent = await bot.api.sendMessage(chat_id, chunks[i], {
              ...(shouldReplyTo ? { reply_parameters: { message_id: reply_to } } : {}),
              ...(parseMode ? { parse_mode: parseMode } : {}),
            })
            sentIds.push(sent.message_id)
          }
        } catch (err) {
          const msg = err instanceof Error ? err.message : String(err)
          throw new Error(
            `reply failed after ${sentIds.length} of ${chunks.length} chunk(s) sent: ${msg}`,
          )
        }

        // Files go as separate messages (Telegram doesn't mix text+file in one
        // sendMessage call). Thread under reply_to if present.
        for (const f of files) {
          const ext = extname(f).toLowerCase()
          const input = new InputFile(f)
          const opts = reply_to != null && replyMode !== 'off'
            ? { reply_parameters: { message_id: reply_to } }
            : undefined
          if (PHOTO_EXTS.has(ext)) {
            const sent = await bot.api.sendPhoto(chat_id, input, opts)
            sentIds.push(sent.message_id)
          } else {
            const sent = await bot.api.sendDocument(chat_id, input, opts)
            sentIds.push(sent.message_id)
          }
        }

        const result =
          sentIds.length === 1
            ? `sent (id: ${sentIds[0]})`
            : `sent ${sentIds.length} parts (ids: ${sentIds.join(', ')})`
        return { content: [{ type: 'text', text: result }] }
      }
      case 'edit_message': {
        assertAllowedChat(args.chat_id as string)
        const editFormat = (args.format as string | undefined) ?? 'text'
        const editParseMode = editFormat === 'markdownv2' ? 'MarkdownV2' as const : undefined
        const edited = await bot.api.editMessageText(
          args.chat_id as string,
          Number(args.message_id),
          args.text as string,
          ...(editParseMode ? [{ parse_mode: editParseMode }] : []),
        )
        const id = typeof edited === 'object' ? edited.message_id : args.message_id
        return { content: [{ type: 'text', text: `edited (id: ${id})` }] }
      }
      default:
        return {
          content: [{ type: 'text', text: `unknown tool: ${req.params.name}` }],
          isError: true,
        }
    }
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err)
    return {
      content: [{ type: 'text', text: `${req.params.name} failed: ${msg}` }],
      isError: true,
    }
  }
})

async function handleInbound(
  ctx: Context,
  text: string,
  downloadImage: (() => Promise<string | undefined>) | undefined,
  attachment?: AttachmentMeta,
): Promise<void> {
  const result = gate(ctx)

  if (result.action === 'drop') return

  const access = result.access
  const from = ctx.from!
  const chat_id = String(ctx.chat!.id)
  const msgId = ctx.message?.message_id

  const imagePath = downloadImage ? await downloadImage() : undefined

  mcp.notification({
    method: 'notifications/claude/channel',
    params: {
      content: text,
      meta: {
        chat_id,
        ...(msgId != null ? { message_id: String(msgId) } : {}),
        user: from.username ?? String(from.id),
        user_id: String(from.id),
        ts: new Date((ctx.message?.date ?? 0) * 1000).toISOString(),
        ...(imagePath ? { image_path: imagePath } : {}),
        ...(attachment ? {
          attachment_kind: attachment.kind,
          attachment_file_id: attachment.file_id,
          ...(attachment.name ? { attachment_name: attachment.name } : {}),
        } : {}),
      },
    },
  }).catch(err => {
    process.stderr.write(`telegram channel: failed to deliver inbound to Claude: ${err}\n`)
  })
}
"""


def _write(d, src=FIXTURE):
    d.mkdir(parents=True, exist_ok=True)
    p = d / "server.ts"
    p.write_text(src, encoding="utf-8")
    return p


def _fresh(d):
    """A new box: the whole chain on the pristine plugin, this step included."""
    p = _write(d)
    tg._patch_candidate(str(p), str(d))
    return p


def _live(d, monkeypatch):
    """A box patched before this fix: the same chain without the new step."""
    p = _write(d)
    with monkeypatch.context() as m:
        m.setattr(tg, "patch_md_parse_mode", lambda path: False)
        tg._patch_candidate(str(p), str(d))
    return p


def _send_line(src):
    (line,) = [l for l in src.splitlines() if "const sent = await bot.api.sendMessage(chat_id, " in l]
    return line


# -- JS: the patched code, executed -------------------------------------------

def _fn(src, name):
    """A helper as it sits in server.ts: its `function` line down to the closing brace at column 0."""
    m = re.search(r"^function " + name + r"\(.*?^\}$", src, re.S | re.M)
    assert m, f"{name} not found"
    return m.group(0)


def _send_expr(src):
    """The text argument of the reply tool's sendMessage, exactly as patched."""
    return re.search(r"sendMessage\(chat_id, (.+), \{  //", _send_line(src)).group(1)


def _run_js(tmp_path, code):
    """bun runs the TypeScript as the boxes do; node gets the two signatures without annotations."""
    if BUN:
        p, cmd = tmp_path / "drive.ts", [BUN, "run"]
    else:
        p, cmd = tmp_path / "drive.mjs", [NODE]
        code = re.sub(r"\((\w+): string\): string", r"(\1)", code)
    p.write_text(code, encoding="utf-8")
    r = subprocess.run(cmd + [str(p)], capture_output=True, text=True, encoding="utf-8",
                       timeout=90, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def _send_both(tmp_path, monkeypatch, cases):
    """What sendMessage receives before the fix (live boxes) and after it, per case:
    [[before, after], ...]. A case is (text, parse_mode or None, entities or None, chunk count);
    every chunk carries the same text and the first one is sent."""
    old = _live(tmp_path / "live", monkeypatch).read_text(encoding="utf-8")
    new = _fresh(tmp_path / "fresh").read_text(encoding="utf-8")
    assert _fn(old, "_apStripMd") == _fn(new, "_apStripMd")
    code = "\n".join([
        _fn(new, "_apStripMd"),
        _fn(new, "_apMdV2"),
        "function _before(chunks, i, parseMode, entities) { return " + _send_expr(old) + " }",
        "function _after(chunks, i, parseMode, entities) { return " + _send_expr(new) + " }",
        "const _cases = " + json.dumps(cases, ensure_ascii=False),
        "console.log(JSON.stringify(_cases.map(([t, pm, ent, n]) => {",
        "  const c = Array(n).fill(t)",
        "  return [_before(c, 0, pm, ent), _after(c, 0, pm, ent)]",
        "})))",
    ])
    return _run_js(tmp_path, code)


@needs_js
def test_markdownv2_keeps_its_bold_and_plain_text_is_stripped_as_before(tmp_path, monkeypatch):
    out = _send_both(tmp_path, monkeypatch, [
        ("*жирний* і _курсив_", V2, None, 1),
        ("**жирний**", V2, None, 1),
        ("\\*не жирний\\*", V2, None, 1),
        ("**x**", None, None, 1),
    ])
    before, after = zip(*out)
    assert list(after) == ["*жирний* і _курсив_", "*жирний*", "\\*не жирний\\*", "x"]
    # the symptom on the line patched boxes run: the italic survives, the bold does not, and
    # _apStripMd even pairs the escaped asterisks, leaving stray backslashes behind.
    assert list(before) == ["жирний і _курсив_", "жирний", "\\не жирний\\", "x"]


# (what the model writes with format='markdownv2', what Telegram must get; None = the same text)
MARKDOWNV2 = [
    # MarkdownV2 as Telegram documents it goes through untouched
    ("__підкреслений__, ~закреслений~, ||спойлер|| і [посилання](https://example.com)", None),
    ("*жирний _і курсив_ разом*", None),
    ("Ціна 10\\.00 грн\\! \\# не заголовок, \\*\\*не жирний\\*\\*", None),
    ("`a**b**c` і ```python\n# коментар\nx = 2**10 + 3**2\n```", None),
    ("***жирний курсив***", None),
    ("*жирний***звичайний**", None),  # ** is MarkdownV2's empty-bold separator; here it forms a *** run
    ("** з пробілами **", None),
    ("**>згорнута цитата**", None),
    # the model's CommonMark habits
    ("**Увага\\!** ціна 10\\.00", "*Увага\\!* ціна 10\\.00"),
    ("**перший** і **другий**", "*перший* і *другий*"),
    ("**Команда `ls -la`**", "*Команда `ls -la`*"),
    ("**2 \\* 3 \\= 6**", "*2 \\* 3 \\= 6*"),
    # an escaped * is never half of a ** delimiter, even right next to one
    ("Ціна 100 грн\\***зі знижкою**", "Ціна 100 грн\\**зі знижкою*"),
    # a bare # is reserved in MarkdownV2: dropped as _apStripMd dropped it, or the reply would 400
    ("# Заголовок\n**Пункт:** текст", "Заголовок\n*Пункт:* текст"),
]


@needs_js
def test_markdownv2_is_left_alone_and_only_commonmark_habits_are_rewritten(tmp_path, monkeypatch):
    out = _send_both(tmp_path, monkeypatch, [(t, V2, None, 1) for t, _ in MARKDOWNV2])
    assert [after for _, after in out] == [want or t for t, want in MARKDOWNV2]


@needs_js
def test_plain_text_and_the_entities_branch_are_exactly_as_before(tmp_path, monkeypatch):
    texts = ("**жирний** і *курсив*", "# Заголовок\n__текст__", "\\*екранований\\*", "`код` **x**")
    paths = ((None, None, 1), (None, None, 2), (None, ENTITIES, 1), (None, ENTITIES, 2), (V2, ENTITIES, 1))
    out = _send_both(tmp_path, monkeypatch, [(t, pm, ent, n) for t in texts for pm, ent, n in paths])
    assert all(before == after for before, after in out), out
    # and "before" is not a no-op: plain text is still stripped, the entities branch still raw
    assert out[0] == ["жирний і курсив", "жирний і курсив"]
    assert out[2] == ["**жирний** і *курсив*", "**жирний** і *курсив*"]


# -- the patch, structure -----------------------------------------------------

def test_live_boxes_run_the_line_this_step_rewrites(tmp_path, monkeypatch):
    """The chain before this fix yields that line verbatim: strip-md and entities-io markers
    in place, no md-parse-mode."""
    src = _live(tmp_path, monkeypatch).read_text(encoding="utf-8")
    assert _send_line(src) == LIVE_SEND_LINE
    assert tg.STRIP_MD_MARKER in src and tg.ENTITIES_IO_MARKER in src
    assert tg.MD_PARSE_MODE_MARKER not in src


def test_a_new_box_gets_it_from_the_whole_chain(tmp_path):
    src = _fresh(tmp_path).read_text(encoding="utf-8")
    assert _send_line(src) == FIXED_SEND_LINE
    assert src.count("function _apMdV2(") == 1 and src.count(tg.MD_PARSE_MODE_MARKER) == 1
    # next to _apStripMd, before the bot is created
    assert (src.index("function _apStripMd(") < src.index("function _apMdV2(")
            < src.index("const bot = new Bot(TOKEN)"))


def test_a_live_box_is_upgraded_in_place_to_what_a_new_box_gets(tmp_path, monkeypatch):
    live = _live(tmp_path / "live", monkeypatch)
    assert tg.patch_md_parse_mode(str(live)) is True
    fresh = _fresh(tmp_path / "fresh")
    assert live.read_text(encoding="utf-8") == fresh.read_text(encoding="utf-8")


def test_running_it_again_changes_nothing(tmp_path):
    p = _fresh(tmp_path)
    first = p.read_text(encoding="utf-8")
    assert tg.patch_md_parse_mode(str(p)) is False
    tg._patch_candidate(str(p), str(tmp_path))
    assert p.read_text(encoding="utf-8") == first


def test_it_changes_the_helper_and_the_send_line_and_nothing_else(tmp_path, monkeypatch):
    """edit_message never went through _apStripMd, so it keeps its text as is."""
    p = _live(tmp_path, monkeypatch)
    before = p.read_text(encoding="utf-8")
    tg.patch_md_parse_mode(str(p))
    after = p.read_text(encoding="utf-8")
    assert after.replace(tg.MD_V2_FUNC, "", 1).replace(
        tg.MD_PARSE_MODE_SEND_NEW, tg.MD_PARSE_MODE_SEND_OLD, 1) == before
    edit = after[after.index("case 'edit_message': {"):after.index("default:")]
    assert "_apStripMd" not in edit and "_apMdV2" not in edit


def test_without_the_entities_io_line_it_warns_and_writes_nothing(tmp_path, capsys):
    """A server.ts where entities-io never ran: its send line is not there to rewrite."""
    p = _write(tmp_path)
    assert tg.patch_strip_markdown(str(p)) is True
    before = p.read_text(encoding="utf-8")
    assert tg.patch_md_parse_mode(str(p)) is False
    assert p.read_text(encoding="utf-8") == before
    assert "WARNING: md-parse-mode" in capsys.readouterr().err


def test_without_a_place_for_the_helper_the_call_is_not_written_either(tmp_path, monkeypatch, capsys):
    p = _live(tmp_path, monkeypatch)
    before = p.read_text(encoding="utf-8").replace("const bot = new Bot(TOKEN)", "const bot = makeBot()")
    p.write_text(before, encoding="utf-8")
    capsys.readouterr()
    assert tg.patch_md_parse_mode(str(p)) is False
    assert p.read_text(encoding="utf-8") == before
    assert "WARNING: md-parse-mode" in capsys.readouterr().err


def _main_on_fixture(tmp_path, monkeypatch):
    p = _write(tmp_path)
    monkeypatch.setattr(tg, "ensure_access_json", lambda: None)
    monkeypatch.setattr(tg.glob, "glob", lambda *a, **k: [str(p)])
    tg.main()
    return p.read_text(encoding="utf-8")


def test_main_ships_it(tmp_path, monkeypatch):
    src = _main_on_fixture(tmp_path, monkeypatch)
    assert _send_line(src) == FIXED_SEND_LINE
    assert "function _apMdV2(" in src


def test_main_never_ships_the_call_without_its_helper(tmp_path, monkeypatch):
    """start.sh loops without starting the agent on ANY patcher failure, so a broken set is
    taken back to the old send line rather than raised: better bold lost again than every
    markdownv2 reply failing on a ReferenceError."""
    def call_only(path):
        with open(path, encoding="utf-8") as f:
            s = f.read()
        with open(path, "w", encoding="utf-8") as f:
            f.write(s.replace(tg.MD_PARSE_MODE_SEND_OLD, tg.MD_PARSE_MODE_SEND_NEW, 1))
        return True
    monkeypatch.setattr(tg, "patch_md_parse_mode", call_only)
    src = _main_on_fixture(tmp_path, monkeypatch)
    assert "_apMdV2" not in src
    assert _send_line(src) == LIVE_SEND_LINE           # the rest of the patch set still shipped


def test_validation_rejects_the_call_without_its_helper():
    with pytest.raises(ValueError, match="md-parse-mode"):
        tg.validate_md_parse_mode(tg.MD_PARSE_MODE_SEND_NEW)
    tg.validate_md_parse_mode(tg.MD_V2_FUNC + tg.MD_PARSE_MODE_SEND_NEW)
    tg.validate_md_parse_mode(tg.MD_PARSE_MODE_SEND_OLD)


def test_the_helper_regex_has_no_lookbehind():
    """Kept to what every JavaScriptCore build bun ships can parse."""
    (regex,) = re.findall(r"^    (/.+/gm),$", tg.MD_V2_FUNC, re.M)
    assert "(?<" not in regex


def test_the_inserted_code_has_no_template_placeholders():
    """render_tree() substitutes double-brace UPPER_CASE placeholders in every template file,
    this one included (services/builder-worker/builder/template_renderer.py: PLACEHOLDER_RE)."""
    for block in (tg.MD_V2_FUNC, tg.MD_PARSE_MODE_SEND_NEW):
        assert re.search(r"\{\{[A-Z_]+\}\}", block) is None
