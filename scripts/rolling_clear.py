#!/usr/bin/env python3
"""Rolling session clear: `/clear` the live Claude session whenever its context has grown past a
threshold and the agent is quiet — so every API call stops re-reading hours of old turns.

Why: cache READS dominate token use. A call re-reads the whole context, so reads = calls × context.
A long-lived session sits between the start-up part (CLAUDE.md, tools, system prompt) and the
auto-compact threshold, and most of every read is old conversation. Chat history comes back on each
prompt from messages.db (the history slots of ctx_slot), memory and rules are read on demand, so the
old turns mostly cost and seldom help.

`/clear` keeps the process — the Telegram plugin stays connected, nothing restarts. On Claude Code
2.1.x: SessionEnd reason=clear → SessionStart source=clear with a new session id, the new transcript
appears at once, background shells survive the clear (so we wait for them: the pane footer shows
«· N shell»).

An earlier "clear cycle" design lost context in three ways; each is closed here:
  1. recency — nothing is cleared while anyone wrote within QUIET_S, a staff DM within STAFF_QUIET_S,
     or a reply is owed (reply_debt / find_stuck_inbound in the watchdog);
  2. no nudge — a handoff note (scripts/session_handoff.py, reason «rolling») is written first and
     hooks/ctx_core.py points every chat to it once within an hour;
  3. no cooldown — EVERY_S between clears.

This module is pure (tests: scripts/test_rolling_clear.py); scripts/mcp_watchdog.py acts on it.
.env: ROLLING_CLEAR=off|alert|on (default off), ROLLING_CLEAR_TOKENS, ROLLING_CLEAR_QUIET_S,
ROLLING_CLEAR_STAFF_QUIET_S, ROLLING_CLEAR_EVERY_S.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

TAIL_BYTES = 8 << 20

#: Footer of an idle Claude Code pane while background subagents run: «· 1 agent ·». «← for agents»
#: carries no number and does not match. Shells are judged by process age instead (young_shells):
#: an agent can keep «9 shells» for days — wait loops like `until ! pgrep -f x.sh` that find
#: themselves and never end — and a footer check would block the clear forever.
_BACKGROUND_RE = re.compile(r"·\s*\d+\s+(?:agents?|tasks?|local agents?)\b")
SHELL_MARK = "/shell-snapshots/snapshot-"


@dataclass(frozen=True)
class Config:
    mode: str = "off"
    tokens: int = 160_000
    quiet_s: float = 90
    # 30 min, not 10: an owner who goes quiet for 10 min mid-task would otherwise get a clear between
    # two steps, and the agent would then doubt a decision it had made itself an hour earlier.
    staff_quiet_s: float = 1800
    every_s: float = 600
    shell_max_age_s: float = 1800

    @classmethod
    def from_env(cls, env=os.environ) -> "Config":
        """ROLLING_CLEAR, ROLLING_CLEAR_TOKENS, … from the environment (the agent's .env)."""
        def get(suffix):
            return env.get(f"ROLLING_CLEAR{suffix}")

        def num(suffix, default, cast=float):
            try:
                return cast(get(suffix) or default)
            except (TypeError, ValueError):
                return default
        mode = (get("") or "off").strip().lower()
        if mode not in ("off", "alert", "on"):
            mode = "off"
        return cls(mode=mode,
                   tokens=num("_TOKENS", cls.tokens, int),
                   quiet_s=num("_QUIET_S", cls.quiet_s),
                   staff_quiet_s=num("_STAFF_QUIET_S", cls.staff_quiet_s),
                   every_s=num("_EVERY_S", cls.every_s),
                   shell_max_age_s=num("_SHELL_MAX_AGE_S", cls.shell_max_age_s))


def _ts(raw) -> float:
    from datetime import datetime
    if not isinstance(raw, str):
        return 0.0
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def transcript_facts(path: Path, tail_bytes: int = TAIL_BYTES) -> dict:
    """Context of the last real API call, timestamp of the last entry, and whether the session has
    already been compacted or cleared since (tokens then belong to the old context)."""
    facts = {"tokens": 0, "last_entry": 0.0, "last_call": 0.0}
    try:
        with path.open("rb") as fh:
            size = fh.seek(0, 2)
            fh.seek(max(0, size - tail_bytes))
            if size > tail_bytes:
                fh.readline()
            for raw in fh:
                if b'"timestamp"' not in raw:
                    continue
                is_call = b'"type":"assistant"' in raw and b'"usage"' in raw
                is_boundary = b'"compact_boundary"' in raw
                try:
                    entry = json.loads(raw)
                except ValueError:
                    continue
                ts = _ts(entry.get("timestamp"))
                if ts:
                    facts["last_entry"] = max(facts["last_entry"], ts)
                if is_boundary and entry.get("subtype") == "compact_boundary":
                    post = (entry.get("compactMetadata") or {}).get("postTokens")
                    facts["tokens"] = int(post or 0)
                    continue
                if not is_call:
                    continue
                msg = entry.get("message") or {}
                if entry.get("isApiErrorMessage") or msg.get("model") in (None, "<synthetic>"):
                    continue
                u = msg.get("usage") or {}
                ctx = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens",
                                                       "cache_creation_input_tokens"))
                if ctx > 0:
                    facts["tokens"] = ctx
                    facts["last_call"] = ts
    except OSError:
        pass
    return facts


