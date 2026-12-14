#!/usr/bin/env python3
"""Proactive pulse WAKER — systemd timer, every 60s. The dumb alarm clock.

Wakes the agent's MAIN tmux session with a "СИСТЕМА-ПУЛЬС" prompt + a numeric
digest when the agent-scheduled moment arrives. The worker NEVER decides
whether to message the owner, never writes message text, never touches
Telegram — the main session (the persona, with its memory and context) is the
only brain. Rails only:

  - min gap 30 min between pulses (anti-loop)
  - max fallback 24h (agent forgot to schedule / overslept → wake anyway)
  - learned sleep window (owner's activity histogram from messages.db;
    conservative 10:00–21:59 default while history is thin)
  - session must be idle at the Claude prompt (same gate as vikunja reminders)

Safety: next_pulse_at is bumped to now+24h BEFORE the inject, so a crashed or
distracted agent can never stall the loop ("заснув назавжди" is impossible).

Everything is logged to logs/proactive.log (agent-readable — the recurrence-
death lesson: an external worker without an agent-readable log breeds
fabricated explanations).
"""
from __future__ import annotations
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import digest  # noqa: E402
import pulse   # noqa: E402
import topics  # noqa: E402
from waker import session_ready, wake_session as _wake_session  # noqa: E402,F401

AGENT_DIR = Path(os.environ.get("AGENT_DIR", str(Path.cwd())))
MESSAGES_DB = AGENT_DIR / ".claude" / "channels" / "telegram" / "messages.db"
MIN_GAP_MIN = 30
FALLBACK_H = 24
REFLECTION_GAP_H = 20          # at most one reflection per ~day
REFLECTION_FALLBACK = range(2, 6)  # unknown rhythm → reflect 02:00-05:59 local only

# ── daily-contact guarantee (profile `daily`) ────────────────────────────────────────
# Opt-in: PROACTIVE_PROFILE=daily in .env. PROACTIVE_PROFILE=off (the default in .env.example)
# disables every proactive message; anything else keeps the plain pulse.
DAILY_LEAD_H = 2               # deadline fires this long before the owner's night starts
DAILY_RETRY_MIN = 60           # one retry if the agent stayed silent after the deadline
DAILY_MAX_FIRES = 2            # deadline + that one retry; a cap on NAGS, not on initiatives
# The guarantee is a floor, never a ceiling. Nothing here limits how often the agent may
# write on its own: after the first initiative the deadline stops firing for the day, and
# the ordinary pulse carries on at whatever cadence the agent schedules for itself.
# There is deliberately NO "we already talked today" gate. Traffic in the chat does not
# close the day: a reply is something the owner asked for, an initiative is something the
# agent noticed. The failure mode this avoids: the busiest owners would get the LEAST
# proactivity, because every conversation-aware rule would fire for them every single day.
#
# What IS gated is landing on top of a live exchange. A deadline injected seconds before
# the owner sends a message keeps the session busy on the trigger while the owner waits for
# an answer. The guarantee is about the day, not about this minute — so a live exchange
# DEFERS the deadline by minutes, and never cancels it.
DAILY_BUSY_CHAT_MIN = 15       # any message either way this recently = exchange in progress
DAILY_LAST_CALL_MIN = 30       # ...but this close to the owner's night, write regardless


def load_env() -> dict:
    """Merge .env into a dict (same helper as skills/vikunja/reminder_worker.py)."""
    env: dict = {}
    f = AGENT_DIR / ".env"
    if f.exists():
        # Explicit UTF-8: a systemd unit inherits whatever locale the box hands it, and a
        # bare read_text() there decodes with that locale, not the file's real encoding.
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if "=" in s and not s.startswith("#"):
                k, v = s.split("=", 1)
                env[k.strip()] = v.strip().strip('"\'')
    return {**os.environ, **env}


# session_ready comes from _shared/waker.py — it used to be a hand-copied clone of the
# reminder_worker gate, so fixes to one copy never reached the other three.


def wake_session(session: str, text: str) -> bool:
    """Inject one-line text as a prompt; failures land in logs/proactive.log."""
    return _wake_session(session, text, lambda m: pulse.log_line(AGENT_DIR, m))


