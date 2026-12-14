#!/usr/bin/env python3
"""
Stop hook — reply_guard.

Failure mode it catches: on a long, tool-heavy turn the per-turn Telegram
routing rule (injected by context_injector at the START of the turn) fades, and
the agent ends the turn with a substantial written answer in the TERMINAL but
never calls the `reply` tool — so the person who asked in Telegram gets nothing
(and the agent may falsely believe it replied).

It must NOT override the agent's own judgement about whether a message is even
addressed to it — the agent reads every message and decides what to answer. So
this hook only nudges when the agent clearly PRODUCED an answer (or claims it
sent one) yet never called `reply`. The nudge is non-coercive: if the agent
deliberately chose not to reply, it may finish.

On Stop, block ONLY when all hold —
  (a) the most recent inbound was a Telegram message (<channel> tag from Telegram — an
      another channel's event is not one, see _is_telegram_tag),
  (b) the agent did NOT call the Telegram `reply` tool since that inbound, AND
  (c) the last text-bearing assistant message is either a substantial answer
      (>= MIN chars) OR explicitly claims it delivered/replied (fake-status).

Bounded to ONE nudge per turn via `stop_hook_active` (no loops). Stays silent
for turns that produced no real answer — internal work, or observed group
chatter the agent legitimately ignores (short/no terminal text, no claim).

A platform prompt typed into the terminal (`СИСТЕМА-…` from a worker, `[PLATFORM-…]`
from the watchdog) is a turn of its own, judged against the chat it names — not
against whatever the owner wrote before it. Without this, after
every reminder and nightly reflection the guard measured the turn against the owner's
last Telegram message, found no fresh long reply, and twice demanded a duplicate.
`СИСТЕМА-…` turns are blocked only for a tool call printed as text: their terminal
text is a report to the platform, silence is a legitimate outcome (reflection, pulse,
a silent task), and the reminder worker checks delivery itself.
`[PLATFORM-…]` turns (catch-up, announce) exist to get a reply out, so they keep the
full check — counted from that prompt.
"""
import sys
import os
import json
import re

MIN_ANSWER_CHARS = 200
MIN_PRIVATE_DM_ANSWER_CHARS = 40
# HARD-FIX: sometimes the agent emits a tool call
# as PLAIN TEXT in the terminal (e.g. `<invoke name="...reply">...`, `antml:invoke`,
# `<parameter name=...`) instead of actually invoking the tool. The harness does NOT
# execute it, so the Telegram message is silently NOT sent. Detect that markup in the
# final assistant text and FORCE a real re-send (bypassing the soft length/claim checks
# and the one-nudge loop-guard), capped per inbound to avoid true infinite loops.
_TOOLCALL_MARKUP_RE = re.compile(
    r"(?:antml:invoke|<\s*invoke\b|invoke\s+name\s*=|<\s*/?\s*antml:|"
    r"<\s*parameter\s+name\s*=|function_calls|<\s*/\s*invoke\s*>)",
    re.IGNORECASE,
)
_FORCE_RETRY_CAP = 4  # max forced re-sends per single inbound before giving up (safety)
_PRIVATE_DM_RETRY_CAP = 2
# Short acks the agents are told to send before non-instant work («гляну», «секунду», «ок, роблю»,
# «слухаю голосове»).
_PROGRESS_RE = re.compile(r"^(?:дивлю(?:ся|сь|ш)|перевіряю|зараз перевірю|починаю|беру в роботу|(?:зараз )?гляну|"
                          r"секунд(?:у|очку)|хвилинк(?:у|очку)|(?:ок,? )?роблю|слухаю|подивлю[сш]|"
                          r"working on|checking|looking into|on it|one sec)\b", re.IGNORECASE)
_STATE_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                           ".claude", ".reply_guard_state.json")
_CHANNEL_RE = re.compile(r'<channel\b[^>]*?chat_id=["\']?(-?\d+)', re.IGNORECASE)
_SOURCE_RE = re.compile(r'<channel\b[^>]*?\bsource=["\']([^"\']*)["\']', re.IGNORECASE)
# Long tmux pastes are recorded wrapped in <pasted_content …>.
_SYSTEM_PROMPT_RE = re.compile(r"^\s*(?:<pasted_content\b[^>]*>\s*)?(СИСТЕМА-|\[PLATFORM-)")
_NAMED_CHAT_RE = re.compile(r"chat_id=(-?\d+)")


