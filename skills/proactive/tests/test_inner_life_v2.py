"""Wave-2 tests: inbound debts (digest) + nightly reflection track (worker)."""
import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import digest        # noqa: E402
import pulse_worker as w  # noqa: E402

TZ = ZoneInfo("Europe/Kyiv")
OWNER = "111222333"
NOW = datetime(2026, 7, 3, 12, 0, tzinfo=timezone.utc)
ACTIVE_HIST = [0] * 8 + [10] * 14 + [0, 0]   # sleep = 0-7,22,23 local


def make_db(tmp_path, rows, allow=None):
    """rows: (chat_id, username, direction, dt_utc). access.json next to it allows `allow` (default: every chat)."""
    chats = sorted({r[0] for r in rows} | {OWNER}) if allow is None else list(allow)
    (tmp_path / "access.json").write_text(json.dumps({"allowFrom": chats, "groups": {}}), encoding="utf-8")
    db = tmp_path / "messages.db"
    conn = sqlite3.connect(db)
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY, chat_id TEXT, user_id TEXT,"
        " username TEXT, direction TEXT DEFAULT 'in', text TEXT, ts INTEGER, message_id INTEGER)"
    )
    for i, (chat_id, username, direction, dt) in enumerate(rows):
        conn.execute(
            "INSERT INTO messages (chat_id, user_id, username, direction, text, ts) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, chat_id, username, direction, f"m{i}", int(dt.timestamp() * 1000)),
        )
    conn.commit()
    conn.close()
    return str(db)


def test_unanswered_chats_basic(tmp_path):
    db = make_db(tmp_path, [
        (OWNER,   "owner",  "in",  NOW - timedelta(hours=30)),   # owner chat — excluded
        ("chatA", "maryna", "in",  NOW - timedelta(hours=26)),   # hangs 26h → listed
        ("chatB", "workgrp", "in", NOW - timedelta(hours=40)),
        ("chatB", "bot",    "out", NOW - timedelta(hours=39)),   # last is OUT → not listed
        ("chatC", "ivan",   "in",  NOW - timedelta(hours=3)),    # only 3h → below threshold
    ])
    got = digest.unanswered_chats(db, OWNER, NOW)
    assert got == [("maryna", 26, "chatA")]


def test_unanswered_chats_sorted_and_capped(tmp_path):
    rows = []
    for i in range(7):
        rows.append((f"c{i}", f"u{i}", "in", NOW - timedelta(hours=13 + i)))
    db = make_db(tmp_path, rows)
    got = digest.unanswered_chats(db, OWNER, NOW)
    assert len(got) == 5                       # capped
    assert got[0][1] >= got[-1][1]             # oldest first


def test_unanswered_chats_skips_a_chat_nobody_allowed(tmp_path):
    """messages.db takes every line before the gate, so a stranger's group or DM would be a «debt»."""
    db = make_db(tmp_path, [
        ("chatA",        "maryna",  "in", NOW - timedelta(hours=26)),
        ("-1000000000001",  "chuzhyi", "in", NOW - timedelta(hours=30)),
        ("9000000002",   "stranger", "in", NOW - timedelta(hours=28)),
    ], allow=[OWNER, "chatA"])
    assert digest.unanswered_chats(db, OWNER, NOW) == [("maryna", 26, "chatA")]


def test_unanswered_chats_empty_db(tmp_path):
    missing = str(tmp_path / "nope.db")
    assert digest.unanswered_chats(missing, OWNER, NOW) == []


def test_build_digest_includes_pending(tmp_path):
    db = make_db(tmp_path, [
        (OWNER,   "owner",  "in", NOW - timedelta(hours=2)),
        ("chatA", "maryna", "in", NOW - timedelta(hours=26)),
    ])
    text = digest.build_digest(db, OWNER, TZ, NOW)
    assert "висячі вхідні" in text and "maryna" in text and "\n" not in text