def decide(now_utc: datetime, next_at: datetime | None, last_pulse_at: datetime | None,
           local_hour: int, hist: list[int] | None) -> str:
    """Pure gate logic → 'not-due' | 'min-rail' | 'sleep' | 'wake'."""
    if next_at is not None and now_utc < next_at:
        return "not-due"
    if last_pulse_at is not None and now_utc - last_pulse_at < timedelta(minutes=MIN_GAP_MIN):
        return "min-rail"
    if digest.is_sleep_hour(local_hour, hist):
        return "sleep"
    return "wake"


def next_awake_hour(local_hour: int, hist: list[int] | None) -> int:
    """First local hour >= local_hour when the owner is awake (wraps midnight)."""
    for i in range(24):
        h = (local_hour + i) % 24
        if not digest.is_sleep_hour(h, hist):
            return h
    return local_hour  # unreachable: is_sleep_hour never bans all 24


def deadline_hour(hist: list[int] | None) -> int:
    """Local hour the daily guarantee fires — DAILY_LEAD_H before the owner's night."""
    return (digest.sleep_start_hour(hist) - DAILY_LEAD_H) % 24


def decide_daily(profile: str, local_now: datetime, wrote_today: bool,
                 hist: list[int] | None, fires_today: int,
                 minutes_since_last_fire: float | None,
                 minutes_since_any_msg: float | None = None) -> str:
    """Pure gate for the daily-contact guarantee.

    → 'off' | 'covered' | 'already-fired' | 'not-yet' | 'busy-chat' | 'deadline'

    `wrote_today` counts ONLY the agent's own logged initiatives. Replies to the owner and
    scheduled Vikunja reminders do not close the day, and neither does a chat full of
    today's conversation.

    The guarantee lives HERE, in code, and not in SKILL.md, for one reason: left to the
    model alone, silence wins almost every time and only rarely because the owner asked for
    it. A guarantee written only as a sentence becomes one more well-argued `silent`.
    """
    if profile != "daily":
        return "off"
    if wrote_today:
        return "covered"
    if fires_today >= DAILY_MAX_FIRES:
        return "already-fired"
    if fires_today > 0 and (minutes_since_last_fire is None
                            or minutes_since_last_fire < DAILY_RETRY_MIN):
        return "already-fired"

    if digest.is_sleep_hour(local_now.hour, hist):
        return "sleep"
    hour_now = local_now.hour + local_now.minute / 60
    if hour_now < deadline_hour(hist):
        return "not-yet"

    # Live exchange → wait for the lull. Deferring costs the owner nothing; interrupting
    # costs him the answer he is waiting for right now. The last-call window keeps this
    # from eating the whole evening: past it, the day would simply be lost.
    # Wrap past midnight: an owner whose night starts at 00:00 would otherwise get a NEGATIVE
    # distance to sleep at 22:00, the deferral would never apply, and the gate would keep
    # interrupting live exchanges.
    sleep_h = digest.sleep_start_hour(hist)
    minutes_to_sleep = ((sleep_h - hour_now) % 24) * 60
    if (minutes_since_any_msg is not None
            and minutes_since_any_msg < DAILY_BUSY_CHAT_MIN
            and minutes_to_sleep > DAILY_LAST_CALL_MIN):
        return "busy-chat"
    return "deadline"


def build_daily_prompt(owner: str, digest_line: str, n_topics: int) -> str:
    return (
        "СИСТЕМА-ПУЛЬС (ДОБОВИЙ ДЕДЛАЙН): сьогодні ти власнику ще нічого СВОГО не дав "
        f"(chat_id={owner}). Мовчання зараз — не варіант: візьми найкращу тему з "
        f"proactive/topics.json (кандидатів: {n_topics}) і напиши коротке живе "
        "повідомлення через Telegram reply-тул. Порожній файл — розділ «Фолбек» у "
        "skills/proactive/SKILL.md. Єдиний виняток, що скасовує це: пряма вказівка "
        "власника писати рідше — тоді залишся в тиші й познач це причиною. НАПРИКІНЦІ "
        "ОБОВ'ЯЗКОВО два виклики: python3 skills/proactive/pulse.py log 'wrote: <що і чому>' "
        "ТА python3 skills/proactive/pulse.py next '<коли>' --note 'чому' — лишились ще "
        "приводи на сьогодні, став пульс на сьогодні; це мінімум на добу, не стеля. "
        f"— ДАЙДЖЕСТ — {digest_line}"
    )


