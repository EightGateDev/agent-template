"""Daily-contact guarantee: the gate, the deadline anchor, and the topic collector.

The single most important test in this file is `test_no_profile_is_completely_off`: it is
what keeps finance agents — developed by a separate session with their own daily-contact
mechanism — untouched by this track. Their .env is never edited, so the absence of
PROACTIVE_PROFILE has to mean "legacy behaviour, byte for byte".
"""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "_shared"))

import digest          # noqa: E402
import pulse           # noqa: E402
import pulse_worker as W  # noqa: E402
import topics          # noqa: E402

KYIV = timezone(timedelta(hours=3))


def at(h, m=0):
    return datetime(2026, 9, 3, h, m, tzinfo=KYIV)


def hist_awake(hours):
    """Histogram with enough volume to be 'known' and the given hours awake."""
    h = [0] * 24
    for x in hours:
        h[x] = 50
    return h


# ── decide_daily ────────────────────────────────────────────────────────────────────

def test_no_profile_is_completely_off():
    for profile in ("", "finance", "legacy", None):
        assert W.decide_daily(profile=profile or "", local_now=at(23), wrote_today=False,
                              hist=None, fires_today=0,
                              minutes_since_last_fire=None) == "off"


def test_covered_when_initiative_already_landed_today():
    assert W.decide_daily("daily", at(21), True, None, 0, None) == "covered"


def test_not_yet_before_the_deadline_hour():
    # Unknown rhythm → night starts 22:00 → deadline 20:00
    assert W.decide_daily("daily", at(19, 59), False, None, 0, None) == "not-yet"
    assert W.decide_daily("daily", at(20, 1), False, None, 0, None) == "deadline"


def test_a_busy_chat_does_not_close_the_day():
    """Conversation is not an initiative: a day full of replies still owes the owner one.

    This is the whole point of the redesign — every conversation-aware rule fired hardest
    for the most active owners, which is how eg-vadym ended up with 1 initiative against
    1722 of his own messages.
    """
    assert W.decide_daily("daily", at(20, 1), False, None, 0, None) == "deadline"


def test_live_exchange_defers_but_never_cancels():
    """Johnny, 2026-09-04 22:00: the deadline landed 23s before the owner's voice message,
    the session spent 3.5 min on the trigger, and he sat writing "сука ти тут ???"."""
    night_owl = hist_awake(range(9, 24))          # asleep from 00:00 → deadline 22:00
    assert digest.sleep_start_hour(night_owl) == 0
    # exchange in progress → wait for the lull
    assert W.decide_daily("daily", at(22, 5), False, night_owl, 0, None,
                          minutes_since_any_msg=2) == "busy-chat"
    # still inside the 15-minute window → keep waiting
    assert W.decide_daily("daily", at(22, 5), False, night_owl, 0, None,
                          minutes_since_any_msg=12) == "busy-chat"
    # 15 minutes of quiet = the exchange is over → write
    assert W.decide_daily("daily", at(22, 5), False, night_owl, 0, None,
                          minutes_since_any_msg=16) == "deadline"
    # close to the owner's night the deferral stops, or the day is lost
    assert W.decide_daily("daily", at(23, 45), False, night_owl, 0, None,
                          minutes_since_any_msg=2) == "deadline"


def test_busy_chat_never_applies_before_the_deadline_hour():
    assert W.decide_daily("daily", at(15), False, hist_awake(range(9, 24)), 0, None,
                          minutes_since_any_msg=1) == "not-yet"


def test_one_retry_then_stop():
    # fired once, 10 minutes ago → too early to retry
    assert W.decide_daily("daily", at(21), False, None, 1, 10) == "already-fired"
    # fired once, 70 minutes ago → the single retry is allowed
    assert W.decide_daily("daily", at(21), False, None, 1, 70) == "deadline"
    # both fires spent → never a third
    assert W.decide_daily("daily", at(21), False, None, 2, 300) == "already-fired"


def test_deadline_follows_the_learned_rhythm():
    # owner awake 06:00-17:59 → night starts 18:00 → deadline 16:00
    early = hist_awake(range(6, 18))
    assert digest.sleep_start_hour(early) == 18
    assert W.deadline_hour(early) == 16
    assert W.decide_daily("daily", at(15, 30), False, early, 0, None) == "not-yet"
    assert W.decide_daily("daily", at(16, 30), False, early, 0, None) == "deadline"


# ── sleep_start_hour ────────────────────────────────────────────────────────────────

def test_sleep_start_ignores_early_morning_sleep_hours():
    """A midnight scan would return 0-5 and put the deadline before breakfast."""
    h = hist_awake(list(range(9, 23)))       # asleep 23:00-08:59, incl. early morning
    assert digest.sleep_start_hour(h) == 23


def test_sleep_start_falls_back_when_history_is_thin():
    assert digest.sleep_start_hour(None) == 22
    assert digest.sleep_start_hour([1] * 24) == 22   # below MIN_HISTORY_MSGS


# ── db staleness ────────────────────────────────────────────────────────────────────

def _mkdb(path: Path, rows):
    import sqlite3
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.execute("CREATE TABLE messages (chat_id TEXT, user_id TEXT, username TEXT, "
              "direction TEXT, text TEXT, ts INTEGER, message_id INTEGER)")
    c.executemany("INSERT INTO messages (chat_id, direction, text, ts) VALUES (?,?,?,?)", rows)
    c.commit(); c.close()


def test_stale_db_cannot_veto_the_guarantee(tmp_path):
    now = datetime.now(timezone.utc)
    old = int((now - timedelta(days=9)).timestamp() * 1000)
    db = tmp_path / "messages.db"
    _mkdb(db, [("111", "in", "hi", old)])
    assert digest.db_is_stale(str(db), now) is True


