"""Запити: агрегати чесні щодо переказів, курсів і категорій."""
import pathlib

import pytest

from ledgerlib import db, queries, writes
from ledgerlib.errors import LedgerError


def _book(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    writes.upsert_account(conn, {"id": "monobank:p", "source": "monobank", "external_id": "p",
                                 "owner_scope": "personal", "title": "Чорна", "currency": "UAH",
                                 "balance_minor": 500000, "balance_at": "2026-07-29T10:00:00Z"})
    writes.upsert_account(conn, {"id": "monobank:f", "source": "monobank", "external_id": "f",
                                 "owner_scope": "fop", "title": "ФОП UAH", "currency": "UAH",
                                 "balance_minor": 900000, "balance_at": "2026-07-29T10:00:00Z"})
    return conn


def _tx(conn, acc, amount, day, base=None, category=None, internal=0,
        counterparty="SILPO", converted=True):
    row = {"dedup_base": base or f"{acc}-{day}-{amount}", "source": "mono_api",
           "source_family": "monobank", "external_id": base or f"{acc}{day}{amount}",
           "account_id": acc, "booked_at": f"{day}T10:00:00Z", "booked_on": day,
           "amount_minor": amount, "currency": "UAH", "category": category,
           "is_internal": internal, "counterparty_raw": counterparty}
    if converted:
        row.update({"amount_base_minor": amount, "base_currency": "UAH",
                    "fx_rate_e8": 10 ** 8, "fx_source": "same"})
    writes.insert_api_rows(conn, [row])


def test_empty_ledger_is_an_error_not_a_zero(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    with pytest.raises(LedgerError) as ei:
        queries.q_balance(conn)
    assert ei.value.code == "NO_ACCOUNTS"
    conn.close()


def test_balance_reports_the_ledger_source(tmp_path):
    conn = _book(tmp_path)
    d = queries.q_balance(conn)
    assert d["live"] is False
    assert {a["source"] for a in d["accounts"]} == {"ledger"}
    assert d["totals_by_currency"]["UAH"] == 1_400_000
    conn.close()


def test_balance_live_overrides_and_marks_the_failures_stale(tmp_path):
    """Never present a ledger-derived figure as 'зараз на рахунку' without the flag —
    that is a fabricated number with extra steps."""
    conn = _book(tmp_path)
    d = queries.q_balance(conn, live={"monobank:p": {"balance_minor": 777700,
                                                     "balance_at": "2026-07-29T12:00:00Z"}})
    by_id = {a["account_id"]: a for a in d["accounts"]}
    assert by_id["monobank:p"]["source"] == "live" and by_id["monobank:p"]["stale"] is False
    assert by_id["monobank:f"]["source"] == "ledger" and by_id["monobank:f"]["stale"] is True
    conn.close()


def test_scope_filter_splits_personal_from_fop(tmp_path):
    conn = _book(tmp_path)
    assert len(queries.q_balance(conn, scope="fop")["accounts"]) == 1
    conn.close()


def test_bad_scope_is_a_named_error(tmp_path):
    conn = _book(tmp_path)
    with pytest.raises(LedgerError) as ei:
        queries.q_balance(conn, scope="corporate")
    assert ei.value.code == "BAD_ARGS"
    conn.close()


def test_tx_shows_internal_transfers_by_default(tmp_path):
    """The client asked to SEE transactions — hiding a real movement looks like a bug."""
    conn = _book(tmp_path)
    _tx(conn, "monobank:p", -50000, "2026-03-01", internal=1)
    assert queries.q_tx(conn, "2026-01-01", "2026-12-31")["count"] == 1
    conn.close()


def test_summary_excludes_internal_transfers_by_default(tmp_path):
    """Moving 50 000 ₴ between your own cards is not income. A naive SUM says it is,
    and for a FOP near a group limit that is a false alarm."""
    conn = _book(tmp_path)
    _tx(conn, "monobank:f", 5_000_000, "2026-03-01", category="Дохід ФОП")
    _tx(conn, "monobank:f", 5_000_000, "2026-03-02", base="int", internal=1)
    d = queries.q_summary(conn, "2026-01-01", "2026-12-31", "category", direction="in")
    assert d["total_base_minor"] == 5_000_000
    assert queries.q_summary(conn, "2026-01-01", "2026-12-31", "category", direction="in",
                             include_internal=True)["total_base_minor"] == 10_000_000
    conn.close()


def test_summary_reports_unconverted_and_uncategorised_counts(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:p", -10000, "2026-03-01", category="Продукти")
    _tx(conn, "monobank:p", -20000, "2026-03-02", base="nofx", converted=False)
    d = queries.q_summary(conn, "2026-01-01", "2026-12-31", "category", direction="out")
    assert d["unconverted_count"] == 1 and d["uncategorised_count"] == 1
    conn.close()


def test_summary_shares_sum_to_a_hundred(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:p", -30000, "2026-03-01", category="Продукти")
    _tx(conn, "monobank:p", -10000, "2026-03-02", base="b2", category="Транспорт")
    d = queries.q_summary(conn, "2026-01-01", "2026-12-31", "category", direction="out")
    assert round(sum(r["share_pct"] for r in d["rows"]), 1) == 100.0
    conn.close()


def test_cashflow_buckets_by_month_with_a_running_close(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:p", 1_600_000, "2026-01-10")
    _tx(conn, "monobank:p", -1_231_400, "2026-01-20", base="b2")
    _tx(conn, "monobank:p", 500_000, "2026-02-05", base="b3")
    d = queries.q_cashflow(conn, "2026-01-01", "2026-02-28", "month")
    assert [r["period"] for r in d["rows"]] == ["2026-01", "2026-02"]
    assert d["rows"][0]["net_base_minor"] == 368_600
    assert d["rows"][1]["closing_base_minor"] == 868_600
    conn.close()


def test_cashflow_quarter_bucket_labels(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:p", 100, "2026-02-05")
    _tx(conn, "monobank:p", 100, "2026-04-05", base="b2")
    d = queries.q_cashflow(conn, "2026-01-01", "2026-12-31", "quarter")
    assert [r["period"] for r in d["rows"]] == ["2026-Q1", "2026-Q2"]
    conn.close()


def test_turnover_counts_only_incoming_on_the_requested_scope(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:f", 3_000_000, "2026-02-10")
    _tx(conn, "monobank:f", -1_000_000, "2026-02-11", base="b2")
    _tx(conn, "monobank:p", 9_000_000, "2026-02-12", base="b3")   # personal, not FOP turnover
    assert queries.q_turnover(conn, 2026, "fop")["gross_in_minor"] == 3_000_000
    conn.close()


def test_turnover_reports_what_it_excluded(tmp_path):
    """This is the number the client will challenge — 'чому в тебе менше, ніж у банку?'"""
    conn = _book(tmp_path)
    _tx(conn, "monobank:f", 3_000_000, "2026-02-10")
    _tx(conn, "monobank:f", 5_800_000, "2026-02-11", base="int", internal=1)
    d = queries.q_turnover(conn, 2026, "fop")
    assert d["excluded"]["internal_transfers_minor"] == 5_800_000
    assert d["excluded"]["internal_transfers_count"] == 1
    conn.close()


def test_turnover_hardcodes_no_tax_thresholds():
    """Spec §6.6: limits change every year and belong on tax.gov.ua, not in our source."""
    src = pathlib.Path(queries.__file__).read_text(encoding="utf-8")
    for banned in ("1444049", "7211598", "10091049", "1 444 049", "8647", "1902.34", "864.70"):
        assert banned not in src, f"a tax constant leaked into queries.py: {banned}"
    assert "tax.gov.ua" in src   # the note the agent relays instead


def test_categorize_pending_groups_by_merchant_not_by_transaction(tmp_path):
    """§5 pays for ONE web lookup per merchant — the queue must be merchant-shaped."""
    conn = _book(tmp_path)
    for i in range(3):
        _tx(conn, "monobank:p", -10000 - i, f"2026-03-0{i + 1}", base=f"g{i}",
            counterparty="GLOVO KYIV UA")
    _tx(conn, "monobank:p", -5000, "2026-03-04", base="s1", counterparty="SILPO 4521")
    d = queries.q_categorize_pending(conn)
    glovo = [g for g in d["groups"] if "GLOVO" in g["merchant_key"]][0]
    assert glovo["count"] == 3 and d["pending_count"] == 4
    assert glovo["first_seen"] == "2026-03-01" and glovo["last_seen"] == "2026-03-03"
    conn.close()


def test_status_says_what_the_book_actually_holds(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "monobank:p", -10000, "2026-03-01")
    d = queries.q_status(conn)
    assert d["tx_count"] == 1 and d["accounts"] == 2
    assert d["period"] == {"from": "2026-03-01", "to": "2026-03-01"}
    conn.close()
