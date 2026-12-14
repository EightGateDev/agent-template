"""`sync` проти СПРАВЖНЬОЇ книги, а не проти мока.

Юніт-тести перевіряють форму рядка. Тільки цей тест перевіряє, що рядок узагалі
приймається схемою: FK `tx.account_id → accounts.id` (рахунок під депозит BNB
створюється не в `accounts()`, а вже в циклі по рядках), `CHECK typeof='integer'` на
кожній грошовій колонці, `CHECK fx_source IN (…)` і `currencies.scale BETWEEN 0 AND 8`.
Плюс головне: повторний синк не подвоює історію.
"""
import binance_client as bc
import pytest

from test_client import ACCOUNT, DEPOSIT, TRADE, WITHDRAW

SYMBOLS = [{"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT",
            "status": "TRADING"}]


@pytest.fixture
def wired(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    monkeypatch.delenv("LEDGER_DB", raising=False)
    monkeypatch.setattr(bc, "account", lambda: ACCOUNT)
    monkeypatch.setattr(bc, "deposits", lambda a, b: [DEPOSIT])
    monkeypatch.setattr(bc, "withdrawals", lambda a, b: [WITHDRAW])
    monkeypatch.setattr(bc, "exchange_symbols", lambda: SYMBOLS)
    monkeypatch.setattr(bc, "my_trades", lambda symbol, from_id=0: [TRADE])
    return tmp_path / ".config" / "ledger" / "ledger.db"


def _open(path):
    from ledgerlib import db
    return db.open_ledger(str(path))


def test_a_sync_lands_in_the_real_book(wired, capsys):
    assert bc.cmd_sync(30, as_json=True) == 0
    capsys.readouterr()
    conn = _open(wired)
    try:
        rows = conn.execute("SELECT account_id, currency, amount_minor, direction,"
                            " source_family, fx_source FROM tx ORDER BY external_id").fetchall()
        # 3 rows for the trade (base, quote, fee) + 1 deposit + 1 withdrawal
        assert len(rows) == 5
        assert {r["source_family"] for r in rows} == {"binance"}
        assert {r["fx_source"] for r in rows} == {"none"}
        # crypto has no NBU rate — the base column must stay NULL, never a guess
        assert conn.execute("SELECT COUNT(*) FROM tx WHERE amount_base_minor IS NOT NULL"
                            ).fetchone()[0] == 0
        # the account for the BNB deposit exists although BNB has no Spot balance
        assert conn.execute("SELECT COUNT(*) FROM accounts WHERE id='binance:spot:BNB'"
                            ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT COUNT(*) FROM tx WHERE typeof(amount_minor)<>'integer'"
            " OR typeof(commission_minor)<>'integer'").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM accounts WHERE balance_minor IS NOT NULL"
            " AND typeof(balance_minor)<>'integer'").fetchone()[0] == 0
    finally:
        conn.close()


def test_a_second_sync_does_not_duplicate_history(wired, capsys):
    assert bc.cmd_sync(30, as_json=True) == 0
    assert bc.cmd_sync(30, as_json=True) == 0
    capsys.readouterr()
    conn = _open(wired)
    try:
        assert conn.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 5
        # the state survives the run: the next call starts after the last trade id
        state = bc.load_state(conn)
        assert state["last_trade_id"]["BTCUSDT"] == TRADE["id"] + 1
        assert "BTC" in state["known_assets"] and "BNB" in state["known_assets"]
    finally:
        conn.close()


def test_the_fiat_side_of_a_pair_is_registered_as_fiat(wired, monkeypatch, capsys):
    """A TRY leg must land as 2-decimal fiat, not as an 8-decimal coin — otherwise the
    same lira from a bank statement is a million times bigger in the same book."""
    monkeypatch.setattr(bc, "exchange_symbols", lambda: [
        {"symbol": "BTCTRY", "baseAsset": "BTC", "quoteAsset": "TRY", "status": "TRADING"}])
    monkeypatch.setattr(bc, "my_trades", lambda symbol, from_id=0: [
        dict(TRADE, symbol="BTCTRY", quoteQty="60000.00", price="60000000.00")])
    assert bc.cmd_sync(30, as_json=True) == 0
    capsys.readouterr()
    conn = _open(wired)
    try:
        row = conn.execute("SELECT scale, kind FROM currencies WHERE code='TRY'").fetchone()
        assert (row["scale"], row["kind"]) == (2, "fiat")
        amount = conn.execute("SELECT amount_minor FROM tx WHERE currency='TRY'").fetchone()[0]
        assert amount == -6_000_000
    finally:
        conn.close()


def test_booked_on_is_the_agents_calendar_day(monkeypatch):
    """Угода о 01:30 за Києвом належить сьогоднішньому дню, а не вчорашньому UTC.

    monobank і privatbank локалізували дату з самого початку — binance ні.
    """
    from datetime import datetime, timezone

    monkeypatch.setenv("AGENT_TIMEZONE", "Europe/Kyiv")
    at = datetime(2026, 3, 1, 22, 30, tzinfo=timezone.utc)   # 2026-03-02 01:30 у Києві
    row = bc._row("ext1", "USDT", -100, at, "TEST")
    assert row["booked_on"] == "2026-03-02"
    assert row["booked_at"] == "2026-03-01T22:30:00Z"        # сховище лишається UTC
