#!/usr/bin/env python3
"""Tests for mempalace FTS5 search.

Self-contained: `python test_mempalace_server.py`; also pytest-collectable.
Importing the module is safe — it only defines constants at import time.
"""
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mempalace_server as mp  # noqa: E402


def _source_db(tmp_path, rows):
    """rows: (chat_id, direction, username, text). ts is auto-assigned, ascending."""
    path = tmp_path / "messages.db"
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE messages (id INTEGER PRIMARY KEY AUTOINCREMENT, chat_id TEXT, "
        "user_id TEXT, username TEXT, direction TEXT, text TEXT, ts INTEGER, "
        "message_id INTEGER)"
    )
    base = int(time.time() * 1000)
    for i, (chat_id, direction, username, text) in enumerate(rows):
        conn.execute(
            "INSERT INTO messages (chat_id,user_id,username,direction,text,ts,message_id)"
            " VALUES (?,?,?,?,?,?,?)",
            (chat_id, "u", username, direction, text, base + i, i),
        )
    conn.commit()
    conn.close()
    return path


def _arm(monkeypatch, tmp_path, rows):
    monkeypatch.setattr(mp, "DB_PATH", _source_db(tmp_path, rows))
    monkeypatch.setattr(mp, "INDEX_PATH", tmp_path / "index.sqlite3")


# ── build_match ───────────────────────────────────────────────────────────────

def test_long_words_become_prefix_terms():
    """The ending is trimmed before the star, or the prefix can't match an inflection."""
    assert mp.build_match("квартира") == '"кварти"*'   # >6 chars -> 2 trimmed
    assert mp.build_match("оплата") == '"оплат"*'      # 4-6 chars -> 1 trimmed


def test_short_words_are_exact():
    """A 3-char word prefix-matches far too much to be useful."""
    assert mp.build_match("дім bob") == '"дім" OR "bob"'


def test_words_of_two_chars_are_dropped():
    assert mp.build_match("чи в на") == ""


def test_fts_keywords_are_quoted():
    """A bare OR/NOT/NEAR is FTS5 syntax — unquoted it changes the query's meaning."""
    assert mp.build_match("near not") == '"nea"* OR "not"'


def test_punctuation_cannot_reach_the_matcher():
    """Quotes and operators in user text must not become FTS5 syntax."""
    match = mp.build_match('оплата" OR text:*')
    assert match == '"оплат"* OR "tex"*'


def test_term_count_is_capped():
    words = " ".join(f"слово{i}" for i in range(30))
    assert mp.build_match(words).count(" OR ") == mp.MAX_TERMS - 1


def test_empty_query_yields_no_match():
    assert mp.build_match("   ") == ""


# ── search ────────────────────────────────────────────────────────────────────

def test_finds_an_inflected_form(tmp_path, monkeypatch):
    """The whole point of prefix terms: 'квартира' must find 'квартирі'."""
    _arm(monkeypatch, tmp_path, [("111", "in", "alice", "зустрінемось у квартирі о 5")])
    rows = mp.fts_search("111", "квартира")
    assert len(rows) == 1 and "квартирі" in rows[0]["text"]


def test_other_chats_are_not_returned(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path, [
        ("111", "in", "alice", "рахунок за газ"),
        ("222", "in", "bob", "рахунок за газ"),
    ])
    rows = mp.fts_search("111", "рахунок")
    assert len(rows) == 1 and rows[0]["username"] == "alice"


def test_non_matching_query_returns_nothing(tmp_path, monkeypatch):
    """Must return [] rather than silently degrading to recent messages."""
    _arm(monkeypatch, tmp_path, [("111", "in", "alice", "привіт")])
    assert mp.fts_search("111", "бухгалтерія") == []


def test_index_picks_up_new_rows(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path, [("111", "in", "alice", "перше про депозит")])
    assert len(mp.fts_search("111", "депозит")) == 1

    conn = sqlite3.connect(str(mp.DB_PATH))
    conn.execute(
        "INSERT INTO messages (chat_id,username,direction,text,ts) VALUES (?,?,?,?,?)",
        ("111", "alice", "in", "друге про депозит", int(time.time() * 1000) + 99),
    )
    conn.commit()
    conn.close()

    assert len(mp.fts_search("111", "депозит")) == 2


def test_recreated_source_rebuilds_the_index(tmp_path, monkeypatch):
    """rowid going backwards means messages.db was recreated — a delta can't repair that."""
    _arm(monkeypatch, tmp_path, [("111", "in", "alice", "старий рахунок")])
    assert len(mp.fts_search("111", "рахунок")) == 1

    mp.DB_PATH.unlink()
    monkeypatch.setattr(mp, "DB_PATH", _source_db(tmp_path, [("111", "in", "o", "новий рахунок")]))

    rows = mp.fts_search("111", "рахунок")
    assert len(rows) == 1 and "новий" in rows[0]["text"]


def test_missing_source_is_inert(tmp_path, monkeypatch):
    monkeypatch.setattr(mp, "DB_PATH", tmp_path / "nope.db")
    monkeypatch.setattr(mp, "INDEX_PATH", tmp_path / "index.sqlite3")
    assert mp.fts_search("111", "будь-що") == []


# ── query() end-to-end ────────────────────────────────────────────────────────

def test_hit_is_labelled_as_relevant(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path, [("111", "in", "alice", "домовились про знижку 10%")])
    context = mp.query("111", "знижка")["context"]
    assert context.startswith("Relevant history") and "знижку" in context


def test_miss_is_labelled_as_a_miss(tmp_path, monkeypatch):
    """Recent-messages fallback must not masquerade as a search result."""
    _arm(monkeypatch, tmp_path, [("111", "in", "alice", "привіт")])
    context = mp.query("111", "бухгалтерія")["context"]
    assert context.startswith("NO MATCH") and "привіт" in context


def test_unknown_chat_yields_empty_context(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path, [("111", "in", "alice", "привіт")])
    assert mp.query("", "будь-що")["context"] == ""


def _run():
    import tempfile

    class _MP:
        def setattr(self, obj, name, value):
            self._saved.append((obj, name, getattr(obj, name)))
            setattr(obj, name, value)

        def __init__(self):
            self._saved = []

        def undo(self):
            for obj, name, value in reversed(self._saved):
                setattr(obj, name, value)

    failures = 0
    for name, fn in sorted(globals().items()):
        if not (name.startswith("test_") and callable(fn)):
            continue
        needs_fixtures = fn.__code__.co_argcount > 0
        patcher = _MP()
        try:
            if needs_fixtures:
                with tempfile.TemporaryDirectory() as directory:
                    fn(Path(directory), patcher)
            else:
                fn()
            print(f"ok   {name}")
        except AssertionError:
            failures += 1
            print(f"FAIL {name}")
        finally:
            patcher.undo()
    return failures


if __name__ == "__main__":
    sys.exit(1 if _run() else 0)
