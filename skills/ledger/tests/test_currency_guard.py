"""Рядок може бути тільки у валюті СВОГО рахунку — і показувати час по-київськи.

Обидва тести закривають реальні збої:

  • конектор monobank підставив у `currency` валюту ОПЕРАЦІЇ (840 з `currencyCode`)
    замість валюти рахунку → гривневі суми помножились на курс: «Claude 241 930 ₴»
    при загальних витратах картки 200 837 ₴ за той самий місяць;
  • `booked_at` віддавався клієнту сирим UTC-рядком → час покупок на 3 години раніше.

Без цих тестів це не ловилось, бо всі фікстури були гривня-на-гривні.
"""
import pytest

from ledgerlib import db, dedup, queries, timeutil, writes
from ledgerlib.errors import LedgerError


def _conn(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    writes.upsert_account(conn, {
        "id": "monobank:acc1", "source": "monobank", "external_id": "acc1",
        "owner_scope": "personal", "title": "Чорна", "currency": "UAH",
    })
    return conn


def _row(ext="tx1", ccy="UAH", **kw):
    row = {
        "dedup_base": dedup.dedup_base_api("monobank", "monobank:acc1", ext),
        "dedup_seq": 0, "source": "mono_api", "source_family": "monobank",
        "external_id": ext, "account_id": "monobank:acc1",
        "booked_at": "2026-07-23T15:45:00Z", "booked_on": "2026-07-23",
        "amount_minor": -540370, "currency": ccy, "counterparty_raw": "Claude",
    }
    row.update(kw)
    return row


def test_a_foreign_currency_row_on_a_hryvnia_account_is_refused(tmp_path):
    """Типова форма збою: гривнева сума з ярликом USD."""
    conn = _conn(tmp_path)
    with pytest.raises(LedgerError) as e:
        writes.insert_api_rows(conn, [_row(ccy="USD")])
    assert e.value.code == "CURRENCY_MISMATCH"
    assert "USD" in str(e.value) and "UAH" in str(e.value)
    assert conn.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 0
    conn.close()


def test_the_same_guard_covers_file_imports(tmp_path):
    """Виписка файлом іде іншими дверима — вони мусять бути замкнені так само."""
    conn = _conn(tmp_path)
    with pytest.raises(LedgerError) as e:
        writes.insert_file_rows(conn, [_row(ccy="EUR")], "batch1")
    assert e.value.code == "CURRENCY_MISMATCH"
    conn.close()


def test_matching_currency_passes_untouched(tmp_path):
    conn = _conn(tmp_path)
    assert writes.insert_api_rows(conn, [_row()]) == {"inserted": 1, "updated": 0}
    conn.close()


def test_unknown_account_is_left_to_the_foreign_key(tmp_path):
    """Гард не має підміняти собою FK — інакше він з'їдає чужу помилку."""
    conn = _conn(tmp_path)
    writes._assert_account_currency(conn, [_row(account_id="monobank:missing", ccy="USD")])
    conn.close()


def test_tx_output_carries_local_time_and_keeps_utc_available(tmp_path, monkeypatch):
    """Клієнт бачить свій час; абсолютна мітка лишається під booked_at_utc."""
    monkeypatch.setenv("AGENT_TIMEZONE", "Europe/Kyiv")
    conn = _conn(tmp_path)
    writes.insert_api_rows(conn, [_row()])
    txn = queries.q_tx(conn, "2026-07-01", "2026-07-31")["txns"][0]
    assert txn["booked_at"] == "2026-07-23T18:45:00+03:00"
    assert txn["booked_at_utc"] == "2026-07-23T15:45:00Z"
    assert txn["booked_on"] == "2026-07-23"
    conn.close()


def test_no_timezone_configured_stays_utc_rather_than_guessing(monkeypatch):
    monkeypatch.delenv("AGENT_TIMEZONE", raising=False)
    assert timeutil.to_local_iso("2026-07-23T15:45:00Z") == "2026-07-23T15:45:00+00:00"


def test_unparseable_timestamp_is_returned_as_is(monkeypatch):
    """Краще показати сире, ніж вигадати час."""
    monkeypatch.setenv("AGENT_TIMEZONE", "Europe/Kyiv")
    assert timeutil.to_local_iso("хтозна") == "хтозна"
    assert timeutil.to_local_iso(None) is None
