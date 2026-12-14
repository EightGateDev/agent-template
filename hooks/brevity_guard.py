#!/usr/bin/env python3
"""
PreToolUse hook — brevity_guard.

Failure mode it catches (measured on a live agent): outbound replies grew from a median
of ~300 chars to ~800 over a few months, and over half passed 800 chars. Long
messages do not get read, so past a certain length the answer is functionally not
delivered even though every delivery check says it was.

Why a deterministic hook and not the LLM guard: `absolute_guard` cannot do this, by
construction. Its instruction to the guard model is "produce a corrected version with
MINIMAL changes — preserve the meaning … keep everything else word-for-word", and
shortening means dropping content. persona/GUARD.md.tmpl says so in as many words:
brevity rules are "не enforce-иться" there. On top of that, the guard runs on the same
Claude subscription as the agent and dies first when the quota runs out, so it can make ZERO
successful checks for days while messages keep going out. A char count needs
no model, no quota and no socket, so it is the one thing that holds on those days.

Two tiers, both bounded:
  len <= SOFT        → allow.
  SOFT < len <= HARD → deny ONCE per episode. One chance to compress; the second
                       attempt goes through whatever its length.
  len > HARD         → deny up to HARD_RETRIES times per episode, then allow.

An episode is per chat_id and expires after WINDOW seconds, so a later long answer in
the same chat gets its own budget. The cap is what makes this safe: the guard can cost
an answer some rewrite passes, never the answer itself.

The denial names the bloat actually present in THIS draft (decorative rules, stacked
bold headers, an evidence dump, a filler opener), because "too long" alone gets padded
prose back. Fenced code blocks are subtracted from the measured length — a pasted
command is not water.

Links are not water either, and they have their own failure: a
Google sign-in link is ~900 chars by itself, so it bounced as prose, and the agent's workarounds
went on to lose it — a ``` block passes this gate, and the client got a link she could not tap.
So a link never counts against the length (`[text](url)` counts as its text), while a link inside
`code` or a ``` block, or any link over LONG_URL chars in the text, is bounced ONCE with the recipe:
the link goes on an inline button (`reply_markup`), not into the text. A long `[text](url)` is no
way out either: the agent copied the old recipe's `(<url>)` with its
brackets, Telegram dropped the invalid link without a word, and «Підключити Google» arrived as
plain words.

FAIL-OPEN, ALWAYS: malformed input, unreadable state file, any exception → allow.

Every decision is appended to logs/brevity_guard.log. Without it the only trace of a bounce
is the state file, which expires, and the tmux pane, which scrolls — so there would be no way
to answer "did it fire, and did the rewrite actually come back shorter" after the fact. The
log carries the length BEFORE and, on the next call for that chat, the length it came back as.

Env:
  BREVITY_SOFT          soft ceiling, chars          (default 500)
  BREVITY_HARD          hard ceiling, chars          (default 900)
  BREVITY_WINDOW        episode length, seconds      (default 600)
  BREVITY_HARD_RETRIES  denials allowed over HARD    (default 2)
  BREVITY_LONG_URL      longest bare link let through, chars (default 200)
  BREVITY_EXEMPT_CHATS  comma-separated chat_ids never gated (default none)
  BREVITY_LOG           log path (default <agent_dir>/logs/brevity_guard.log; "" disables)

Wire (settings.json):
  "PreToolUse": [{"matcher": "mcp__plugin_telegram_telegram__reply",
    "hooks": [{"type":"command","command":"python3 /opt/<slug>/hooks/brevity_guard.py"}]}]
"""
import datetime
import json
import os
import re
import sys
import time

AGENT_DIR = os.environ.get("AGENT_DIR") or os.path.dirname(
    os.path.dirname(os.path.abspath(__file__))
)
STATE_FILE = os.path.join(AGENT_DIR, ".claude", ".brevity_guard_state.json")
LOG_FILE = os.environ.get("BREVITY_LOG")
if LOG_FILE is None:
    LOG_FILE = os.path.join(AGENT_DIR, "logs", "brevity_guard.log")

SOFT = int(os.environ.get("BREVITY_SOFT", "500"))
HARD = int(os.environ.get("BREVITY_HARD", "900"))
WINDOW = float(os.environ.get("BREVITY_WINDOW", "600"))
HARD_RETRIES = int(os.environ.get("BREVITY_HARD_RETRIES", "2"))
SOFT_RETRIES = 1
EXEMPT = {c.strip() for c in (os.environ.get("BREVITY_EXEMPT_CHATS") or "").split(",") if c.strip()}
LONG_URL = int(os.environ.get("BREVITY_LONG_URL", "200"))

