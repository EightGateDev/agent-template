"""`sync` проти СПРАВЖНЬОЇ книги.

Мапінг, який ніколи не проходив крізь схему, — це здогадка: FK на `currencies`,
CHECK(typeof(amount_minor)='integer') і ревізія hold-рядка ловляться тільки реальним
INSERT. План покриває мапінг моками; ці тести доводять, що воно ще й лягає.
"""
import json

import pytest

import monobank_client as mc

CLIENT_INFO = {
    "name": "Іван",
    "accounts": [
        {"id": "acc1", "balance": 1234567, "creditLimit": 0, "type": "black",
         "currencyCode": 980, "maskedPan": ["444444******4444"], "iban": "UA111"},
        {"id": "accf", "balance": 900000, "creditLimit": 0, "type": "fop",
         "currencyCode": 980, "maskedPan": [], "iban": "UA222"},
    ],
    "jars": [{"id": "jar1", "title": "На відпустку", "currencyCode": 840,
              "balance": 50000}],
}

TXN = {"id": "ZuHWzqkKGVo=", "time": 1_772_000_000, "description": "SILPO 4521 KYIV UA",
       "mcc": 5411, "hold": False, "amount": -24900, "operationAmount": -600,
       "currencyCode": 980, "commissionRate": 0, "cashbackAmount": 249,
       "balance": 1234567, "comment": None, "counterName": "", "counterIban": "",
       "counterEdrpou": ""}


@pytest.fixture
def book(monkeypatch, tmp_path):
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "ledger.db"))
    monkeypatch.delenv("AGENT_DIR", raising=False)
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    from ledgerlib import db
    return db


def _rows(txns):
    return lambda tok, acc, frm, to, sleep=61: list(txns) if acc == "acc1" else []


def test_sync_lands_in_the_book(monkeypatch, book, capsys):
    monkeypatch.setattr(mc, "statement_paged", _rows([TXN]))
    mc.cmd_sync(31, None, as_json=True)
    res = json.loads(capsys.readouterr().out)
    assert res["fetched"] == 1 and res["inserted"] == 1

    conn = book.open_ledger()
    row = conn.execute("SELECT * FROM tx").fetchone()
    assert row["amount_minor"] == -24900 and row["account_id"] == "monobank:acc1"
    assert row["source"] == "mono_api" and row["direction"] == "out"
    assert conn.execute(
        "SELECT COUNT(*) FROM tx WHERE typeof(amount_minor) != 'integer'"
    ).fetchone()[0] == 0
    scopes = dict(conn.execute("SELECT id, owner_scope FROM accounts").fetchall())
    assert scopes == {"monobank:acc1": "personal", "monobank:accf": "fop",
                      "monobank:jar1": "personal"}
    conn.close()


def test_a_second_sync_changes_nothing(monkeypatch, book, capsys):
    """«Повторний імпорт не змінює обіг» — a settled row is immutable, so a re-run of
    the same window must report zero inserts, not a second copy of the month."""
    monkeypatch.setattr(mc, "statement_paged", _rows([TXN]))
    mc.cmd_sync(31, None, as_json=True)
    capsys.readouterr()
    mc.cmd_sync(31, None, as_json=True)
    res = json.loads(capsys.readouterr().out)
    assert res["inserted"] == 0 and res["updated"] == 0 and res["fetched"] == 1

    conn = book.open_ledger()
    assert conn.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 1
    conn.close()


def test_a_hold_is_revised_when_it_settles(monkeypatch, book, capsys):
    """monobank keeps the id and changes the amount when an authorization clears —
    the tip on a restaurant bill. Same id, new number."""
    monkeypatch.setattr(mc, "statement_paged", _rows([dict(TXN, hold=True)]))
    mc.cmd_sync(31, None, as_json=True)
    capsys.readouterr()
    monkeypatch.setattr(mc, "statement_paged",
                        _rows([dict(TXN, hold=False, amount=-27400)]))
    mc.cmd_sync(31, None, as_json=True)
    res = json.loads(capsys.readouterr().out)
    assert res["updated"] == 1 and res["inserted"] == 0

    conn = book.open_ledger()
    row = conn.execute("SELECT amount_minor, hold FROM tx").fetchone()
    assert row["amount_minor"] == -27400 and row["hold"] == 0
    conn.close()


def test_sync_records_when_it_last_ran(monkeypatch, book, capsys):
    monkeypatch.setattr(mc, "statement_paged", _rows([TXN]))
    mc.cmd_sync(31, None, as_json=True)
    capsys.readouterr()
    conn = book.open_ledger()
    assert all(r["last_synced_at"] for r in
               conn.execute("SELECT last_synced_at FROM accounts").fetchall())
    conn.close()


def test_sync_without_the_ledger_is_an_error_but_balance_still_works(monkeypatch, capsys):
    """The skill is deployed on agents that have no ledger. A missing one is a clear
    error for `sync` alone — never an import-time crash that kills `balance`."""
    real_import = __builtins__["__import__"] if isinstance(__builtins__, dict) \
        else __builtins__.__import__

    def no_ledger(name, *a, **k):
        if name.startswith("ledgerlib"):
            raise ImportError("no ledger here")
        return real_import(name, *a, **k)

    monkeypatch.setattr("builtins.__import__", no_ledger)
    with pytest.raises(SystemExit) as ei:
        mc.cmd_sync(31, None, as_json=False)
    assert ei.value.code == 1
    assert "ledger не встановлений" in capsys.readouterr().err


def test_the_window_never_exceeds_the_api_limit(monkeypatch):
    """`--days 31` між ВКЛЮЧНИМИ днями = 32 доби, і Monobank віддає
    `400 Period must be no more than 31 days`. Годинний синк ішов саме з цим дефолтом,
    тож падав на КОЖНОМУ прогоні."""
    seen = {}

    def fake_paged(_token, _acc, start, end):
        seen["span"] = end - start
        return []

    monkeypatch.setattr(mc, "load_token", lambda: "t")
    monkeypatch.setattr(mc, "accounts", lambda: [
        {"id": "monobank:a", "external_id": "a", "currency": "UAH", "title": "Чорна",
         "owner_scope": "personal", "source": "monobank"}])
    monkeypatch.setattr(mc, "statement_paged", fake_paged)
    mc.transactions("2026-07-02", "2026-08-02")
    assert seen["span"] <= mc.MAX_WINDOW_SEC, seen["span"]


def test_a_short_window_is_left_alone(monkeypatch):
    seen = {}

    def fake_paged(_token, _acc, start, end):
        seen["span"] = end - start
        return []

    monkeypatch.setattr(mc, "load_token", lambda: "t")
    monkeypatch.setattr(mc, "accounts", lambda: [
        {"id": "monobank:a", "external_id": "a", "currency": "UAH", "title": "Чорна",
         "owner_scope": "personal", "source": "monobank"}])
    monkeypatch.setattr(mc, "statement_paged", fake_paged)
    mc.transactions("2026-08-01", "2026-08-03")
    assert 3 * 86400 - 60 <= seen["span"] <= 3 * 86400
