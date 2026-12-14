#!/usr/bin/env python3
"""Outreach ledger and the ONE door for outgoing sales mail.

Everything the agent does to a lead goes through this file: leads, drafts, sends,
replies, mockups, the final offer, notifications — and the counters (proposals sent, dialogs). Stdlib only, state in data/outreach.db.

OUTREACH_MODE (.env of the box), read on every call:
  dry    (default, anything unknown) — the whole pipeline runs, NOTHING leaves the box: `send` only marks the
         message `dry-sent`. Counted as dry, never as a proposal.
  draft  — `send` makes a Gmail DRAFT (gog gmail drafts create); a human presses send. Not a proposal either.
  live   — `send` really sends (gog gmail send). Only this counts as a proposal. Switch it on only deliberately.
Live is further limited in code: a daily cap of FIRST mails — the warm-up of a new domain counted from the first
live mail: 20/day in week 1, 30 in week 2, 40 after; OUTREACH_DAILY_CAP
overrides it, never above MAX_DAILY_CAP=50. A suppression list, one first mail per lead and per company domain,
OUTREACH_FROM (the sending mailbox, e.g. sales@example.com) must be set. Telegram notices to the owner need their own
switch OUTREACH_NOTIFY_ENABLED=true on top of a non-dry mode. Days follow AGENT_TIMEZONE (default UTC). Instagram is prepared and OFF: `send --channel instagram` needs OUTREACH_INSTAGRAM_ENABLED=true
AND an inbound Instagram message from that lead less than 24 h ago (Meta's window — never a cold message).

    outreach.py lead add --company X --email a@b.c [--site URL] [--country UA] [--contact Name] [--source URL] [--note …]
    outreach.py lead list [--status S] | lead show ID | lead set ID --status S
    outreach.py draft ID --subject S (--body TEXT | --body-file F) [--kind first|reply|followup] [--channel email|instagram]
    outreach.py send MSG_ID
    outreach.py inbound ID --text … [--channel email|instagram] [--subject S]
    outreach.py mockup ID --path FILE            (at most 5 per lead)
    outreach.py offer ID --text …                (draft of the final offer for a human; nothing is sent)
    outreach.py notify [--list|--done ID|--deliver]   (short Telegram notices for the owner; --deliver never sends in dry)
    outreach.py optout EMAIL
    outreach.py sync [--days 14]                 (READ-ONLY Gmail: replies and bounces of leads we really wrote to)
    outreach.py stats [--json] | mode
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

AGENT_DIR = Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[2])
DB_PATH = AGENT_DIR / "data" / "outreach.db"
TZ = ZoneInfo(os.environ.get("AGENT_TIMEZONE") or "UTC")
WARMUP = ((7, 20), (14, 30))                # (days since the first live mail, cap) — then STEADY_CAP
STEADY_CAP, MAX_DAILY_CAP = 40, 50
MODES = ("dry", "draft", "live")
MAX_MOCKUPS = 5
IG_WINDOW_S = 24 * 3600
LEAD_STATUSES = ("new", "contacted", "replied", "dialog", "offer", "handed_off", "rejected", "bounced", "optout")

SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
  id INTEGER PRIMARY KEY AUTOINCREMENT, company TEXT NOT NULL, domain TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '', site TEXT NOT NULL DEFAULT '', country TEXT NOT NULL DEFAULT '',
  contact TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'new', created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
CREATE UNIQUE INDEX IF NOT EXISTS leads_email ON leads(email) WHERE email != '';
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INTEGER NOT NULL, direction TEXT NOT NULL,
  channel TEXT NOT NULL DEFAULT 'email', kind TEXT NOT NULL DEFAULT 'first', subject TEXT NOT NULL DEFAULT '',
  body TEXT NOT NULL DEFAULT '', status TEXT NOT NULL, mode TEXT NOT NULL DEFAULT '', external_id TEXT NOT NULL DEFAULT '',
  created_at INTEGER NOT NULL, sent_at INTEGER);
CREATE INDEX IF NOT EXISTS messages_lead ON messages(lead_id);
CREATE TABLE IF NOT EXISTS mockups (id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INTEGER NOT NULL,
  path TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS offers (id INTEGER PRIMARY KEY AUTOINCREMENT, lead_id INTEGER NOT NULL,
  text TEXT NOT NULL, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS notifications (id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
  lead_id INTEGER, text TEXT NOT NULL, created_at INTEGER NOT NULL, delivered_at INTEGER);
CREATE TABLE IF NOT EXISTS optout (email TEXT PRIMARY KEY, created_at INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS seen_mail (gmail_id TEXT PRIMARY KEY, lead_id INTEGER, kind TEXT NOT NULL, created_at INTEGER NOT NULL);
"""