def _is_telegram_tag(content):
    """Only Telegram's tags count. Another channel plugin (e.g. `source="plugin:<other>:…"`) may carry a chat_id
    too — an ID the Telegram reply tool can never reach — and its messages must not end in STOP-GUARD.
    No `source` = an old Telegram transcript."""
    m = _SOURCE_RE.search(content)
    return not m or m.group(1) in ("", "telegram") or m.group(1).startswith("plugin:telegram:")
# narrow "I already sent it" phrasing — the fake-status the agent emits when it
# THINKS it replied but never called the tool. Kept narrow to avoid matching
# ordinary narration.
_CLAIM_RE = re.compile(
    r"\b(?:replied|sent\s+(?:it|to|the)|delivered|messaged|forwarded\s+to)\b"
    r"|(?:[ув]|до)\s*(?:tg|тг|чат\w*|телеграм\w*|dev-?chat|лс|дірект\w*)"
    r"|reply[\s-]*тул\w*|через\s*reply|викликав\s*reply|надісл\w*\s+(?:[ув]|до)",
    re.IGNORECASE,
)


def _tail_lines(path, nbytes=200000):
    try:
        sz = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, sz - nbytes))
            return f.read().decode("utf-8", "ignore").splitlines()
    except Exception:
        return []


def _allow():
    print(json.dumps({}))


def _force_retry_count(inbound_key):
    """Count forced markup-retries for the CURRENT inbound (keyed by its index in the
    transcript). Resets when a new inbound arrives. Returns the incremented count."""
    try:
        st = json.loads(open(_STATE_FILE).read())
    except Exception:
        st = {}
    if st.get("key") == inbound_key:
        st["n"] = int(st.get("n", 0)) + 1
    else:
        st = {"key": inbound_key, "n": 1}
    try:
        os.makedirs(os.path.dirname(_STATE_FILE), exist_ok=True)
        open(_STATE_FILE, "w").write(json.dumps(st))
    except Exception:
        pass
    return st["n"]


