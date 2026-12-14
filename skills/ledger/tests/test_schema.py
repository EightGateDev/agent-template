"""Схема книги: міграції ідемпотентні, гроші цілі, звʼязки увімкнені."""
import sqlite3

import pytest

from ledgerlib import db, schema


def _open(tmp_path):
    return db.open_ledger(str(tmp_path / "ledger.db"))


def _account(conn, acc_id="monobank:acc1", currency="UAH", scope="personal"):
    conn.execute(
        "INSERT INTO accounts (id, source, external_id, owner_scope, title, currency) "
        "VALUES (?,?,?,?,?,?)",
        (acc_id, acc_id.split(":")[0], acc_id.split(":")[-1], scope, "Тест", currency),
    )
    return acc_id


def _tx(conn, acc, amount, base="b1", seq=0):
    conn.execute(
        "INSERT INTO tx (dedup_base, dedup_seq, source, source_family, account_id, "
        "booked_at, booked_on, amount_minor, currency) VALUES (?,?,?,?,?,?,?,?,?)",
        (base, seq, "mono_api", "monobank", acc,
         "2026-03-14T09:21:00Z", "2026-03-14", amount, "UAH"),
    )


def test_migrate_is_idempotent(tmp_path):
    conn = _open(tmp_path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == len(schema.MIGRATIONS)
    assert db.migrate(conn) == len(schema.MIGRATIONS)   # second run is a no-op
    conn.close()


def test_no_strict_tables_anywhere():
    """Ubuntu 22.04 → SQLite 3.37.2. STRICT landed in 3.37.0 — one patch of margin
    is not a margin. CHECK(typeof(...)) gives the same guarantee on any version."""
    for _ver, sql in schema.MIGRATIONS:
        assert ") STRICT" not in sql.upper().replace("\n", " ")


def test_money_column_rejects_a_float(tmp_path):
    conn = _open(tmp_path)
    acc = _account(conn)
    with pytest.raises(sqlite3.IntegrityError):
        _tx(conn, acc, 1.5)
    conn.close()


def test_direction_is_generated_from_the_sign(tmp_path):
    conn = _open(tmp_path)
    acc = _account(conn)
    _tx(conn, acc, -24900, base="out")
    _tx(conn, acc, 24900, base="in")
    got = dict(conn.execute("SELECT dedup_base, direction FROM tx").fetchall())
    assert got == {"out": "out", "in": "in"}
    conn.close()


def test_foreign_keys_are_enforced(tmp_path):
    conn = _open(tmp_path)
    with pytest.raises(sqlite3.IntegrityError):
        _tx(conn, "monobank:ghost", -100)
    conn.close()


def test_dedup_uniqueness_is_base_plus_seq(tmp_path):
    conn = _open(tmp_path)
    acc = _account(conn)
    _tx(conn, acc, -24900, base="same", seq=0)
    _tx(conn, acc, -24900, base="same", seq=1)      # two identical coffees — legal
    with pytest.raises(sqlite3.IntegrityError):
        _tx(conn, acc, -24900, base="same", seq=1)  # the same row twice — not
    conn.close()


def test_wal_and_busy_timeout(tmp_path):
    conn = _open(tmp_path)
    assert conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
    conn.close()


def test_currency_seed_has_non_two_scales(tmp_path):
    conn = _open(tmp_path)
    scales = dict(conn.execute("SELECT code, scale FROM currencies").fetchall())
    assert scales["UAH"] == 2 and scales["JPY"] == 0 and scales["BTC"] == 8
    conn.close()


def test_category_seed_is_usable_on_day_one(tmp_path):
    conn = _open(tmp_path)
    names = [r[0] for r in conn.execute("SELECT name FROM categories").fetchall()]
    assert "Продукти" in names and "Дохід ФОП" in names
    kinds = {r[0] for r in conn.execute("SELECT DISTINCT kind FROM categories").fetchall()}
    assert kinds == {"income", "expense", "transfer"}
    conn.close()


def test_base_currency_seeded(tmp_path):
    conn = _open(tmp_path)
    val = conn.execute("SELECT value FROM client_profile WHERE key='base_currency'").fetchone()[0]
    assert val == "UAH"
    conn.close()


def test_db_path_prefers_agent_dir_over_home(tmp_path, monkeypatch):
    """The systemd worker runs as fin_<slug>, whose passwd HOME is /home/fin_<slug> —
    NOT the agent's /opt/<slug>. If db_path() trusted HOME, the worker would fill one
    file while the agent read an empty one, and nobody would see an error."""
    monkeypatch.setenv("AGENT_DIR", str(tmp_path / "opt" / "agent"))
    monkeypatch.setenv("HOME", str(tmp_path / "home" / "fin_agent"))
    monkeypatch.delenv("LEDGER_DB", raising=False)
    assert db.db_path() == tmp_path / "opt" / "agent" / ".config" / "ledger" / "ledger.db"
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "explicit.db"))
    assert db.db_path() == tmp_path / "explicit.db"
