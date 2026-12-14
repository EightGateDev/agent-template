#!/usr/bin/env python3
"""
PreToolUse hook — outbound_guard.

Failure mode it catches: asked to DM a new contact, the agent read
TELEGRAM_BOT_TOKEN out of .env and called `api.telegram.org/bot<token>/sendMessage`
straight from a Bash python block. Telegram delivered it. Nothing else knew.

The plugin writes the `out` row in messages.db from inside its own send path, so a
message that leaves any other way is invisible to everything that reads that table:

  • the chat stays listed as waiting for an answer, counting from the last inbound;
  • the conversation log shows the question and no answer;
  • the unanswered-message sweep (scripts/reply_debt.py) would nudge for a reply already sent.

The `reply` tool takes an arbitrary chat_id — including someone the agent has never
answered before — and records the row. So the raw call buys nothing and costs the trail:
deny it and say what to use instead.

NOT caught here, by design: skills that weld a send into something else
(tg_voice_output → sendVoice, tg_file_out → sendPhoto/sendDocument, nanobanana →
sendPhoto). Their Bash command is `python3 skills/<name>/handler.py …` — the API call
lives inside the handler, where each one mirrors the send itself.

A script file the command runs is read too: with the plugin disconnected the agent may put
the same raw send into a scratch script with Write and run it — the command itself has nothing
to match, and the messages never reach messages.db. A file under the agent's
`skills/` or `hooks/`, or one that mirrors (`tg_mirror`, `record_outbound`, `tg_send`), passes.

FAIL-OPEN: any malformed input, any exception, anything that isn't a Bash command → allow.
A logging guard must never be the reason a real message doesn't go out.

Wire (settings.json):
  "PreToolUse": [{"matcher": "Bash",
    "hooks": [{"type":"command","command":"python3 /opt/<slug>/hooks/outbound_guard.py"}]}]
"""
import json
import os
import re
import sys

# Bot API methods that CREATE a message in a chat. Edits, reactions, deletes and every read
# method stay allowed — they don't add a row anyone is counting.
_METHOD_RE = re.compile(
    r"""(?:/|["'`])(sendMessage|sendPhoto|sendVoice|sendDocument|sendAudio|sendVideo"""
    r"""|sendVideoNote|sendAnimation|sendMediaGroup|sendSticker|sendPoll|sendContact"""
    r"""|sendLocation|copyMessage|forwardMessage)\b""")
# Telegram context — the method name alone is not enough to know whose API this is.
_TELEGRAM_RE = re.compile(r"api\.telegram\.org|TELEGRAM_BOT_TOKEN|TG_API|\bchat_id\b", re.I)
# And it has to look like an actual outbound HTTP call. Without this, `grep sendMessage
# transcript.jsonl` — a legitimate way to investigate exactly this bug — would be denied.
_HTTP_RE = re.compile(
    r"\bcurl\b|\bwget\b|\bhttpie\b|urllib|urlopen|\brequests\.|httpx|aiohttp"
    r"|HTTPSConnection|Invoke-WebRequest|\bfetch\s*\(", re.I)
# Deliberate raw send: the agent needs a method the plugin has no tool for (inline
# keyboards, sendPoll …). Marking it is cheap, greppable, and keeps the decision explicit —
# and the reason text below tells the agent to mirror the send afterwards.
_OVERRIDE = "ap:raw-send-ok"
# A file that records its own sends. `tg_send` covers skills/_shared/tg_send.py and its importers.
_MIRRORED_RE = re.compile(r"tg_mirror|record_outbound|tg_send|" + re.escape(_OVERRIDE))
# `python3 [-flags] path.py`, `bash path.sh` … — the script a command runs.
_SCRIPT_RE = re.compile(
    r"""(?:^|[\s;&|(])(?:python3?(?:\.\d+)?|bash|sh|node|bun)\s+(?:-[A-Za-z]+\s+)*"""
    r"""["']?([^\s"';&|()<>]+\.(?:py|sh|js|mjs|ts))""")
_ASSIGN_RE = re.compile(r"""(?:^|[\s;&(])([A-Za-z_]\w*)=["']?([^\s"';&|()]+)""")
_SCRIPT_MAX = 256 * 1024

_REASON = (
    "BLOCKED: raw Telegram Bot API send from Bash. Telegram would deliver it, but the "
    "message would exist NOWHERE else: no `out` row in ~/.claude/channels/telegram/"
    "messages.db. That row is how the platform knows a chat was answered — without it the "
    "conversation log shows the question with no answer, and the unanswered "
    "sweep will nudge you to reply to a message you already replied to.\n"
    "Use instead:\n"
    "  • text (ANY chat_id, including a first-ever DM to someone new) → the Telegram "
    "`reply` tool: mcp__plugin_telegram_telegram__reply with chat_id + text. It records "
    "the row for you.\n"
    "  • the `reply` tool is gone (\"MCP server disconnected: plugin:telegram\") → do NOT "
    "write your own sender; use the platform one, it sends AND records: "
    "python3 $HOME/skills/_shared/tg_send.py --chat <chat_id> --text-file <file> "
    "(files: --file <path> --caption <text>, one per call; prints message_id).\n"
    "  • files/images → the tg_file_out skill; voice → tg_voice_output. Both mirror the send.\n"
    "  • a method no tool covers (inline keyboard, poll …) → keep the raw call, add the "
    "marker `# ap:raw-send-ok` to the command, and immediately after it record the send:\n"
    "      python3 $HOME/hooks/tg_mirror.py --chat <chat_id> --message-id <id> --text-file <file>"
)


def _allow():
    print(json.dumps({}))


def _deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))


def is_raw_send(command: str) -> bool:
    """True when this Bash command sends a Telegram message behind the plugin's back."""
    if not command or _OVERRIDE in command:
        return False
    return bool(_METHOD_RE.search(command)
                and _TELEGRAM_RE.search(command)
                and _HTTP_RE.search(command))


def _agent_home() -> str:
    return os.path.realpath(os.environ.get("HOME") or os.path.expanduser("~"))


def scripts_run(command: str, cwd: str = "") -> list:
    """Existing script files the command runs, with `VAR=…` set in the same command expanded."""
    found = []
    vars_ = dict(_ASSIGN_RE.findall(command))
    for raw in _SCRIPT_RE.findall(command):
        path = re.sub(r"\$\{?([A-Za-z_]\w*)\}?",
                      lambda m: vars_.get(m.group(1), os.environ.get(m.group(1), m.group(0))), raw)
        path = os.path.expanduser(path)
        if not os.path.isabs(path):
            path = os.path.join(cwd or os.getcwd(), path)
        if os.path.isfile(path):
            found.append(os.path.realpath(path))
    return found


def script_is_raw_send(path: str) -> bool:
    """True for a script outside the agent's skills/hooks that sends without recording it."""
    home = _agent_home()
    for own in ("skills", "hooks"):
        if path.startswith(os.path.join(home, own) + os.sep):
            return False
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            body = f.read(_SCRIPT_MAX)
    except OSError:
        return False
    return is_raw_send(body) and not _MIRRORED_RE.search(body)


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return _allow()
    if data.get("tool_name") != "Bash":
        return _allow()
    try:
        command = (data.get("tool_input") or {}).get("command") or ""
        if is_raw_send(command):
            return _deny(_REASON)
        if _OVERRIDE not in command:
            for path in scripts_run(command, data.get("cwd") or ""):
                if script_is_raw_send(path):
                    return _deny(f"{path}: " + _REASON)
    except Exception:
        return _allow()
    return _allow()


if __name__ == "__main__":
    main()
