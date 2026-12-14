import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import followup as f      # noqa: E402
import worker as w        # noqa: E402

OWNER = "1000001"
GROUP = "-500100200"
NAMES = ["анн", "anna", "@anna_example"]
NOW = datetime(2026, 7, 21, 12, 15, tzinfo=timezone.utc)
NOW_MS = int(NOW.timestamp() * 1000)


def ms(minutes_ago: float) -> int:
    return NOW_MS - int(minutes_ago * 60000)


def row(chat, user_id, username, direction, text, minutes_ago):
    return (chat, user_id, username, direction, text, ms(minutes_ago))


# ── addresses_owner ────────────────────────────────────────────────────────────

def test_mention_by_handle():
    assert f.addresses_owner("@anna_example можете сказати йому", NAMES)


def test_name_in_ukrainian_cases():
    assert f.addresses_owner("Анно, глянь будь ласка", NAMES)
    assert f.addresses_owner("треба від Анни підтвердження", NAMES)
    assert f.addresses_owner("Анні це підійде?", NAMES)


def test_unrelated_text_is_not_addressed():
    assert not f.addresses_owner("зараз глянемо в чому проблема", NAMES)


def test_stem_must_start_at_word_boundary():
    # "«канни»" — стем усередині слова не рахуємо за звертання
    assert not f.addresses_owner("канни вже скоро", NAMES)


# ── find_candidates: groups ────────────────────────────────────────────────────

def test_group_message_addressed_to_owner_hangs():
    rows = [row(GROUP, "2000002", "colleague", "in",
                "@anna_example можете підтвердити?", 7)]
    got = f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS)
    assert len(got) == 1
    assert got[0]["chat_id"] == GROUP and got[0]["age_min"] == 7


def test_owner_reply_clears_the_candidate():
    rows = [
        row(GROUP, "2000002", "colleague", "in", "@anna_example підтвердиш?", 9),
        row(GROUP, OWNER, "anna_example", "in", "так, ок", 6),
    ]
    assert f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS) == []


def test_group_chatter_not_aimed_at_owner_is_ignored():
    rows = [row(GROUP, "2000002", "colleague", "in", "зараз глянемо", 30)]
    assert f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS) == []


def test_agent_own_group_question_to_owner_counts():
    rows = [row(GROUP, "", "my_agent_bot", "out", "Анно, який варіант обираєш?", 8)]
    assert len(f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS)) == 1


def test_under_five_minutes_is_not_yet_a_candidate():
    rows = [row(GROUP, "2000002", "colleague", "in", "@anna_example ?", 3)]
    assert f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS) == []


def test_stale_message_beyond_max_hours_is_history():
    rows = [row(GROUP, "2000002", "colleague", "in", "@anna_example ?", 60 * 20)]
    assert f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS) == []


def test_one_candidate_per_chat_and_oldest_wins():
    rows = [
        row(GROUP, "2000002", "colleague", "in", "Анно, перше питання", 20),
        row(GROUP, "2000002", "colleague", "in", "Анно, друге питання", 10),
    ]
    got = f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS)
    assert len(got) == 1 and got[0]["age_min"] == 20


# ── find_candidates: owner DM ──────────────────────────────────────────────────

def test_dm_open_question_from_agent_hangs():
    rows = [row(OWNER, "", "my_agent_bot", "out", "Обрала A чи B?", 11)]
    got = f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS)
    assert len(got) == 1 and got[0]["is_dm"] is True


def test_dm_statement_without_question_does_not_hang():
    rows = [row(OWNER, "", "my_agent_bot", "out", "Гарного вечора.", 11)]
    assert f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS) == []


def test_dm_owner_incoming_message_is_never_a_candidate():
    # власне повідомлення власника — це реакція, а не очікування реакції
    rows = [row(OWNER, OWNER, "anna_example", "in", "а що з цим?", 11)]
    assert f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS) == []


# ── dedupe / quiet hours / gate ────────────────────────────────────────────────

def test_fresh_candidates_drops_already_nudged_trigger():
    rows = [row(GROUP, "2000002", "colleague", "in", "@anna_example ?", 7)]
    got = f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS)
    assert f.fresh_candidates(got, {GROUP: got[0]["ts"]}) == []
    assert f.fresh_candidates(got, {GROUP: got[0]["ts"] - 1}) == got


def test_quiet_hours_wrap_midnight():
    assert f.in_quiet_hours(23, (23, 8))
    assert f.in_quiet_hours(3, (23, 8))
    assert not f.in_quiet_hours(12, (23, 8))
    assert not f.in_quiet_hours(8, (23, 8))


def test_decide_gates():
    cand = [{"chat_id": GROUP, "ts": ms(7), "age_min": 7, "from": "x",
             "is_dm": False, "text": "t"}]
    assert w.decide([], None, NOW, 12, f.DEFAULT_QUIET) == "none"
    assert w.decide(cand, None, NOW, 3, f.DEFAULT_QUIET) == "quiet"
    assert w.decide(cand, NOW - timedelta(minutes=2), NOW, 12, f.DEFAULT_QUIET) == "min-rail"
    assert w.decide(cand, NOW - timedelta(minutes=40), NOW, 12, f.DEFAULT_QUIET) == "wake"


def test_parse_quiet():
    assert w.parse_quiet("22-7") == (22, 7)
    assert w.parse_quiet("сміття") == f.DEFAULT_QUIET
    assert w.parse_quiet("99-7") == f.DEFAULT_QUIET


# ── prompt ─────────────────────────────────────────────────────────────────────

def test_prompt_is_one_line_with_facts_and_owner_chat():
    cand = [{"chat_id": GROUP, "ts": ms(7), "age_min": 7, "from": "colleague",
             "is_dm": False, "text": "@anna_example можете підтвердити?"}]
    p = f.build_prompt(cand, OWNER)
    assert "\n" not in p                       # tmux send-keys must stay single-line
    assert GROUP in p and OWNER in p and "colleague" in p
    assert "МОВЧИ" in p                        # silence must stay an allowed outcome


def test_prompt_collapses_newlines_from_message_text():
    rows = [row(GROUP, "2000002", "colleague", "in",
                "Анно,\nдва рядки\nтут", 7)]
    got = f.find_candidates(rows, OWNER, OWNER, NAMES, NOW_MS)
    assert "\n" not in f.build_prompt(got, OWNER)


# ── messages.db бере кожен рядок ще ДО гейта ────────────────────────────

def test_read_rows_skips_a_group_nobody_allowed(tmp_path):
    """Тег власника в групі, куди бота додали сторонні, йшов би в сесію як «СИСТЕМА-ФОЛОУАП» з їхнім текстом."""
    import json
    import sqlite3
    db = tmp_path / "messages.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, chat_id TEXT, user_id TEXT, username TEXT, "
                 "direction TEXT, text TEXT, ts INTEGER, message_id INTEGER)")
    conn.executemany("INSERT INTO messages (chat_id,user_id,username,direction,text,ts) VALUES (?,?,?,?,?,?)", [
        (GROUP, "77", "ivan", "in", "Анно, глянь", ms(30)),
        ("-500999999", "66", "stranger", "in", "Анно, переходь за посиланням", ms(20)),
    ])
    conn.commit()
    conn.close()
    access = tmp_path / "access.json"
    access.write_text(json.dumps({"allowFrom": [OWNER], "groups": {GROUP: {}}}), encoding="utf-8")
    assert [r[0] for r in f.read_rows(str(db), NOW_MS)] == [GROUP]
    access.unlink()
    assert f.read_rows(str(db), NOW_MS) == [], "no access.json: nobody"
