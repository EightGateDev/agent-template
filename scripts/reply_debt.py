#!/usr/bin/env python3
"""Does this agent owe anyone a reply? — one answer for every detector that asks.

Every detector that asks this ("is there an unanswered message?") has only thin evidence to go on:
"the last row of a chat in messages.db is inbound". That row proves Telegram DELIVERED something; it
says nothing about whether an answer was due — a lone "Thanks 🙏" would raise a false alarm.

So the verdict comes from what the SESSION did with the message, read from its transcript:

  not owed (each a named reason, so a false alarm can always be traced to one rule)
    gate              the plugin's own gate (access.json) never let it through
    answered          the agent answered through a Telegram tool (reply / edit_message)
    reacted           the agent put a reaction on it
    sent_by_script    the turn sent to Telegram from a script or skill (voice, files, Bot API)
    acted_elsewhere   the turn acted in another chat — "скинь у ту групу"
    ack               a closer: "дякую", "ок", an emoji, a sticker
    silent_decision   the agent decided, in so many words, to stay quiet
    group_silence     a group message the agent read and chose not to engage with
    group_unaddressed a group message that neither tagged the bot nor reached the session

  owed
    lost              never reached the session at all (the request vanished between the plugin
                      and Claude)
    unprocessed       reached the session, but no turn followed (an API error, a hung turn)
    terminal_only     the agent wrote its answer to the terminal and never sent it — the person
                      got nothing
    silent_work       the agent worked on it and never said a word back
    unverified        the transcripts do not reach back far enough to tell

stdlib only, read-only, never raises into its caller. Imported by scripts/mcp_watchdog.py; also a
CLI for the operator:

    python3 scripts/reply_debt.py [--home $AGENT_DIR] [--hours 24] [--groups]
"""
from __future__ import annotations

import calendar
import glob
import json
import os
import re
import sqlite3
import sys
import time
from pathlib import Path

# ── what the person wrote ────────────────────────────────────────────────────────────────────
# Deliberately NOT here: "так" / "да" / "ні" / "є" — a bare yes or no is an ANSWER to something the
# agent asked, and usually means work should happen now. Greetings too: "Привіт" alone is the one
# message that most obviously wants a reply.
ACK_WORDS = {
    "дякую", "дяки", "дякс", "спасибі", "спасибо", "благодарю", "мерсі",
    "thanks", "thank", "thx", "ty",
    "ок", "окей", "окі", "ok", "okay", "okey",
    "добре", "гаразд", "хорошо", "ясно", "зрозуміло", "зрозумів", "зрозуміла",
    "понял", "поняла", "понятно",
    "супер", "круто", "класно", "класс", "клас", "чудово", "відмінно", "отлично", "ідеально",
    "идеально", "good", "nice", "great", "cool", "perfect",
    "прийняв", "принял", "прийнято", "принято", "готово", "done",
    "ага", "угу", "будь", "ласка", "пожалуйста",
    "поки", "пока", "бувай", "bye",
    # "I'll wait" is a closer too: the person is telling the agent there is nothing to say yet.
    "жду", "ждать", "чекаю", "чекати", "подожду", "подождать", "почекаю", "почекати",
    # "I sorted it out myself" closes the thread as surely as a thanks.
    "розібрався", "розібралась", "разобрался", "разобралась",
}

# Words that can pad an acknowledgement without turning it into a request.
ACK_FILLER = {
    "тобі", "вам", "тебе", "вас", "дуже", "велике", "большое", "за", "все", "всё",
    "це", "і", "й", "та", "ще", "раз", "you", "much", "a", "lot", "so", "very",
    "я", "буду", "тоді", "тогда", "а", "аа", "ну", "о",
}

_STICKER = re.compile(r"^\(sticker\b", re.I)


def needs_reply(text: str) -> bool:
    """Does this inbound message leave the person waiting?

    Conservative on purpose: only a confident acknowledgement is dismissed. Anything longer than
    five words, anything with a question mark, anything with one unrecognised word — needs one.
    """
    raw = (text or "").strip()
    if not raw:
        return False
    if _STICKER.match(raw):
        return False                       # a sticker is a reaction sent as a message
    if "?" in raw:
        return True
    if len(raw) > 120:
        return True
    words = [w for w in re.sub(r"[^\w\s]+", " ", raw.lower()).split() if w]
    if not words:
        return False                       # emoji only
    if len(words) > 5:
        return True
    return not (any(w in ACK_WORDS for w in words)
                and all(w in ACK_WORDS or w in ACK_FILLER for w in words))


