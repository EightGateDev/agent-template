#!/usr/bin/env python3
"""
PreToolUse hook — absolute_guard.

Fires BEFORE the Telegram `reply` tool runs. Sends the DRAFT reply text to the
persistent guard daemon (a warm Claude Code session on your own Claude subscription — no API key)
together with the agent's ABSOLUTE rules (`persona/GUARD.md`). The guard is
context-free: it sees only the absolutes + the draft (NOT the user's request), so
the files are the final authority. If the draft violates any absolute, the guard
returns a minimally corrected version; the hook swaps the tool's `text` argument
via `updatedInput` so the CORRECTED message is what gets sent.

FAIL-OPEN, ALWAYS. Any problem — no GUARD.md, empty rules, daemon down, timeout,
unparseable answer, any exception — sends the ORIGINAL draft unchanged. The guard
must NEVER block or fail a real reply to a person. (This is also why the guard is
court-tolerant: if the guard model itself misbehaves, the hook just can't parse it
and the original goes out — zero client harm.)

Wire (settings.json):
  "PreToolUse": [{"matcher": "mcp__plugin_telegram_telegram__reply",
    "hooks": [{"type":"command","command":"python3 /opt/<slug>/hooks/absolute_guard.py"}]}]

Daemon protocol (unix socket, newline-terminated JSON):
  hook -> daemon : {"rules": "<GUARD.md text>", "draft": "<reply text>"}
  daemon -> hook : {"action": "PASS"}  |  {"action": "REWRITE", "text": "<corrected>"}
"""
import sys
import os
import json
import socket

AGENT_DIR = os.environ.get("AGENT_DIR") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)
GUARD_FILE = os.path.join(AGENT_DIR, "persona", "GUARD.md")
SOCK_PATH = os.environ.get("GUARD_SOCK") or os.path.join(AGENT_DIR, "guard", "guard.sock")
TIMEOUT_S = float(os.environ.get("GUARD_TIMEOUT", "12"))


def _allow():
    """Proceed with the original tool input (empty output = normal flow)."""
    print("{}")
    sys.exit(0)


def _rewrite(updated_input):
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": updated_input,
        }
    }))
    sys.exit(0)


def _has_real_rules(rules_text):
    """True only if GUARD.md carries at least one actual rule line (not just header/
    comments). Empty/comment-only GUARD.md → pure passthrough (e.g. a fresh agent)."""
    for ln in rules_text.splitlines():
        s = ln.strip()
        if s and not s.startswith("#") and not s.startswith("<!--"):
            return True
    return False


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return _allow()

    if "reply" not in (data.get("tool_name") or "").lower():
        return _allow()  # not the reply tool — nothing to guard

    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        return _allow()
    draft = tool_input.get("text")
    if not isinstance(draft, str) or not draft.strip():
        return _allow()  # nothing to check (e.g. a file-only reply)

    try:
        with open(GUARD_FILE, "r", encoding="utf-8") as f:
            rules = f.read()
    except Exception:
        return _allow()  # no rules file → passthrough
    if not _has_real_rules(rules):
        return _allow()  # empty absolutes → passthrough

    # Ask the guard daemon.
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(TIMEOUT_S)
        s.connect(SOCK_PATH)
        s.sendall((json.dumps({"rules": rules, "draft": draft}) + "\n").encode("utf-8"))
        buf = b""
        while b"\n" not in buf:
            chunk = s.recv(65536)
            if not chunk:
                break
            buf += chunk
        s.close()
    except Exception:
        return _allow()  # daemon down / timeout → send original

    resp = buf.decode("utf-8", "ignore").strip()
    if not resp:
        return _allow()
    try:
        obj = json.loads(resp)
    except Exception:
        return _allow()

    if (obj.get("action") or "").upper() == "REWRITE":
        new_text = obj.get("text")
        if isinstance(new_text, str) and new_text.strip() and new_text != draft:
            updated = dict(tool_input)
            updated["text"] = new_text
            return _rewrite(updated)
    return _allow()  # PASS / unknown / no change → original


if __name__ == "__main__":
    try:
        main()
    except Exception:
        # last-resort fail-open — never block a reply
        try:
            print("{}")
        except Exception:
            pass
        sys.exit(0)
