"""V3: перебудова `tx` зберігає все, а категорія «Переказ між рахунками» стає переказом.

Кейс: агент завів 11 операцій клієнтки під категорію
«Переказ між рахунками» — а всі підсумки на `kind` категорії не дивились, тож −57 700 /
+90 544 ₴ лишались у витратах і доходах. Після V3 категорія сама ставить is_internal.
"""
import sqlite3

from ledgerlib import db, merchants, queries, transfers, writes
from ledgerlib.schema import MIGRATIONS

CAT = transfers.TRANSFER_CATEGORY


def _v2_book(path):
    """Книга рівно в тому стані, у якому її застала V3 у живих книгах: user_version=2."""
    conn = db.connect(path)
    for ver, sql in MIGRATIONS:
        if ver > 2:
            break
        conn.executescript(sql)
        conn.execute(f"PRAGMA user_version = {ver}")
    return conn


def _acc(conn, aid="monobank:a", ccy="UAH"):
    writes.upsert_account(conn, {"id": aid, "source": "monobank", "external_id": aid,
                                 "owner_scope": "personal", "title": aid, "currency": ccy,
                                 "is_own": 1})


def _row(base, amount, day="2026-09-08", cp="Анна Х.", **kw):
    r = {"dedup_base": base, "source": "mono_api", "source_family": "monobank",
         "external_id": base, "account_id": "monobank:a", "booked_at": f"{day}T09:46:02Z",
         "booked_on": day, "amount_minor": amount, "currency": "UAH",
         "amount_base_minor": amount, "base_currency": "UAH", "fx_rate_e8": 10 ** 8,
         "fx_source": "same", "counterparty_raw": cp}
    r.update(kw)
    return r


def test_the_rebuild_keeps_ids_rows_and_flags(tmp_path):
    path = tmp_path / "l.db"
    conn = _v2_book(path)
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -3_050_000), _row("b", 100_000, cp="Glovo")])
    conn.execute("UPDATE tx SET is_internal=1, internal_source='pair', transfer_group='tg_1'"
                 " WHERE dedup_base='b'")
    before = [tuple(r) for r in conn.execute("SELECT * FROM tx ORDER BY id")]
    conn.close()

    conn = db.open_ledger(str(path))
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 3
    after = [tuple(r) for r in conn.execute("SELECT * FROM tx ORDER BY id")]
    assert after == before
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    idx = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='tx'"
        " AND name LIKE 'idx_%'")}
    assert idx == {"idx_tx_acct_date", "idx_tx_date", "idx_tx_cat_date", "idx_tx_merchant",
                   "idx_tx_batch", "idx_tx_external", "idx_tx_pending", "idx_tx_transfer"}
    # direction лишився генерованою колонкою, а не застиглим значенням
    assert conn.execute("SELECT direction FROM tx WHERE dedup_base='a'").fetchone()[0] == "out"
    conn.close()


def test_the_rebuild_accepts_the_client_rate_source(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -100)])
    conn.execute("UPDATE tx SET fx_source='client'")          # до V3 — CHECK constraint failed
    try:
        conn.execute("UPDATE tx SET fx_source='whatever'")
        raise AssertionError("CHECK мав відкинути невідоме джерело курсу")
    except sqlite3.IntegrityError:
        pass
    conn.close()


def test_rows_already_filed_as_transfers_become_internal_on_upgrade(tmp_path):
    """Типовий стан: категорія стоїть, прапорця немає."""
    path = tmp_path / "l.db"
    conn = _v2_book(path)
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -3_050_000), _row("b", 6_000_000, cp="Iryna"),
                                  _row("c", -50_000, cp="Glovo")])
    conn.execute("UPDATE tx SET category=?, category_source='rule' WHERE dedup_base IN ('a','b')",
                 (CAT,))
    conn.close()

    conn = db.open_ledger(str(path))
    rows = {r["dedup_base"]: (r["is_internal"], r["internal_source"]) for r in conn.execute(
        "SELECT dedup_base, is_internal, internal_source FROM tx")}
    assert rows == {"a": (1, "category"), "b": (1, "category"), "c": (0, None)}
    s = queries.q_summary(conn, "2026-09-01", "2026-09-30", "category", direction="out")
    assert s["total_base_minor"] == -50_000
    assert s["internal_excluded"] == {"count": 1, "out_base_minor": -3_050_000,
                                      "in_base_minor": 0}
    conn.close()