def young_shells(rows, max_age_s: float) -> list:
    """Background Bash shells of the session younger than max_age_s, from (pid, age_s, args) rows of
    claude's children. Their result reports back into the session that started them; an older one is
    a loop that is not going to finish (see _BACKGROUND_RE)."""
    return [pid for pid, age, args in rows if SHELL_MARK in (args or "") and float(age) < max_age_s]


def background_work(pane: str) -> Optional[str]:
    """«2 agents» from the idle footer: subagents that report back into this session."""
    for line in reversed(pane.splitlines()[-6:]):
        m = _BACKGROUND_RE.search(line)
        if m:
            return m.group(0).strip("· ").strip()
    return None


#: A fresh empty input box shows a dim suggestion: «❯ Try "fix lint errors"». Plain capture-pane text
#: loses the dimming, so the suggestion is recognised by its shape.
_PLACEHOLDER_RE = re.compile(r'^❯\s+Try "[^"]*"$')


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
#: Claude Code's prompt suggestion — a guessed next message drawn DIM after «❯» — is not typed text.
#: Read without attributes it looked typed, and the session never rotated.
_DIM_RE = re.compile(r"\x1b\[2m.*?(?:\x1b\[(?:0|22)?m|$)")


def input_box_empty(pane: str, raw: Optional[str] = None) -> bool:
    """The last «❯» line has nothing typed after it (we must not append to someone's half-line).

    raw — the same pane captured with attributes (tmux capture-pane -e): dim ghost text is ignored."""
    if raw:
        for line in reversed(raw.splitlines()):
            plain = _ANSI_RE.sub("", line).strip()
            if plain.startswith("❯"):
                typed = _ANSI_RE.sub("", _DIM_RE.sub("", line.split("❯", 1)[1])).strip()
                return typed == "" or bool(_PLACEHOLDER_RE.match(plain))
        return False
    for line in reversed(pane.splitlines()):
        s = line.strip()
        if s.startswith("❯"):
            return s == "❯" or bool(_PLACEHOLDER_RE.match(s))
    return False


def due(cfg: Config, facts: dict, now: float, *, last_clear: float, last_inbound: float,
        last_staff: float) -> Optional[str]:
    """Why the session should be cleared now, or None. Busy / dialog / owed reply / background work
    are the watchdog's checks (they need the pane and the database); this decides on numbers."""
    tokens = int(facts.get("tokens") or 0)
    if tokens < cfg.tokens:
        return None
    if now - last_clear < cfg.every_s:
        return None
    quiet = now - max(float(facts.get("last_entry") or 0), last_inbound)
    if quiet < cfg.quiet_s:
        return None
    if now - last_staff < cfg.staff_quiet_s:
        return None
    return (f"context {tokens // 1000}K ≥ {cfg.tokens // 1000}K, quiet {quiet:.0f}s, "
            f"staff DM quiet {(now - last_staff) / 60:.0f} min")
