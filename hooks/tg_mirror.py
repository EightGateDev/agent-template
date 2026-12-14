#!/usr/bin/env python3
"""Record an outbound Telegram message that did NOT leave through the plugin's `reply` tool.

Delivery ground truth on this platform is an `out` row in
`~/.claude/channels/telegram/messages.db`. Everything downstream reads that table and nothing
else: the unanswered-message sweep (scripts/reply_debt.py) nudges an agent whose last row in a
chat is inbound. A message the agent really sent but never recorded is, to all of them, a
message that was never sent — the chat shows as waiting and the sweep nudges for an answer
already given.

The plugin writes the row from inside its own send path, so anything that reaches Telegram
another way has to record itself. `tg_voice_output` and `tg_file_out` each carry their own copy
of this for sendVoice/sendPhoto. This is the same job as a standalone unit, for the two cases
those skills don't cover:

  • the escape hatch in `outbound_guard.py` — a raw Bot API call the agent had a real
    reason to make (inline keyboards, a method the plugin has no tool for);
  • backfilling a send that already happened unrecorded.

Usage:
    python3 hooks/tg_mirror.py --chat <chat_id> --message-id <id> --text "Hello …"
    python3 hooks/tg_mirror.py --chat <chat_id> --message-id <id> --text-file /tmp/sent.md
    ... | python3 hooks/tg_mirror.py --chat <chat_id> --text -

Idempotent when `--message-id` is given: a second run for the same (chat, message_id)
records nothing and reports `duplicate`. Without one there is nothing to match on, so a
repeat run WILL write a second row.
"""
import argparse
import json
import os
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

TELEGRAM_API = "https://api.telegram.org/bot{}"


def messages_db() -> Path:
    """Where the telegram plugin keeps its message log.

    $HOME first, expanduser second: on Windows expanduser ignores HOME and answers
    USERPROFILE, so a test would write into the developer's profile instead of the
    agent's. On the fleet the two agree and this is a no-op.
    """
    home = os.environ.get("HOME") or os.path.expanduser("~")
    return Path(home) / ".claude" / "channels" / "telegram" / "messages.db"


def bot_username() -> str:
    """The `username` column the plugin writes on outbound rows. Falls back to 'bot'."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        return "bot"
    try:
        with urllib.request.urlopen(TELEGRAM_API.format(token) + "/getMe", timeout=5) as r:
            return json.loads(r.read()).get("result", {}).get("username") or "bot"
    except Exception:
        return "bot"


def _ensure_table(con) -> None:
    """Same DDL the plugin runs at boot — so a mirror written before the plugin's first
    start lands in the table the plugin will then reuse, not a differently-shaped one."""
    con.execute("""CREATE TABLE IF NOT EXISTS messages (
      id INTEGER PRIMARY KEY AUTOINCREMENT,
      chat_id TEXT NOT NULL, user_id TEXT, username TEXT,
      direction TEXT DEFAULT 'in', text TEXT, ts INTEGER NOT NULL, message_id INTEGER
    )""")


def record_outbound(chat_id, text, message_id=None, username=None, ts_ms=None) -> dict:
    """Write the `out` row to the local messages.db. Returns what landed."""
    out = {"sqlite": False, "duplicate": False, "errors": []}
    chat_id = str(chat_id)
    mid = int(message_id) if str(message_id or "").strip().lstrip("-").isdigit() else None
    ts_ms = int(ts_ms or time.time() * 1000)
    username = username or bot_username()

    try:
        db = messages_db()
        db.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(str(db), timeout=5)
        _ensure_table(con)
        if mid is not None:
            hit = con.execute(
                "SELECT 1 FROM messages WHERE chat_id=? AND message_id=? AND direction='out'",
                (chat_id, mid)).fetchone()
            if hit:
                con.close()
                out["duplicate"] = True
                return out
        con.execute(
            "INSERT INTO messages (chat_id,user_id,username,direction,text,ts,message_id) "
            "VALUES (?,?,?,?,?,?,?)",
            (chat_id, "", username, "out", text, ts_ms, mid))
        con.commit()
        con.close()
        out["sqlite"] = True
    except Exception as e:
        out["errors"].append(f"sqlite: {e}")

    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Record an out-of-band outbound Telegram message.")
    ap.add_argument("--chat", required=True, help="chat_id the message was sent to")
    ap.add_argument("--text", help="message text, or '-' to read stdin")
    ap.add_argument("--text-file", help="read the message text from this file")
    ap.add_argument("--message-id", help="message_id Telegram returned (enables dedupe)")
    ap.add_argument("--ts-ms", help="send time in epoch ms (default: now)")
    a = ap.parse_args()

    if a.text_file:
        text = Path(a.text_file).read_text(encoding="utf-8")
    elif a.text == "-":
        text = sys.stdin.read()
    elif a.text is not None:
        text = a.text
    else:
        ap.error("pass --text, --text '-' for stdin, or --text-file")
    if not text.strip():
        ap.error("refusing to record an empty message")

    res = record_outbound(a.chat, text, a.message_id, ts_ms=a.ts_ms)
    print(json.dumps(res, ensure_ascii=False))
    return 0 if (res["sqlite"] or res["duplicate"]) else 1


if __name__ == "__main__":
    sys.exit(main())
