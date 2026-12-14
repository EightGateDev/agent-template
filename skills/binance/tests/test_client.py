"""Binance: підпис по точних байтах, 8 знаків у крипті, історія через fromId."""
import json

import binance_client as bc
import pytest

ACCOUNT = {"uid": 1, "canTrade": False, "canWithdraw": False, "canDeposit": True,
           "permissions": ["SPOT"],
           "balances": [{"asset": "BTC", "free": "0.05000000", "locked": "0.00000000"},
                        {"asset": "USDT", "free": "1200.50000000", "locked": "0.00000000"},
                        {"asset": "DOGE", "free": "0.00000000", "locked": "0.00000000"}]}

TRADE = {"symbol": "BTCUSDT", "id": 28457, "orderId": 100234, "price": "60000.00000000",
         "qty": "0.00100000", "quoteQty": "60.00000000", "commission": "0.00000100",
         "commissionAsset": "BTC", "time": 1_772_000_000_000, "isBuyer": True}

DEPOSIT = {"id": "769800519366885376", "amount": "0.001", "coin": "BNB", "status": 1,
           "txId": "98A3EA", "insertTime": 1_772_000_100_000}

WITHDRAW = {"id": "b6ae22b3", "amount": "8.91000000", "transactionFee": "0.004",
            "coin": "USDT", "status": 6, "txId": "0xb5ef",
            "applyTime": "2026-03-01 11:12:02", "completeTime": "2026-03-01 16:52:41"}


def _legs(rows):
    """The two conversion legs, without the fee row.

    The fee is a THIRD row and its asset is often the SAME as one of the legs (this
    fixture pays commission in BTC). A naive {currency: row} map therefore overwrites
    the base leg with the fee — a naive version of this helper did exactly that
    and asserted on the fee while believing it was reading the leg.
    """
    return {r["currency"]: r for r in rows if not r["external_id"].endswith(":fee")}


def test_signature_is_over_the_exact_query_string_we_send():
    """Rebuilding the query after signing is the #1 cause of -1022, and it reads like
    a wrong secret."""
    q = "symbol=BTCUSDT&timestamp=1700000000000"
    sig = bc.sign(q, "secret")
    assert sig == bc.sign(q, "secret") and len(sig) == 64
    assert bc.sign("timestamp=1700000000000&symbol=BTCUSDT", "secret") != sig


def test_clock_offset_comes_from_the_server_not_the_box(monkeypatch):
    """VPS clock drift produces -1021, which also reads like a broken key."""
    monkeypatch.setattr(bc, "_clock_offset", None)      # it is cached per process
    monkeypatch.setattr(bc, "_public_get", lambda p, params=None: {"serverTime": 1_772_000_005_000})
    monkeypatch.setattr(bc.time, "time", lambda: 1_772_000_000.0)
    assert bc.server_time_offset() == 5000


def test_balances_become_one_account_per_asset(monkeypatch):
    monkeypatch.setattr(bc, "account", lambda: ACCOUNT)
    accs = {a["id"]: a for a in bc.accounts()}
    assert "binance:spot:BTC" in accs and "binance:spot:USDT" in accs
    assert "binance:spot:DOGE" not in accs             # zero balance, no history yet
    assert accs["binance:spot:BTC"]["currency"] == "BTC"
    assert accs["binance:spot:BTC"]["balance_minor"] == 5_000_000     # 0.05 at 8 dp


def test_crypto_keeps_eight_decimals(monkeypatch):
    """int(Decimal(qty) * 100) would destroy six digits of a BTC amount."""
    monkeypatch.setattr(bc, "account", lambda: ACCOUNT)
    accs = {a["id"]: a for a in bc.accounts()}
    assert accs["binance:spot:USDT"]["balance_minor"] == 120_050_000_000


def test_a_trade_becomes_two_legs_plus_a_fee():
    """A trade is a CONVERSION, not a payment: one row cannot represent it without
    breaking per-asset balances."""
    rows = bc.trade_rows(TRADE)
    by_ccy = _legs(rows)
    assert by_ccy["BTC"]["amount_minor"] > 0            # bought BTC
    assert by_ccy["USDT"]["amount_minor"] < 0           # spent USDT
    fee = [r for r in rows if r["external_id"].endswith(":fee")][0]
    assert fee["currency"] == "BTC" and fee["amount_minor"] == -100
    assert len({r["dedup_base"] for r in rows}) == 3


