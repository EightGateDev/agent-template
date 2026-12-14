#!/usr/bin/env python3
"""Handoff note for a fresh Claude session: the last compaction summary + what happened after it.

    session_handoff.py <session.jsonl> <out.md> [archive-dir-name] [reason]

Reads only, prints sizes, never the content. mcp_watchdog uses it when a session that no longer
fits its window is replaced (scripts/context_overflow.py).
"""
from __future__ import annotations

import datetime
import json
import re
import sys

MAX_EVENTS = 200
SR = re.compile(r"<system-reminder>.*?</system-reminder>", re.S)
CH = re.compile(r'<channel source="([^"]*)"([^>]*)>(.*?)</channel>', re.S)
ATTR = re.compile(r'(\w+)="([^"]*)"')

REASONS = {
    "overflow": ("The previous working session overflowed: its context grew past the model window, "
                 "compaction did not help and you could not answer. It was closed and kept in the archive"),
    "idle": ("The previous working session had built up a large context and then nobody wrote for "
             "hours. The first message after such a pause would re-read and re-write the whole old "
             "context, so the session was closed and kept in the archive"),
    "size": ("The previous working session grew to hundreds of MB (mostly images in the history) and "
             "ate so much memory on restart that it endangered the server. It was closed and kept "
             "in the archive"),
    "rolling": ("The working session was cleared so that every model call does not re-read the whole "
                "old conversation (the platform does this regularly during pauses). Chat history "
                "arrives from the database with every message; here are the last events before the "
                "clear. The old session is in the archive"),
}

#: The rolling clear runs several times an hour: its note must stay small enough to read whole.
# Rolling: chat messages whole (up to 1500) — a short clip can cut a step-by-step plan right before
# the value the owner later has to remind the agent of.
LIMITS = {"rolling": (60, 1500)}
ROLLING_NOTE_CHARS = 30_000


def clip(s, n):
    s = re.sub(r"\s+", " ", s or "").strip()
    return s if len(s) <= n else s[:n] + "…"


def texts(content):
    if isinstance(content, str):
        return [content]
    return [b.get("text", "") for b in (content or []) if isinstance(b, dict) and b.get("type") == "text"]


def last_boundary_offset(path):
    """Where the events start: the last compaction, or the one before it when the last one kept a
    verbatim tail (`preservedSegment`) — that tail sits BEFORE the boundary in the file and is not
    in the summary either — and it may be exactly the part the next session has to know about."""
    off = prev = pos = boundaries = 0
    preserved = False
    with open(path, "rb") as fh:
        for raw in fh:
            if b'"compact_boundary"' in raw:
                try:
                    entry = json.loads(raw)
                except ValueError:
                    entry = {}
                if entry.get("subtype") == "compact_boundary":
                    prev, off = off, pos
                    preserved = bool((entry.get("compactMetadata") or {}).get("preservedSegment"))
                    boundaries += 1
            pos += len(raw)
    return (prev if preserved else off), pos, boundaries


DIGEST_EVENTS = 12
DIGEST_CHARS = 4500
DIGEST_LINE = 500


def build(path, out, archive="session-archive", reason="overflow", digest=None) -> str:
    """`digest` (a list) receives the last few events: the rolling clear hands them to the next
    session inline, so it knows what it was doing without opening the note."""
    max_events, clip_n = LIMITS.get(reason, (MAX_EVENTS, 600))
    off, total, boundaries = last_boundary_offset(path)
    summary, events = None, []
    with open(path, "rb") as fh:
        fh.seek(off)
        for raw in fh:
            try:
                o = json.loads(raw)
            except ValueError:
                continue
            if o.get("isSidechain"):
                continue
            msg = o.get("message") or {}
            ts = (o.get("timestamp") or "")[:16].replace("T", " ")
            if o.get("type") == "user":
                if o.get("isCompactSummary"):
                    summary = "\n".join(texts(msg.get("content")))
                    continue
                for t in texts(msg.get("content")):
                    t = SR.sub("", t)
                    m = CH.search(t)
                    if m:
                        a = dict(ATTR.findall(m.group(2)))
                        src = "Telegram" if "telegram" in m.group(1) else m.group(1)
                        events.append(f"- {ts} UTC · {src} chat {a.get('chat_id', '?')} · {a.get('user', '?')}: "
                                      f"{clip(m.group(3), clip_n)}")
                    elif t.strip() and not t.lstrip().startswith(("<command-", "<local-command", "Caveat:")):
                        events.append(f"- {ts} UTC · terminal/system: {clip(t, min(400, clip_n))}")
            elif o.get("type") == "assistant":
                if o.get("isApiErrorMessage"):
                    continue          # «Prompt is too long» ×86 tells the next session nothing
                for b in msg.get("content") or []:
                    if not isinstance(b, dict):
                        continue
                    if b.get("type") == "text" and b.get("text", "").strip():
                        events.append(f"- {ts} UTC · me (note): {clip(b['text'], min(400, clip_n))}")
                    elif b.get("type") == "tool_use" and b.get("name", "").endswith("__reply"):
                        inp = b.get("input") or {}
                        files = inp.get("files") or []
                        extra = f" (+{len(files)} file(s))" if files else ""
                        events.append(f"- {ts} UTC · me → chat {inp.get('chat_id', '?')}: "
                                      f"{clip(inp.get('text', ''), clip_n)}{extra}")
    events = events[-max_events:]
    if reason == "rolling":                   # whole messages, but the note stays one Read
        while len(events) > 10 and sum(len(e) + 1 for e in events) > ROLLING_NOTE_CHARS:
            events.pop(0)
    if digest is not None:
        tail, size = [], 0
        for line in reversed(events[-DIGEST_EVENTS:]):
            line = clip(line, DIGEST_LINE)
            if size + len(line) > DIGEST_CHARS:
                break
            tail.append(line)
            size += len(line) + 1
        digest.extend(reversed(tail))
    doc = [
        f"# Context handoff after a session restart ({datetime.date.today():%Y-%m-%d})",
        "",
        REASONS.get(reason, REASONS["overflow"]),
        f"(`.claude/{archive}/` — do not read it whole, it is huge); you start from a clean session.",
        "Persona, memory, tasks and chat history are in place.",
        "",
        "## Last summary of the previous session",
        "",
        summary.strip() if summary else "(no summary found — see the events below)",
        "",
        f"## What happened after it (last {len(events)} events, UTC)",
        "",
        *events,
        "",
    ]
    with open(out, "w", encoding="utf-8") as fh:
        fh.write("\n".join(doc))
    return (f"session={total / 1e6:.0f}MB boundaries={boundaries} tail_from={off / 1e6:.0f}MB "
            f"summary_chars={len(summary or '')} events={len(events)}")


if __name__ == "__main__":
    a = sys.argv[1:]
    print(build(a[0], a[1], a[2] if len(a) > 2 else "session-archive", a[3] if len(a) > 3 else "overflow"))