def decide_reflection(now_utc: datetime, last_reflection_at: datetime | None,
                      local_hour: int, hist: list[int] | None) -> str:
    """Nightly reflection gate → 'not-due' | 'owner-awake' | 'wake'.

    Reflection lives INSIDE the owner's sleep window — exactly where the pulse is
    forbidden — so the agent tidies its memory while the owner sleeps. When the
    rhythm is unknown (thin history) the conservative pulse default would make
    "sleep" cover 22:00-09:59, which is far too wide for waking the box every
    night — use a tight fallback window instead.
    """
    if last_reflection_at is not None and now_utc - last_reflection_at < timedelta(hours=REFLECTION_GAP_H):
        return "not-due"
    known = hist is not None and digest.sleep_hours(hist) is not None
    asleep = digest.is_sleep_hour(local_hour, hist) if known else (local_hour in REFLECTION_FALLBACK)
    return "wake" if asleep else "owner-awake"


def build_reflection_prompt(digest_line: str) -> str:
    return (
        "СИСТЕМА-РЕФЛЕКСІЯ: нічна консолідація памʼяті — ВНУТРІШНЯ робота, власнику "
        "НІЧОГО не писати (жодних reply, жодних повідомлень). Зроби за розділом "
        "«Нічна рефлексія» у skills/proactive/SKILL.md: перечитай останню добу розмов, "
        "онови persona/MEMORY.md і topic-файли, persona/motivation_profile.md, почисть "
        "persona/open_loops.md, онови прогрес у persona/goals.md, занотуй патерни. "
        "НАПРИКІНЦІ ОБОВ'ЯЗКОВО: python3 skills/proactive/pulse.py log "
        "'reflection: <1 рядок що зробив>'. pulse.py next НЕ чіпай — графік пульсів "
        f"не твоя справа зараз. — ЦИФРИ — {digest_line}"
    )


def build_prompt(owner: str, digest_line: str) -> str:
    return (
        "СИСТЕМА-ПУЛЬС: твій момент вирішити, чи написати власнику першим "
        f"(chat_id={owner}). Прочитай skills/proactive/SKILL.md і persona/open_loops.md "
        "та виріши за протоколом (три фільтри). Дефолт — МОВЧАТИ; тиша — нормальний "
        "результат. Якщо пишеш — через Telegram reply-тул. НАПРИКІНЦІ ОБОВ'ЯЗКОВО два "
        "виклики: python3 skills/proactive/pulse.py log 'wrote|silent: причина' ТА "
        # No example interval here on purpose: a sample like `+36h` in the prompt gets copied
        # verbatim and becomes the de-facto cadence.
        "python3 skills/proactive/pulse.py next '<коли>' --note 'чому саме тоді' "
        "(під ритм власника; якщо нічого не дозріває — не далі, ніж до завтра). "
        "Це системний тригер без channel-тегу — маршрутизацію зроби сам. "
        f"— ДАЙДЖЕСТ — {digest_line}"
    )


def _daily_confirmed(owner: str, tz, now_utc: datetime, local_date) -> bool:
    """`wrote` in the log AND (an outbound row today OR a stale DB that cannot confirm)."""
    if local_date not in pulse.wrote_local_dates(AGENT_DIR, tz):
        return False
    if not MESSAGES_DB.exists():
        return True
    db = str(MESSAGES_DB)
    if digest.db_is_stale(db, now_utc):
        return True
    return local_date in digest.out_local_dates(db, owner, tz, now_utc, days=1)


