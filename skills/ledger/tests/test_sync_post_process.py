"""Післяобробка синку: курси НБУ → перерахунок → перекази собі.

Чому це тут, а не «агент викличе руками»: `transfers --pair` і `fx sync`
існують як ручні команди, і запускати їх нікому. Механізми є — запускати їх має синк.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import sync_worker  # noqa: E402
from ledgerlib import db, writes  # noqa: E402


def _book(tmp_path, days_ago=1):
    import datetime
    day = (datetime.date.today() - datetime.timedelta(days=days_ago)).isoformat()
    conn = db.open_ledger(str(tmp_path / "l.db"))
    for acc, scope, iban in (("a", "personal", "UA111"), ("b", "fop", "UA222")):
        writes.upsert_account(conn, {"id": f"monobank:{acc}", "source": "monobank",
                                     "external_id": acc, "owner_scope": scope,
                                     "title": acc, "currency": "UAH", "iban": iban,
                                     "is_own": 1})
    return conn, day


def _tx(conn, acc, amount, day, base, **kw):
    row = {"dedup_base": base, "source": "mono_api", "source_family": "monobank",
           "external_id": base, "account_id": acc, "booked_at": f"{day}T10:00:00Z",
           "booked_on": day, "amount_minor": amount, "currency": "UAH",
           "counterparty_raw": kw.pop("cp", "Переказ"),
           "amount_base_minor": amount, "base_currency": "UAH",
           "fx_rate_e8": 10 ** 8, "fx_source": "same"}
    row.update(kw)
    writes.insert_api_rows(conn, [row])


def test_post_process_pairs_transfers_without_anyone_asking(tmp_path, monkeypatch):
    """Головне: перекази між своїми рахунками позначаються САМІ, у тому ж проході."""
    conn, day = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, day, "out")
    _tx(conn, "monobank:b", 5_000_000, day, "in")
    monkeypatch.setattr("ledgerlib.fx.sync_days", lambda *a, **k: {"fetched": 0})
    res = sync_worker.post_process(conn)
    assert res["pairs"] == 1 and res["internal_marked"] == 2
    assert conn.execute("SELECT COUNT(*) FROM tx WHERE is_internal=1").fetchone()[0] == 2
    assert res["errors"] == []
    conn.close()


def test_a_dead_nbu_does_not_fail_the_pass(tmp_path, monkeypatch):
    """Синк уже відпрацював; недоступний НБУ — це рядок у звіті, а не провалений юніт."""
    conn, day = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, day, "out")
    _tx(conn, "monobank:b", 5_000_000, day, "in")

    def boom(*a, **k):
        raise RuntimeError("NBU unreachable")

    monkeypatch.setattr("ledgerlib.fx.sync_days", boom)
    res = sync_worker.post_process(conn)
    assert res["pairs"] == 1                    # парування пережило падіння курсів
    assert any("fx sync" in e for e in res["errors"])
    conn.close()


def test_rates_are_fetched_from_the_oldest_unpriced_day(tmp_path, monkeypatch):
    """Рядок без базової суми тягне за собою СВІЙ день, а не тільки останній тиждень."""
    conn, _ = _book(tmp_path)
    _tx(conn, "monobank:a", -5_000_000, "2026-01-05", "old",
        amount_base_minor=None, fx_source="none")
    seen = {}

    def fake_sync(_conn, frm, to):
        seen["frm"] = frm
        return {"fetched": 1}

    monkeypatch.setattr("ledgerlib.fx.sync_days", fake_sync)
    sync_worker.post_process(conn)
    assert seen["frm"] == "2026-01-05"
    conn.close()


def test_an_empty_book_is_quiet(tmp_path, monkeypatch):
    conn, _ = _book(tmp_path)
    monkeypatch.setattr("ledgerlib.fx.sync_days", lambda *a, **k: {"fetched": 0})
    res = sync_worker.post_process(conn)
    assert res["pairs"] == 0 and res["errors"] == []
    conn.close()


def test_confirmed_own_counterparty_is_applied_by_the_worker(tmp_path, monkeypatch):
    """Клієнт підтвердив «це я» один раз — далі кожен синк застосовує це сам."""
    from ledgerlib import transfers
    conn, day = _book(tmp_path)
    transfers.add_own(conn, "name", "Іван Франко")
    _tx(conn, "monobank:a", -3_000_000, day, "out", cp="ФРАНКО ІВАН")
    monkeypatch.setattr("ledgerlib.fx.sync_days", lambda *a, **k: {"fetched": 0})
    assert sync_worker.post_process(conn)["internal_marked"] == 1
    conn.close()
