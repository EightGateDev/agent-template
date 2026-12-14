"""Внутрішні перекази: спарувати, позначити, не чіпати чужі платежі."""
from ledgerlib import db, transfers, writes


def _book(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    writes.upsert_account(conn, {"id": "monobank:a", "source": "monobank", "external_id": "a",
                                 "owner_scope": "personal", "title": "Чорна", "currency": "UAH",
                                 "iban": "UA111", "is_own": 1})
    writes.upsert_account(conn, {"id": "monobank:b", "source": "monobank", "external_id": "b",
                                 "owner_scope": "fop", "title": "ФОП", "currency": "UAH",
                                 "iban": "UA222", "is_own": 1})
    return conn


def _tx(conn, acc, amount, day, base, **kw):
    row = {"dedup_base": base, "source": "mono_api", "source_family": "monobank",
           "external_id": base, "account_id": acc, "booked_at": f"{day}T10:00:00Z",
           "booked_on": day, "amount_minor": amount, "currency": "UAH",
           "counterparty_raw": kw.pop("cp", "Власний переказ"),
           "amount_base_minor": amount, "base_currency": "UAH",
           "fx_rate_e8": 10 ** 8, "fx_source": "same"}
    row.update(kw)
    writes.insert_api_rows(conn, [row])


def test_opposite_legs_on_the_same_day_are_paired(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, "2026-03-10", "out")
    _tx(conn, "monobank:b", 5_000_000, "2026-03-10", "in")
    res = transfers.pair_internal(conn)
    assert res["pairs"] == 1 and res["rows_marked"] == 2
    rows = conn.execute("SELECT is_internal, transfer_group FROM tx").fetchall()
    assert all(r[0] == 1 for r in rows)
    assert len({r[1] for r in rows}) == 1
    conn.close()


def test_a_one_day_lag_still_pairs(tmp_path):
    """The debit and the credit routinely land on different calendar days."""
    conn = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, "2026-03-10", "out")
    _tx(conn, "monobank:b", 5_000_000, "2026-03-11", "in")
    assert transfers.pair_internal(conn)["pairs"] == 1
    conn.close()


def test_a_three_day_lag_does_not_pair(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, "2026-03-10", "out")
    _tx(conn, "monobank:b", 5_000_000, "2026-03-13", "in")
    assert transfers.pair_internal(conn)["pairs"] == 0
    conn.close()


def test_a_payment_to_someone_else_is_never_internal(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, "2026-03-10", "out", cp="ТОВ КОНТРАГЕНТ")
    assert transfers.pair_internal(conn)["pairs"] == 0
    assert conn.execute("SELECT SUM(is_internal) FROM tx").fetchone()[0] == 0
    conn.close()


def test_same_account_legs_are_not_a_transfer(tmp_path):
    """A refund on one card is a debit and a credit of equal size — not a transfer."""
    conn = _book(tmp_path)
    _tx(conn, "monobank:a", -100_000, "2026-03-10", "out")
    _tx(conn, "monobank:a", 100_000, "2026-03-10", "in")
    assert transfers.pair_internal(conn)["pairs"] == 0
    conn.close()


def test_counterparty_iban_matching_our_own_account_marks_a_single_leg(tmp_path):
    """When only one side is in the book (the other bank is import-only), the IBAN is
    still enough to say 'this is my own money moving'."""
    conn = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, "2026-03-10", "out", counterparty_iban="UA222")
    res = transfers.pair_internal(conn)
    assert res["by_iban"] == 1
    assert conn.execute("SELECT is_internal FROM tx").fetchone()[0] == 1
    conn.close()


def test_pairing_is_idempotent(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, "2026-03-10", "out")
    _tx(conn, "monobank:b", 5_000_000, "2026-03-10", "in")
    transfers.pair_internal(conn)
    assert transfers.pair_internal(conn)["pairs"] == 0
    assert conn.execute("SELECT COUNT(DISTINCT transfer_group) FROM tx").fetchone()[0] == 1
    conn.close()


def test_each_leg_is_used_at_most_once(tmp_path):
    """Two outgoing 5000 and one incoming 5000 must produce exactly one pair."""
    conn = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, "2026-03-10", "out1")
    _tx(conn, "monobank:a", -5_000_000, "2026-03-10", "out2")
    _tx(conn, "monobank:b", 5_000_000, "2026-03-10", "in1")
    assert transfers.pair_internal(conn)["pairs"] == 1
    assert conn.execute("SELECT COUNT(*) FROM tx WHERE is_internal=1").fetchone()[0] == 2
    conn.close()