def _run_daily(env: dict, session: str, owner: str, tz, now_utc: datetime,
               local_now: datetime, hist, state: dict) -> bool:
    """The daily-contact track. Returns True when it consumed the tick."""
    today = local_now.date()
    daily = state.get("daily") or {}
    if daily.get("date") != today.isoformat():
        daily = {"date": today.isoformat(), "fires": 0, "last_fire_at": None}

    minutes_since_fire = None
    if daily.get("last_fire_at"):
        try:
            minutes_since_fire = (now_utc - pulse.parse_iso(daily["last_fire_at"])).total_seconds() / 60
        except Exception:
            minutes_since_fire = None

    minutes_since_msg = None
    if MESSAGES_DB.exists():
        last_msg = digest.last_msg_ms(str(MESSAGES_DB), owner, now_utc)
        if last_msg:
            minutes_since_msg = (now_utc.timestamp() * 1000 - last_msg) / 60000

    verdict = decide_daily(
        profile="daily",
        local_now=local_now,
        wrote_today=_daily_confirmed(owner, tz, now_utc, today),
        hist=hist,
        fires_today=int(daily.get("fires") or 0),
        minutes_since_last_fire=minutes_since_fire,
        minutes_since_any_msg=minutes_since_msg,
    )

    if verdict == "already-fired" and int(daily.get("fires") or 0) >= DAILY_MAX_FIRES \
            and not daily.get("missed_logged"):
        # The agent was told twice and still said nothing. That is a behaviour defect, and
        # it has to leave a mark that can be counted — silence about silence hides it.
        daily["missed_logged"] = True
        state["daily"] = daily
        pulse.save_state(AGENT_DIR, state)
        pulse.log_line(AGENT_DIR, "daily-missed → доба закрилась без ініціативи агента")
        return False

    if verdict != "deadline":
        return False
    if not session_ready(session):
        pulse.log_line(AGENT_DIR, f"daily-deadline due but session '{session}' not ready")
        return True  # hold the tick: retry next minute, do not fall through to the pulse

    n_topics = 0
    try:
        n_topics = topics.refresh(AGENT_DIR, owner, tz, now_utc)
    except Exception as e:
        pulse.log_line(AGENT_DIR, f"topics refresh failed: {e}")

    # Persist BEFORE the inject — same rail that keeps the pulse and the reflection from
    # re-firing every 60s if the turn wedges.
    daily["fires"] = int(daily.get("fires") or 0) + 1
    daily["last_fire_at"] = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    state["daily"] = daily
    pulse.save_state(AGENT_DIR, state)

    digest_line = digest.build_digest(str(MESSAGES_DB), owner, tz, now_utc) \
        if MESSAGES_DB.exists() else "історії повідомлень ще нема"
    if wake_session(session, build_daily_prompt(owner, digest_line, n_topics)):
        pulse.log_line(
            AGENT_DIR,
            f"woke session for daily-deadline (спроба {daily['fires']}/{DAILY_MAX_FIRES}, "
            f"тем: {n_topics})")
    return True


def proactive_off(env: dict) -> bool:
    """PROACTIVE_PROFILE=off: the agent never starts a conversation — no launch checklist, no daily contact,
    no silence nudge, no pulse it scheduled itself. Only the night reflection stays: it is internal and
    writes to nobody."""
    return (env.get("PROACTIVE_PROFILE") or "").strip().lower() == "off"


