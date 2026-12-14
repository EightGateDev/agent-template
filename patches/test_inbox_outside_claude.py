"""Telegram downloads go to $HOME/inbox/telegram, not ~/.claude/channels/telegram/inbox ..

A Read of any file under ~/.claude made Claude Code re-attach .claude/CLAUDE.md with every @-import as
nested memory (hundreds of K tokens per reload). Every text here is synthetic.
"""
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("tg_inbox_outside", os.path.join(_HERE, "telegram_plugin.py"))
tg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tg)

SERVER = (
    "import { homedir } from 'os'\n"
    "const STATE_DIR = process.env.TELEGRAM_STATE_DIR\n"
    "  ?? join(process.env.CLAUDE_CONFIG_DIR ?? join(homedir(), '.claude'), 'channels', 'telegram')\n"
    "const INBOX_DIR = join(STATE_DIR, 'inbox')\n"
    "const p = join(INBOX_DIR, 'x.jpg')\n"
)


def _write(tmp_path, text):
    p = tmp_path / "server.ts"
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_inbox_moves_outside_dot_claude_once(tmp_path):
    path = _write(tmp_path, SERVER)
    assert tg.patch_inbox_outside_claude(path) is True
    src = open(path, encoding="utf-8").read()
    assert "join(homedir(), 'inbox', 'telegram')" in src
    assert "process.env.TELEGRAM_INBOX_DIR" in src
    assert "const INBOX_DIR = join(STATE_DIR, 'inbox')" not in src
    assert tg.patch_inbox_outside_claude(path) is False          # idempotent
    assert open(path, encoding="utf-8").read() == src


def test_unknown_plugin_shape_is_left_alone(tmp_path):
    shape = SERVER.replace("const INBOX_DIR = join(STATE_DIR, 'inbox')", "const INBOX_DIR = somewhereElse()")
    path = _write(tmp_path, shape)
    assert tg.patch_inbox_outside_claude(path) is False
    assert open(path, encoding="utf-8").read() == shape
