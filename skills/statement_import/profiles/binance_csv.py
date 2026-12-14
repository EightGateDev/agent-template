"""Binance exports — two shapes, two profiles, told apart by their headers.

  Transaction records: User_ID, UTC_Time, Account, Operation, Coin, Change, Remark
  Trade history:       Date(UTC), Pair, Side, Price, Executed, Amount, Fee

`Change` is a decimal string at up to 8 dp. Scaling it by 100 would destroy six
significant digits of a BTC amount, so every coin goes through DEFAULT_SCALE (8 for
crypto) and unknown tickers default to 8 too.
"""
from __future__ import annotations

from ledgerlib.money import DEFAULT_SCALE, parse_amount

from profiles.base import (ParseResult, Profile, booked_fields, find_header_row,
                           iso_date, period_of, time_of)

TX_FIELDS = {"user": ["user_id"], "dt": ["utc_time"], "account": ["account"],
             "operation": ["operation"], "coin": ["coin"], "change": ["change"],
             "remark": ["remark"]}
TRADE_FIELDS = {"dt": ["dateutc", "date utc"], "pair": ["pair"], "side": ["side"],
                "price": ["price"], "executed": ["executed"], "amount": ["amount"],
                "fee": ["fee"]}


def _scale(coin: str) -> int:
    return DEFAULT_SCALE.get(coin.upper(), 8)


class _BinanceTx(Profile):
    name = "binance_transactions_csv"
    source = "binance_csv"
    source_family = "binance"
    engines = ("csv", "xlsx")

    def sniff(self, p) -> int:
        if p.kind not in self.engines:
            return 0
        idx, cols = find_header_row(p.rows, TX_FIELDS)
        if idx < 0:
            return 0
        return min(20 + 12 * len(cols), 100)

    def parse(self, p, tz: str = "UTC") -> ParseResult:
        idx, cols = find_header_row(p.rows, TX_FIELDS)
        if idx < 0:
            return ParseResult(errors=["не знайшов шапку експорту Binance"])
        out = []
        for i, row in enumerate(p.rows[idx + 1:], start=idx + 1):
            def cell(key, _row=row):
                j = cols.get(key)
                return _row[j] if j is not None and j < len(_row) else ""

            day = iso_date(cell("dt"))
            if not day:
                continue
            coin = str(cell("coin") or "").strip().upper()
            try:
                amount = parse_amount(cell("change"), _scale(coin))
            except ValueError:
                continue
            at, on = booked_fields(day, time_of(cell("dt")), tz)
            out.append({
                "row_index": i, "booked_at": at, "booked_on": on,
                "amount_minor": amount, "amount_raw": str(cell("change")), "currency": coin,
                "counterparty_raw": str(cell("operation") or "").strip(),
                "comment": str(cell("remark") or "").strip() or None,
                "doc_ref": None, "mcc": None, "external_id": None,
                "counterparty_iban": None, "counterparty_tax_id": None,
                "op_amount_minor": None, "op_currency": None, "fx_rate_e8": None,
                "fx_source": "none", "balance_after_minor": None,
                "account_suffix": coin,
            })
        return ParseResult(rows=out, period=period_of(out),
                           detected={"header_row": idx, "columns_mapped": cols})


class _BinanceTrades(Profile):
    name = "binance_trades_csv"
    source = "binance_csv"
    source_family = "binance"
    engines = ("csv", "xlsx")

    def sniff(self, p) -> int:
        if p.kind not in self.engines:
            return 0
        idx, cols = find_header_row(p.rows, TRADE_FIELDS)
        if idx < 0:
            return 0
        return min(20 + 12 * len(cols), 100)

    def parse(self, p, tz: str = "UTC") -> ParseResult:
        idx, cols = find_header_row(p.rows, TRADE_FIELDS)
        if idx < 0:
            return ParseResult(errors=["не знайшов шапку історії угод Binance"])
        out = []
        for i, row in enumerate(p.rows[idx + 1:], start=idx + 1):
            def cell(key, _row=row):
                j = cols.get(key)
                return _row[j] if j is not None and j < len(_row) else ""

            day = iso_date(cell("dt"))
            if not day:
                continue
            at, on = booked_fields(day, time_of(cell("dt")), tz)
            # A trade is a CONVERSION: the executed leg in and the quote leg out.
            for raw, base_sign in ((cell("executed"), 1), (cell("amount"), -1)):
                text = str(raw).strip()
                coin = "".join(ch for ch in text if ch.isalpha()).upper()
                num = text[:len(text) - len(coin)] if coin else text
                if not coin:
                    continue
                try:
                    value = parse_amount(num, _scale(coin))
                except ValueError:
                    continue
                sign = base_sign
                if str(cell("side")).strip().upper() == "SELL":
                    sign = -sign
                out.append({
                    "row_index": i, "booked_at": at, "booked_on": on,
                    "amount_minor": sign * abs(value), "amount_raw": text, "currency": coin,
                    "counterparty_raw": f"{cell('side')} {cell('pair')}".strip(),
                    "comment": None, "doc_ref": None, "mcc": None, "external_id": None,
                    "counterparty_iban": None, "counterparty_tax_id": None,
                    "op_amount_minor": None, "op_currency": None, "fx_rate_e8": None,
                    "fx_source": "none", "balance_after_minor": None,
                    "account_suffix": coin,
                })
        return ParseResult(rows=out, period=period_of(out),
                           detected={"header_row": idx, "columns_mapped": cols})


TRANSACTIONS = _BinanceTx()
TRADES = _BinanceTrades()
