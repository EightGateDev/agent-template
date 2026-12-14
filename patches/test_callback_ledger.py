"""Callback ledger: кожен тап, який плагін передає агенту, ще й пишеться в
messages.db. Апрув чернетки чи FAQ приймається лише за цим рядком — подію в сесії міг би вдавати текст клієнта.
"""
import telegram_plugin as tp

FIXTURE = "\n".join([
    "const _apDb = new Database(_apMsgDbPath)",
    "function _apLogMsg(r:{chat_id:string}):void{",
    "}",
    "bot.on('callback_query:data', async ctx => {",
    "  const data = ctx.callbackQuery.data",
    "  if (!m) {",
    "    // agent-platform: callback-buttons — forward non-permission button taps to the agent",
    "    try {",
    "      const _cbFrom = ctx.from",
    "      if (!_cbOk) { await ctx.answerCallbackQuery().catch(() => {}); return }",
    "      const _cbMsg = ctx.callbackQuery.message",
    "      void mcp.notification({ method: 'notifications/claude/channel', params: {} }).catch(() => {})",
    "    } catch (e) { process.stderr.write(`ap:callback: ${e}\\n`) }",
    "    return",
    "  }",
    "})",
    "",
])


def run(tmp_path, src=FIXTURE):
    p = tmp_path / "server.ts"
    p.write_text(src, encoding="utf-8")
    changed = tp.patch_callback_ledger(str(p))
    return changed, p.read_text(encoding="utf-8")


def test_table_is_created_before_the_logger_and_tap_is_recorded_after_auth(tmp_path):
    changed, out = run(tmp_path)
    assert changed
    assert out.index("CREATE TABLE IF NOT EXISTS callbacks") < out.index("function _apLogMsg(")
    tap = out.index("_apCbAdd.run(")
    assert out.index("if (!_cbOk)") < out.index("const _cbMsg = ctx.callbackQuery.message") < tap
    assert tap < out.index("void mcp.notification(")
    assert "String(ctx.callbackQuery.id)" in out and "String(data ?? '')" in out


def test_idempotent(tmp_path):
    _, once = run(tmp_path)
    changed, twice = run(tmp_path, once)
    assert not changed and twice == once


def test_missing_anchor_changes_nothing(tmp_path):
    src = FIXTURE.replace("      const _cbMsg = ctx.callbackQuery.message\n", "")
    changed, out = run(tmp_path, src)
    assert not changed and out == src