_FENCE_RE = re.compile(r"```.*?```", re.DOTALL)
_CODE_RE = re.compile(r"```.*?```|`[^`\n]+`", re.DOTALL)
_URL_RE = re.compile(r"https?://\S+")
# A MarkdownV2 text link: [text](url), where the url may carry \) and \\ escapes.
_MD_LINK_RE = re.compile(r"\[([^\]\n]*)\]\((?:\\.|[^)\\\s])+\)")
# Decorative rules the agent invented for itself — nothing in any instruction file asks for
# them, and messages carrying them average 2046 chars against 716 for the rest.
_RULE_RE = re.compile(r"^[ \t]*[━═─▬—\-*_]{6,}[ \t]*$", re.MULTILINE)
_BOLD_HEADER_RE = re.compile(r"^[ \t>]*\*\*[^*\n]{2,80}\*\*[ \t]*:?[ \t]*$", re.MULTILINE)
_BULLET_RE = re.compile(r"^[ \t]*(?:[-*•]|\d+[.)])[ \t]+\S", re.MULTILINE)
# The shape "VERIFY BEFORE REPORTING" produces when it wins over the brevity rule: a dump of
# every field that was checked, instead of the conclusion it supports. Cyrillic is in the class
# because the fleet writes its labels in Ukrainian ("**Опис:**") as often as in camelCase
# ("**updatedAt:**") — an ASCII-only match saw 18 of these where the corpus has hundreds.
_EVIDENCE_RE = re.compile(
    r"^[ \t>*\-•]*\**[^\W\d_][^\n:*]{2,30}\**[ \t]*:[ \t]*\S", re.MULTILINE | re.UNICODE)
_OPENER_RE = re.compile(
    r"^\s*(?:отже|коротше|загалом|насправді|дивись|слухай|хочу\s+зазначити"
    r"|варто\s+(?:зазначити|розуміти)|як\s+обіцяв|перш\s+за\s+все"
    r"|so\b|basically|to\s+summar|as\s+promised|i\s+wanted\s+to)", re.IGNORECASE)


def log(chat_id, n, decision, note=""):
    """Append one decision line. Never raises — a logging guard must not cost a reply."""
    if not LOG_FILE:
        return
    try:
        os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write("%sZ chat=%s len=%d %s%s\n" % (
                datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"),
                chat_id or "?", n, decision, (" | " + note) if note else ""))
    except Exception:
        pass


def _allow():
    print("{}")
    sys.exit(0)


def _deny(reason):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "deny",
        "permissionDecisionReason": reason,
    }}))
    sys.exit(0)


def measured_len(text):
    """Length the ceilings apply to: prose only. A fenced code block is content the reader
    asked for, not padding, so it does not count against the budget; nor does a link —
    `[text](url)` counts as its text, a bare URL as nothing."""
    return len(_URL_RE.sub("", _MD_LINK_RE.sub(r"\1", _FENCE_RE.sub("", text))))


def link_problem(text):
    """A link the reader cannot tap, or should not have to read. None when the links are fine."""
    if any(_URL_RE.search(c) for c in _CODE_RE.findall(text)):
        return "a link inside `code` or a ``` block — Telegram shows it as text, it cannot be tapped"
    long = [u for u in _URL_RE.findall(text) if len(u) > LONG_URL]
    if long:
        return (f"a {len(long[0])}-char link in the text — bare it is a wall of characters, and under "
                "[words](link) Telegram drops it without a word whenever anything around it is off")
    return None


def link_reason(problem):
    return (
        f"BLOCKED: {problem}.\n"
        "Put the link on a button instead: one `reply` whose `text` is the explanation with no link in it, "
        "plus `reply_markup: {\"inline_keyboard\": [[{\"text\": \"Підключити Google\", \"url\": LINK}]]}` — "
        "a short label in the reader's language; LINK is the link exactly as it was printed, as a JSON "
        "string, with no angle brackets, spaces or backslashes added. Never put a link in backticks, "
        "a ``` block, `entities` or a long [words](link). A link the reader already could not open is "
        "stale: generate a fresh one."
    )


