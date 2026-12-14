#!/usr/bin/env python3
"""Topic collector — the pulse's supply of REASONS, gathered instead of remembered.

Most silences are "no ripe thread". That is rarely a shortage of things to say — it is a
shortage of things the agent can SEE at pulse time: the only source of a reason would be
persona/open_loops.md, which is often empty or bloated past readability. So the reason is
collected from what the box already holds, ranked, and handed over as a file.

Contract with the worker:
  - stdlib only, no LLM, no writes outside proactive/topics.json
  - capability-aware: a source that is not installed contributes nothing and costs nothing
  - skill-backed sources are NAMED, never called. Reaching into WHOOP/Monobank/GA4 from a
    60-second timer would be slow, fragile, and the session's job anyway — the candidate
    says "there is fresh data here", the session decides whether to go get it.
  - every candidate carries `source` and `urgency` so the agent can judge, not obey.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import digest  # noqa: E402

MAX_CANDIDATES = 12
PER_SOURCE_CAP = 4           # no single source may fill the whole list (see collect())
OPEN_LOOPS_CAP = 6           # never let a huge file drown every other source
STALE_OVERDUE_DAYS = 14      # older than this is abandoned, not a reason to write
GOAL_STALE_DAYS = 7
DROPPED_THREAD_DAYS = 3
GOG_TIMEOUT_S = 12

# urgency → sort weight (lower sorts first)
_RANK = {"overdue": 0, "hanging": 1, "today": 2, "tomorrow": 3,
         "ripe": 4, "stale": 5, "fresh-data": 6}

# Skills whose mere presence means "there is a data source the owner has not seen today".
# The value is what the agent would go and look at — phrased as a lead, not an instruction.
_SKILL_LEADS = {
    "whoop": "WHOOP: відновлення і сон за сьогодні",
    "garmin": "Garmin: сон, Body Battery, навантаження за сьогодні",
    "google_fit": "Google Fit: активність за сьогодні",
    "user_health": "показники здоровʼя за сьогодні",
    "monobank": "Monobank: рух коштів за сьогодні",
    "ga4": "GA4: трафік сайту за вчора",
    "meta_ads": "Meta Ads: як відпрацювали кампанії",
    "google_gmail": "пошта: що прийшло і потребує уваги",
    "instagram": "Instagram: активність і директ",
    "youtube": "YouTube: що вийшло у тих, за ким стежимо",
}


def _env(agent_dir: Path) -> dict:
    env: dict = {}
    f = agent_dir / ".env"
    try:
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if "=" in s and not s.startswith("#"):
                k, v = s.split("=", 1)
                env[k.strip()] = v.strip().strip("\"'")
    except Exception:
        pass
    return {**os.environ, **env}


def _cand(source: str, urgency: str, text: str, ref: str = "") -> dict:
    c = {"source": source, "urgency": urgency, "text": text}
    if ref:
        c["ref"] = ref
    return c


# ── sources ─────────────────────────────────────────────────────────────────────────

def from_vikunja(agent_dir: Path, env: dict, now_local: datetime) -> list[dict]:
    """Overdue / today / tomorrow tasks. Reuses the reminder worker's own client.

    Imported, never re-implemented: a second hand-written Vikunja login is exactly the
    four-copies-of-one-gate mistake that _shared/waker.py was created to end.
    """
    if not env.get("VIKUNJA_URL"):
        return []
    try:
        sys.path.insert(0, str(agent_dir / "skills" / "vikunja"))
        import reminder_worker as rw  # type: ignore
        # `rw.vikunja()` reads env["_jwt"] and does NOT log in itself — only rw.run() puts
        # the token there. Calling it on a bare env raises KeyError, which this function's
        # own except would swallow: Vikunja would contribute zero topics forever, silently.
        # Copy first: the caller's env must not gain a token it never asked for.
        env = dict(env)
        env["_jwt"] = rw.get_jwt(env)
        if not env["_jwt"]:
            return []
        project_id = env.get("VIKUNJA_PROJECT_ID", "")
        if not project_id:
            for p in sorted(rw.vikunja(env, "GET", "/projects") or [],
                            key=lambda x: x.get("id", 0)):
                if not p.get("is_archived") and p.get("id", 0) > 0:
                    project_id = str(p["id"])
                    break
        if not project_id:
            return []
        tasks = rw.fetch_all_tasks(env, project_id)
    except Exception:
        return []

    out: list[dict] = []
    for t in tasks or []:
        if t.get("done"):
            continue
        title = (t.get("title") or "").strip()
        due_raw = t.get("due_date") or t.get("dueDate") or ""
        # Vikunja writes the zero date for "no due date"; it must not read as 1970-overdue.
        if not title or not due_raw or str(due_raw).startswith("0001"):
            continue
        try:
            due = datetime.fromisoformat(str(due_raw).replace("Z", "+00:00")) \
                .astimezone(now_local.tzinfo)
        except Exception:
            continue
        days = (due.date() - now_local.date()).days
        if days < 0:
            # A task 92 days overdue is not a reason to write, it is a dead row nobody will
            # ever close, and a pile of them would fill every slot and push out the live threads.
            if abs(days) > STALE_OVERDUE_DAYS:
                continue
            out.append(_cand("vikunja", "overdue",
                             f"«{title}» прострочена на {abs(days)} дн", str(t.get("id", ""))))
        elif days == 0:
            out.append(_cand("vikunja", "today",
                             f"«{title}» — сьогодні на {due.strftime('%H:%M')}", str(t.get("id", ""))))
        elif days == 1:
            out.append(_cand("vikunja", "tomorrow", f"«{title}» — завтра", str(t.get("id", ""))))
    return out


def from_calendar(agent_dir: Path, now_local: datetime, when: str = "tomorrow") -> list[dict]:
    """Tomorrow's (or, for the morning note, today's) events via gog — only when the calendar skill is installed."""
    if not (agent_dir / "skills" / "google_calendar").exists():
        return []
    gog = "/usr/local/bin/gog" if Path("/usr/local/bin/gog").exists() else "gog"
    try:
        r = subprocess.run([gog, "calendar", "events", "--days", "2", "--plain", "--no-input", "--max", "20"],
                           capture_output=True, text=True, timeout=GOG_TIMEOUT_S,
                           cwd=str(agent_dir), env={**_env(agent_dir), "HOME": str(agent_dir)})
    except Exception:
        return []
    if r.returncode != 0 or not r.stdout.strip():
        return []
    out: list[dict] = []
    today = when == "today"
    day = (now_local + timedelta(days=0 if today else 1)).strftime("%Y-%m-%d")
    for line in r.stdout.splitlines()[:40]:
        line = line.strip()
        if not line or day not in line:
            continue
        out.append(_cand("calendar", when, f"{'сьогодні' if today else 'завтра'}: {line[:120]}"))
        if len(out) >= 3:
            break
    return out


def from_messages(db_path: str, owner: str, tz, now_utc: datetime) -> list[dict]:
    """Hanging inbound elsewhere + threads that simply stopped mid-conversation."""
    out: list[dict] = []
    for username, hours, _chat in digest.unanswered_chats(db_path, owner, now_utc, limit=3):
        out.append(_cand("messages", "hanging",
                         f"від {username} висить вхідне {hours} год"))
    dates = digest.out_local_dates(db_path, owner, tz, now_utc, days=DROPPED_THREAD_DAYS)
    silence = digest.silence_stats(db_path, owner, now_utc)
    in_h = silence.get("in_h")
    if in_h is not None and 24 <= in_h <= DROPPED_THREAD_DAYS * 24 and dates:
        out.append(_cand("messages", "ripe",
                         f"останнє вхідне {round(in_h)} год тому — перечитай розмову; статус теми невідомий"))
    return out


def from_open_loops(agent_dir: Path, limit: int = OPEN_LOOPS_CAP) -> list[dict]:
    """Live threads the agent keeps by hand — capped, so a bloated file cannot dominate."""
    f = agent_dir / "persona" / "open_loops.md"
    try:
        lines = f.read_text(encoding="utf-8", errors="replace").splitlines()
    except Exception:
        return []
    out: list[dict] = []
    for ln in lines:
        s = ln.strip()
        if not s.startswith("-") or "✅" in s or s.lower().startswith('- [x]') or s.startswith("<!--"):
            continue
        out.append(_cand("open_loops", "ripe", s.lstrip("- ").strip()[:160]))
        if len(out) >= limit:
            break
    return out


def from_goals(agent_dir: Path, now_local: datetime) -> list[dict]:
    """A goal the owner voiced that has had no progress note for a week."""
    f = agent_dir / "persona" / "goals.md"
    try:
        text = f.read_text(encoding="utf-8", errors="replace")
    except Exception:
        return []
    out: list[dict] = []
    cutoff = (now_local - timedelta(days=GOAL_STALE_DAYS)).date()
    for ln in text.splitlines():
        s = ln.strip()
        if not s.startswith("-") or "✅" in s:
            continue
        m = re.search(r"\[(\d{4}-\d{2}-\d{2})\]", s)
        if not m:
            continue
        try:
            when = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        except Exception:
            continue
        if when <= cutoff:
            out.append(_cand("goals", "stale",
                             f"ціль із запису від {m.group(1)}: {s.lstrip('- ')[:130]}"))
        if len(out) >= 2:
            break
    return out


def from_skills(agent_dir: Path) -> list[dict]:
    """Installed data sources, NAMED not called — the session fetches if it picks one.

    Deliberately not suppressed on days the owner already heard from us: a chat that saw
    traffic today is not a chat that got an initiative today, and gating leads on traffic
    starved exactly the busiest owners.
    """
    skills_dir = agent_dir / "skills"
    out: list[dict] = []
    for name, lead in _SKILL_LEADS.items():
        if (skills_dir / name).exists():
            out.append(_cand(f"skill:{name}", "fresh-data", 'Можливе джерело, дані ще не перевірені: ' + lead))
    return out[:4]


# ── assembly ────────────────────────────────────────────────────────────────────────

def collect(agent_dir: Path, owner: str, tz, now_utc: datetime) -> list[dict]:
    """Every source, ranked by urgency, capped. Never raises — a broken source is skipped."""
    now_local = now_utc.astimezone(tz)
    db_path = str(agent_dir / ".claude" / "channels" / "telegram" / "messages.db")
    env = _env(agent_dir)
    has_db = Path(db_path).exists()

    sources = [
        lambda: from_vikunja(agent_dir, env, now_local),
        lambda: from_calendar(agent_dir, now_local),
        lambda: from_messages(db_path, owner, tz, now_utc) if has_db else [],
        lambda: from_open_loops(agent_dir),
        lambda: from_goals(agent_dir, now_local),
        lambda: from_skills(agent_dir),
    ]
    out: list[dict] = []
    for fn in sources:
        try:
            out.extend(fn() or [])
        except Exception:
            continue  # one dead source must never cost the agent its whole supply
    out.sort(key=lambda c: _RANK.get(c.get("urgency", ""), 9))
    # Cap per source BEFORE the global cap: one noisy source (a task list with dozens of
    # overdue rows) would otherwise own the whole list and hide every other kind of reason.
    seen: dict = {}
    capped = []
    for c in out:
        family = c["source"].split(":")[0]
        seen[family] = seen.get(family, 0) + 1
        if seen[family] <= PER_SOURCE_CAP:
            capped.append(c)
    return capped[:MAX_CANDIDATES]


def write(agent_dir: Path, candidates: list[dict], now_utc: datetime) -> int:
    """Persist for the session to read (the digest line is single-line by tmux constraint)."""
    p = agent_dir / "proactive" / "topics.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(
        {"generated_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), "candidates": candidates},
        ensure_ascii=False, indent=1), encoding="utf-8")
    return len(candidates)


def refresh(agent_dir: Path, owner: str, tz, now_utc: datetime) -> int:
    return write(agent_dir, collect(agent_dir, owner, tz, now_utc), now_utc)


if __name__ == "__main__":  # manual check on a box: python3 skills/proactive/topics.py
    from zoneinfo import ZoneInfo
    ad = Path(os.environ.get("AGENT_DIR", "."))
    e = _env(ad)
    tzname = e.get("AGENT_TIMEZONE") or e.get("TZ") or "UTC"
    try:
        z = ZoneInfo(tzname)
    except Exception:
        z = timezone.utc
    cands = collect(ad, e.get("TELEGRAM_OWNER_ID", ""), z, datetime.now(timezone.utc))
    print(json.dumps(cands, ensure_ascii=False, indent=1))
