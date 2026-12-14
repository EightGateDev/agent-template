#!/usr/bin/env python3
"""Pure digest math for the proactive pulse — NUMBERS ONLY, no interpretation.

Reads the local Telegram message log (messages.db) and produces the facts the
agent sees at pulse time: silence, the owner's learned rhythm (activity
histogram → sleep window), proactive-initiative stats. Interpretation (topics,
mood, whether to write) is the AGENT's job — this module never decides anything.

All timestamps in messages.db are epoch milliseconds (telegram_plugin.py).
"""
from __future__ import annotations
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
import chat_acl  # noqa: E402 — the plugin's gate() for what is read back

MIN_HISTORY_MSGS = 20        # below this the rhythm is unknown → conservative defaults
SLEEP_SHARE = 0.02           # local hour with < 2% of owner's in-messages = asleep
PROACTIVE_SILENCE_H = 6.0    # out-message after >= this many hours of in-silence = initiative
REPLY_WINDOW_H = 24.0        # in-message within this window after an initiative = "replied"
CONSERVATIVE_AWAKE = range(10, 22)  # no-history default: owner awake 10:00–21:59 local

_DAYS_UA = ["понеділок", "вівторок", "середа", "четвер", "пʼятниця", "субота", "неділя"]


def _rows(db_path: str, owner_chat_id: str, since_ms: int) -> list[tuple[str, int]]:
    """[(direction, ts_ms)] in the owner DM, ascending. Empty list on any error."""
    try:
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT direction, ts FROM messages WHERE chat_id=? AND ts>=? ORDER BY ts",
            (owner_chat_id, since_ms),
        ).fetchall()
        conn.close()
        return [(r[0] or "in", int(r[1])) for r in rows]
    except Exception as e:
        print(f"[digest] db read failed: {e}", file=sys.stderr)
        return []


def activity_histogram(db_path: str, owner_chat_id: str, tz, days: int = 30,
                       now_utc: datetime | None = None) -> list[int]:
    """24 buckets of the owner's in-messages by LOCAL hour over the last `days`."""
    now = now_utc or datetime.now(timezone.utc)
    since_ms = int((now - timedelta(days=days)).timestamp() * 1000)
    hist = [0] * 24
    for direction, ts in _rows(db_path, owner_chat_id, since_ms):
        if direction != "in":
            continue
        local = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).astimezone(tz)
        hist[local.hour] += 1
    return hist


def sleep_hours(hist: list[int]) -> set[int] | None:
    """Hours the owner is (statistically) asleep. None = not enough history."""
    total = sum(hist)
    if total < MIN_HISTORY_MSGS:
        return None
    return {h for h, n in enumerate(hist) if n < total * SLEEP_SHARE}


def is_sleep_hour(hour: int, hist: list[int] | None) -> bool:
    """True when the pulse must NOT fire at this local hour."""
    sleep = sleep_hours(hist) if hist is not None else None
    if sleep is None:
        return hour not in CONSERVATIVE_AWAKE
    return hour in sleep


def sleep_start_hour(hist: list[int] | None) -> int:
    """Local hour the owner's night begins — the anchor for the daily deadline.

    Scanned FORWARD FROM NOON, not from midnight: many owners' histograms mark a few
    early-morning hours as "asleep" too, and a midnight scan would return one of those,
    putting the day's deadline before breakfast. Unknown rhythm falls back to the end of
    CONSERVATIVE_AWAKE, so no new magic number enters the system.
    """
    fallback = CONSERVATIVE_AWAKE[-1] + 1  # 22:00 while history is thin
    if hist is None or sleep_hours(hist) is None:
        return fallback
    for i in range(24):
        h = (12 + i) % 24
        if is_sleep_hour(h, hist) and not is_sleep_hour((h - 1) % 24, hist):
            return h
    return fallback  # owner never sleeps by the histogram — keep the conservative anchor


def db_is_stale(db_path: str, now_utc: datetime, max_age_h: float = 48.0) -> bool:
    """True when messages.db stopped being written to (or cannot be read).

    A stale DB must not be allowed to veto the daily guarantee: boxes whose last
    row is weeks old exist, where "did the message land?" can never be answered
    yes, and a delivery-confirmed guarantee would re-fire every single day forever.
    """
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        row = conn.execute("SELECT MAX(ts) FROM messages").fetchone()
        conn.close()
    except Exception:
        return True
    if not row or not row[0]:
        return True
    return (now_utc.timestamp() * 1000 - int(row[0])) > max_age_h * 3_600_000


def out_local_dates(db_path: str, owner_chat_id: str, tz, now_utc: datetime,
                    days: int = 3) -> set:
    """Owner-local dates on which SOMETHING outbound reached the owner's DM."""
    since_ms = int((now_utc - timedelta(days=days)).timestamp() * 1000)
    return {
        datetime.fromtimestamp(ts / 1000, tz=timezone.utc).astimezone(tz).date()
        for direction, ts in _rows(db_path, owner_chat_id, since_ms) if direction == "out"
    }


def last_msg_ms(db_path: str, owner_chat_id: str, now_utc: datetime) -> int | None:
    """Timestamp of the last message in the owner DM, EITHER direction.

    Used only to tell "an exchange is happening right now" from "the chat is quiet" — the
    daily deadline defers on the former so it never lands mid-conversation.
    """
    since_ms = int((now_utc - timedelta(days=2)).timestamp() * 1000)
    rows = _rows(db_path, owner_chat_id, since_ms)
    return rows[-1][1] if rows else None