def test_filing_a_row_under_the_transfer_category_takes_it_out_of_spending(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -3_050_000)])
    tx_id = conn.execute("SELECT id FROM tx").fetchone()[0]
    merchants.set_category(conn, tx_id, CAT)
    r = conn.execute("SELECT is_internal, internal_source FROM tx").fetchone()
    assert (r[0], r[1]) == (1, "category")
    conn.close()


def test_a_rule_to_the_transfer_category_works_the_same_way(tmp_path):
    """Категорію ставили саме правилами (`rule add`), а не по одній операції."""
    conn = db.open_ledger(str(tmp_path / "l.db"))
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -1_500_000, cp="роб приват SERIOZNA")])
    merchants.upsert_rule(conn, "роб приват SERIOZNA", category=CAT)
    merchants.apply_rules(conn)
    assert conn.execute("SELECT is_internal FROM tx").fetchone()[0] == 1
    conn.close()


def test_an_imported_row_already_categorised_as_transfer_is_internal(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -100_000, category=CAT, category_source="import")])
    assert conn.execute("SELECT is_internal, internal_source FROM tx").fetchone()[:] == (1, "category")
    conn.close()


def test_moving_the_row_to_a_spending_category_undoes_only_the_categorys_flag(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -100_000), _row("b", -200_000, cp="Тарас")])
    ida, idb = [r[0] for r in conn.execute("SELECT id FROM tx ORDER BY id")]
    merchants.set_category(conn, ida, CAT)
    merchants.set_category(conn, ida, "Подарунки")
    assert conn.execute("SELECT is_internal FROM tx WHERE id=?", (ida,)).fetchone()[0] == 0
    # парований переказ, якому просто дали категорію, свого прапорця не втрачає
    conn.execute("UPDATE tx SET is_internal=1, internal_source='pair' WHERE id=?", (idb,))
    merchants.set_category(conn, idb, CAT)
    merchants.set_category(conn, idb, "Подарунки")
    r = conn.execute("SELECT is_internal, internal_source FROM tx WHERE id=?", (idb,)).fetchone()
    assert (r[0], r[1]) == (1, "pair")
    conn.close()


def test_cash_categories_stay_where_they_were(tmp_path):
    """Готівку з банкомату книга далі рахує витратою: на що її потрачено, не видно ніде."""
    conn = db.open_ledger(str(tmp_path / "l.db"))
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -8_000_000, cp="Банкомат")])
    merchants.set_category(conn, conn.execute("SELECT id FROM tx").fetchone()[0], "Зняття готівки")
    assert conn.execute("SELECT is_internal FROM tx").fetchone()[0] == 0
    conn.close()


def test_the_client_saying_not_a_transfer_sticks(tmp_path):
    """Інакше тригер і правило повернули б прапорець на наступному ж apply."""
    conn = db.open_ledger(str(tmp_path / "l.db"))
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -3_050_000)])
    merchants.upsert_rule(conn, "Анна Х.", category=CAT)
    merchants.apply_rules(conn)
    tx_id = conn.execute("SELECT id FROM tx").fetchone()[0]
    transfers.mark(conn, tx_id, internal=False)
    merchants.apply_rules(conn)
    r = conn.execute("SELECT is_internal, category, category_source FROM tx").fetchone()
    assert (r[0], r[1], r[2]) == (0, None, "client")
    conn.close()


def test_a_failed_migration_leaves_the_book_as_it_was(tmp_path, monkeypatch):
    """Зламана міграція не має лишити напівперебудовану таблицю й відкриту транзакцію."""
    path = tmp_path / "l.db"
    conn = _v2_book(path)
    _acc(conn)
    writes.insert_api_rows(conn, [_row("a", -100)])
    conn.close()
    broken = [(v, s) for v, s in MIGRATIONS if v < 3] + [
        (3, MIGRATIONS[2][1].replace("DROP TABLE tx;", "DROP TABLE tx; SELECT * FROM nope;"))]
    monkeypatch.setattr(db, "MIGRATIONS", broken)
    conn = db.connect(path)
    try:
        db.migrate(conn)
        raise AssertionError("міграція мала впасти")
    except sqlite3.OperationalError:
        pass
    assert not conn.in_transaction
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 2
    assert conn.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 1
    assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
    conn.close()