def diagnose(text):
    """Name the bloat that is actually in this draft. Empty list = it is simply long prose."""
    found = []
    n_rules = len(_RULE_RE.findall(text))
    if n_rules:
        found.append(
            f"{n_rules} decorative separator line(s) — delete them, they carry no information "
            f"and each one drags a section of prose along with it")
    n_head = len(_BOLD_HEADER_RE.findall(text))
    if n_head >= 2:
        found.append(
            f"{n_head} bold section headers — a chat message is not a report; if it needs "
            f"sections it needs to be several short messages or none")
    n_bul = len(_BULLET_RE.findall(text))
    if n_bul >= 5:
        found.append(f"{n_bul} bullets — keep the ones that change what the reader does, drop the rest")
    n_ev = len(_EVIDENCE_RE.findall(text))
    if n_ev >= 3:
        found.append(
            f"{n_ev} field:value evidence lines — verifying is required, dumping the evidence is "
            f"not. State the conclusion; offer the details if asked")
    if _OPENER_RE.match(text or ""):
        found.append("a filler opener — start on the answer")
    return found


def _episode(chat_id):
    """Denials already spent on this chat inside the current window. Returns the count BEFORE
    this call; the caller bumps it only when it actually denies."""
    try:
        st = json.loads(open(STATE_FILE).read())
    except Exception:
        st = {}
    rec = st.get(str(chat_id)) or {}
    if not isinstance(rec, dict) or (time.time() - float(rec.get("ts") or 0)) > WINDOW:
        return st, 0
    return st, int(rec.get("n") or 0)


def _bump(st, chat_id, n):
    st = {k: v for k, v in st.items() if isinstance(v, dict)
          and (time.time() - float(v.get("ts") or 0)) <= WINDOW}
    st[str(chat_id)] = {"n": n + 1, "ts": time.time()}
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        open(STATE_FILE, "w").write(json.dumps(st))
    except Exception:
        pass


def build_reason(n, ceiling, problems, attempts_left):
    head = (
        f"BLOCKED: this reply is {n} chars — over the {ceiling}-char ceiling for a chat message. "
        f"Long messages do not get read, so sending it is closer to not answering than to "
        f"answering.\n"
    )
    if problems:
        head += "What is making it long, in THIS draft:\n" + "".join(
            "  • %s\n" % p for p in problems)
    # The middle of a multi-message greeting can bounce; the agent must then keep the original
    # order, or the call to action arrives before the list it closes.
    head += (
        "Re-send it, same language, with:\n"
        "  • the answer and anything the reader must DO — kept;\n"
        "  • reasoning, evidence, chronology, restating the question, hedging — cut;\n"
        "  • genuinely separate points → separate `reply` calls, not one wall of text.\n"
        "Re-send THIS message before any other `reply` to this chat — a message you planned to send "
        "after it must not overtake it.\n"
        f"Do not pad it back out. ({attempts_left} rewrite attempt(s) left before it is sent as-is.)"
    )
    return head


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return _allow()
    if "reply" not in (data.get("tool_name") or "").lower():
        return _allow()
    tool_input = data.get("tool_input")
    if not isinstance(tool_input, dict):
        return _allow()
    text = tool_input.get("text")
    if not isinstance(text, str) or not text.strip():
        return _allow()  # file-only reply — nothing to measure

    chat_id = str(tool_input.get("chat_id") or "")
    if chat_id and chat_id in EXEMPT:
        return _allow()

    n = measured_len(text)
    st, spent = _episode(chat_id)
    problem = link_problem(text)
    if problem and not spent:
        _bump(st, chat_id, spent)
        log(chat_id, n, "BOUNCE-link", problem.split(" — ")[0])
        return _deny(link_reason(problem))
    if n <= SOFT:
        # Log the pass only when it ends an episode — that line is the answer to "did the
        # rewrite actually come back shorter", and logging every short reply would bury it.
        if spent:
            log(chat_id, n, "SENT-after-%d-bounce" % spent)
        return _allow()

    cap = HARD_RETRIES if n > HARD else SOFT_RETRIES
    if spent >= cap:
        log(chat_id, n, "SENT-over-ceiling", "budget spent after %d bounce(s)" % spent)
        return _allow()  # budget used — the answer goes out, however long. Never block delivery.

    problems = diagnose(text)
    _bump(st, chat_id, spent)
    log(chat_id, n, "BOUNCE-%d/%d" % (spent + 1, cap),
        "; ".join(p.split(" — ")[0] for p in problems) or "long prose")
    return _deny(build_reason(n, HARD if n > HARD else SOFT, problems, cap - spent - 1))


if __name__ == "__main__":
    try:
        main()
    except Exception:
        try:
            print("{}")
        except Exception:
            pass
        sys.exit(0)