def silence_stats(db_path: str, owner_chat_id: str, now_utc: datetime) -> dict:
    """Hours since the owner's last message (in_h) and the agent's last (out_h)."""
    since_ms = int((now_utc - timedelta(days=60)).timestamp() * 1000)
    last: dict[str, int] = {}
    for direction, ts in _rows(db_path, owner_chat_id, since_ms):
        last[direction] = ts
    def _h(ts_ms):
        return round((now_utc.timestamp() - ts_ms / 1000) / 3600, 1) if ts_ms else None
    return {"in_h": _h(last.get("in")), "out_h": _h(last.get("out"))}


def proactive_stats(db_path: str, owner_chat_id: str, now_utc: datetime, days: int = 7) -> dict:
    """Detect the agent's past initiatives and whether the owner replied.

    Initiative = out-message with >= PROACTIVE_SILENCE_H hours since the last
    in-message (i.e. NOT a reply in a live conversation). Replied = any
    in-message within REPLY_WINDOW_H after it.
    """
    lookback = int((now_utc - timedelta(days=days, hours=REPLY_WINDOW_H)).timestamp() * 1000)
    rows = _rows(db_path, owner_chat_id, lookback)
    window_start_ms = (now_utc - timedelta(days=days)).timestamp() * 1000
    sent = replied = 0
    last_at_ms: int | None = None
    last_replied: bool | None = None
    last_in: int | None = None
    for i, (direction, ts) in enumerate(rows):
        if direction == "in":
            last_in = ts
            continue
        gap_h = (ts - last_in) / 3_600_000 if last_in is not None else float("inf")
        if gap_h < PROACTIVE_SILENCE_H or ts < window_start_ms:
            continue
        got_reply = any(
            d2 == "in" and 0 < t2 - ts <= REPLY_WINDOW_H * 3_600_000
            for d2, t2 in rows[i + 1:]
        )
        sent += 1
        replied += 1 if got_reply else 0
        last_at_ms, last_replied = ts, got_reply
    return {"sent": sent, "replied": replied, "last_at_ms": last_at_ms,
            "last_replied": last_replied}


def unanswered_chats(db_path: str, owner_chat_id: str, now_utc: datetime,
                     min_hours: float = 12.0, limit: int = 5) -> list[tuple[str, int, str]]:
    """Non-owner chats whose LAST message is inbound and has hung >= min_hours.

    Candidates only — the agent judges relevance (a real question vs noise).
    Returns [(last_sender_username, hours_hanging, chat_id)], oldest first, capped.
    Only chats the plugin's gate() delivers: messages.db is written before the gate.
    """
    since_ms = int((now_utc - timedelta(days=14)).timestamp() * 1000)
    acl = chat_acl.load(Path(db_path).parent)
    try:
        conn = sqlite3.connect(db_path)
        rows = conn.execute(
            "SELECT chat_id, username, direction, ts, user_id FROM messages "
            "WHERE ts >= ? AND chat_id != ? ORDER BY ts",
            (since_ms, owner_chat_id),
        ).fetchall()
        conn.close()
    except Exception as e:
        print(f"[digest] db read failed: {e}", file=sys.stderr)
        return []
    last: dict[str, tuple[str, str, int]] = {}
    for chat_id, username, direction, ts, user_id in rows:
        if not chat_acl.row_ok(acl, chat_id, user_id, direction):
            continue
        last[str(chat_id)] = (direction or "in", username or "?", int(ts))
    out: list[tuple[str, int, str]] = []
    for chat_id, (direction, username, ts) in last.items():
        if direction != "in":
            continue
        hours = (now_utc.timestamp() - ts / 1000) / 3600
        if hours >= min_hours:
            out.append((username, round(hours), chat_id))
    out.sort(key=lambda x: -x[1])
    return out[:limit]


def build_digest(db_path: str, owner_chat_id: str, tz, now_utc: datetime) -> str:
    """SINGLE-LINE digest (tmux send-keys constraint) — Ukrainian, numbers only."""
    s = silence_stats(db_path, owner_chat_id, now_utc)
    p = proactive_stats(db_path, owner_chat_id, now_utc)
    hist = activity_histogram(db_path, owner_chat_id, tz, now_utc=now_utc)
    local = now_utc.astimezone(tz)
    parts = []
    parts.append(
        "Тиша: від власника "
        + (f"{s['in_h']} год" if s["in_h"] is not None else "— (повідомлень ще нема)")
        + ", від тебе "
        + (f"{s['out_h']} год" if s["out_h"] is not None else "—")
    )
    if p["last_at_ms"]:
        last_dt = datetime.fromtimestamp(p["last_at_ms"] / 1000, tz=timezone.utc).astimezone(tz)
        parts.append(
            f"остання твоя ініціатива {last_dt.strftime('%d.%m %H:%M')} — "
            + ("відповідь БУЛА" if p["last_replied"] else "БЕЗ відповіді")
        )
    else:
        parts.append("проактивних ініціатив ще не було")
    parts.append(f"за 7 дн ініціатив: {p['sent']}, з відповіддю: {p['replied']}")
    asleep = is_sleep_hour(local.hour, hist)
    rhythm = "ритм ще невідомий (мало історії)" if sleep_hours(hist) is None else \
        ("типово СПИТЬ о цій годині" if asleep else "типово активний о цій годині")
    parts.append(f"зараз у власника {_DAYS_UA[local.weekday()]} {local.strftime('%H:%M')} — {rhythm}")
    pending = unanswered_chats(db_path, owner_chat_id, now_utc)
    if pending:
        parts.append("висячі вхідні: " + ", ".join(f"{u} {h}г" for u, h, _cid in pending))
    return " · ".join(parts)
