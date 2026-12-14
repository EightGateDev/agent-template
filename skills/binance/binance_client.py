#!/usr/bin/env python3
"""Binance Spot — read-only. Four signed account GETs, two unsigned public ones.

Design rule: "рівно чотири GET-и і жодного POST". The four that touch the client's
account are:
  GET /api/v3/account                       weight 20 — spot balances + permissions
  GET /api/v3/myTrades                      weight 20 — trades for ONE symbol
  GET /sapi/v1/capital/deposit/hisrec       weight  1 — deposits, window <= 90 days
  GET /sapi/v1/capital/withdraw/history     weight 18000 UID — withdrawals, <= 90 days
plus two UNSIGNED public endpoints that carry no client data at all:
  GET /api/v3/time          — clock offset (VPS drift is the #1 cause of -1021)
  GET /api/v3/exchangeInfo  — the symbol universe, cached 24 h

Ready-made Binance MCP servers are deliberately not used: every one of them is
trading-first and exposes orders and withdrawals. The point is that trading is
UNREACHABLE, not merely uncalled — `tests/test_no_write_paths.py` proves it by parsing
this file, and there is no code path here that sends anything but a GET.

⚠ /api/v3/account is SPOT ONLY. Funding, Simple Earn and Margin are not in it. Never
call the result "total Binance balance" — say "Spot".

⚠ myTrades needs a symbol and Binance has no endpoint answering "which symbols did
this user ever trade". The universe is therefore built from balances, transfer history
and a PERSISTED known-assets list (see discover_assets), because a coin sold out years
ago holds a zero balance today and would otherwise vanish from the client's history.

Credentials (the client's OWN, read-only): BINANCE_API_KEY + BINANCE_API_SECRET in env
or ~/.claude/channels/telegram/.env. See SETUP.md — the key must carry ONLY
"Enable Reading"; `check` refuses one that can withdraw.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ledger"))
try:
    from ledgerlib.dedup import dedup_base_api
    from ledgerlib.money import DEFAULT_SCALE
    from ledgerlib.timeutil import agent_tz
except ImportError:                                     # pragma: no cover
    # The connector must still run on a box without the ledger skill (an install that
    # gets `balance`/`check` but no book). Keep the identity formula byte-identical to
    # ledgerlib.dedup.dedup_base_api, or the same trade would dedup differently
    # depending on which skills happen to be installed.
    DEFAULT_SCALE = {}

    def dedup_base_api(source_family: str, account_id: str, external_id: str) -> str:
        parts = ("v1", "id", source_family, account_id, str(external_id))
        return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()

    def agent_tz():
        from zoneinfo import ZoneInfo
        try:
            return ZoneInfo(os.environ.get("AGENT_TIMEZONE") or "UTC")
        except Exception:
            return ZoneInfo("UTC")

# Every user-facing string here is Ukrainian and two of them carry ⚠ / ↔, which cp1251
# cannot encode: on a piped or non-UTF-8 stdout `print` would raise UnicodeEncodeError
# and the client would get a traceback instead of "вимкни Enable Withdrawals". Same
# guard the ledger CLI carries — a no-op on a UTF-8 system, a fix everywhere else.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):   # pragma: no cover — replaced stream in tests
        pass

BASE_URL = "https://api.binance.com"
RECV_WINDOW = 20_000
WEIGHT_LIMIT = 6000            # observed live in exchangeInfo rateLimits (1 minute)
WEIGHT_SOFT = int(WEIGHT_LIMIT * 0.8)
UID_WEIGHT_LIMIT = 180_000     # sapi UID budget; one withdraw/history call costs 18000
UID_WEIGHT_SOFT = int(UID_WEIGHT_LIMIT * 0.8)
BACKOFF_SEC = 20
TRADE_PAGE = 1000
TRANSFER_WINDOW_DAYS = 90      # hard cap on one deposit/withdraw query
TRANSFER_HISTORY_DAYS = 180    # Binance keeps ~6 months of transfer history on the API
QUOTES = {"USDT", "USDC", "BTC", "ETH", "BNB", "FDUSD", "TUSD", "BUSD", "DAI", "USD1",
          "EUR", "TRY", "UAH", "PLN", "GBP", "JPY", "BRL", "RON", "ARS", "ZAR", "MXN", "IDR"}

# Fiat quoted on Binance that the ledger does not seed. Without this they would fall to
# the crypto default of 8 decimals and a TRY row from the exchange would not line up
# with a TRY row from a bank statement — same currency, two different minor units.
FIAT_SCALE = {"UAH": 2, "USD": 2, "EUR": 2, "GBP": 2, "PLN": 2, "CHF": 2, "CZK": 2,
              "TRY": 2, "BRL": 2, "RON": 2, "ARS": 2, "ZAR": 2, "MXN": 2, "IDR": 2,
              "JPY": 0}
EXCHANGE_TTL = 86_400
STATE_KEY = "binance.state"

_used_weight = 0
_used_uid_weight = 0
_clock_offset: int | None = None
# symbol -> (baseAsset, quoteAsset), filled from exchangeInfo when we already had to
# read it. NEVER triggers a fetch of its own: trade_rows must stay offline-safe.
_symbol_info: dict[str, tuple[str, str]] = {}
# Per-process fallback for callers that do not persist state themselves (the sync
# worker calls transactions(frm, to, account_id=...) with no state kwarg). It keeps
# one run's negative cache; real persistence is load_state/save_state.
_process_state: dict = {}


class BinanceError(RuntimeError):
    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


def _agent_home() -> Path:
    """AGENT_DIR wins over HOME — the same rule as ledgerlib.db.ledger_home().

    The sync worker runs as the tenant Linux user whose passwd HOME is /home/fin_<slug>
    while the agent's shell has HOME=/opt/<slug>. Trusting HOME would make the worker
    read credentials from a path the client never wrote to, with no error anywhere.
    """
    agent_dir = os.environ.get("AGENT_DIR")
    return Path(agent_dir) if agent_dir else Path.home()


def _cache_dir() -> Path:
    return _agent_home() / ".config" / "binance" / "cache"


def load_creds() -> tuple[str, str]:
    key = os.environ.get("BINANCE_API_KEY", "").strip()
    secret = os.environ.get("BINANCE_API_SECRET", "").strip()
    if not (key and secret):
        env_path = _agent_home() / ".claude/channels/telegram/.env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line.startswith("BINANCE_API_KEY=") and not key:
                    key = line.split("=", 1)[1].strip()
                elif line.startswith("BINANCE_API_SECRET=") and not secret:
                    secret = line.split("=", 1)[1].strip()
    if not (key and secret):
        raise BinanceError("TOKEN_INVALID",
                           "Немає ключів Binance: потрібні BINANCE_API_KEY і "
                           "BINANCE_API_SECRET (тільки Enable Reading). "
                           "Див. skills/binance/SETUP.md.")
    return key, secret


def sign(query: str, secret: str) -> str:
    """HMAC-SHA256 over the EXACT query string that will be sent.

    Build once, sign that string, then concatenate. Re-encoding after signing (or
    letting urlencode run twice) produces -1022, which reads like a wrong secret and
    sends everyone hunting the wrong bug.
    """
    return hmac.new(secret.encode(), query.encode(), hashlib.sha256).hexdigest()


def explain_error(code: int, msg: str) -> str:
    """Binance error code → something the agent can act on."""
    return {
        -1003: "Binance: забагато запитів за хвилину. Почекаю і продовжу наступним циклом.",
        -1021: "Годинник сервера розійшовся з Binance. Синхронізую час і повторю.",
        -1022: "Підпис запиту не прийнято. Схоже, secret скопійований не повністю.",
        -1121: "Binance більше не знає такої торгової пари — пропускаю її.",
        -2014: "Ключ Binance неправильного формату — скопіюй його ще раз повністю.",
        -2015: ("Binance відхилив ключ: або він недійсний, або IP цього сервера не в "
                "білому списку. Додай IP фін-VPS у «Restrict access to trusted IPs only»."),
    }.get(code, f"Binance: {msg} (код {code})")


def _guard_weight() -> None:
    """Back off on the weight Binance itself reports, not on a count we keep ourselves.

    Two budgets, two counters: the IP weight (6000/min, spent by /api/v3/*) and the UID
    weight (180000/min, of which ONE withdraw/history call costs 18000). Summing them
    into one number would either stall the cheap calls or miss the expensive one.
    """
    global _used_weight, _used_uid_weight
    if _used_weight >= WEIGHT_SOFT or _used_uid_weight >= UID_WEIGHT_SOFT:
        time.sleep(BACKOFF_SEC)
        _used_weight = 0
        _used_uid_weight = 0


def _request(url: str, headers: dict) -> dict | list:
    global _used_weight, _used_uid_weight
    req = urllib.request.Request(url, method="GET")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            used = resp.headers.get("x-mbx-used-weight-1m")
            if used:
                _used_weight = int(used)
            uid_used = resp.headers.get("x-sapi-used-uid-weight-1m")
            if uid_used:
                _used_uid_weight = int(uid_used)
            # parse_float=Decimal: Binance sends money as strings, but a stray JSON
            # float anywhere in the payload must never reach the money path as a float.
            return json.loads(resp.read().decode("utf-8"), parse_float=Decimal)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(body)
            code, msg = int(payload.get("code", 0)), payload.get("msg", body)
        except Exception:                                   # noqa: BLE001
            code, msg = 0, body[:300]
        if e.code == 418:
            # An IP ban lasts 2 minutes to 3 days. Retrying into it makes it longer.
            raise BinanceError("RATE_LIMIT",
                               "Binance тимчасово заблокував IP за частоту запитів. "
                               "Не повторюю — почекаю до наступного циклу.") from e
        if e.code == 429:
            raise BinanceError("RATE_LIMIT", "Binance: перевищено ліміт ваги запитів.") from e
        if code == -1121:
            # A symbol that vanished from the exchange between two exchangeInfo reads.
            # One dead pair must not abort a whole sync, so it gets its own code.
            raise BinanceError("SYMBOL_UNKNOWN", explain_error(code, msg), http=e.code) from e
        raise BinanceError("AUTH_FAILED", explain_error(code, msg), http=e.code) from e
    except urllib.error.URLError as e:
        raise BinanceError("NETWORK", f"Binance недоступний: {e}") from e


def _public_get(path: str, params: dict | None = None):
    _guard_weight()
    query = urllib.parse.urlencode(params or {})
    return _request(f"{BASE_URL}{path}" + (f"?{query}" if query else ""), {})


def _signed_get(path: str, params: dict):
    key, secret = load_creds()
    _guard_weight()
    payload = dict(params)
    payload["recvWindow"] = RECV_WINDOW
    payload["timestamp"] = int(time.time() * 1000) + server_time_offset()
    query = urllib.parse.urlencode(payload)
    url = f"{BASE_URL}{path}?{query}&signature={sign(query, secret)}"
    return _request(url, {"X-MBX-APIKEY": key})


def server_time_offset() -> int:
    """serverTime - our clock, in ms. Fetched once per process."""
    global _clock_offset
    if _clock_offset is None:
        data = _public_get("/api/v3/time")
        _clock_offset = int(data["serverTime"]) - int(time.time() * 1000)
    return _clock_offset


# ------------------------------------------------------------------ endpoints (GET)

def account() -> dict:
    data = _signed_get("/api/v3/account", {"omitZeroBalances": "false"})
    return data if isinstance(data, dict) else {}


def my_trades(symbol: str, from_id: int = 0) -> list[dict]:
    """Every trade for one symbol from `from_id` onwards, paged by trade id.

    fromId is the only way to walk full history: the startTime/endTime pair is hard
    capped at 24 hours, so time-based paging would need 365 calls per symbol per year.
    """
    out: list[dict] = []
    cursor = int(from_id)
    for _ in range(200):        # 200k trades on one symbol; beyond that ask for the CSV
        page = _signed_get("/api/v3/myTrades", {"symbol": symbol, "fromId": cursor,
                                                "limit": TRADE_PAGE})
        if not page:
            break
        out.extend(page)
        if len(page) < TRADE_PAGE:
            break
        cursor = max(int(t["id"]) for t in page) + 1
    return out


def deposits(start_ms: int, end_ms: int) -> list[dict]:
    data = _signed_get("/sapi/v1/capital/deposit/hisrec",
                       {"startTime": int(start_ms), "endTime": int(end_ms), "limit": 1000})
    return data if isinstance(data, list) else []


def withdrawals(start_ms: int, end_ms: int) -> list[dict]:
    data = _signed_get("/sapi/v1/capital/withdraw/history",
                       {"startTime": int(start_ms), "endTime": int(end_ms), "limit": 1000})
    return data if isinstance(data, list) else []


def transfer_windows(start_ms: int, end_ms: int,
                     days: int = TRANSFER_WINDOW_DAYS) -> list[tuple[int, int]]:
    """Split [start, end] into slices Binance will actually answer.

    Both transfer endpoints reject a span wider than 90 days. Without this a
    `--days 180` backfill returns an error that looks like a broken key.
    """
    step = int(days) * 86_400_000
    out: list[tuple[int, int]] = []
    a = int(start_ms)
    end_ms = int(end_ms)
    while a <= end_ms:
        b = min(a + step - 1, end_ms)
        out.append((a, b))
        a = b + 1
    return out


def all_deposits(start_ms: int, end_ms: int) -> list[dict]:
    rows: list[dict] = []
    for a, b in transfer_windows(start_ms, end_ms):
        rows.extend(deposits(a, b))
    return rows


def all_withdrawals(start_ms: int, end_ms: int) -> list[dict]:
    rows: list[dict] = []
    for a, b in transfer_windows(start_ms, end_ms):
        rows.extend(withdrawals(a, b))
    return rows


def exchange_symbols() -> list[dict]:
    """All SPOT symbols, cached 24 h. Unsigned, no client data."""
    cache_dir = _cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / "exchange_info.json"
    if cache.exists() and time.time() - cache.stat().st_mtime < EXCHANGE_TTL:
        try:
            return json.loads(cache.read_text(encoding="utf-8"))
        except Exception:                                   # noqa: BLE001
            pass                                            # corrupt cache → refetch
    data = _public_get("/api/v3/exchangeInfo", {"permissions": "SPOT"})
    symbols = data.get("symbols", []) if isinstance(data, dict) else []
    # default=str: parse_float=Decimal can leave Decimals in the payload and
    # json.dumps refuses them — the cache write would blow up mid-sync.
    cache.write_text(json.dumps(symbols, default=str), encoding="utf-8")
    return symbols


def candidate_symbols(assets: set[str]) -> list[str]:
    """Symbols worth asking myTrades about.

    Measured live: 3629 SPOT symbols exist. A realistic 12-asset portfolio produces
    95 candidates — 1900 weight (~19 s of the 6000/min budget) instead of 72580
    (~12 min) for a brute-force sweep.

    Deliberately NOT filtered to status == "TRADING": a delisted pair still holds the
    client's history, and hiding it would silently shrink their record.
    """
    out = []
    for s in exchange_symbols():
        base, quote = s.get("baseAsset"), s.get("quoteAsset")
        if base and quote:
            _symbol_info[s["symbol"]] = (base, quote)
        if (base in assets and quote in QUOTES) or (base in assets and quote in assets):
            out.append(s["symbol"])
    return sorted(set(out))


# ---------------------------------------------------------------------- money → rows

def _scale(coin: str) -> int:
    """Minor-unit exponent. The ledger's table first, then fiat, then the crypto 8."""
    coin = coin.upper()
    if coin in DEFAULT_SCALE:
        return DEFAULT_SCALE[coin]
    return FIAT_SCALE.get(coin, 8)


def _kind(coin: str) -> str:
    # 0-3 decimals is the fiat range; 8 is what exchanges report crypto at. Same guess
    # ledgerlib.money.ensure_currency makes, kept here so both agree on a new ticker.
    return "fiat" if _scale(coin) <= 3 else "crypto"


def to_minor(value, coin: str) -> int:
    """Exchange decimal string → signed minor units. int() of a float would lose digits."""
    return int((Decimal(str(value)).scaleb(_scale(coin)))
               .quantize(Decimal(1), rounding=ROUND_HALF_UP))


def fmt_minor(minor: int, coin: str) -> str:
    scale = _scale(coin)
    if scale == 0:
        return str(int(minor))
    return str(Decimal(int(minor)).scaleb(-scale).quantize(Decimal(1).scaleb(-scale)))


def account_id_for(coin: str) -> str:
    return f"binance:spot:{coin}"


def _row(external_id: str, coin: str, amount_minor: int, at: datetime, label: str,
         comment: str | None = None) -> dict:
    acc = account_id_for(coin)
    return {"dedup_base": dedup_base_api("binance", acc, external_id), "dedup_seq": 0,
            "source": "binance_api", "source_family": "binance",
            "external_id": external_id, "account_id": acc,
            "booked_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"),
            # `booked_on` is the client's CALENDAR day, so it must be read in the agent's
            # timezone — `at` is UTC, and at.date() put every trade made between midnight
            # and 03:00 Kyiv into the previous day (monobank and privatbank already
            # localise; binance was the one that did not).
            "booked_on": at.astimezone(agent_tz()).date().isoformat(),
            "amount_minor": int(amount_minor),
            "currency": coin, "op_amount_minor": None, "op_currency": None,
            "fx_rate_e8": None, "fx_source": "none", "commission_minor": 0,
            "cashback_minor": 0, "balance_after_minor": None,
            "counterparty_raw": label, "counterparty_iban": None,
            "counterparty_tax_id": None, "mcc": None, "comment": comment,
            "doc_ref": None, "hold": 0}


def _quote_of(symbol: str) -> str:
    for q in sorted(QUOTES, key=len, reverse=True):
        if symbol.endswith(q):
            return q
    return ""


def split_symbol(symbol: str) -> tuple[str, str]:
    """(base, quote). exchangeInfo when we have it, longest-suffix match otherwise.

    The map is only ever filled by a call that already read exchangeInfo, so this
    stays usable with no network — trade_rows must work on a bare fixture.
    """
    known = _symbol_info.get(symbol)
    if known:
        return known
    quote = _quote_of(symbol)
    if not quote or quote == symbol:
        return symbol, "USDT"
    return symbol[:-len(quote)], quote


def trade_rows(t: dict) -> list[dict]:
    """One trade → two or three ledger rows.

    A trade is a CONVERSION, not a payment: representing it as a single row breaks
    per-asset balances, and per-asset balances are the only thing a crypto report can
    honestly be built on. The fee is a third row and NOT netted into a leg — its asset
    is frequently a third one (BNB discount), and netting would misstate both.
    """
    symbol = t["symbol"]
    base, quote = split_symbol(symbol)
    at = datetime.fromtimestamp(int(t["time"]) / 1000, tz=timezone.utc)
    buy = bool(t.get("isBuyer"))
    label = f"{'BUY' if buy else 'SELL'} {symbol}"
    qty = to_minor(t["qty"], base)
    quote_qty = to_minor(t["quoteQty"], quote)
    note = (f"{Decimal(str(t['qty']))} {base} ↔ {Decimal(str(t['quoteQty']))} {quote}"
            f" @ {Decimal(str(t.get('price', '0')))}")
    rows = [
        _row(f"binance:trade:{symbol}:{t['id']}:base", base, qty if buy else -qty, at,
             label, note),
        _row(f"binance:trade:{symbol}:{t['id']}:quote", quote,
             -quote_qty if buy else quote_qty, at, label, note),
    ]
    commission = Decimal(str(t.get("commission", "0")))
    if commission > 0:
        casset = t.get("commissionAsset") or quote
        fee = _row(f"binance:trade:{symbol}:{t['id']}:fee", casset,
                   -to_minor(commission, casset), at, f"FEE {symbol}", note)
        fee["commission_minor"] = to_minor(commission, casset)
        rows.append(fee)
    return rows


def _parse_ts(value) -> datetime:
    """Binance mixes formats in the same table: epoch-ms here, a string there."""
    if isinstance(value, (int, float, Decimal)):
        return datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc)
    text = str(value).strip()
    if text.isdigit():
        return datetime.fromtimestamp(int(text) / 1000, tz=timezone.utc)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    raise BinanceError("BAD_DATA", f"Binance: незрозумілий час операції «{value}».")


def deposit_row(d: dict) -> dict | None:
    if int(d.get("status", -1)) != 1:                # 1 = success
        return None
    coin = d["coin"]
    return _row(f"binance:deposit:{d['id']}", coin, to_minor(d["amount"], coin),
                _parse_ts(d["insertTime"]), "Deposit", d.get("txId"))


def withdraw_row(w: dict) -> dict | None:
    if int(w.get("status", -1)) != 6:                # 6 = completed
        return None
    coin = w["coin"]
    # Withdrawals carry a string timestamp, deposits carry epoch-ms. Same table.
    row = _row(f"binance:withdraw:{w['id']}", coin, -to_minor(w["amount"], coin),
               _parse_ts(w["applyTime"]), "Withdraw", w.get("txId"))
    row["commission_minor"] = to_minor(w.get("transactionFee", "0"), coin)
    return row


# ------------------------------------------------------------- connector protocol

def probe() -> tuple[bool, str]:
    """Verify from the OUTSIDE that the key cannot move money."""
    try:
        acc = account()
    except BinanceError as e:
        return False, e.message
    except Exception as e:                                  # noqa: BLE001
        return False, f"Binance: {e}"
    if acc.get("canWithdraw"):
        return False, ("Ключ Binance має право на виведення коштів. Я з таким ключем не "
                       "працюю: вимкни «Enable Withdrawals» і надішли новий.")
    assets = [b["asset"] for b in acc.get("balances", [])
              if Decimal(str(b["free"])) > 0 or Decimal(str(b["locked"])) > 0]
    msg = f"Binance Spot: підключено, {len(assets)} актив(ів)."
    if acc.get("canTrade"):
        msg += " ⚠ Ключ ще має право на торгівлю — краще вимкнути «Enable Spot Trading»."
    extra = [p for p in acc.get("permissions", []) if p not in ("SPOT",)]
    if extra:
        msg += f" ⚠ Ключ також має дозволи: {', '.join(extra)}."
    return True, msg


def accounts() -> list[dict]:
    acc = account()
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for b in acc.get("balances", []):
        total = Decimal(str(b["free"])) + Decimal(str(b["locked"]))
        if total <= 0:
            continue
        coin = b["asset"]
        out.append({"id": account_id_for(coin), "source": "binance",
                    "external_id": f"spot:{coin}", "owner_scope": "personal",
                    "title": f"Binance Spot {coin}", "currency": coin, "iban": None,
                    "masked_pan": None, "is_own": 1,
                    "balance_minor": to_minor(total, coin), "balance_at": now})
    return out


def discover_assets(state: dict, start_ms: int, end_ms: int,
                    deposits_seen: list[dict] | None = None,
                    withdrawals_seen: list[dict] | None = None) -> set[str]:
    """Every asset the client has ever touched, remembered across syncs.

    Persisting the universe is what keeps a coin sold out years ago discoverable: it
    holds a zero balance today and would otherwise vanish from the client's history.
    """
    assets = {b["asset"] for b in account().get("balances", [])
              if Decimal(str(b["free"])) > 0 or Decimal(str(b["locked"])) > 0}
    dep = all_deposits(start_ms, end_ms) if deposits_seen is None else deposits_seen
    wdr = all_withdrawals(start_ms, end_ms) if withdrawals_seen is None else withdrawals_seen
    assets |= {d["coin"] for d in dep}
    assets |= {w["coin"] for w in wdr}
    assets |= set(state.get("known_assets") or [])
    state["known_assets"] = sorted(assets)
    return assets


def transactions(frm: str, to: str, account_id: str | None = None,
                 state: dict | None = None) -> list[dict]:
    """Trades, deposits and withdrawals for [frm, to].

    `state` is an opaque dict the CALLER persists (load_state/save_state keep it in
    client_profile). It carries known_assets, the per-symbol last trade id and a
    negative cache of symbols with no trades — so the second sync costs almost nothing.
    The connector itself never touches the database; a caller that passes nothing gets
    a per-process dict, which still saves the repeat calls inside one run.
    """
    state = _process_state if state is None else state
    start_ms = int(datetime.strptime(frm, "%Y-%m-%d")
                   .replace(tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int((datetime.strptime(to, "%Y-%m-%d").replace(tzinfo=timezone.utc)
                  + timedelta(days=1)).timestamp() * 1000) - 1
    rows: list[dict] = []
    dep = all_deposits(start_ms, end_ms)
    wdr = all_withdrawals(start_ms, end_ms)
    for d in dep:
        row = deposit_row(d)
        if row:
            rows.append(row)
    for w in wdr:
        row = withdraw_row(w)
        if row:
            rows.append(row)

    assets = discover_assets(state, start_ms, end_ms,
                             deposits_seen=dep, withdrawals_seen=wdr)
    last_ids = state.setdefault("last_trade_id", {})
    empty = state.setdefault("empty_symbols", {})
    now = int(time.time())
    for symbol in candidate_symbols(assets):
        # Negative cache: a symbol with no trades is skipped for 30 days.
        if now - int(empty.get(symbol, 0)) < 30 * 86400:
            continue
        try:
            trades = my_trades(symbol, from_id=int(last_ids.get(symbol, 0)))
        except BinanceError as e:
            if e.code != "SYMBOL_UNKNOWN":
                raise
            # A pair Binance removed between two exchangeInfo reads. One dead symbol
            # must not cost the client the other ninety-four.
            empty[symbol] = now
            continue
        if not trades:
            empty[symbol] = now
            continue
        empty.pop(symbol, None)
        last_ids[symbol] = max(int(t["id"]) for t in trades) + 1
        for t in trades:
            rows.extend(trade_rows(t))
    if account_id:
        rows = [r for r in rows if r["account_id"] == account_id]
    return rows


def load_state(conn) -> dict:
    """Read the opaque sync state out of the ledger's client_profile."""
    from ledgerlib import writes as _w
    try:
        return json.loads(_w.get_profile(conn, STATE_KEY, "{}") or "{}")
    except (ValueError, TypeError):
        return {}


def save_state(conn, state: dict) -> None:
    from ledgerlib import writes as _w
    _w.set_profile(conn, STATE_KEY, json.dumps(state, ensure_ascii=False))


# ------------------------------------------------------------------------- commands

def cmd_balance(as_json: bool):
    accs = accounts()
    if as_json:
        print(json.dumps({"accounts": accs}, ensure_ascii=False))
        return
    print("Binance Spot (тільки Spot — Earn/Funding/Margin сюди не входять):")
    if not accs:
        print("  Порожньо — на Spot немає ненульових балансів.")
    for a in accs:
        print(f"  {a['currency']:<8} {fmt_minor(a['balance_minor'], a['currency']):>20}")


def cmd_trades(symbol: str, from_id: int, as_json: bool):
    raw = my_trades(symbol, from_id=from_id)
    rows = [r for t in raw for r in trade_rows(t)]
    if as_json:
        print(json.dumps({"symbol": symbol, "trades": len(raw), "rows": rows},
                         ensure_ascii=False, default=str))
        return
    print(f"{symbol}: {len(raw)} угод(и), {len(rows)} рядків для книги")
    for r in rows:
        print(f"  {r['booked_at']}  {r['counterparty_raw']:<16} "
              f"{fmt_minor(r['amount_minor'], r['currency']):>20} {r['currency']}")


def cmd_sync(days: int, as_json: bool):
    try:
        from ledgerlib import db as _db, money as _m, writes as _w
    except ImportError:
        print("ERROR: скіл ledger не встановлений — `sync` без нього не працює.",
              file=sys.stderr)
        return 1
    if days > TRANSFER_HISTORY_DAYS:
        print(f"(Binance віддає через API приблизно {TRANSFER_HISTORY_DAYS} днів історії "
              f"поповнень і виводів. Глибша історія — тільки експортом "
              f"Wallet → Transaction History у `ledger import`.)", file=sys.stderr)
    conn = _db.open_ledger()
    try:
        state = load_state(conn)
        end = datetime.now(timezone.utc).date()
        start = end - timedelta(days=max(int(days), 1))
        for a in accounts():
            _m.ensure_currency(conn, a["currency"], scale=_scale(a["currency"]),
                               kind=_kind(a["currency"]))
            _w.upsert_account(conn, a)
        rows = transactions(start.isoformat(), end.isoformat(), state=state)
        for r in rows:
            ccy = r["currency"]
            _m.ensure_currency(conn, ccy, scale=_scale(ccy), kind=_kind(ccy))
            _w.upsert_account(conn, {"id": r["account_id"], "source": "binance",
                                     "external_id": r["account_id"].split(":", 1)[1],
                                     "title": f"Binance Spot {ccy}",
                                     "currency": ccy, "owner_scope": "personal"})
        res = _w.insert_api_rows(conn, rows)
        save_state(conn, state)
    finally:
        conn.close()
    out = {"source": "binance", "window": {"from": start.isoformat(), "to": end.isoformat()},
           "fetched": len(rows), **res}
    print(json.dumps(out, ensure_ascii=False) if as_json else
          f"Binance: {len(rows)} рядків, записано {res['inserted']}.")
    return 0


def _globals_parent() -> argparse.ArgumentParser:
    """--json accepted before OR after the subcommand.

    SUPPRESS so the subparser never overwrites a flag the root already set — a fresh
    parser per subcommand because `parents=` shares Action objects.
    """
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                   help="machine-readable output")
    return p


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Binance Spot (read-only)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("balance", parents=[_globals_parent()], help="Spot balances")
    sub.add_parser("check", parents=[_globals_parent()],
                   help="Verify the key is read-only")
    tr = sub.add_parser("trades", parents=[_globals_parent()],
                        help="Trades for ONE symbol, as ledger rows")
    tr.add_argument("--symbol", required=True, help="e.g. BTCUSDT")
    tr.add_argument("--from-id", type=int, default=0, dest="from_id")
    sy = sub.add_parser("sync", parents=[_globals_parent()],
                        help="Write balances + history into the ledger")
    sy.add_argument("--days", type=int, default=90)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.cmd == "balance":
            cmd_balance(args.json)
        elif args.cmd == "check":
            ok, msg = probe()
            print(json.dumps({"ok": ok, "message": msg}, ensure_ascii=False)
                  if args.json else msg)
            return 0 if ok else 2
        elif args.cmd == "trades":
            cmd_trades(args.symbol, args.from_id, args.json)
        else:
            return cmd_sync(args.days, args.json)
    except BinanceError as e:
        print(e.message, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
