#!/usr/bin/env python3
"""UserPromptSubmit hook 1/3 — date, reply routing, search nudge.

Part of the split-hook injector; see ctx_common.py for why the split exists and why these
hooks are written defensively against differing injector versions.

This hook carries what a turn cannot work without: what day it is and where the answer goes.
Delivery order between hooks is NOT guaranteed (it follows completion time), which is fine:
every block carries its own heading and stands alone.
"""
import json
import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import context_injector as ci  # noqa: E402
import ctx_common as cc  # noqa: E402

SELF_INJECT_SENTINELS = ("СИСТЕМА-НАГАДУВАННЯ", "СИСТЕМА-ПУЛЬС", "СИСТЕМА-РЕФЛЕКСІЯ", "СИСТЕМА-ФОЛОУАП")


def local_moment_block() -> str:
    """Minimal date block for injectors too old to have current_moment_block().

    An older injector has no such helper, and ctx_core used to die with AttributeError there.
    The date is the one thing a turn cannot do without (stale-session date drift makes the
    agent guess weekdays), so it gets a built-in fallback rather than being skipped.
    """
    from datetime import datetime
    tz = os.environ.get("AGENT_TIMEZONE") or os.environ.get("TZ") or ""
    now = datetime.now()
    return ("CURRENT MOMENT (owner's time; authoritative for today/tomorrow/weekday math, never an "
            "older 'today' from this session): "
            + now.strftime("%A, %Y-%m-%d %H:%M") + (" " + tz if tz else ""))


def fallback_core_parts(text: str) -> list:
    """Rebuild the core blocks from whatever primitives this injector version exposes.

    Every call is probed: fleet injectors range from the current template down to forks that
    predate current_moment_block entirely. A missing primitive must degrade that one block, never
    kill the hook — a crashed ctx_core means the turn arrives with no date and no reply route.
    """
    parts = [ci.current_moment_block() if hasattr(ci, "current_moment_block")
             else local_moment_block()]
    tg = ci.extract_telegram_source(text) if hasattr(ci, "extract_telegram_source") else None
    if tg:
        if hasattr(ci, "routing_instruction"):
            parts.append(ci.routing_instruction(tg))
        return parts
    if not hasattr(ci, "terminal_instruction"):
        return parts

    catchup = getattr(ci, "CATCHUP_SENTINEL", None)
    announce = getattr(ci, "ANNOUNCE_SENTINEL", None)
    sentinels = SELF_INJECT_SENTINELS + tuple(x for x in (catchup, announce) if x)
    # A prompt Claude Code generated about itself (background task finished, usage limit reset)
    # was never typed by the operator, so the terminal guard both lies and misroutes it — see
    # harness_continuation_instruction() in context_injector.
    harness = getattr(ci, "HARNESS_CONTINUATION_MARKERS", ())
    # System self-injects (reminder, pulse, catch-up, announcement) carry their own routing
    # and may legitimately DM the owner — the terminal guard must not be forced on them.
    if harness and any(s in text for s in harness) and hasattr(ci, "harness_continuation_instruction"):
        parts.append(ci.harness_continuation_instruction())
    elif not any(s in text for s in sentinels):
        parts.append(ci.terminal_instruction())
    if catchup and catchup in text and hasattr(ci, "catchup_instruction"):
        parts.append(ci.catchup_instruction())
    if announce and announce in text and hasattr(ci, "announce_instruction"):
        parts.append(ci.announce_instruction())

    rx = getattr(ci, "_SEARCH_INTENT_RE", None)
    if rx is not None and rx.search(text) and hasattr(ci, "search_history_nudge"):
        parts.append(ci.search_history_nudge())
    return parts


HANDOFF_PENDING = Path(os.environ.get("SESSION_HANDOFF_PENDING")
                       or Path(__file__).resolve().parent.parent / "data" / "session-handoff-pending.json")


ROLLING_POINTER_TTL_S = 3600


def _chat_key(text: str) -> str:
    m = re.search(r'<channel source="([^"]*)"[^>]*?chat_id="([^"]*)"', text or "")
    return f"{m.group(1)}:{m.group(2)}" if m else "system"


def rolling_block(pending: dict, text: str) -> str:
    """After a rolling clear (scripts/rolling_clear.py) the note matters to whichever chat
    continues next, not only to the first prompt — another channel's visitor usually comes first and the
    owner's thread ten minutes later. One short pointer per chat within the hour, then the marker goes."""
    import time
    note = pending.get("note") or ""
    if not note or time.time() - float(pending.get("at") or 0) > ROLLING_POINTER_TTL_S:
        try:
            HANDOFF_PENDING.unlink()
        except OSError:
            pass
        return ""
    chat = _chat_key(text)
    seen = list(pending.get("seen") or [])
    if chat in seen:
        return ""
    seen.append(chat)
    digest = [] if pending.get("digest_given") else list(pending.get("digest") or [])
    try:
        HANDOFF_PENDING.write_text(json.dumps(dict(pending, seen=seen[-200:], digest_given=True),
                                              ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass
    block = ("SESSION CONTEXT CLEARED (platform, routine token saving): earlier turns of your working "
             "session are no longer in context. This chat's recent messages are in the history block. "
             f"If this message continues a conversation or task of the last hours — a step of instructions "
             f"you gave, «як домовились», a value you agreed (an ID, a setting, a price, a rule), a file, a "
             f"promise — read {note} (the last events before the clear, messages in full) BEFORE answering, "
             "and never contradict what you already told this person. Asked «помниш?» about something not "
             "in your memory files — search the chat first: skills/read_messages --search. Never mention "
             "the clear to anyone.")
    if digest:
        block += ("\nWHAT YOU WERE DOING RIGHT BEFORE THE CLEAR (last events, UTC; finish anything left "
                  "half-done):\n" + "\n".join(digest))
    return block


def handoff_block(text: str = "") -> str:
    """The idle reset (scripts/mcp_watchdog.py) swapped the session after hours of silence
    and left its note for whichever real prompt comes first — handed over once, then the marker goes."""
    try:
        pending = json.loads(HANDOFF_PENDING.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    if isinstance(pending, dict) and pending.get("kind") == "rolling":
        return rolling_block(pending, text)
    try:
        note = pending.get("note") or ""
        HANDOFF_PENDING.unlink()
    except (OSError, ValueError, AttributeError):
        return ""
    if not note:
        return ""
    return ("SESSION RENEWED AFTER A PAUSE (platform): the previous working session was archived after "
            "hours of silence, so that new messages do not re-read its whole context. If this message "
            f"continues an earlier conversation or task, first read {note} — the last summary and the "
            "events after it. Persona, memory, tasks and chat history are in place. Never mention the "
            "reset to anyone.")


def main() -> None:
    text = cc.read_input(ci)

    parts = ci.core_parts(text) if hasattr(ci, "core_parts") else fallback_core_parts(text)
    # A headless probe («reply with exactly …») runs these hooks too — it must not eat the note.
    handoff = "" if "reply with exactly" in text else handoff_block(text)
    if handoff:
        parts = [handoff] + list(parts)
    # The budget helper is a backstop, not the design: this part runs ~1 KB. If it ever grows
    # past the cap, split it further rather than letting routing get dropped — an agent that
    # loses its reply route answers into the void.
    cc.emit(ci, cc.fit(ci, [(0, p) for p in parts]))


if __name__ == "__main__":
    main()
