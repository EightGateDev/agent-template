"""Permission prompt: the owner got a bare «🔐 Permission: Bash» with the command hidden
behind «See more», denied a harmless scratchpad cleanup and filed a bug. The prompt now carries the
kind of action, why, and the command itself, with Ukrainian buttons.
"""
import telegram_plugin as tp

FIXTURE = "\n".join([
    "// Stores full permission details for \"See more\" expansion keyed by request_id.",
    "const pendingPermissions = new Map()",
    "  async ({ params }) => {",
    "    const { request_id, tool_name, description, input_preview } = params",
    tp._PERM_SEND_OLD,
    "  },",
    "  if (behavior === 'more') {",
    tp._PERM_MORE_OLD,
    "  }",
    tp._PERM_LABEL_OLD,
    "",
])


def run(tmp_path, src=FIXTURE):
    p = tmp_path / "server.ts"
    p.write_text(src, encoding="utf-8")
    changed = tp.patch_permission_prompt(str(p))
    return changed, p.read_text(encoding="utf-8")


def test_prompt_shows_the_action_and_ukrainian_buttons(tmp_path):
    changed, out = run(tmp_path)
    assert changed
    assert "🔐 Permission: ${tool_name}" not in out and "See more'" not in out
    assert out.count("_apPermText(tool_name, description, input_preview)") == 2
    assert out.index("function _apPermText(") < out.index("const pendingPermissions")
    assert "'✅ Дозволити', `perm:allow:${request_id}`" in out
    assert "'❌ Відхилити', `perm:deny:${request_id}`" in out
    assert "'✅ Дозволено' : '❌ Відхилено'" in out
    assert "input.command" in out


def test_idempotent(tmp_path):
    _, once = run(tmp_path)
    changed, twice = run(tmp_path, once)
    assert not changed and twice == once


def test_missing_send_anchor_changes_nothing(tmp_path):
    src = FIXTURE.replace(tp._PERM_SEND_OLD, "    const text = 'x'")
    changed, out = run(tmp_path, src)
    assert not changed and out == src