# ── who the plugin lets through ──────────────────────────────────────────────────────────────

def load_access(path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None
    return data if isinstance(data, dict) else None


def gate(access: dict | None, chat_id: str, user_id: str, text: str, bot_username: str) -> str:
    """"allowed" | "blocked" | "unknown" — a replica of the plugin's gate().

    messages.db is written BEFORE the gate (the log must show a stranger knock), so every row
    is a claim about delivery, never about authorization. Unreadable access.json → "unknown"; the
    caller decides which way that falls (the watchdog refuses to re-inject).
    """
    if access is None:
        return "unknown"
    if access.get("dmPolicy") == "disabled":
        return "blocked"
    uid = str(user_id or "")
    chat = str(chat_id)
    if chat.startswith("-"):
        groups = access.get("groups") or {}
        if not isinstance(groups, dict):
            return "blocked"
        # Some variants log a forum topic as "<group>:<thread>"; the policy is per group.
        policy = groups.get(chat) or groups.get(chat.split(":", 1)[0])
        if not isinstance(policy, dict):
            return "blocked"
        allow = [str(x) for x in (policy.get("allowFrom") or [])]
        if allow and uid not in allow:
            return "blocked"
        if policy.get("requireMention", True) and not mentions(text, bot_username):
            # A reply to the bot also passes the real gate, and messages.db does not record
            # reply-to. The transcript settles it: delivered means it passed.
            return "unknown"
        return "allowed"
    # A DM: chat_id == user_id. "pairing" is not membership — a pending code is not an allowance.
    return "allowed" if uid in [str(x) for x in (access.get("allowFrom") or [])] else "blocked"


def mentions(text: str, bot_username: str) -> bool:
    return bool(bot_username) and f"@{bot_username.lower()}" in (text or "").lower()


# ── what the session did with it ─────────────────────────────────────────────────────────────

# The agent saying, in so many words, that it is staying quiet on purpose.
_SILENCE = re.compile(
    r"мовчу|молчу|не відповіда|не отвеча|відповідь не потрібн|не потребує відповіді|"
    r"ответ не нуж|не требует ответа|reply не потрібен|reply не нужен|пропускаю reply|"
    r"нічого не пишу|ничего не пишу|не звернення до мене|не мій тег|не до мене|не мне|"
    r"standing by|no reply needed|no response needed|nothing to reply|not addressed to me",
    re.I)

# A turn that talks to Telegram from Bash: the skills' senders, or the Bot API itself.
_SCRIPT_SEND = re.compile(
    r"api\.telegram\.org/bot[^\s\"']*/send|tg_voice_output|_shared/tg_send|tg_send\.py|"
    r"send_[a-z_]*\.py|sendMessage|sendVoice|sendDocument|sendPhoto|sendVideo", re.I)

_CHANNEL_CHAT = re.compile(r'<channel\b[^>]*?\bchat_id="([^"]+)"')
_TS = re.compile(r'"timestamp"\s*:\s*"([0-9T:.\-]+)Z?"')

# Claude Code writes this itself after an API error — it is not the agent speaking.
_SYNTHETIC = {"No response requested."}

TAIL_BYTES = 24 * 1024 * 1024      # a transcript reaches hundreds of MB; only the tail matters
TURN_LINES = 400                   # how far one turn is followed
EXT_LINES = 1500                   # how far a later answer to the same chat is looked for
EXT_S = 6 * 3600


def _iso_ms(stamp: str) -> int | None:
    """Transcript timestamps are UTC ("2026-01-02T12:12:14.123Z")."""
    try:
        return calendar.timegm(time.strptime(stamp[:19], "%Y-%m-%dT%H:%M:%S")) * 1000
    except Exception:
        return None


def _content_text(entry: dict) -> tuple[str, bool]:
    """(text of a user entry, is it a tool result)."""
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        return content, False
    if isinstance(content, list):
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                return "", True
        return " ".join(b.get("text", "") for b in content
                        if isinstance(b, dict) and b.get("type") == "text"), False
    return "", False


def _prompt_text(entry: dict) -> tuple[str, bool] | None:
    """(prompt text, is it a tool result) of an entry that hands the session input; None otherwise.

    A channel message that arrives while the session is busy is not a `user` entry: Claude Code
    logs it as an `attachment` of type `queued_command` with the `<channel>` tag in `prompt`.
    An edited-in tag can arrive that way: the agent reacts, and the message must not read as «lost».
    """
    kind = entry.get("type")
    if kind == "user":
        return _content_text(entry)
    if kind == "attachment":
        att = entry.get("attachment") or {}
        if att.get("type") == "queued_command" and isinstance(att.get("prompt"), str):
            return att["prompt"], False
    return None


def _telegram_action(name: str, args: dict) -> tuple[str, str] | None:
    if "telegram" not in (name or "").lower():
        return None
    for action in ("reply", "react", "edit_message"):
        if name.endswith("__" + action) or name == action:
            return action, str((args or {}).get("chat_id", ""))
    return None


def transcript_files(home) -> list[str]:
    base = os.path.join(str(home), ".claude")
    files = glob.glob(os.path.join(base, "projects", "*", "*.jsonl"))
    # oversized transcripts parked here before a resume.
    files += glob.glob(os.path.join(base, "_parked_bloat", "*.jsonl"))
    # mcp_watchdog moves the old transcript out on a rolling clear (session-archive-rolling) and on an
    # overflow reset (session-archive-<stamp>). A message answered in the archived transcript must not
    # read as «unverified» and be handed back a second time.
    files += glob.glob(os.path.join(base, "session-archive*", "*.jsonl"))
    return files


def _read_tail(path: str) -> tuple[list[str], int | None]:
    """Lines of the transcript's tail, and the time of the first entry read (None: unknown)."""
    try:
        with open(path, "rb") as handle:
            size = handle.seek(0, 2)
            start = max(0, size - TAIL_BYTES)
            handle.seek(start)
            data = handle.read()
    except OSError:
        return [], None
    lines = data.decode("utf-8", "replace").splitlines()
    if start:
        lines = lines[1:]                      # the first line was cut in half
    for raw in lines[:50]:
        m = _TS.search(raw)
        if m:
            return lines, _iso_ms(m.group(1))
    return lines, None


def _follow(lines: list[str], start: int, chat: str, delivered_ms: int) -> dict:
    """What the session did after delivering a message at lines[start].

    `turn` stops at the first new prompt after the agent has started acting; `ext` keeps looking
    for anything later sent to the same chat. Channel messages that arrive before the agent acts
    are one batch: a reply to one of THEM is not "acting elsewhere" on this one.
    """
    turn = {"texts": [], "tools": [], "tg": [], "script": False, "api_error": False,
            "acted": False, "batch": {chat}}
    ext_tg: list[tuple[str, str]] = []
    in_turn = True
    for raw in lines[start + 1:start + 1 + EXT_LINES]:
        try:
            entry = json.loads(raw)
        except ValueError:
            continue
        kind = entry.get("type")
        stamp = _iso_ms(entry.get("timestamp") or "")
        if stamp and stamp - delivered_ms > EXT_S * 1000:
            break
        prompt = _prompt_text(entry)
        if prompt is not None:
            text, is_result = prompt
            if is_result:
                continue
            # A refused turn is over too: the next prompt is a new turn. Otherwise a reply to a later
            # prompt would read as this turn's batch work.
            if in_turn and (turn["acted"] or turn["api_error"]):
                in_turn = False
            elif in_turn:
                m = _CHANNEL_CHAT.search(text)
                if m:
                    turn["batch"].add(m.group(1))
            continue
        if kind != "assistant":
            continue
        blocks = (entry.get("message") or {}).get("content") or []
        if in_turn and entry.get("isApiErrorMessage"):
            turn["api_error"] = True
            continue
        for block in blocks if isinstance(blocks, list) else []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                name, args = block.get("name") or "", block.get("input") or {}
                action = _telegram_action(name, args)
                if action:
                    ext_tg.append(action)
                if not in_turn:
                    continue
                turn["acted"] = True
                if action:
                    turn["tg"].append(action)
                elif name == "Bash" and _SCRIPT_SEND.search(str(args.get("command", ""))):
                    turn["script"] = True
                else:
                    turn["tools"].append(name)
            elif block.get("type") == "text" and in_turn:
                said = (block.get("text") or "").strip()
                if said and said not in _SYNTHETIC:
                    turn["acted"] = True
                    turn["texts"].append(said)
    turn["ext_tg"] = ext_tg
    return turn


def _catchup_quote(text: str) -> str:
    """What a catch-up prompt quotes of this message — the start of its first line.

    Both re-injectors collapse newlines, and the raw JSON line escapes quotes and backslashes, so
    only a stretch free of those can be matched verbatim.
    """
    first = (text or "").strip().splitlines()[0] if (text or "").strip() else ""
    quote = first[:30]
    return "" if (not quote or '"' in quote or "\\" in quote) else quote


def find_windows(home, wanted: list[dict]) -> dict:
    """{(chat_id, message_id): {"windows": [...], "covered": bool}} for each wanted message.

    A message is "covered" when some transcript we read reaches back to before it arrived — only
    then does "not found" mean the session never saw it rather than "we did not look far enough".
    Catch-up prompts ([PLATFORM-CATCHUP], chat_id=… plus the quoted text) count as a delivery too.
    """
    out = {(w["chat_id"], str(w["message_id"])): {"windows": [], "covered": False} for w in wanted}
    if not wanted:
        return out
    oldest = min(int(w["ts"]) for w in wanted)
    files = []
    for path in transcript_files(home):
        try:
            if os.path.getmtime(path) * 1000 >= oldest - 120_000:
                files.append(path)
        except OSError:
            continue
    needles = {}
    for w in wanted:
        key = (w["chat_id"], str(w["message_id"]))
        # Leading space: ` message_id=` must not match inside ` reply_to_message_id=`.
        needles[key] = (' message_id=\\"%s\\"' % key[1], ' chat_id=\\"%s\\"' % key[0],
                        _catchup_quote(w.get("text", "")))
    for path in files:
        lines, first_ms = _read_tail(path)
        if first_ms is not None:
            for w in wanted:
                if first_ms <= int(w["ts"]):
                    out[(w["chat_id"], str(w["message_id"]))]["covered"] = True
        for idx, raw in enumerate(lines):
            if '"user"' not in raw and '"queued_command"' not in raw:
                continue
            catchup = "PLATFORM-CATCHUP" in raw
            for w in wanted:
                key = (w["chat_id"], str(w["message_id"]))
                mid_needle, chat_needle, quote = needles[key]
                if catchup:
                    hit = bool(quote) and ("chat_id=%s" % key[0]) in raw and quote in raw
                else:
                    hit = mid_needle in raw and chat_needle in raw
                if not hit:
                    continue
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue
                prompt = _prompt_text(entry)
                if prompt is None:
                    continue
                text, is_result = prompt
                if is_result:
                    continue
                if not catchup and not text.lstrip().startswith("<channel"):
                    continue               # the id quoted inside some other prompt
                stamp = _iso_ms(entry.get("timestamp") or "") or int(w["ts"])
                out[key]["windows"].append(_follow(lines, idx, key[0], stamp))
    return out


def judge(msg: dict, found: dict | None, is_group: bool) -> tuple[bool, str]:
    """(owed, kind-or-reason) for one inbound message. Pure: every rule is testable on its own."""
    windows = (found or {}).get("windows") or []
    if not windows:
        if not needs_reply(msg.get("text", "")):
            return False, "ack"
        if is_group and not msg.get("addressed"):
            return False, "group_unaddressed"
        if not (found or {}).get("covered"):
            return True, "unverified"
        return True, "lost"

    verdicts = [_judge_window(msg, win, is_group) for win in windows]
    for owed, reason in verdicts:
        if not owed:
            return False, reason             # handled once is handled
    return verdicts[-1]


def _judge_window(msg: dict, win: dict, is_group: bool) -> tuple[bool, str]:
    chat = str(msg["chat_id"])
    for action, target in win["ext_tg"]:
        if target == chat:
            return False, "reacted" if action == "react" else "answered"
    if win["script"]:
        return False, "sent_by_script"
    if any(target not in win["batch"] for _action, target in win["tg"]):
        return False, "acted_elsewhere"
    if not win["acted"]:
        # A usage limit or a refused account: the session saw the message and the API refused the turn.
        # Named apart because a catch-up for it can meet the same refusal and must be tried again.
        return True, ("api_error" if win.get("api_error") else "unprocessed")
    if not needs_reply(msg.get("text", "")):
        return False, "ack"
    if is_group:
        return False, "group_silence"
    if any(_SILENCE.search(t) for t in win["texts"]):
        return False, "silent_decision"
    if win["texts"]:
        return True, "terminal_only"
    return True, "silent_work"


# ── the one entry point ──────────────────────────────────────────────────────────────────────

def assess(home, *, since_ms: int, until_ms: int, include_groups: bool = False,
           db_path=None, access_path=None, tail: int = 8) -> list[dict]:
    """Every chat whose last row is inbound (in [since_ms, until_ms]), judged.

    One record per chat: {chat_id, is_group, owed, owed_msgs[], excused[]}. Both lists hold the
    message (message_id, ts, text, username, user_id, gate verdict), oldest first; owed_msgs add its
    `kind`, excused its `reason`. A chat is owed when any of its unanswered messages is.
    """
    home = str(home)
    tg_dir = os.path.join(home, ".claude", "channels", "telegram")
    db_path = db_path or os.path.join(tg_dir, "messages.db")
    access = load_access(access_path or os.path.join(tg_dir, "access.json"))
    if not os.path.exists(db_path):
        return []
    con = sqlite3.connect("file:%s?mode=ro" % db_path, uri=True, timeout=5)
    try:
        rows = con.execute(
            "SELECT chat_id, MAX(CASE WHEN direction='in' THEN ts END) AS last_in, "
            "       MAX(CASE WHEN direction='out' THEN ts END) AS last_out "
            "FROM messages WHERE ts >= ? GROUP BY chat_id "
            "HAVING last_in IS NOT NULL AND last_in <= ? AND (last_out IS NULL OR last_out < last_in)",
            (since_ms, until_ms)).fetchall()
        bot = con.execute("SELECT username FROM messages WHERE direction='out' AND username <> '' "
                          "ORDER BY ts DESC LIMIT 1").fetchone()
        bot_username = (bot[0] if bot else "") or ""
        chats = []
        for chat_id, _last_in, last_out in rows:
            chat_id = str(chat_id)
            is_group = chat_id.startswith("-")
            if is_group and not include_groups:
                continue
            msgs = con.execute(
                "SELECT chat_id, user_id, username, text, ts, message_id FROM messages "
                "WHERE chat_id = ? AND direction = 'in' AND ts > ? AND ts >= ? AND ts <= ? "
                "ORDER BY ts DESC LIMIT ?",
                (chat_id, last_out or 0, since_ms, until_ms, tail)).fetchall()
            chats.append((chat_id, is_group, [
                {"chat_id": str(c), "user_id": str(u or ""), "username": n or "", "text": t or "",
                 "ts": int(ts), "message_id": str(mid if mid is not None else "")}
                for c, u, n, t, ts, mid in reversed(msgs)]))
    finally:
        con.close()

    fallback = _fallback_stamps(tg_dir)
    records, wanted = [], []
    for chat_id, is_group, msgs in chats:
        record = {"chat_id": chat_id, "is_group": is_group, "owed": False, "owed_msgs": [],
                  "excused": [], "_candidates": []}
        for msg in msgs:
            msg["gate"] = gate(access, chat_id, msg["user_id"], msg["text"], bot_username)
            if fallback.get(chat_id, 0) >= msg["ts"]:
                record["excused"].append(_item(msg, reason="answered"))
                continue
            if msg["gate"] == "blocked":
                record["excused"].append(_item(msg, reason="gate"))
                continue
            msg["addressed"] = mentions(msg["text"], bot_username)
            record["_candidates"].append(msg)
            if msg["message_id"]:
                wanted.append(msg)
        records.append(record)

    found = find_windows(home, wanted)
    for record in records:
        for msg in record.pop("_candidates"):
            owed, why = judge(msg, found.get((msg["chat_id"], msg["message_id"])), record["is_group"])
            if owed:
                record["owed_msgs"].append(_item(msg, kind=why))
            else:
                record["excused"].append(_item(msg, reason=why))
        record["owed"] = bool(record["owed_msgs"])
    return records


def _item(msg: dict, **verdict) -> dict:
    item = {k: msg.get(k) for k in ("message_id", "ts", "text", "username", "user_id", "gate")}
    item.update(verdict)
    return item


def _fallback_stamps(tg_dir: str) -> dict:
    """A direct Bot API fallback writes a per-chat stamp instead of an `out` row."""
    stamps = {}
    for path in glob.glob(os.path.join(tg_dir, "fallback-outbound", "*.ts")):
        try:
            stamps[Path(path).stem] = int(Path(path).read_text().strip() or 0)
        except Exception:
            continue
    return stamps


def main(argv: list[str]) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="Which chats does this agent owe a reply, and why not the others.")
    parser.add_argument("--home", default=os.environ.get("AGENT_HOME") or os.environ.get("HOME") or ".")
    parser.add_argument("--hours", type=float, default=24)
    parser.add_argument("--min-age-min", type=float, default=2)
    parser.add_argument("--groups", action="store_true")
    args = parser.parse_args(argv)
    now = int(time.time() * 1000)
    records = assess(args.home, since_ms=now - int(args.hours * 3600_000),
                     until_ms=now - int(args.min_age_min * 60_000), include_groups=args.groups)
    print(json.dumps(records, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
