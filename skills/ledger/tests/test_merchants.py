"""Правила мерчантів: один запис — усі минулі й майбутні транзакції."""
import pytest

from ledgerlib import db, merchants, writes
from ledgerlib.errors import LedgerError


def _book(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    writes.upsert_account(conn, {"id": "monobank:p", "source": "monobank", "external_id": "p",
                                 "title": "Чорна", "currency": "UAH"})
    return conn


def _tx(conn, base, counterparty, day="2026-03-01", amount=-10000):
    writes.insert_api_rows(conn, [{
        "dedup_base": base, "source": "mono_api", "source_family": "monobank",
        "external_id": base, "account_id": "monobank:p", "booked_at": f"{day}T10:00:00Z",
        "booked_on": day, "amount_minor": amount, "currency": "UAH",
        "counterparty_raw": counterparty}])


def test_rule_applies_to_past_transactions(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "a", "SILPO 4521 KYIV UA")
    _tx(conn, "b", "silpo  4521  kyiv/ua", day="2026-03-02")
    merchants.upsert_rule(conn, "SILPO 4521 KYIV UA", category="Продукти",
                          display_name="Сільпо")
    res = merchants.apply_rules(conn)
    assert res["categorised"] == 2 and res["linked"] == 2
    rows = conn.execute("SELECT category, category_source FROM tx").fetchall()
    assert all(r[0] == "Продукти" and r[1] == "rule" for r in rows)
    conn.close()


def test_rule_never_overwrites_a_client_decision(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "a", "GLOVO KYIV UA")
    merchants.set_category(conn, 1, "Продукти")
    merchants.upsert_rule(conn, "GLOVO KYIV UA", category="Кафе і ресторани")
    merchants.apply_rules(conn)
    row = conn.execute("SELECT category, category_source FROM tx WHERE id=1").fetchone()
    assert row[0] == "Продукти" and row[1] == "client"
    conn.close()


def test_unknown_category_is_refused(tmp_path):
    conn = _book(tmp_path)
    with pytest.raises(LedgerError) as ei:
        merchants.upsert_rule(conn, "SILPO", category="Нема такої")
    assert ei.value.code == "BAD_ARGS"
    conn.close()


def test_list_and_remove(tmp_path):
    conn = _book(tmp_path)
    merchants.upsert_rule(conn, "SILPO", category="Продукти", ambiguous=True,
                          client_rule="у мене це завжди продукти",
                          source_urls=["https://silpo.ua"])
    rules = merchants.list_rules(conn)
    assert len(rules) == 1 and rules[0]["ambiguous"] is True
    assert rules[0]["source_urls"] == ["https://silpo.ua"]
    assert merchants.remove_rule(conn, "SILPO") is True
    assert merchants.remove_rule(conn, "SILPO") is False
    conn.close()


def test_apply_rules_since_limits_the_window(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "old", "SILPO", day="2026-01-01")
    _tx(conn, "new", "SILPO", day="2026-06-01")
    merchants.upsert_rule(conn, "SILPO", category="Продукти")
    assert merchants.apply_rules(conn, since="2026-05-01")["categorised"] == 1
    conn.close()
