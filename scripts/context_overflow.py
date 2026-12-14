#!/usr/bin/env python3
"""Is the Claude session stuck because its context no longer fits, and did compaction fail?

mcp_watchdog asks this once a minute. The answer comes from the
session transcript alone: the API's own «prompt is too long: N tokens > M maximum», the compaction
boundaries Claude Code writes (preTokens / postTokens), and the usage of the last reply that worked.

Failure mode: a flood of input pushes the context past the 1M window, autocompaction runs twice and
leaves more than the window (it keeps the fresh tail verbatim), and every later request fails with
«Prompt is too long» for hours, until a person runs /clear.

The watchdog may wipe a session only on evidence that compaction cannot help — it must catch the
compaction failure itself, and never wipe because a single prompt was too big while the context is
still normal. So a reset needs ALL of:
  * requests keep failing: ≥ 2 «Prompt is too long» since the last reply that worked, the first one
    ≥ 10 min ago, the latest within 30 min;
  * the context was big before that: the last working reply already used ≥ 50% of the window
    (a single oversized input into a normal context never qualifies);
  * and proof that compaction did not or cannot make room: a compaction after that reply left
    ≥ 90% of the window, or recorded a failure, or the window was ≥ 85% full and the failures have
    gone on ≥ 20 min with no compaction at all (the pre-2.1.288 CLI never retries after the first).
Everything else that fails with «Prompt is too long» is reported, never wiped.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

DEFAULT_WINDOW = 1_000_000          # Sonnet 5.x / Opus 4.8+ are natively 1M
SMALL_WINDOW = 200_000              # Haiku
FAIL_MIN = 2
STUCK_AFTER_S = 10 * 60
NO_COMPACT_AFTER_S = 20 * 60
ACTIVE_WITHIN_S = 30 * 60
BIG_BEFORE = 0.50
FULL_BEFORE = 0.85
LEFT_AFTER_COMPACT = 0.90
CHUNK = 4 << 20
MAX_SCAN = 64 << 20                 # a wedged session can sit ~20 MB after its last good reply

_PTL = re.compile(r"prompt is too long:\s*([\d,]+)\s*tokens\s*>\s*([\d,]+)", re.I)
_COMPACT_FAILED = ("compaction failed", "conversation too long. press esc", "failed to compact")


def _ts(entry: dict) -> float:
    from datetime import datetime
    raw = entry.get("timestamp")
    if not isinstance(raw, str):
        return 0.0
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _text(entry: dict) -> str:
    parts = [str(entry.get("errorDetails") or ""), str(entry.get("content") or "")]
    content = (entry.get("message") or {}).get("content")
    if isinstance(content, str):
        parts.append(content)
    elif isinstance(content, list):
        parts += [str(b.get("text", "")) for b in content if isinstance(b, dict)]
    return " ".join(parts)


def _is_ptl(entry: dict, text: str) -> bool:
    return entry.get("isApiErrorMessage") is True and "prompt is too long" in text.lower()


def _usage(entry: dict) -> int:
    u = (entry.get("message") or {}).get("usage") or {}
    return sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                             "cache_creation_input_tokens"))


def _is_ok(entry: dict) -> bool:
    msg = entry.get("message") or {}
    return (entry.get("type") == "assistant" and not entry.get("isApiErrorMessage")
            and msg.get("model") not in (None, "<synthetic>") and _usage(entry) > 0)


def _relevant(raw: bytes) -> bool:
    return (b'"type":"assistant"' in raw or b'"compact_boundary"' in raw
            or b"ompaction failed" in raw or b"Conversation too long" in raw)


def _entries_since_last_ok(path: Path):
    """(last working reply, entries after it oldest first) — read backwards, at most MAX_SCAN."""
    after: list = []
    with path.open("rb") as fh:
        end = fh.seek(0, 2)
        pos, carry, scanned = end, b"", 0
        while pos > 0 and scanned < MAX_SCAN:
            step = min(CHUNK, pos)
            pos -= step
            scanned += step
            fh.seek(pos)
            block = fh.read(step) + carry
            lines = block.split(b"\n")
            carry = lines.pop(0) if pos > 0 else b""
            for raw in reversed(lines):
                if not raw.strip() or not _relevant(raw):
                    continue
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue
                if entry.get("isSidechain"):
                    continue
                if _is_ok(entry):
                    after.reverse()
                    return entry, after
                after.append(entry)
    after.reverse()
    return None, after


def scan(path) -> dict:
    """Facts from one transcript: the last working reply and what failed or compacted after it."""
    last_ok, after = _entries_since_last_ok(Path(path))
    failures, compactions, compact_errors = [], [], []
    for entry in after:
        text = _text(entry)
        if entry.get("type") == "system" and entry.get("subtype") == "compact_boundary":
            meta = entry.get("compactMetadata") or {}
            compactions.append({"at": _ts(entry), "pre": int(meta.get("preTokens") or 0),
                                "post": int(meta.get("postTokens") or 0),
                                "trigger": meta.get("trigger")})
        elif _is_ptl(entry, text):
            m = _PTL.search(text)
            failures.append({"at": _ts(entry),
                             "tokens": int(m.group(1).replace(",", "")) if m else 0,
                             "max": int(m.group(2).replace(",", "")) if m else 0})
        elif any(k in text.lower() for k in _COMPACT_FAILED):
            compact_errors.append(_ts(entry))
    return {
        "last_ok": {"at": _ts(last_ok), "used": _usage(last_ok),
                    "model": (last_ok.get("message") or {}).get("model")} if last_ok else None,
        "failures": failures, "compactions": compactions, "compact_errors": compact_errors,
    }


def window_of(facts: dict) -> int:
    env = os.environ.get("CONTEXT_WINDOW_TOKENS", "").strip()
    if env.isdigit():
        return int(env)
    stated = [f["max"] for f in facts.get("failures", []) if f.get("max")]
    if stated:
        return max(stated)
    model = ((facts.get("last_ok") or {}).get("model") or "").lower()
    return SMALL_WINDOW if "haiku" in model else DEFAULT_WINDOW


def decide(facts: dict, now: float) -> dict:
    """{'verdict': 'ok'|'alert'|'reset', 'why': str, ...numbers for the log}."""
    fails = facts.get("failures") or []
    if len(fails) < FAIL_MIN:
        return {"verdict": "ok", "why": "no repeated «Prompt is too long»"}
    window = window_of(facts)
    first, last = fails[0]["at"], fails[-1]["at"]
    used = (facts.get("last_ok") or {}).get("used", 0)
    info = {"window": window, "failures": len(fails), "first_failure_age_s": int(now - first),
            "used_before": used, "tokens_now": max(f["tokens"] for f in fails)}
    if now - last > ACTIVE_WITHIN_S:
        return {"verdict": "ok", "why": "the failures stopped", **info}
    if now - first < STUCK_AFTER_S:
        return {"verdict": "ok", "why": "failing for less than 10 min — compaction may still fix it", **info}

    if used < BIG_BEFORE * window:
        return {"verdict": "alert", **info,
                "why": "«Prompt is too long», but the context was not big before it — maybe one "
                       "oversized input; not wiping"}
    left = [c for c in facts.get("compactions") or [] if c["post"] >= LEFT_AFTER_COMPACT * window]
    if left:
        return {"verdict": "reset", **info, "compaction_post": left[-1]["post"],
                "why": f"compaction left {left[-1]['post']:,} tokens of a {window:,} window and "
                       f"requests keep failing"}
    if facts.get("compact_errors"):
        return {"verdict": "reset", **info, "why": "compaction itself failed and requests keep failing"}
    if (not facts.get("compactions") and used >= FULL_BEFORE * window and len(fails) >= 3
            and now - first >= NO_COMPACT_AFTER_S):
        return {"verdict": "reset", **info,
                "why": "the window was full and no compaction happened for 20 min of failures"}
    return {"verdict": "alert", **info,
            "why": "«Prompt is too long» persists, but compaction did not prove it cannot help"}


def check(path, now: float) -> dict:
    return decide(scan(path), now)


if __name__ == "__main__":
    import sys
    import time
    print(json.dumps(check(sys.argv[1], time.time()), ensure_ascii=False, indent=1))