def test_a_zero_commission_produces_no_fee_row():
    rows = bc.trade_rows(dict(TRADE, commission="0.00000000"))
    assert len(rows) == 2


def test_a_sell_flips_both_legs():
    rows = _legs(bc.trade_rows(dict(TRADE, isBuyer=False)))
    assert rows["BTC"]["amount_minor"] < 0 and rows["USDT"]["amount_minor"] > 0


def test_a_fiat_quote_keeps_two_decimals():
    """Binance quotes BTC in TRY, and the ledger does not seed TRY. At the crypto
    default of 8 dp the same lira from a bank statement would be a million times off."""
    t = dict(TRADE, symbol="BTCTRY", quoteQty="60000.00", price="60000000.00")
    legs = _legs(bc.trade_rows(t))
    assert legs["TRY"]["amount_minor"] == -6_000_000
    assert bc._scale("TRY") == 2 and bc._kind("TRY") == "fiat"


def test_deposit_and_withdraw_use_different_time_formats():
    """Deposits carry epoch-ms (insertTime); withdrawals carry a
    'YYYY-MM-DD HH:MM:SS' string (applyTime). Same table, two parsers."""
    d = bc.deposit_row(DEPOSIT)
    w = bc.withdraw_row(WITHDRAW)
    assert d["booked_at"].startswith("2026-") and d["amount_minor"] > 0
    assert w["booked_at"] == "2026-03-01T11:12:02Z" and w["amount_minor"] < 0
    assert w["external_id"] == "binance:withdraw:b6ae22b3"


def test_a_withdrawal_timestamp_may_also_arrive_as_epoch_ms():
    """Binance changed applyTime to epoch-ms on some accounts; strptime alone dies
    on it and the whole sync fails on one row."""
    w = bc.withdraw_row(dict(WITHDRAW, applyTime=1_772_000_100_000))
    assert w["booked_at"].startswith("2026-") and w["amount_minor"] < 0


def test_an_unparseable_timestamp_is_a_named_error_not_a_traceback():
    with pytest.raises(bc.BinanceError):
        bc.withdraw_row(dict(WITHDRAW, applyTime="учора ввечері"))


def test_only_successful_transfers_are_ingested():
    assert bc.deposit_row(dict(DEPOSIT, status=0)) is None      # pending
    assert bc.withdraw_row(dict(WITHDRAW, status=1)) is None    # cancelled/processing


def test_no_money_field_is_ever_a_float():
    rows = bc.trade_rows(TRADE) + [bc.deposit_row(DEPOSIT), bc.withdraw_row(WITHDRAW)]
    for r in rows:
        for field in ("amount_minor", "commission_minor", "cashback_minor"):
            assert isinstance(r[field], int) and not isinstance(r[field], bool), field


def test_dedup_base_is_the_ledgers_own_identity_key():
    """A row written by this connector and the same row reconciled by the book must
    hash identically — otherwise a re-sync duplicates history."""
    from ledgerlib.dedup import dedup_base_api
    row = bc.deposit_row(DEPOSIT)
    assert row["dedup_base"] == dedup_base_api(
        "binance", "binance:spot:BNB", "binance:deposit:769800519366885376")


