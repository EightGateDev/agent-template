"""Курс клієнта поверх НБУ — записаний у книгу, а не «запамʼятований» агентом.

Правило «клієнт каже свій курс — рахуй за ним» могло жити лише в промпті: книзі
не було куди його покласти, тож агент або множив у голові (правило 2 забороняє саме це),
або наступний звіт мовчки повертався до НБУ.
"""
import json

from ledgerlib import db, fx, queries, writes

E8 = 10 ** 8


def _book(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    for aid, ccy in (("monobank:usd", "USD"), ("monobank:uah", "UAH")):
        writes.upsert_account(conn, {"id": aid, "source": "monobank", "external_id": aid,
                                     "owner_scope": "personal", "title": aid, "currency": ccy,
                                     "is_own": 1, "balance_minor": 100_000})
    for day, rate in (("2026-09-01", "41.20"), ("2026-09-02", "41.30"), ("2026-10-01", "41.50")):
        fx.store_nbu_day(conn, day, [{"cc": "USD", "rate": fx.Decimal(rate)}])
    return conn


def _usd(conn, base, amount, day, **kw):
    row = {"dedup_base": base, "source": "mono_api", "source_family": "monobank",
           "external_id": base, "account_id": "monobank:usd", "booked_at": f"{day}T10:00:00Z",
           "booked_on": day, "amount_minor": amount, "currency": "USD",
           "counterparty_raw": "YOUSCAN LIMITED"}
    row.update(kw)
    writes.insert_api_rows(conn, [row])
    fx.backfill(conn)
    return conn.execute("SELECT id FROM tx WHERE dedup_base=?", (base,)).fetchone()[0]


def _row(conn, tx_id):
    return dict(conn.execute("SELECT amount_base_minor, fx_rate_e8, fx_source FROM tx WHERE id=?",
                             (tx_id,)).fetchone())


def test_by_default_every_operation_uses_the_nbu_rate_of_its_own_day(tmp_path):
    conn = _book(tmp_path)
    a = _usd(conn, "a", 100_000, "2026-09-01")
    b = _usd(conn, "b", 100_000, "2026-09-02")
    assert _row(conn, a) == {"amount_base_minor": 4_120_000, "fx_rate_e8": 41_20 * 10 ** 6,
                             "fx_source": "nbu"}
    assert _row(conn, b)["amount_base_minor"] == 4_130_000
    conn.close()


def test_a_standing_client_rate_recomputes_history_and_future(tmp_path):
    conn = _book(tmp_path)
    a = _usd(conn, "a", 100_000, "2026-09-01")
    res = fx.set_override(conn, "45,20", currency="usd", note="мій курс")
    assert res["recomputed"] == 1 and res["override"]["rate"] == "45,2"
    assert _row(conn, a) == {"amount_base_minor": 4_520_000, "fx_rate_e8": 4_520_000_000,
                             "fx_source": "client"}
    b = _usd(conn, "b", 100_000, "2026-09-02")          # нова операція після налаштування
    assert _row(conn, b)["fx_source"] == "client"
    conn.close()


def test_a_period_rate_touches_only_its_period(tmp_path):
    conn = _book(tmp_path)
    sept = _usd(conn, "a", 100_000, "2026-09-01")
    octo = _usd(conn, "b", 100_000, "2026-10-01")
    fx.set_override(conn, "45.20", currency="USD", frm="2026-09-01", to="2026-09-30")
    assert _row(conn, sept)["fx_source"] == "client"
    assert _row(conn, octo) == {"amount_base_minor": 4_150_000, "fx_rate_e8": 4_150_000_000,
                                "fx_source": "nbu"}
    conn.close()


def test_the_newest_standing_rate_wins_an_overlap(tmp_path):
    conn = _book(tmp_path)
    a = _usd(conn, "a", 100_000, "2026-09-01")
    fx.set_override(conn, "45", currency="USD")
    fx.set_override(conn, "46", currency="USD")
    assert _row(conn, a)["amount_base_minor"] == 4_600_000
    conn.close()


def test_a_single_operation_rate_beats_the_standing_one(tmp_path):
    conn = _book(tmp_path)
    a = _usd(conn, "a", 100_000, "2026-09-01")
    b = _usd(conn, "b", 100_000, "2026-09-01")
    fx.set_override(conn, "44", tx_id=a)
    fx.set_override(conn, "45", currency="USD")
    assert _row(conn, a)["amount_base_minor"] == 4_400_000
    assert _row(conn, b)["amount_base_minor"] == 4_500_000
    conn.close()


def test_a_bank_exchange_rate_is_not_rewritten_by_a_standing_rate(tmp_path):
    """Банк назвав обидві валюти — це курс, за яким реально рухались гроші."""
    conn = _book(tmp_path)
    a = _usd(conn, "a", 100_000, "2026-09-01", fx_source="implied",
             fx_rate_e8=4_450_000_000, fx_rate_day="2026-09-01")
    res = fx.set_override(conn, "45", currency="USD")
    assert res["kept_bank_rate"] == 1
    assert _row(conn, a) == {"amount_base_minor": 4_450_000, "fx_rate_e8": 4_450_000_000,
                             "fx_source": "implied"}
    conn.close()


def test_clearing_a_single_operation_rate_gives_the_bank_rate_back(tmp_path):
    conn = _book(tmp_path)
    a = _usd(conn, "a", 100_000, "2026-09-01", fx_source="implied",
             fx_rate_e8=4_450_000_000, fx_rate_day="2026-09-01")
    oid = fx.set_override(conn, "46", tx_id=a)["override"]["id"]
    assert _row(conn, a)["fx_source"] == "client"
    fx.clear_override(conn, oid)
    assert _row(conn, a) == {"amount_base_minor": 4_450_000, "fx_rate_e8": 4_450_000_000,
                             "fx_source": "implied"}
    conn.close()


def test_clearing_a_standing_rate_returns_to_the_nbu(tmp_path):
    conn = _book(tmp_path)
    a = _usd(conn, "a", 100_000, "2026-09-01")
    oid = fx.set_override(conn, "45", currency="USD")["override"]["id"]
    res = fx.clear_override(conn, oid)
    assert res["recomputed"] == 1
    assert _row(conn, a)["fx_source"] == "nbu"
    assert fx.list_overrides(conn) == {"overrides": []}
    conn.close()


def test_the_balance_uses_the_client_rate_too(tmp_path):
    """«Скільки в мене всього» з курсом клієнта в історії, але НБУ в залишку — дві правди."""
    conn = _book(tmp_path)
    fx.set_override(conn, "45", currency="USD")
    usd = next(a for a in queries.q_balance(conn)["accounts"] if a["currency"] == "USD")
    assert usd["fx_source"] == "client" and usd["balance_base_minor"] == 4_500_000
    conn.close()


def test_a_rate_for_the_base_currency_is_refused(tmp_path):
    conn = _book(tmp_path)
    try:
        fx.set_override(conn, "1", currency="UAH")
        raise AssertionError("базова валюта не має курсу до себе")
    except fx.LedgerError as e:
        assert e.code == "BAD_ARGS"
    conn.close()


def test_a_nonsense_rate_is_refused(tmp_path):
    conn = _book(tmp_path)
    for bad in ("0", "-5", "сорок", "nan"):
        try:
            fx.set_override(conn, bad, currency="USD")
            raise AssertionError(f"курс «{bad}» мав бути відхилений")
        except fx.LedgerError as e:
            assert e.code == "BAD_ARGS"
    assert fx.list_overrides(conn) == {"overrides": []}
    conn.close()


def test_missing_says_whether_to_sync_or_to_ask_the_client(tmp_path):
    """НБУ котирує валюту, але курсу на дату немає → синк. Не котирує взагалі → питати."""
    conn = _book(tmp_path)
    writes.upsert_account(conn, {"id": "binance:btc", "source": "binance", "external_id": "btc",
                                 "owner_scope": "personal", "title": "BTC", "currency": "BTC",
                                 "is_own": 1})
    writes.insert_api_rows(conn, [{
        "dedup_base": "x", "source": "binance", "source_family": "binance", "external_id": "x",
        "account_id": "binance:btc", "booked_at": "2026-09-01T10:00:00Z",
        "booked_on": "2026-09-01", "amount_minor": 1_000_000, "currency": "BTC"}])
    _usd(conn, "old", 100_000, "2026-01-05")             # НБУ є, але не на той день
    got = {c["currency"]: c["reason"] for c in fx.missing(conn)["currencies"]}
    assert got == {"BTC": "nbu_does_not_quote", "USD": "no_rate_near_date"}
    btc = next(c for c in fx.missing(conn)["currencies"] if c["currency"] == "BTC")
    assert "fx override set --currency BTC" in btc["action"]
    conn.close()


def test_the_client_rate_fills_a_currency_the_nbu_does_not_publish(tmp_path):
    conn = _book(tmp_path)
    writes.upsert_account(conn, {"id": "binance:btc", "source": "binance", "external_id": "btc",
                                 "owner_scope": "personal", "title": "BTC", "currency": "BTC",
                                 "is_own": 1})
    writes.insert_api_rows(conn, [{
        "dedup_base": "x", "source": "binance", "source_family": "binance", "external_id": "x",
        "account_id": "binance:btc", "booked_at": "2026-09-01T10:00:00Z",
        "booked_on": "2026-09-01", "amount_minor": 1_000_000, "currency": "BTC"}])
    res = fx.set_override(conn, "4 700 000", currency="BTC")
    assert res["still_unconverted"] == 0
    assert conn.execute("SELECT amount_base_minor FROM tx WHERE currency='BTC'").fetchone()[0] \
        == 4_700_000        # 0,01 BTC × 4 700 000 ₴ = 47 000,00 ₴
    assert fx.missing(conn)["total"] == 0
    conn.close()


def test_cli_override_round_trip(tmp_path, capsys):
    import ledger
    dbp = str(tmp_path / "l.db")
    conn = _book(tmp_path)
    _usd(conn, "a", 100_000, "2026-09-01")
    conn.close()

    def run(*argv):
        ledger.main(["--db", dbp, "--json", *argv])
        return json.loads(capsys.readouterr().out)

    out = run("fx", "override", "set", "--currency", "USD", "--rate", "45,20", "--note", "мій")
    assert out["ok"] and out["data"]["recomputed"] == 1
    oid = out["data"]["override"]["id"]
    assert run("fx", "override", "list")["data"]["overrides"][0]["rate"] == "45,2"
    both = run("fx", "override", "set", "--currency", "USD", "--tx-id", "1", "--rate", "1")
    assert not both["ok"] and both["error"]["code"] == "BAD_ARGS"
    assert run("fx", "override", "clear", "--id", str(oid))["data"]["recomputed"] == 1
    assert run("fx", "missing")["data"]["total"] == 0
    status = run("status")["data"]
    assert status["client_rates"] == [] and status["unconverted_by_currency"] == []


def test_status_reports_the_real_last_sync(tmp_path, capsys):
    """sync_log порожній на всіх живих книгах — час синку живе в accounts.last_synced_at."""
    import ledger
    dbp = str(tmp_path / "l.db")
    conn = db.open_ledger(dbp)
    writes.upsert_account(conn, {"id": "monobank:a", "source": "monobank", "external_id": "a",
                                 "owner_scope": "personal", "title": "a", "currency": "UAH",
                                 "is_own": 1, "last_synced_at": "2026-09-28T16:04:30Z"})
    conn.close()
    ledger.main(["--db", dbp, "--json", "status"])
    assert json.loads(capsys.readouterr().out)["data"]["last_synced_at"] == "2026-09-28T16:04:30Z"
    ledger.main(["--db", dbp, "status"])
    out = capsys.readouterr().out
    assert "Останній синк банків: 2026-09-28T16:04:30Z" in out and "жоден банк" not in out
