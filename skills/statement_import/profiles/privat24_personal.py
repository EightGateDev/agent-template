"""Privat24 personal card export (real BIFF .xls).

Eight POSITIONAL columns and no reliable header text — confirmed against
leonid-shevtsov/privatbank2csv, which parses this export with Roo::Excel:

  0 date/time · 1 card number · 2 description · 3 amount in CARD currency
  4 card currency · 5 amount in TRANSACTION currency · 6 transaction currency · 7 balance

Columns 3-6 name BOTH currencies, which is what makes the implied rate available here.

⚠ This file used to add «and NOT for monobank, whose API never names the transaction
currency at all». That was wrong: monobank's statement row DOES name it, in
`currencyCode` — believing otherwise is exactly what let a hryvnia amount be tagged USD
and multiplied by the rate (see monobank_client.transactions).
"""
from __future__ import annotations

from decimal import Decimal

from ledgerlib.money import DEFAULT_SCALE, parse_amount, rate_to_e8

from profiles.base import ParseResult, Profile, booked_fields, iso_date, period_of, time_of

C_DATE, C_CARD, C_DESC, C_AMT, C_CCY, C_OP_AMT, C_OP_CCY, C_BAL = range(8)


def map_rows(rows: list[list], tz: str) -> ParseResult:
    """Positional mapping over already-read spreadsheet rows.

    Kept as a plain function over lists so it is testable without a BIFF fixture: the
    binary decoding is xlrd's job, the column semantics are ours.
    """
    out: list[dict] = []
    for idx, row in enumerate(rows):
        cells = list(row) + [""] * (8 - len(row))
        day = iso_date(cells[C_DATE])
        if not day:
            continue                       # title block, totals row, page header
        ccy = str(cells[C_CCY] or "UAH").strip().upper() or "UAH"
        scale = DEFAULT_SCALE.get(ccy, 2)
        try:
            amount = parse_amount(cells[C_AMT], scale)
        except ValueError:
            continue
        at, on = booked_fields(day, time_of(cells[C_DATE]), tz)
        rec = {
            "row_index": idx, "booked_at": at, "booked_on": on,
            "amount_minor": amount, "amount_raw": str(cells[C_AMT]), "currency": ccy,
            "counterparty_raw": str(cells[C_DESC] or "").strip(),
            "comment": None, "doc_ref": None, "mcc": None, "external_id": None,
            "counterparty_iban": None, "counterparty_tax_id": None,
            "op_amount_minor": None, "op_currency": None,
            "fx_rate_e8": None, "fx_source": "none", "balance_after_minor": None,
            "card": str(cells[C_CARD] or "").strip(),
        }
        try:
            rec["balance_after_minor"] = parse_amount(cells[C_BAL], scale)
        except ValueError:
            pass
        op_ccy = str(cells[C_OP_CCY] or "").strip().upper()
        if op_ccy:
            try:
                op_scale = DEFAULT_SCALE.get(op_ccy, 2)
                op_amount = parse_amount(cells[C_OP_AMT], op_scale)
            except ValueError:
                op_amount = None
            if op_amount:
                rec["op_amount_minor"] = op_amount
                rec["op_currency"] = op_ccy
                if op_ccy != ccy:
                    # The rate the client actually paid, in account-currency per
                    # transaction-currency unit.
                    rate = (Decimal(abs(amount)).scaleb(-scale)
                            / Decimal(abs(op_amount)).scaleb(-op_scale))
                    rec["fx_rate_e8"] = rate_to_e8(rate)
                    rec["fx_source"] = "implied"
        out.append(rec)
    return ParseResult(rows=out, period=period_of(out),
                       detected={"mapping": "positional", "columns": 8})


class _Privat24Personal(Profile):
    name = "privat24_personal"
    source = "privat24_xls"
    source_family = "privatbank"
    engines = ("xls", "xlsx", "html")

    def sniff(self, p) -> int:
        if p.kind not in self.engines:
            return 0
        score = 0
        dated = [r for r in p.rows if len(r) >= 8 and iso_date(r[C_DATE])]
        if not dated:
            return 0
        score += 40                                    # eight columns, dated first cell
        sample = dated[0]
        if str(sample[C_CCY]).strip().upper() in DEFAULT_SCALE:
            score += 25                                # column 4 is a currency code
        if str(sample[C_OP_CCY]).strip().upper() in DEFAULT_SCALE:
            score += 20                                # column 6 too — the signature
        if "*" in str(sample[C_CARD]):
            score += 15                                # masked card number
        return min(score, 100)

    def parse(self, p, tz: str = "UTC") -> ParseResult:
        res = map_rows(p.rows, tz)
        cards = {r["card"] for r in res.rows if r.get("card")}
        if cards:
            res.account_hint = {"external_id": sorted(cards)[0], "masked_pan": sorted(cards)[0],
                                "currency": res.rows[0]["currency"], "title": "Privat24 картка"}
        for r in res.rows:
            r.pop("card", None)
        return res


PROFILE = _Privat24Personal()