class Refused(Exception):
    """A rule of the ledger said no — the message is for the lane, in Ukrainian, with what to do instead."""


def connect(path: Path | None = None) -> sqlite3.Connection:
    path = Path(path or DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    if "thread_id" not in {r[1] for r in conn.execute("PRAGMA table_info(messages)")}:
        conn.execute("ALTER TABLE messages ADD COLUMN thread_id TEXT NOT NULL DEFAULT ''")
    return conn


def runtime_env() -> dict:
    """os.environ with the OUTREACH_* keys of the box `.env` on top, read on every call, so that flipping
    OUTREACH_MODE needs no restart of the lane. Only those keys are taken; the file is never printed."""
    env = dict(os.environ)
    try:
        for line in (AGENT_DIR / ".env").read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            key = key.strip().removeprefix("export ").strip()
            if sep and key.startswith("OUTREACH_"):
                env[key] = value.strip().strip("'\"")
    except OSError:
        pass
    return env


def mode(env: dict | None = None) -> str:
    value = ((env if env is not None else runtime_env()).get("OUTREACH_MODE") or "dry").strip().lower()
    return value if value in MODES else "dry"


def daily_cap(env: dict | None = None, conn=None, now=None) -> int:
    """First mails per local day. OUTREACH_DAILY_CAP wins (capped at MAX_DAILY_CAP); otherwise the warm-up
    schedule from the day of the first live mail — a new domain that starts at 50/day lands in spam."""
    raw = ((env if env is not None else runtime_env()).get("OUTREACH_DAILY_CAP") or "").strip()
    if raw:
        try:
            return max(0, min(int(raw), MAX_DAILY_CAP))
        except ValueError:
            pass
    first = conn.execute("SELECT MIN(sent_at) FROM messages WHERE direction='out' AND status='sent'").fetchone()[0] \
        if conn is not None else None
    if not first:
        return WARMUP[0][1]
    days = (_day_start(_now(now)) - _day_start(int(first))) // 86400
    return next((cap for limit, cap in WARMUP if days < limit), STEADY_CAP)


def _domain(email: str, site: str) -> str:
    if "@" in email:
        host = email.rsplit("@", 1)[1]
    else:
        host = re.sub(r"^https?://", "", site.strip().lower()).split("/")[0]
    return re.sub(r"^www\.", "", host.strip().lower())


def _now(now) -> int:
    return int(time.time() if now is None else now)


def _day_start(now: int) -> int:
    local = datetime.fromtimestamp(now, TZ)
    return int(local.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def _notify(conn, kind: str, lead_id, text: str, now: int) -> None:
    conn.execute("INSERT INTO notifications(kind, lead_id, text, created_at) VALUES (?,?,?,?)",
                 (kind, lead_id, text, now))


def add_lead(conn, company: str, email: str = "", site: str = "", country: str = "", contact: str = "",
             source: str = "", note: str = "", now=None) -> int:
    now = _now(now)
    email = email.strip().lower()
    if not company.strip():
        raise Refused("потрібна назва компанії")
    if not email and not site:
        raise Refused("потрібен хоч email або сайт — без цього лід не знайти знову")
    if email and conn.execute("SELECT 1 FROM optout WHERE email=?", (email,)).fetchone():
        raise Refused(f"{email} відписався — не додаємо")
    if email and conn.execute("SELECT id FROM leads WHERE email=?", (email,)).fetchone():
        raise Refused(f"{email} уже є в базі")
    cur = conn.execute(
        "INSERT INTO leads(company, domain, email, site, country, contact, source, note, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (company.strip(), _domain(email, site), email, site.strip(), country, contact, source, note, now, now))
    conn.commit()
    return int(cur.lastrowid)


def set_status(conn, lead_id: int, status: str, now=None) -> None:
    if status not in LEAD_STATUSES:
        raise Refused(f"статус має бути один із: {', '.join(LEAD_STATUSES)}")
    conn.execute("UPDATE leads SET status=?, updated_at=? WHERE id=?", (status, _now(now), lead_id))
    conn.commit()


def _lead(conn, lead_id: int):
    row = conn.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
    if row is None:
        raise Refused(f"ліда #{lead_id} немає")
    return row


def draft(conn, lead_id: int, subject: str, body: str, kind: str = "first", channel: str = "email", now=None) -> int:
    lead = _lead(conn, lead_id)
    if lead["status"] in ("optout", "rejected", "bounced"):
        raise Refused(f"лід #{lead_id} у статусі {lead['status']} — не пишемо")
    if not body.strip():
        raise Refused("порожній текст")
    if channel == "email" and not lead["email"]:
        raise Refused("у ліда немає email — спершу знайди контакт")
    cur = conn.execute("INSERT INTO messages(lead_id, direction, channel, kind, subject, body, status, created_at) "
                       "VALUES (?,?,?,?,?,?,?,?)", (lead_id, "out", channel, kind, subject, body.strip(), "drafted", _now(now)))
    conn.commit()
    return int(cur.lastrowid)


def _gog(args: list[str], runner=None, account: str = "") -> str:
    run = runner or (lambda a: subprocess.run(a, capture_output=True, text=True, timeout=120))
    res = run(["gog", *(["-a", account] if account else []), *args])
    if res.returncode != 0:
        raise Refused(f"gog: {(res.stderr or res.stdout or '').strip()[:300]}")
    return (res.stdout or "").strip()


def send(conn, msg_id: int, env: dict | None = None, now=None, runner=None) -> dict:
    """The only door out. Returns {"status": …, "mode": …}; raises Refused with the reason."""
    env = runtime_env() if env is None else env
    now = _now(now)
    msg = conn.execute("SELECT * FROM messages WHERE id=? AND direction='out'", (msg_id,)).fetchone()
    if msg is None:
        raise Refused(f"листа #{msg_id} немає")
    if msg["status"] != "drafted":
        raise Refused(f"лист #{msg_id} уже {msg['status']} — другий раз не шлемо")
    lead = _lead(conn, msg["lead_id"])
    if lead["status"] in ("optout", "rejected", "bounced"):
        raise Refused(f"лід #{lead['id']} у статусі {lead['status']}")
    if lead["email"] and conn.execute("SELECT 1 FROM optout WHERE email=?", (lead["email"],)).fetchone():
        raise Refused("адреса у списку відписок")
    m = mode(env)

    if msg["channel"] == "instagram":
        if str(env.get("OUTREACH_INSTAGRAM_ENABLED", "")).lower() != "true":
            raise Refused("Instagram вимкнений (OUTREACH_INSTAGRAM_ENABLED не true) — лист лишається чернеткою")
        inbound = conn.execute("SELECT MAX(created_at) FROM messages WHERE lead_id=? AND direction='in' "
                               "AND channel='instagram'", (lead["id"],)).fetchone()[0]
        if not inbound or now - inbound > IG_WINDOW_S:
            raise Refused("Instagram лише у відповідь на вхідне, не старше 24 год — холодних повідомлень немає")
        if m != "dry":
            raise Refused("відправку в Instagram цей білд лише готує (dry): канал підключає окремий крок")
        return _finish(conn, msg, m, "dry-sent", m, now, "")

    if msg["kind"] == "first":
        dup = conn.execute(
            "SELECT 1 FROM messages x JOIN leads l ON l.id=x.lead_id WHERE x.direction='out' AND x.kind='first' "
            "AND x.status IN ('sent','dry-sent','draft-created') AND x.id!=? AND (l.id=? OR (l.domain!='' AND l.domain=?))",
            (msg_id, lead["id"], lead["domain"])).fetchone()
        if dup:
            raise Refused("цій компанії (домен) перший лист уже ішов — далі лише відповідь або фоллоуап")

    if m == "dry":
        return _finish(conn, msg, m, "dry-sent", m, now, "")
    sender = (env.get("OUTREACH_FROM") or "").strip()
    if not sender:
        raise Refused("OUTREACH_FROM не задано — без відомої скриньки не шлемо і не кладемо чернеток")
    thread = ""
    if msg["kind"] != "first":
        thread = (conn.execute("SELECT thread_id FROM messages WHERE lead_id=? AND thread_id!='' ORDER BY id DESC LIMIT 1",
                               (lead["id"],)).fetchone() or [""])[0]
    mail = ["--to", lead["email"], "--subject", msg["subject"], "--body", msg["body"], "--no-input", "-j"]
    if m == "draft":
        out = _gog(["gmail", "drafts", "create", *mail], runner, sender)
        return _finish(conn, msg, m, "draft-created", m, now, out[:200], _thread_of(out))
    # live
    if msg["kind"] == "first":
        sent_today = conn.execute("SELECT COUNT(*) FROM messages WHERE direction='out' AND kind='first' AND status='sent' "
                                  "AND sent_at>=?", (_day_start(now),)).fetchone()[0]
        cap = daily_cap(env, conn, now)
        if sent_today >= cap:
            raise Refused(f"денний ліміт {cap} перших листів вичерпано — завтра (прогрів скриньки)")
    out = _gog(["gmail", "send", *mail, *(["--thread-id", thread] if thread else [])], runner, sender)
    return _finish(conn, msg, m, "sent", m, now, out[:200], _thread_of(out) or thread)


def _thread_of(out: str) -> str:
    """gog -j prints the created message; keep its thread so a reply lands in the same Gmail conversation."""
    try:
        data = json.loads(out)
    except ValueError:
        return ""
    for d in (data, data.get("message") if isinstance(data, dict) else None, data.get("draft") if isinstance(data, dict) else None):
        if isinstance(d, dict):
            t = d.get("threadId") or d.get("thread_id") or (d.get("message") or {}).get("threadId")
            if t:
                return str(t)
    return ""


def _finish(conn, msg, m: str, status: str, mode_name: str, now: int, external: str, thread: str = "") -> dict:
    conn.execute("UPDATE messages SET status=?, mode=?, sent_at=?, external_id=?, thread_id=? WHERE id=?",
                 (status, mode_name, now, external, thread, msg["id"]))
    if status in ("sent", "dry-sent") and msg["kind"] == "first":
        conn.execute("UPDATE leads SET status='contacted', updated_at=? WHERE id=? AND status='new'", (now, msg["lead_id"]))
    conn.commit()
    return {"status": status, "mode": m}


def inbound(conn, lead_id: int, text: str, channel: str = "email", subject: str = "", now=None,
            external_id: str = "", thread_id: str = "") -> int:
    now = _now(now)
    _lead(conn, lead_id)
    first_reply = not conn.execute("SELECT 1 FROM messages WHERE lead_id=? AND direction='in'", (lead_id,)).fetchone()
    cur = conn.execute("INSERT INTO messages(lead_id, direction, channel, kind, subject, body, status, created_at, "
                       "external_id, thread_id) VALUES (?,?,?,?,?,?,?,?,?,?)",
                       (lead_id, "in", channel, "reply", subject, text.strip(), "received", now, external_id, thread_id))
    conn.execute("UPDATE leads SET status=CASE WHEN status IN ('new','contacted') THEN 'replied' ELSE status END, "
                 "updated_at=? WHERE id=?", (now, lead_id))
    lead = _lead(conn, lead_id)
    if first_reply:
        _notify(conn, "reply", lead_id, f"Відповів лід: {lead['company']} ({channel}). Подробиці — у діалозі.", now)
    conn.commit()
    return int(cur.lastrowid)


def add_mockup(conn, lead_id: int, path: str, now=None) -> int:
    _lead(conn, lead_id)
    used = conn.execute("SELECT COUNT(*) FROM mockups WHERE lead_id=?", (lead_id,)).fetchone()[0]
    if used >= MAX_MOCKUPS:
        raise Refused(f"для ліда #{lead_id} уже {MAX_MOCKUPS} макетів — більше не генеруємо")
    cur = conn.execute("INSERT INTO mockups(lead_id, path, created_at) VALUES (?,?,?)", (lead_id, path, _now(now)))
    conn.commit()
    return used + 1


def add_offer(conn, lead_id: int, text: str, now=None) -> int:
    now = _now(now)
    lead = _lead(conn, lead_id)
    if not text.strip():
        raise Refused("порожня пропозиція")
    cur = conn.execute("INSERT INTO offers(lead_id, text, created_at) VALUES (?,?,?)", (lead_id, text.strip(), now))
    conn.execute("UPDATE leads SET status='offer', updated_at=? WHERE id=?", (now, lead_id))
    _notify(conn, "offer", lead_id, f"Готова чернетка фінальної пропозиції: {lead['company']}.", now)
    conn.commit()
    return int(cur.lastrowid)


def deliver_notifications(conn, env: dict | None = None, runner=None, now=None) -> list[dict]:
    """Send queued notices to the owner through skills/_shared/tg_send.py — it also writes
    the `out` row to messages.db. In dry mode NOTHING is sent: test data must never reach the owner."""
    env = runtime_env() if env is None else env
    chat = (env.get("OUTREACH_NOTIFY_CHAT") or env.get("TELEGRAM_OWNER_ID") or "").strip()
    enabled = str(env.get("OUTREACH_NOTIFY_ENABLED", "")).strip().lower() == "true"
    why = "dry" if mode(env) == "dry" else "OUTREACH_NOTIFY_ENABLED не true" if not enabled else "no chat" if not chat else ""
    out = []
    for row in conn.execute("SELECT * FROM notifications WHERE delivered_at IS NULL ORDER BY id").fetchall():
        if why:
            out.append({"id": row["id"], "sent": False, "why": why, "text": row["text"]})
            continue
        run = runner or (lambda a: subprocess.run(a, capture_output=True, text=True, timeout=120))
        res = run([sys.executable, str(AGENT_DIR / "skills" / "_shared" / "tg_send.py"), "--chat", chat, "--text", row["text"]])
        ok = res.returncode == 0
        if ok:
            conn.execute("UPDATE notifications SET delivered_at=? WHERE id=?", (_now(now), row["id"]))
            conn.commit()
        out.append({"id": row["id"], "sent": ok, "text": row["text"]})
    return out


def opt_out(conn, email: str, now=None) -> None:
    email = email.strip().lower()
    conn.execute("INSERT OR IGNORE INTO optout(email, created_at) VALUES (?,?)", (email, _now(now)))
    conn.execute("UPDATE leads SET status='optout', updated_at=? WHERE email=?", (_now(now), email))
    conn.commit()


def stats(conn, now=None, env: dict | None = None) -> dict:
    """The counters. `proposals_sent` and `dialogs` count live mail only; the dry and
    draft numbers are shown next to them so a test run is never mistaken for work."""
    now = _now(now)
    one = lambda q, *a: conn.execute(q, a).fetchone()[0]  # noqa: E731
    day, week = _day_start(now), _day_start(now) - 6 * 86400
    firsts = "direction='out' AND kind='first' AND status="
    dialog_leads = ("SELECT lead_id FROM messages WHERE direction='in' GROUP BY lead_id "
                    "HAVING EXISTS (SELECT 1 FROM messages o WHERE o.lead_id=messages.lead_id AND o.direction='out' "
                    "AND o.status IN ('sent','dry-sent'))")
    live_dialogs = (f"SELECT COUNT(*) FROM ({dialog_leads}) d WHERE EXISTS (SELECT 1 FROM messages o WHERE "
                    "o.lead_id=d.lead_id AND o.direction='out' AND o.status='sent')")
    return {
        "mode": mode(env),
        "daily_cap": daily_cap(env, conn, now),
        "leads": one("SELECT COUNT(*) FROM leads"),
        "leads_by_status": {r[0]: r[1] for r in conn.execute("SELECT status, COUNT(*) FROM leads GROUP BY status")},
        "proposals_sent": one(f"SELECT COUNT(*) FROM messages WHERE {firsts}'sent'"),
        "proposals_sent_today": one(f"SELECT COUNT(*) FROM messages WHERE {firsts}'sent' AND sent_at>=?", day),
        "proposals_sent_7d": one(f"SELECT COUNT(*) FROM messages WHERE {firsts}'sent' AND sent_at>=?", week),
        "proposals_dry": one(f"SELECT COUNT(*) FROM messages WHERE {firsts}'dry-sent'"),
        "drafts_created": one(f"SELECT COUNT(*) FROM messages WHERE {firsts}'draft-created'"),
        "dialogs": one(live_dialogs),
        "dialogs_dry": one(f"SELECT COUNT(*) FROM ({dialog_leads})"),
        "offers": one("SELECT COUNT(*) FROM offers"),
        "handed_off": one("SELECT COUNT(*) FROM leads WHERE status='handed_off'"),
        "mockups": one("SELECT COUNT(*) FROM mockups"),
        "notifications_pending": one("SELECT COUNT(*) FROM notifications WHERE delivered_at IS NULL"),
        "bounced": one("SELECT COUNT(*) FROM leads WHERE status='bounced'"),
    }


def render(s: dict) -> str:
    return (f"Режим: {s['mode']} (ліміт {s['daily_cap']}/день)\n"
            f"Лідів: {s['leads']} · макетів: {s['mockups']}\n"
            f"Пропозицій надіслано: {s['proposals_sent']} (сьогодні {s['proposals_sent_today']}, 7 днів {s['proposals_sent_7d']})\n"
            f"Діалогів: {s['dialogs']} · пропозицій передано людині: {s['handed_off']} (чернеток пропозицій {s['offers']})\n"
            f"Відмов доставки: {s['bounced']}\n"
            f"Тестові (не в рахунок): dry {s['proposals_dry']}, чернеток у Gmail {s['drafts_created']}, діалогів dry {s['dialogs_dry']}")


# ── Gmail sync (read-only) ───────────────────────────────────────────────────────────────────

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def _messages(out: str) -> list[dict]:
    try:
        data = json.loads(out or "{}")
    except ValueError:
        return []
    rows = data.get("messages") if isinstance(data, dict) else data
    return [m for m in rows or [] if isinstance(m, dict) and m.get("id")]


def sync(conn, env: dict | None = None, runner=None, days: int = 14, now=None) -> dict:
    """Replies and bounces from the mailbox into the ledger. Only READS Gmail (messages search), and only for leads
    that really got a mail from us (sent or a Gmail draft a human may have sent) — test (dry) leads cost no call."""
    env = runtime_env() if env is None else env
    now = _now(now)
    sender = (env.get("OUTREACH_FROM") or "").strip()
    leads = {r["email"]: r["id"] for r in conn.execute(
        "SELECT DISTINCT l.email, l.id FROM leads l JOIN messages m ON m.lead_id=l.id WHERE l.email!='' AND "
        "m.direction='out' AND m.status IN ('sent','draft-created')")}
    res = {"replies": 0, "bounces": 0, "checked_leads": len(leads)}
    if not leads:
        return res
    seen = lambda gid: conn.execute("SELECT 1 FROM seen_mail WHERE gmail_id=?", (gid,)).fetchone()  # noqa: E731
    emails = sorted(leads)
    for i in range(0, len(emails), 20):
        q = f"newer_than:{days}d -in:sent -in:drafts from:({' OR '.join(emails[i:i + 20])})"
        for m in _messages(_gog(["gmail", "messages", "search", q, "--max", "100", "--include-body", "-j"], runner, sender)):
            if seen(m["id"]):
                continue
            found = [e.lower() for e in EMAIL_RE.findall(m.get("from", ""))]
            lead_id = next((leads[e] for e in found if e in leads), None)
            if lead_id is not None:
                inbound(conn, lead_id, (m.get("body") or "")[:20000], "email", m.get("subject", ""), now,
                        external_id=m["id"], thread_id=str(m.get("threadId") or ""))
                res["replies"] += 1
            conn.execute("INSERT OR IGNORE INTO seen_mail(gmail_id, lead_id, kind, created_at) VALUES (?,?,?,?)",
                         (m["id"], lead_id, "reply", now))
    q = f"newer_than:{days}d from:(mailer-daemon OR postmaster)"
    for m in _messages(_gog(["gmail", "messages", "search", q, "--max", "50", "--include-body", "-j"], runner, sender)):
        if seen(m["id"]):
            continue
        body = (m.get("body") or "").lower()
        hit = next((e for e in emails if e in body), None)
        if hit:
            conn.execute("UPDATE leads SET status='bounced', updated_at=? WHERE id=?", (now, leads[hit]))
            res["bounces"] += 1
        conn.execute("INSERT OR IGNORE INTO seen_mail(gmail_id, lead_id, kind, created_at) VALUES (?,?,?,?)",
                     (m["id"], leads.get(hit) if hit else None, "bounce", now))
    conn.commit()
    return res


def _body(a) -> str:
    if getattr(a, "body_file", None):
        return Path(a.body_file).read_text(encoding="utf-8")
    return a.body if a.body is not None else sys.stdin.read()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    lead = sub.add_parser("lead").add_subparsers(dest="sub", required=True)
    p = lead.add_parser("add")
    for k in ("company", "email", "site", "country", "contact", "source", "note"):
        p.add_argument(f"--{k}", default="")
    p = lead.add_parser("list"); p.add_argument("--status"); p.add_argument("--limit", type=int, default=50)
    p = lead.add_parser("show"); p.add_argument("id", type=int)
    p = lead.add_parser("set"); p.add_argument("id", type=int); p.add_argument("--status", required=True)
    p = sub.add_parser("draft"); p.add_argument("id", type=int); p.add_argument("--subject", default="")
    p.add_argument("--body"); p.add_argument("--body-file"); p.add_argument("--kind", default="first", choices=("first", "reply", "followup"))
    p.add_argument("--channel", default="email", choices=("email", "instagram"))
    p = sub.add_parser("send"); p.add_argument("msg", type=int)
    p = sub.add_parser("inbound"); p.add_argument("id", type=int); p.add_argument("--text", required=True)
    p.add_argument("--channel", default="email", choices=("email", "instagram")); p.add_argument("--subject", default="")
    p = sub.add_parser("mockup"); p.add_argument("id", type=int); p.add_argument("--path", required=True)
    p = sub.add_parser("offer"); p.add_argument("id", type=int); p.add_argument("--text", required=True)
    p = sub.add_parser("notify"); p.add_argument("--list", action="store_true"); p.add_argument("--done", type=int)
    p.add_argument("--deliver", action="store_true", help="send the queue to the owner (never in dry mode)")
    p = sub.add_parser("optout"); p.add_argument("email")
    p = sub.add_parser("sync"); p.add_argument("--days", type=int, default=14)
    p = sub.add_parser("stats"); p.add_argument("--json", action="store_true")
    sub.add_parser("mode")
    a = ap.parse_args(argv)
    conn = connect()
    try:
        if a.cmd == "lead":
            if a.sub == "add":
                print(add_lead(conn, a.company, a.email, a.site, a.country, a.contact, a.source, a.note))
            elif a.sub == "list":
                q, args = "SELECT id, company, email, status FROM leads", []
                if a.status:
                    q += " WHERE status=?"; args.append(a.status)
                for r in conn.execute(q + " ORDER BY id DESC LIMIT ?", (*args, a.limit)):
                    print(f"#{r['id']} [{r['status']}] {r['company']} <{r['email']}>")
            elif a.sub == "show":
                print(json.dumps({**dict(_lead(conn, a.id)),
                                  "messages": [dict(r) for r in conn.execute("SELECT id,direction,channel,kind,status,subject,substr(body,1,200) AS body FROM messages WHERE lead_id=? ORDER BY id", (a.id,))],
                                  "mockups": [r[0] for r in conn.execute("SELECT path FROM mockups WHERE lead_id=?", (a.id,))]},
                                 ensure_ascii=False, indent=1))
            else:
                set_status(conn, a.id, a.status); print("ok")
        elif a.cmd == "draft":
            print(draft(conn, a.id, a.subject, _body(a), a.kind, a.channel))
        elif a.cmd == "send":
            print(json.dumps(send(conn, a.msg), ensure_ascii=False))
        elif a.cmd == "inbound":
            print(inbound(conn, a.id, a.text, a.channel, a.subject))
        elif a.cmd == "mockup":
            print(f"макет {add_mockup(conn, a.id, a.path)} з {MAX_MOCKUPS}")
        elif a.cmd == "offer":
            print(add_offer(conn, a.id, a.text))
        elif a.cmd == "notify":
            if a.deliver:
                for r in deliver_notifications(conn):
                    print(f"{r['id']}\t{'відправлено' if r['sent'] else 'НЕ відправлено (' + str(r.get('why', 'збій')) + ')'}\t{r['text']}")
            elif a.done:
                conn.execute("UPDATE notifications SET delivered_at=? WHERE id=?", (int(time.time()), a.done)); conn.commit(); print("ok")
            else:
                for r in conn.execute("SELECT * FROM notifications WHERE delivered_at IS NULL ORDER BY id"):
                    print(f"{r['id']}\t{r['kind']}\t{r['text']}")
        elif a.cmd == "optout":
            opt_out(conn, a.email); print("ok")
        elif a.cmd == "sync":
            print(json.dumps(sync(conn, days=a.days), ensure_ascii=False))
        elif a.cmd == "stats":
            s = stats(conn)
            print(json.dumps(s, ensure_ascii=False) if a.json else render(s))
        elif a.cmd == "mode":
            print(f"{mode()} cap={daily_cap(conn=conn)}")
    except Refused as exc:
        print(f"ВІДМОВА: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
