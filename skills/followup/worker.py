#!/usr/bin/env python3
"""Owner follow-up WAKER — systemd timer, every 60s. The dumb alarm clock.

Wakes the agent's MAIN tmux session with a "СИСТЕМА-ФОЛОУАП" prompt listing
messages that have been waiting for the OWNER's reaction for >= 5 minutes. The
worker never decides whether to ping the owner, never writes message text, never
touches Telegram — the main session is the only brain (same contract as
skills/proactive/pulse_worker.py).

Rails:
  - OFF unless FOLLOWUP_WATCH=1 (dormant by default)
  - per-trigger dedupe: one nudge per hanging message, never a repeat
  - MIN_GAP_MIN between nudges (a burst of group traffic is one nudge, not six)
  - quiet hours in the owner's timezone (no 03:00 nudges)
  - session must be idle at the Claude prompt (same gate as vikunja reminders)

Safety: state is written BEFORE the inject, so a crashed or distracted agent
re-nudges nothing and can never spin the loop.

.env knobs:
  FOLLOWUP_WATCH=1                 # required — feature is off without it
  FOLLOWUP_MIN_MINUTES=5           # how long the owner may stay silent
  FOLLOWUP_MAX_HOURS=12            # older than this is history, not a miss
  FOLLOWUP_QUIET=23-8              # do-not-disturb window, owner-local
  FOLLOWUP_OWNER_NAMES=анн,anna     # name stems that mean "aimed at the owner"
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import followup  # noqa: E402
from waker import session_ready, wake_session as _wake_session  # noqa: E402,F401

AGENT_DIR = Path(os.environ.get("AGENT_DIR", str(Path.cwd())))
MESSAGES_DB = AGENT_DIR / ".claude" / "channels" / "telegram" / "messages.db"
MIN_GAP_MIN = 15


def load_env() -> dict:
    """Merge .env into a dict (same helper as skills/vikunja/reminder_worker.py)."""
    env: dict = {}
    f = AGENT_DIR / ".env"
    if f.exists():
        for line in f.read_text(errors="replace").splitlines():
            s = line.strip()
            if "=" in s and not s.startswith("#"):
                k, v = s.split("=", 1)
                env[k.strip()] = v.strip().strip('"\'')
    return {**os.environ, **env}


# session_ready comes from _shared/waker.py — it used to be a hand-copied clone of the
# reminder_worker gate, so fixes to one copy never reached the other three.


def wake_session(session: str, text: str) -> bool:
    """Inject one-line text as a prompt; failures land in this skill's own log."""
    return _wake_session(session, text, lambda m: followup.log_line(AGENT_DIR, m))


def parse_quiet(raw: str) -> tuple[int, int]:
    """'23-8' → (23, 8); anything unparseable falls back to the default window."""
    try:
        a, b = raw.split("-", 1)
        start, end = int(a), int(b)
        if 0 <= start <= 23 and 0 <= end <= 23:
            return start, end
    except Exception:
        pass
    return followup.DEFAULT_QUIET


def decide(candidates: list[dict], last_nudge_at: datetime | None,
           now_utc: datetime, local_hour: int, quiet: tuple[int, int]) -> str:
    """Pure gate logic → 'none' | 'quiet' | 'min-rail' | 'wake'."""
    if not candidates:
        return "none"
    if followup.in_quiet_hours(local_hour, quiet):
        return "quiet"
    if last_nudge_at is not None and now_utc - last_nudge_at < timedelta(minutes=MIN_GAP_MIN):
        return "min-rail"
    return "wake"


def run() -> None:
    env = load_env()
    if (env.get("FOLLOWUP_WATCH") or "").strip().lower() not in ("1", "true", "yes", "on"):
        return  # dormant — the only way this feature ever runs is an explicit opt-in

    owner = env.get("TELEGRAM_OWNER_ID", "").strip()
    if not owner or not MESSAGES_DB.exists():
        return  # not paired yet / no history — stay silent

    session = env.get("TMUX_SESSION") or env.get("AGENT_NAME") or AGENT_DIR.name
    names = [n for n in (env.get("FOLLOWUP_OWNER_NAMES") or "").split(",") if n.strip()]
    if not names:
        followup.log_line(AGENT_DIR, "FOLLOWUP_OWNER_NAMES порожній — нічого детектувати")
        return

    try:
        min_minutes = int(env.get("FOLLOWUP_MIN_MINUTES") or followup.DEFAULT_MIN_MINUTES)
        max_hours = int(env.get("FOLLOWUP_MAX_HOURS") or followup.DEFAULT_MAX_HOURS)
    except ValueError:
        min_minutes, max_hours = followup.DEFAULT_MIN_MINUTES, followup.DEFAULT_MAX_HOURS
    quiet = parse_quiet(env.get("FOLLOWUP_QUIET") or "")

    tz_name = env.get("AGENT_TIMEZONE") or env.get("TZ") or "UTC"
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc

    now = datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    state = followup.load_state(AGENT_DIR)
    nudged = state.get("nudged") or {}

    rows = followup.read_rows(str(MESSAGES_DB), now_ms)
    candidates = followup.find_candidates(
        rows, owner_id=owner, owner_chat_id=owner, owner_names=names,
        now_ms=now_ms, min_minutes=min_minutes, max_hours=max_hours,
    )
    candidates = followup.fresh_candidates(candidates, nudged)

    last_nudge_at = None
    if state.get("last_nudge_at"):
        try:
            last_nudge_at = datetime.fromisoformat(state["last_nudge_at"].replace("Z", "+00:00"))
        except Exception:
            last_nudge_at = None

    action = decide(candidates, last_nudge_at, now, now.astimezone(tz).hour, quiet)
    if action != "wake":
        if action in ("quiet", "min-rail"):
            followup.log_line(AGENT_DIR, f"{len(candidates)} кандидат(ів), але {action} — чекаю")
        return
    if not session_ready(session):
        followup.log_line(AGENT_DIR, f"є фолоуап, але сесія '{session}' зайнята — наступний тік")
        return

    # SAFETY FIRST: remember the triggers BEFORE injecting, so a wedged or
    # distracted turn can never make the same message nudge twice.
    for c in candidates:
        nudged[c["chat_id"]] = c["ts"]
    state["nudged"] = {k: v for k, v in nudged.items()
                       if now_ms - int(v) <= max_hours * 3600 * 1000 * 2}
    state["last_nudge_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    followup.save_state(AGENT_DIR, state)

    if wake_session(session, followup.build_prompt(candidates, owner)):
        which = ", ".join(f"{c['chat_id']}({c['age_min']}хв)" for c in candidates[:4])
        followup.log_line(AGENT_DIR, f"розбудив сесію: {which}")


if __name__ == "__main__":
    run()