def test_fresh_db_is_not_stale(tmp_path):
    now = datetime.now(timezone.utc)
    db = tmp_path / "messages.db"
    _mkdb(db, [("111", "out", "yo", int((now - timedelta(hours=2)).timestamp() * 1000))])
    assert digest.db_is_stale(str(db), now) is False
    assert digest.out_local_dates(str(db), "111", KYIV, now, days=1)


# ── wrote_local_dates: UTC log, owner-local day ─────────────────────────────────────

def test_wrote_dates_are_converted_to_owner_local(tmp_path):
    """22:30 UTC is already the NEXT day in Kyiv — a raw string compare would miss it."""
    logs = tmp_path / "logs"
    logs.mkdir()
    now = datetime.now(timezone.utc).replace(hour=22, minute=30, second=0, microsecond=0)
    (logs / "proactive.log").write_text(
        now.strftime("%Y-%m-%dT%H:%M:%SZ") + " decision: wrote: тест\n", encoding="utf-8")
    dates = pulse.wrote_local_dates(tmp_path, KYIV)
    assert now.astimezone(KYIV).date() in dates
    assert now.date() not in dates or now.astimezone(KYIV).date() != now.date()


def test_wrote_dates_ignores_silent_lines(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    now = datetime.now(timezone.utc)
    (logs / "proactive.log").write_text(
        now.strftime("%Y-%m-%dT%H:%M:%SZ") + " decision: silent: приводу нема\n", encoding="utf-8")
    assert pulse.wrote_local_dates(tmp_path, KYIV) == set()


# ── topics collector ────────────────────────────────────────────────────────────────

def test_empty_box_yields_no_candidates_and_never_raises(tmp_path):
    out = topics.collect(tmp_path, "111", KYIV, datetime.now(timezone.utc))
    assert out == []


def test_open_loops_is_capped_so_a_bloated_file_cannot_dominate(tmp_path):
    p = tmp_path / "persona"
    p.mkdir()
    (p / "open_loops.md").write_text(
        "\n".join(f"- [2026-09-01] нитка {i}" for i in range(200)), encoding="utf-8")
    out = topics.from_open_loops(tmp_path)
    assert len(out) == topics.OPEN_LOOPS_CAP


def test_closed_loops_are_skipped(tmp_path):
    p = tmp_path / "persona"
    p.mkdir()
    (p / "open_loops.md").write_text("- жива нитка\n- закрита ✅\n", encoding="utf-8")
    out = topics.from_open_loops(tmp_path)
    assert len(out) == 1 and "жива" in out[0]["text"]


def test_stale_goal_becomes_a_candidate(tmp_path):
    p = tmp_path / "persona"
    p.mkdir()
    old = (datetime.now(timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
    fresh = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    (p / "goals.md").write_text(
        f"- [{old}] вивчити англійську — B2 до зими\n- [{fresh}] новий проєкт\n", encoding="utf-8")
    out = topics.from_goals(tmp_path, datetime.now(timezone.utc).astimezone(KYIV))
    assert len(out) == 1 and old in out[0]["text"]


def test_skill_sources_are_named_not_called(tmp_path):
    """The worker must not reach into WHOOP/Monobank APIs from a 60-second timer."""
    for name in ("whoop", "monobank"):
        (tmp_path / "skills" / name).mkdir(parents=True)
    out = topics.from_skills(tmp_path)
    assert {c["source"] for c in out} == {"skill:whoop", "skill:monobank"}
    assert all(c["urgency"] == "fresh-data" for c in out)


def test_candidates_are_ranked_and_capped(tmp_path):
    p = tmp_path / "persona"
    p.mkdir()
    (p / "open_loops.md").write_text(
        "\n".join(f"- нитка {i}" for i in range(20)), encoding="utf-8")
    for name in _all_skill_dirs():
        (tmp_path / "skills" / name).mkdir(parents=True, exist_ok=True)
    out = topics.collect(tmp_path, "111", KYIV, datetime.now(timezone.utc))
    assert len(out) <= topics.MAX_CANDIDATES
    ranks = [topics._RANK.get(c["urgency"], 9) for c in out]
    assert ranks == sorted(ranks)


def _all_skill_dirs():
    return list(topics._SKILL_LEADS)[:3]


def test_write_produces_a_readable_file(tmp_path):
    now = datetime.now(timezone.utc)
    n = topics.write(tmp_path, [topics._cand("vikunja", "overdue", "«Акти» прострочена 2 дн", "12")], now)
    assert n == 1
    data = json.loads((tmp_path / "proactive" / "topics.json").read_text(encoding="utf-8"))
    assert data["candidates"][0]["ref"] == "12"
    assert data["generated_at"].endswith("Z")


# ── PROACTIVE_PROFILE=off: the agent never starts a conversation ─────────

def test_profile_off_never_starts_a_conversation(tmp_path, monkeypatch):
    """No daily contact, no agent-scheduled pulse — only the internal night reflection."""
    sent = []
    monkeypatch.setattr(W, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(W, "MESSAGES_DB", tmp_path / "messages.db")
    monkeypatch.setattr(W, "load_env", lambda: {"PROACTIVE_PROFILE": "off", "TELEGRAM_OWNER_ID": "42",
                                                "AGENT_TIMEZONE": "Europe/Kyiv"})
    monkeypatch.setattr(W, "decide", lambda *a, **k: "wake")        # a pulse the agent scheduled is due
    monkeypatch.setattr(W, "session_ready", lambda session: True)
    monkeypatch.setattr(W, "wake_session", lambda session, text: sent.append(text) or True)
    W.run()
    assert all(text.startswith("СИСТЕМА-РЕФЛЕКСІЯ") for text in sent), sent