def test_build_digest_omits_pending_when_none(tmp_path):
    db = make_db(tmp_path, [(OWNER, "owner", "in", NOW - timedelta(hours=2))])
    assert "висячі вхідні" not in digest.build_digest(db, OWNER, TZ, NOW)


def test_decide_reflection_not_due():
    last = NOW - timedelta(hours=5)
    assert w.decide_reflection(NOW, last, 3, ACTIVE_HIST) == "not-due"


def test_decide_reflection_known_rhythm():
    assert w.decide_reflection(NOW, None, 3, ACTIVE_HIST) == "wake"        # owner asleep
    assert w.decide_reflection(NOW, None, 12, ACTIVE_HIST) == "owner-awake"
    old = NOW - timedelta(hours=25)
    assert w.decide_reflection(NOW, old, 23, ACTIVE_HIST) == "wake"        # 23:00 = sleep hour


def test_decide_reflection_unknown_rhythm_uses_fallback_window():
    empty = [0] * 24
    assert w.decide_reflection(NOW, None, 3, empty) == "wake"          # 02:00–05:59
    assert w.decide_reflection(NOW, None, 23, empty) == "owner-awake"  # NOT conservative-sleep
    assert w.decide_reflection(NOW, None, 12, empty) == "owner-awake"
    assert w.decide_reflection(NOW, None, 3, None) == "wake"           # no db at all


def test_reflection_prompt_single_line_and_forbids_messaging():
    p = w.build_reflection_prompt("тиша 8 год")
    assert "\n" not in p
    assert "СИСТЕМА-РЕФЛЕКСІЯ" in p
    assert "pulse.py log" in p and "next НЕ чіпай" in p


def test_run_reflection_saves_state_before_inject(tmp_path, monkeypatch):
    """Reflection mirrors the pulse safety invariant: last_reflection_at on disk BEFORE send-keys."""
    monkeypatch.setattr(w, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(w, "MESSAGES_DB", tmp_path / "nope.db")
    monkeypatch.setattr(w, "load_env", lambda: {
        "TELEGRAM_OWNER_ID": OWNER, "AGENT_NAME": "test-agent",
        "AGENT_TIMEZONE": "Europe/Kyiv",
    })
    monkeypatch.setattr(w, "decide", lambda *a, **k: "not-due")            # pulse quiet
    monkeypatch.setattr(w, "decide_reflection", lambda *a, **k: "wake")    # reflection due
    monkeypatch.setattr(w, "session_ready", lambda session: True)

    captured = {}
    def fake_wake(session, text):
        st = json.loads((tmp_path / "proactive" / "pulse_state.json").read_text(encoding="utf-8"))
        captured["state"], captured["prompt"] = st, text
        return True
    monkeypatch.setattr(w, "wake_session", fake_wake)

    w.run()

    assert captured["state"].get("last_reflection_at")     # persisted pre-inject
    assert "СИСТЕМА-РЕФЛЕКСІЯ" in captured["prompt"]
    assert "\n" not in captured["prompt"]


def test_run_pulse_wins_over_reflection(tmp_path, monkeypatch):
    monkeypatch.setattr(w, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(w, "MESSAGES_DB", tmp_path / "nope.db")
    monkeypatch.setattr(w, "load_env", lambda: {
        "TELEGRAM_OWNER_ID": OWNER, "AGENT_NAME": "test-agent",
        "AGENT_TIMEZONE": "Europe/Kyiv",
    })
    monkeypatch.setattr(w, "decide", lambda *a, **k: "wake")
    monkeypatch.setattr(w, "decide_reflection", lambda *a, **k: "wake")
    monkeypatch.setattr(w, "session_ready", lambda session: True)
    prompts = []
    monkeypatch.setattr(w, "wake_session", lambda session, text: prompts.append(text) or True)

    w.run()

    assert len(prompts) == 1 and "СИСТЕМА-ПУЛЬС" in prompts[0]   # only the pulse fired
