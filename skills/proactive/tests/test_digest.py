"""Unit tests for digest.py — synthetic messages.db, no network, no tmux."""
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import digest  # noqa: E402

TZ = ZoneInfo("Europe/Kyiv")
OWNER = "111222333"
NOW = datetime(2026, 7, 2, 12, 0, tzinfo=timezone.utc)  # 15:00 Kyiv (UTC+3)


def make_db(tmp_path, rows):
    """rows: list of (direction, dt_utc) in the owner chat."""
    db = tmp_path / "messages.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, chat_id TEXT, user_id TEXT,"
        " username TEXT, direction TEXT DEFAULT 'in', text TEXT, ts INTEGER, message_id INTEGER)"
    )
    for i, (direction, dt) in enumerate(rows):
        conn.execute(
            "INSERT INTO messages (chat_id, user_id, username, direction, text, ts) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (OWNER, OWNER, "owner", direction, f"msg{i}", int(dt.timestamp() * 1000)),
        )
    conn.commit()
    conn.close()
    return str(db)


def daily_owner_rows(days=30, hours=range(8, 23)):
    """Owner writes every day at the given LOCAL hours (in-messages)."""
    rows = []
    for d in range(1, days + 1):
        day = NOW - timedelta(days=d)
        for h in hours:
            local = day.astimezone(TZ).replace(hour=h, minute=0, second=0, microsecond=0)
            rows.append(("in", local.astimezone(timezone.utc)))
    return rows


def test_histogram_counts_only_in_messages(tmp_path):
    rows = daily_owner_rows(days=5, hours=[10]) + [("out", NOW - timedelta(days=1))] * 3
    db = make_db(tmp_path, rows)
    hist = digest.activity_histogram(db, OWNER, TZ, days=30, now_utc=NOW)
    assert len(hist) == 24
    assert hist[10] == 5          # 5 days × one in-message at 10:00 local
    assert sum(hist) == 5         # out-messages not counted


def test_sleep_hours_learned_from_rhythm(tmp_path):
    db = make_db(tmp_path, daily_owner_rows(days=30, hours=range(8, 23)))
    hist = digest.activity_histogram(db, OWNER, TZ, days=30, now_utc=NOW)
    sleep = digest.sleep_hours(hist)
    assert sleep is not None
    assert 3 in sleep             # 03:00 — no activity ever
    assert 12 not in sleep        # midday — active


def test_sleep_hours_none_when_history_too_small(tmp_path):
    db = make_db(tmp_path, daily_owner_rows(days=1, hours=[10, 11]))  # 2 messages
    hist = digest.activity_histogram(db, OWNER, TZ, days=30, now_utc=NOW)
    assert digest.sleep_hours(hist) is None


def test_is_sleep_hour_conservative_default():
    assert digest.is_sleep_hour(3, None) is True    # night → asleep
    assert digest.is_sleep_hour(9, None) is True    # before 10:00 → asleep
    assert digest.is_sleep_hour(12, None) is False  # midday → awake
    assert digest.is_sleep_hour(22, None) is True   # after 21:59 → asleep


def test_silence_stats(tmp_path):
    db = make_db(tmp_path, [
        ("in",  NOW - timedelta(hours=28)),
        ("out", NOW - timedelta(hours=26)),
    ])
    s = digest.silence_stats(db, OWNER, NOW)
    assert round(s["in_h"]) == 28
    assert round(s["out_h"]) == 26


def test_proactive_stats_detects_initiative_and_reply(tmp_path):
    rows = [
        ("in",  NOW - timedelta(days=3, hours=10)),           # conversation
        ("out", NOW - timedelta(days=3, hours=10, minutes=-1)),  # normal reply (1 min later)
        ("out", NOW - timedelta(days=2)),                      # PROACTIVE (>=6h after last in)
        ("in",  NOW - timedelta(days=2) + timedelta(hours=2)), # reply within 24h
        ("out", NOW - timedelta(hours=20)),                    # PROACTIVE #2 (>=6h silence)
    ]                                                          # no reply after #2
    db = make_db(tmp_path, rows)
    p = digest.proactive_stats(db, OWNER, NOW, days=7)
    assert p["sent"] == 2
    assert p["replied"] == 1
    assert p["last_replied"] is False


def test_build_digest_single_line(tmp_path):
    db = make_db(tmp_path, daily_owner_rows(days=10, hours=range(9, 22)))
    text = digest.build_digest(db, OWNER, TZ, NOW)
    assert "\n" not in text
    assert "Тиша" in text and "7 дн" in text
