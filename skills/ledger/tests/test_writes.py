"""Шлях запису: холди ревізуються, проведене — незмінне, батч відкочується цілком."""
import pytest

from ledgerlib import db, dedup, writes
from ledgerlib.errors import LedgerError


def _conn(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    writes.upsert_account(conn, {
        "id": "monobank:acc1", "source": "monobank", "external_id": "acc1",
        "owner_scope": "personal", "title": "Чорна", "currency": "UAH",
    })
    return conn


def _api_row(ext="ZuHWzqkKGVo=", amount=-24900, hold=0, **kw):
    row = {
        "dedup_base": dedup.dedup_base_api("monobank", "monobank:acc1", ext),
        "dedup_seq": 0, "source": "mono_api", "source_family": "monobank",
        "external_id": ext, "account_id": "monobank:acc1",
        "booked_at": "2026-03-14T09:21:00Z", "booked_on": "2026-03-14",
        "amount_minor": amount, "currency": "UAH", "hold": hold,
        "counterparty_raw": "SILPO", "balance_after_minor": 100000,
    }
    row.update(kw)
    return row


def test_upsert_account_is_idempotent_and_updates_balance(tmp_path):
    conn = _conn(tmp_path)
    writes.upsert_account(conn, {
        "id": "monobank:acc1", "source": "monobank", "external_id": "acc1",
        "owner_scope": "personal", "title": "Чорна", "currency": "UAH",
        "balance_minor": 1234567, "balance_at": "2026-07-29T11:59:40Z",
    })
    rows = conn.execute("SELECT balance_minor, balance_at FROM accounts").fetchall()
    assert len(rows) == 1 and rows[0][0] == 1234567
    conn.close()


def test_api_insert_is_idempotent(tmp_path):
    conn = _conn(tmp_path)
    assert writes.insert_api_rows(conn, [_api_row()]) == {"inserted": 1, "updated": 0}
    assert writes.insert_api_rows(conn, [_api_row()]) == {"inserted": 0, "updated": 0}
    assert conn.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 1
    conn.close()


def test_a_hold_is_revised_when_it_settles(tmp_path):
    """monobank keeps the id and CHANGES the amount when an authorization hold clears
    (restaurant tips, fuel pumps). Pure INSERT OR IGNORE freezes the pre-auth figure."""
    conn = _conn(tmp_path)
    writes.insert_api_rows(conn, [_api_row(amount=-24900, hold=1)])
    res = writes.insert_api_rows(conn, [_api_row(amount=-31200, hold=0)])
    assert res == {"inserted": 0, "updated": 1}
    row = conn.execute("SELECT amount_minor, hold, updated_at FROM tx").fetchone()
    assert row[0] == -31200 and row[1] == 0 and row[2]
    conn.close()


def test_a_settled_row_is_immutable(tmp_path):
    """A re-sync must never silently rewrite history that was already final."""
    conn = _conn(tmp_path)
    writes.insert_api_rows(conn, [_api_row(amount=-24900, hold=0)])
    res = writes.insert_api_rows(conn, [_api_row(amount=-99999, hold=0)])
    assert res == {"inserted": 0, "updated": 0}
    assert conn.execute("SELECT amount_minor FROM tx").fetchone()[0] == -24900
    conn.close()


def test_file_rows_go_through_reconcile_and_carry_the_batch(tmp_path):
    conn = _conn(tmp_path)
    batch = writes.create_batch(conn, {"file_name": "v.csv", "profile": "mono_csv",
                                       "engine": "csv", "account_id": "monobank:acc1"})
    rows = []
    for i in range(3):
        r = _api_row(ext=f"x{i}")
        r.pop("external_id")
        r["source"] = "mono_csv"
        r["dedup_base"] = dedup.dedup_base_file(
            "monobank", "monobank:acc1", "2026-03-14", -24900, "UAH", "SILPO", f"p{i}", "")
        rows.append(r)
    assert writes.insert_file_rows(conn, rows, batch) == {"inserted": 3, "duplicates": 0}
    assert conn.execute("SELECT COUNT(*) FROM tx WHERE import_batch=?", (batch,)).fetchone()[0] == 3
    conn.close()


def test_undo_batch_removes_exactly_that_batch(tmp_path):
    conn = _conn(tmp_path)
    writes.insert_api_rows(conn, [_api_row(ext="keep")])
    batch = writes.create_batch(conn, {"file_name": "v.csv", "profile": "mono_csv"})
    r = _api_row(ext="drop")
    r.pop("external_id")
    r["dedup_base"] = dedup.dedup_base_file("monobank", "monobank:acc1", "2026-03-14",
                                            -1, "UAH", "X", "", "")
    r["amount_minor"] = -1
    writes.insert_file_rows(conn, [r], batch)
    writes.finish_batch(conn, batch, "committed", {"parsed": 1, "inserted": 1, "duplicates": 0})
    assert writes.undo_batch(conn, batch) == 1
    assert conn.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 1
    assert conn.execute("SELECT status FROM import_batches WHERE id=?", (batch,)).fetchone()[0] == "undone"
    conn.close()


def test_undo_unknown_batch_is_a_named_error(tmp_path):
    conn = _conn(tmp_path)
    with pytest.raises(LedgerError) as ei:
        writes.undo_batch(conn, "imp_nope")
    assert ei.value.code == "BATCH_NOT_FOUND"
    conn.close()


def test_batch_ids_are_unique_and_sortable():
    a, b = writes.new_batch_id(), writes.new_batch_id()
    assert a != b and a.startswith("imp_") and len(a) == len(b)


def test_profile_roundtrip(tmp_path):
    conn = _conn(tmp_path)
    writes.set_profile(conn, "base_currency", "USD")
    assert writes.get_profile(conn, "base_currency") == "USD"
    assert writes.get_profile(conn, "nope", "fallback") == "fallback"
    conn.close()