def _errored_deliveries(entries, delivery_ids):
    """Ids from `delivery_ids` whose tool_result came back is_error=true.

    Results arrive as `user` entries carrying tool_result blocks, so this walks every entry,
    not just assistant ones. Only an explicit is_error is counted: an id with no result at all
    stays out of this set, which keeps the caller fail-open.
    """
    errored = set()
    if not delivery_ids:
        return errored
    for o, raw in entries:
        m = o.get("message", {})
        if not isinstance(m, dict):
            continue
        c = m.get("content")
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict) or b.get("type") != "tool_result":
                continue
            tid = str(b.get("tool_use_id") or "")
            if tid in delivery_ids and b.get("is_error") is True:
                errored.add(tid)
    return errored


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return _allow()

    # NOTE: stop_hook_active (already nudged once this turn) is honored only for the SOFT
    # path below. The HARD markup case (printed-as-text tool call) bypasses it so a
    # silently-unsent message is always forced to re-send (capped to avoid infinite loops).
    stop_active = bool(data.get("stop_hook_active"))

    tpath = data.get("transcript_path", "")
    if not tpath or not os.path.exists(tpath):
        return _allow()

    entries = []
    for ln in _tail_lines(tpath):
        try:
            entries.append((json.loads(ln), ln))
        except Exception:
            pass
    if not entries:
        return _allow()

    # most recent Telegram inbound = user message carrying a <channel chat_id=...> tag.
    # Match against the DECODED content — the raw JSON line escapes quotes (chat_id=\")
    # which would break the regex.
    last_in_idx, chat_id, last_in_content, system_kind = -1, None, "", None
    for i, (o, raw) in enumerate(entries):
        m = o.get("message", {})
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(b.get("text", "") for b in c if isinstance(b, dict) and b.get("type") == "text")
        if not isinstance(c, str):
            continue
        sm = _SYSTEM_PROMPT_RE.match(c)
        if sm:
            # A platform prompt is the turn being judged now. One named chat = the one it is about;
            # none (reflection, healthcheck) or several (tag ledger) = nothing this guard can pin.
            named = set(_NAMED_CHAT_RE.findall(c))
            last_in_idx, last_in_content = i, c
            chat_id = named.pop() if len(named) == 1 else None
            system_kind = "worker" if sm.group(1) == "СИСТЕМА-" else "platform"
            continue
        if "<channel" not in c:
            continue
        mm = _CHANNEL_RE.search(c)
        if mm and _is_telegram_tag(c):
            last_in_idx, chat_id, last_in_content, system_kind = i, mm.group(1), c, None
        elif mm:
            # A later event from another channel (another channel plugin) is the turn being judged now;
            # whether and where to answer it is that channel's business, not this guard's.
            last_in_idx, chat_id, last_in_content, system_kind = -1, None, "", None
    if last_in_idx < 0 or not chat_id:
        return _allow()
    import hashlib
    # Include the transcript path and entry index: two real turns can contain the same words, and
    # a content-only key would carry the retry cap from the first turn into the second and silently
    # allow another dropped reply.
    # The index alone is not stable: it counts from the start of the 200 KB tail, and every Stop appends lines, so
    # on a long transcript the same inbound got a new index — and a fresh retry cap — on each block.
    # Without a stable id, forced blocks on one reflection exceeded the cap of 2. The entry's uuid is stable.
    in_entry = entries[last_in_idx][0]
    in_id = in_entry.get("uuid") or in_entry.get("timestamp") or last_in_idx
    inbound_identity = f"{tpath}:{in_id}:{last_in_content or ''}"
    inbound_key = hashlib.md5(inbound_identity.encode("utf-8", "ignore")).hexdigest()[:16]

    # since that inbound: was a delivery ATTEMPTED, did it SUCCEED, and what is the final text?
    # Collecting ids (not a bool) because a call that came back is_error=true delivered nothing —
    # counting the mere invocation let a failed reply pass as answered and the user got silence.
    delivery_ids = set()
    delivery_text = {}
    last_text = ""
    last_tool_id = ""
    for o, raw in entries[last_in_idx + 1:]:
        m = o.get("message", {})
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        c = m.get("content")
        if not isinstance(c, list):
            continue
        text_here = ""
        for b in c:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "tool_use":
                last_tool_id = str(b.get("id") or "")
                name = (b.get("name") or "").lower()
                if "telegram" in name and "reply" in name:
                    inp = b.get("input") or {}
                    if str(inp.get("chat_id", "")) == chat_id:
                        tid = str(b.get("id") or "")
                        delivery_ids.add(tid)
                        delivery_text[tid] = str(inp.get("text") or inp.get("message") or "")
                # A voice reply (tg_voice_output via Bash → Telegram sendVoice) IS a
                # delivered answer, even though it never calls the `reply` tool. Without
                # this, the guard would force a redundant TEXT re-send on top of the voice.
                elif name == "bash" and "tg_voice_output" in ((b.get("input") or {}).get("command") or ""):
                    cmd = (b.get("input") or {}).get("command") or ""
                    if re.search(r"--chat(?:-id)?[=\s]+['\"]?" + re.escape(chat_id) + r"(?:['\"]|\s|$)", cmd):
                        delivery_ids.add(str(b.get("id") or ""))
            elif b.get("type") == "text":
                text_here += b.get("text", "") or ""
        if text_here.strip():
            last_text = text_here  # most recent text-bearing assistant message

    # A delivery counts as answered unless its result came back an error. Fail OPEN on a missing
    # result (truncated transcript, turn cut short): only a result we can SEE to be an error
    # revokes the delivery, so this never blocks a turn the old logic would have let through.
    confirmed = set()
    for o, _ in entries[last_in_idx + 1:]:
        content = (o.get("message") or {}).get("content")
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "tool_result" and not block.get("is_error"):
                confirmed.add(str(block.get("tool_use_id") or ""))
    delivered = (delivery_ids & confirmed) - _errored_deliveries(entries[last_in_idx + 1:], delivery_ids)
    # A worker's wake (`СИСТЕМА-…`): only a tool call printed as text is a certain failed send.
    if system_kind == "worker" and not _TOOLCALL_MARKUP_RE.search(last_text or ""):
        return _allow()
    # The turn's LAST tool call was a reply that landed: nothing was done after it, so the terminal text that
    # follows can only be the model narrating what it sent. a 120-character
    # answer went out, the summary after it was longer, the guard twice demanded a re-send, and the client got
    # «Якщо попередні повідомлення раптом не дійшли…». An ack that is followed by work still falls through.
    if (last_tool_id and last_tool_id in delivered and not _TOOLCALL_MARKUP_RE.search(last_text or "")
            and not _PROGRESS_RE.search(delivery_text.get(last_tool_id, "").strip())):
        return _allow()
    # A short progress reply cannot account for a substantial, different terminal answer.
    # Keep this a bounded nudge: deliberate silence and short completed replies still pass.
    if len(last_text) >= MIN_ANSWER_CHARS or _TOOLCALL_MARKUP_RE.search(last_text):
        delivered = {tid for tid in delivered if tid not in delivery_text or
                     (len(delivery_text[tid]) >= MIN_ANSWER_CHARS and not _PROGRESS_RE.search(delivery_text[tid].strip()) and
                      not _TOOLCALL_MARKUP_RE.search(last_text)) or
                     last_text.strip() == delivery_text[tid].strip()}
    if delivered:
        return _allow()  # a delivery landed — nothing to do

    # HARD CASE: the final assistant text contains tool-call MARKUP (a tool call printed as
    # text). The message was NOT sent. Force a real re-send — bypass stop_hook_active and the
    # length/claim checks — capped per inbound so we never loop forever.
    if _TOOLCALL_MARKUP_RE.search(last_text or ""):
        n = _force_retry_count(inbound_key)
        if n <= _FORCE_RETRY_CAP:
            reason = (
                f"STOP-GUARD (HARD): you PRINTED a tool call as plain text instead of invoking "
                f"it — so NOTHING was sent to chat_id={chat_id}. The harness does not execute "
                f"tool-call text. Re-issue it NOW as a REAL tool call (actual tool invocation, "
                f"not text, no <invoke>/<parameter> tags typed in your message). Do not claim it "
                f"was sent until you see a real `sent (id: ...)` tool result. (forced retry {n}/{_FORCE_RETRY_CAP})"
            )
            print(json.dumps({"decision": "block", "reason": reason}))
            return
        # cap reached — stop forcing to avoid an infinite loop; leave a loud note.
        return _allow()

    # PRIVATE-DM DELIVERY CASE: if the agent has clearly composed a real answer, terminal text is
    # never an acceptable completion. This bypasses stop_hook_active because the production loss
    # we are guarding happened after the soft nudge had already been consumed: Claude wrote a
    # concise answer in the terminal, stopped, and the owner received nothing. Groups
    # remain outside this rule because deliberate silence there is common. A short progress phrase
    # also remains permissive. The retry cap prevents a broken reply tool from creating a loop.
    private_dm_answer = (
        not str(chat_id).startswith("-")
        and len((last_text or "").strip()) >= MIN_PRIVATE_DM_ANSWER_CHARS
        and not _PROGRESS_RE.search((last_text or "").strip())
    )
    if private_dm_answer:
        n = _force_retry_count(f"plain:{inbound_key}")
        if n <= _PRIVATE_DM_RETRY_CAP:
            reason = (
                f"STOP-GUARD (PRIVATE DM): you composed a final answer for chat_id={chat_id}, "
                f"but no confirmed Telegram delivery exists. Terminal text is invisible to the "
                f"person. Call the Telegram `reply` tool now with this answer and wait for a "
                f"successful tool result. (forced retry {n}/{_PRIVATE_DM_RETRY_CAP})"
            )
            print(json.dumps({"decision": "block", "reason": reason}))
            return
        return _allow()

    # SOFT CASE: substantial answer or fake-status claim, but no reply tool called.
    if stop_active:
        return _allow()  # already nudged once this turn — let it stop
    claims_sent = bool(_CLAIM_RE.search(last_text))
    if len(last_text) < MIN_ANSWER_CHARS and not claims_sent:
        return _allow()  # no real answer produced — respect the agent's choice not to reply

    reason = (
        f"STOP-GUARD: no confirmed final delivery accounts for this answer to "
        f"chat_id={chat_id}. An earlier progress/ack or reply to another chat is not the final result. "
        f"Terminal text is never delivered, even if it reads as though "
        f"you replied. If you meant to answer that message, call `reply` (chat_id={chat_id}) "
        f"now to actually send it. If you judged the message was not addressed to you / needs "
        f"no reply, you may finish — but do not state or assume you replied when you did not."
    )
    print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    main()