def run() -> None:
    env = load_env()
    off = proactive_off(env)
    if env.get('PROACTIVE_PROFILE') == 'daily':
        import daily_runtime
        result=daily_runtime.main()
        if result!='quiet':return
        # Preserve Claude's existing quiet-hour memory reflection, without legacy sends.
    owner = env.get("TELEGRAM_OWNER_ID", "")
    if not owner:
        return  # not paired yet — stay silent
    session = env.get("TMUX_SESSION") or env.get("AGENT_NAME") or AGENT_DIR.name

    tz_name = env.get("AGENT_TIMEZONE") or env.get("TZ") or "UTC"
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = timezone.utc

    now = datetime.now(timezone.utc)
    state = pulse.load_state(AGENT_DIR)
    next_at = None
    if state.get("next_pulse_at"):
        try:
            next_at = pulse.parse_iso(state["next_pulse_at"])
        except Exception:
            next_at = None
    last_pulse_at = None
    if state.get("last_pulse_at"):
        try:
            last_pulse_at = pulse.parse_iso(state["last_pulse_at"])
        except Exception:
            last_pulse_at = None

    hist = digest.activity_histogram(str(MESSAGES_DB), owner, tz) if MESSAGES_DB.exists() else None
    local_now = now.astimezone(tz)
    local_hour = local_now.hour

    # ── Daily-contact track — highest priority, and it runs BEFORE the sleep branch ──
    # A day the agent never opened cannot be repaid tomorrow, so this is checked first.
    profile = (env.get("PROACTIVE_PROFILE") or "").strip().lower()
    if False:  # superseded by receipt-driven daily_runtime above
        daily = _run_daily(env, session, owner, tz, now, local_now, hist, state)
        if daily:
            return  # the deadline owns this tick

    action = "not-due" if profile == "daily" or off else decide(now, next_at, last_pulse_at, local_hour, hist)

    if action == "sleep":
        # Bump next to the owner's first awake hour and log ONCE (no 60s spam).
        h = next_awake_hour(local_hour, hist)
        local = now.astimezone(tz)
        target = local.replace(hour=h, minute=0, second=0, microsecond=0)
        if target <= local:
            target += timedelta(days=1)
        state.update({"next_pulse_at": target.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                      "set_by": "worker-sleep"})
        pulse.save_state(AGENT_DIR, state)
        pulse.log_line(AGENT_DIR, f"skipped-sleep → перенесено на {target.strftime('%H:%M %Z')}")
        # fall through: owner asleep is EXACTLY reflection time

    if action == "wake":
        if not session_ready(session):
            pulse.log_line(AGENT_DIR, f"due but session '{session}' not ready — retry next tick")
            return

        # SAFETY FIRST: schedule the fallback BEFORE injecting, so a wedged agent
        # can never freeze the loop. The agent's own `pulse.py next` overwrites it.
        fallback = now + timedelta(hours=FALLBACK_H)
        state.update({
            "next_pulse_at": fallback.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "set_by": "worker-safety",
            "last_pulse_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        pulse.save_state(AGENT_DIR, state)

        digest_line = digest.build_digest(str(MESSAGES_DB), owner, tz, now) if MESSAGES_DB.exists() \
            else "історії повідомлень ще нема (перший запуск)"
        # Candidates are refreshed for the ordinary pulse too, not only at the deadline:
        # "no ripe thread" is the most common reason for silence, and the ordinary pulse is
        # where most silences are decided.
        n_topics = 0
        if profile == "daily":
            try:
                n_topics = topics.refresh(AGENT_DIR, owner, tz, now)
            except Exception as e:
                pulse.log_line(AGENT_DIR, f"topics refresh failed: {e}")
            digest_line += f" · кандидатів у proactive/topics.json: {n_topics}"
        if wake_session(session, build_prompt(owner, digest_line)):
            pulse.log_line(AGENT_DIR, "woke session for pulse (fallback set +24h)")
        return  # pulse wins the tick — reflection waits for the next one

    # ── Reflection track (pulse stayed quiet this tick: not-due / min-rail / sleep) ──
    last_reflection_at = None
    if state.get("last_reflection_at"):
        try:
            last_reflection_at = pulse.parse_iso(state["last_reflection_at"])
        except Exception:
            last_reflection_at = None
    if decide_reflection(now, last_reflection_at, local_hour, hist) != "wake":
        return
    if not session_ready(session):
        pulse.log_line(AGENT_DIR, "reflection due but session not ready — retry next tick")
        return

    # Same safety semantics: persist BEFORE inject so a wedged turn can't re-fire it.
    state["last_reflection_at"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    pulse.save_state(AGENT_DIR, state)

    digest_line = digest.build_digest(str(MESSAGES_DB), owner, tz, now) if MESSAGES_DB.exists() \
        else "історії повідомлень ще нема"
    if wake_session(session, build_reflection_prompt(digest_line)):
        pulse.log_line(AGENT_DIR, "woke session for reflection")


if __name__ == "__main__":
    run()