def test_candidate_symbols_do_not_brute_force_the_exchange(monkeypatch):
    """Measured live: 3629 SPOT symbols. A 12-asset portfolio needs 95 candidates —
    1900 weight instead of 72580."""
    monkeypatch.setattr(bc, "exchange_symbols", lambda: [
        {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING"},
        {"symbol": "BTCEUR", "baseAsset": "BTC", "quoteAsset": "EUR", "status": "TRADING"},
        {"symbol": "ETHBTC", "baseAsset": "ETH", "quoteAsset": "BTC", "status": "TRADING"},
        {"symbol": "LUNAUSDT", "baseAsset": "LUNA", "quoteAsset": "USDT", "status": "BREAK"},
        {"symbol": "XRPTRY", "baseAsset": "XRP", "quoteAsset": "TRY", "status": "TRADING"},
    ])
    got = set(bc.candidate_symbols({"BTC", "USDT"}))
    assert "BTCUSDT" in got and "BTCEUR" in got
    assert "XRPTRY" not in got


def test_delisted_pairs_stay_in_the_candidate_set(monkeypatch):
    """Filtering to status=='TRADING' would make a delisted pair's history invisible."""
    monkeypatch.setattr(bc, "exchange_symbols", lambda: [
        {"symbol": "LUNAUSDT", "baseAsset": "LUNA", "quoteAsset": "USDT", "status": "BREAK"}])
    assert "LUNAUSDT" in bc.candidate_symbols({"LUNA"})


def test_trade_paging_walks_from_id_not_time(monkeypatch):
    """startTime/endTime are capped at 24 h, so time-based full-history paging would
    need 365 calls per symbol per year."""
    seen = []

    def fake(path, params):
        seen.append(dict(params))
        if params.get("fromId", 0) == 0:
            return [dict(TRADE, id=i) for i in range(1000)]
        return [dict(TRADE, id=1000)]

    monkeypatch.setattr(bc, "_signed_get", fake)
    out = bc.my_trades("BTCUSDT", from_id=0)
    assert len(out) == 1001
    assert seen[1]["fromId"] == 1000
    assert "startTime" not in seen[0]


def test_transfer_history_is_chunked_into_ninety_day_windows(monkeypatch):
    """Both transfer endpoints refuse a span wider than 90 days, and the refusal reads
    like a broken key rather than a too-wide window."""
    seen = []
    monkeypatch.setattr(bc, "deposits", lambda a, b: seen.append((a, b)) or [])
    day = 86_400_000
    assert bc.all_deposits(0, 200 * day) == []
    assert len(seen) == 3
    assert all(b - a < 90 * day for a, b in seen)
    assert seen[0][0] == 0 and seen[-1][1] == 200 * day


def test_known_assets_survive_a_fully_sold_position(monkeypatch):
    """Persisting the universe means a coin sold out years ago stays discoverable."""
    monkeypatch.setattr(bc, "account", lambda: ACCOUNT)
    monkeypatch.setattr(bc, "deposits", lambda a, b: [])
    monkeypatch.setattr(bc, "withdrawals", lambda a, b: [])
    state = {"known_assets": ["LUNA"]}
    assets = bc.discover_assets(state, 0, 1)
    assert "LUNA" in assets and "BTC" in assets
    assert set(state["known_assets"]) == assets


def test_a_symbol_binance_forgot_does_not_kill_the_sync(monkeypatch):
    """exchangeInfo is cached 24 h; a pair removed inside that window answers -1121.
    One dead symbol must not cost the client the other ninety-four."""
    monkeypatch.setattr(bc, "account", lambda: ACCOUNT)
    monkeypatch.setattr(bc, "deposits", lambda a, b: [])
    monkeypatch.setattr(bc, "withdrawals", lambda a, b: [])
    monkeypatch.setattr(bc, "exchange_symbols", lambda: [
        {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING"},
        {"symbol": "BTCEUR", "baseAsset": "BTC", "quoteAsset": "EUR", "status": "BREAK"}])

    def fake_trades(symbol, from_id=0):
        if symbol == "BTCEUR":
            raise bc.BinanceError("SYMBOL_UNKNOWN", "Binance більше не знає такої пари")
        return [TRADE]

    monkeypatch.setattr(bc, "my_trades", fake_trades)
    state = {}
    rows = bc.transactions("2026-03-01", "2026-03-02", state=state)
    assert {r["currency"] for r in rows} == {"BTC", "USDT"}
    assert "BTCEUR" in state["empty_symbols"]
    assert state["last_trade_id"]["BTCUSDT"] == TRADE["id"] + 1


def test_a_second_sync_skips_symbols_that_had_nothing(monkeypatch):
    """The negative cache is what makes the hourly run cost almost nothing."""
    monkeypatch.setattr(bc, "account", lambda: ACCOUNT)
    monkeypatch.setattr(bc, "deposits", lambda a, b: [])
    monkeypatch.setattr(bc, "withdrawals", lambda a, b: [])
    monkeypatch.setattr(bc, "exchange_symbols", lambda: [
        {"symbol": "BTCUSDT", "baseAsset": "BTC", "quoteAsset": "USDT", "status": "TRADING"}])
    asked = []

    def fake_trades(symbol, from_id=0):
        asked.append(symbol)
        return []

    monkeypatch.setattr(bc, "my_trades", fake_trades)
    state = {}
    bc.transactions("2026-03-01", "2026-03-02", state=state)
    bc.transactions("2026-03-01", "2026-03-02", state=state)
    assert asked == ["BTCUSDT"]


def test_probe_refuses_a_key_that_can_withdraw(monkeypatch):
    """The read-only guarantee made observable from the outside: we check the key's own permissions
    instead of only asking the client nicely in SETUP.md."""
    monkeypatch.setattr(bc, "account", lambda: dict(ACCOUNT, canWithdraw=True))
    ok, msg = bc.probe()
    assert ok is False and "виведення" in msg.lower()


def test_probe_warns_when_trading_is_still_enabled(monkeypatch):
    monkeypatch.setattr(bc, "account", lambda: dict(ACCOUNT, canTrade=True))
    ok, msg = bc.probe()
    assert ok is True and "торг" in msg.lower()


def test_probe_ok(monkeypatch):
    monkeypatch.setattr(bc, "account", lambda: ACCOUNT)
    ok, msg = bc.probe()
    assert ok is True and "spot" in msg.lower()


def test_probe_reports_a_named_failure_instead_of_a_traceback(monkeypatch):
    def boom():
        raise bc.BinanceError("TOKEN_INVALID", "Немає ключів Binance: потрібні ключі.")

    monkeypatch.setattr(bc, "account", boom)
    ok, msg = bc.probe()
    assert ok is False and "ключ" in msg.lower()


class _Resp:
    """Minimal stand-in for the urlopen context manager."""

    def __init__(self, payload, headers=None):
        self._payload = json.dumps(payload).encode()
        self.headers = headers or {}

    def read(self):
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(status, payload):
    import io
    import urllib.error
    from email.message import Message
    return urllib.error.HTTPError("https://api.binance.com/x", status, "err", Message(),
                                  io.BytesIO(json.dumps(payload).encode()))


def test_the_signature_matches_the_query_actually_sent(monkeypatch):
    """The static guard proves no write path exists; this proves the one request we do
    send is a GET whose signature covers the exact bytes in the URL. Re-encoding the
    query after signing is the #1 cause of -1022 and it reads like a wrong secret."""
    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["key"] = req.get_header("X-mbx-apikey")
        seen["method"] = req.get_method()
        seen["data"] = req.data
        return _Resp({"ok": 1})

    monkeypatch.setattr(bc.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(bc, "load_creds", lambda: ("KEY", "SECRET"))
    monkeypatch.setattr(bc, "server_time_offset", lambda: 7000)
    monkeypatch.setattr(bc.time, "time", lambda: 1_772_000_000.0)
    bc._signed_get("/api/v3/account", {"symbol": "BTCUSDT", "omitZeroBalances": "false"})
    head, _, sig = seen["url"].partition("&signature=")
    query = head.split("?", 1)[1]
    assert sig == bc.sign(query, "SECRET")
    assert seen["key"] == "KEY"
    assert seen["method"] == "GET" and seen["data"] is None
    assert "recvWindow=20000" in query
    # the clock offset is applied to the SIGNED timestamp, not just fetched
    assert "timestamp=1772000007000" in query


def test_a_dead_pair_is_a_survivable_named_error(monkeypatch):
    """-1121 arrives as an ordinary HTTP 400. Mapped to AUTH_FAILED like everything
    else, one delisted symbol out of ninety-five kills the whole sync."""
    monkeypatch.setattr(bc.urllib.request, "urlopen",
                        lambda req, timeout=None: (_ for _ in ()).throw(
                            _http_error(400, {"code": -1121, "msg": "Invalid symbol."})))
    with pytest.raises(bc.BinanceError) as excinfo:
        bc._request("https://api.binance.com/api/v3/myTrades", {})
    assert excinfo.value.code == "SYMBOL_UNKNOWN"


def test_an_ip_ban_is_never_retried(monkeypatch):
    """418 lasts from 2 minutes to 3 days and retrying into it makes it longer."""
    monkeypatch.setattr(bc.urllib.request, "urlopen",
                        lambda req, timeout=None: (_ for _ in ()).throw(
                            _http_error(418, {"code": -1003, "msg": "banned"})))
    with pytest.raises(bc.BinanceError) as excinfo:
        bc._request("https://api.binance.com/api/v3/account", {})
    assert excinfo.value.code == "RATE_LIMIT"


def test_a_rejected_key_carries_the_ip_hint_to_the_client(monkeypatch):
    monkeypatch.setattr(bc.urllib.request, "urlopen",
                        lambda req, timeout=None: (_ for _ in ()).throw(
                            _http_error(401, {"code": -2015, "msg": "Invalid API-key."})))
    with pytest.raises(bc.BinanceError) as excinfo:
        bc._request("https://api.binance.com/api/v3/account", {})
    assert excinfo.value.code == "AUTH_FAILED" and "фін-VPS" in excinfo.value.message


def test_the_weight_counter_comes_from_the_response_header(monkeypatch):
    """Counting our own calls drifts; Binance tells us what it charged."""
    monkeypatch.setattr(bc.urllib.request, "urlopen",
                        lambda req, timeout=None: _Resp(
                            {"ok": 1}, {"x-mbx-used-weight-1m": "1234",
                                        "x-sapi-used-uid-weight-1m": "18000"}))
    assert bc._request("https://api.binance.com/api/v3/time", {}) == {"ok": 1}
    assert bc._used_weight == 1234 and bc._used_uid_weight == 18000


def test_json_numbers_never_arrive_as_floats(monkeypatch):
    """A float in a money field is a rounding bug waiting for a big enough number."""
    from decimal import Decimal
    monkeypatch.setattr(bc.urllib.request, "urlopen",
                        lambda req, timeout=None: _Resp({"price": 0.1}))
    data = bc._request("https://api.binance.com/api/v3/time", {})
    assert isinstance(data["price"], Decimal)


def test_ip_whitelist_error_names_the_actual_problem():
    msg = bc.explain_error(-2015, "Invalid API-key, IP, or permissions for action.")
    assert "IP" in msg and "фін-VPS" in msg


def test_weight_guard_backs_off_before_the_limit(monkeypatch):
    slept = []
    monkeypatch.setattr(bc.time, "sleep", lambda s: slept.append(s))
    bc._used_weight = 5200                      # >80% of the observed 6000/min limit
    bc._guard_weight()
    assert slept and slept[0] > 0
    bc._used_weight = 0


def test_the_uid_budget_is_counted_separately(monkeypatch):
    """One withdraw/history call costs 18000 UID weight out of 180000 — summing it
    into the 6000/min IP budget would stall every cheap call after the first."""
    slept = []
    monkeypatch.setattr(bc.time, "sleep", lambda s: slept.append(s))
    bc._used_uid_weight = 150_000
    bc._guard_weight()
    assert slept and bc._used_uid_weight == 0


def test_cli_check_exits_nonzero_when_the_key_can_withdraw(monkeypatch, capsys):
    monkeypatch.setattr(bc, "account", lambda: dict(ACCOUNT, canWithdraw=True))
    assert bc.main(["check"]) == 2
    assert "виведення" in capsys.readouterr().out.lower()


def test_cli_takes_json_before_or_after_the_command(monkeypatch, capsys):
    """An agent taught `binance balance --json` must not collect an argparse exit 2."""
    monkeypatch.setattr(bc, "account", lambda: ACCOUNT)
    assert bc.main(["--json", "balance"]) == 0
    first = json.loads(capsys.readouterr().out)["accounts"]
    assert bc.main(["balance", "--json"]) == 0
    second = json.loads(capsys.readouterr().out)["accounts"]
    assert [a["id"] for a in first] == [a["id"] for a in second]
    assert first[0]["balance_minor"] == second[0]["balance_minor"]


def test_cli_human_output_names_spot_and_nothing_else(monkeypatch, capsys):
    """/api/v3/account is Spot only; calling it 'the Binance balance' is the lie this
    connector must never tell."""
    monkeypatch.setattr(bc, "account", lambda: ACCOUNT)
    assert bc.main(["balance"]) == 0
    out = capsys.readouterr().out
    assert "Spot" in out and "Earn" in out
    assert "0.05" in out and "1200.5" in out
