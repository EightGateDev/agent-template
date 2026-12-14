"""Last resort: any table with a date, an amount and some text.

Scores deliberately BELOW the auto threshold, so it never wins `auto` — it is what the
agent reaches for with an explicit --profile generic after telling the client "формат
не впізнав, спробую загальний розбір і покажу превʼю".
"""
from __future__ import annotations

from ledgerlib.money import DEFAULT_SCALE, parse_amount

from profiles.base import (ParseResult, Profile, booked_fields, find_header_row,
                           iso_date, period_of, time_of)

FIELDS = {"dt": ["дата", "date"],
          "amount": ["сума", "amount", "сумма"],
          "desc": ["опис", "призначення", "description", "контрагент", "деталі"],
          "currency": ["валюта", "currency"],
          "balance": ["залишок", "balance"]}


class _Generic(Profile):
    name = "generic_table"
    source = "generic_table"
    source_family = "import"
    engines = ("csv", "xlsx", "xls", "html")

    def sniff(self, p) -> int:
        if p.kind not in self.engines:
            return 0
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0 or "dt" not in cols or "amount" not in cols:
            return 0
        return min(25 + 8 * len(cols), 55)          # capped below MIN_CONFIDENCE

    def parse(self, p, tz: str = "UTC") -> ParseResult:
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0:
            return ParseResult(errors=["не знайшов колонок «дата» і «сума»"])
        out = []
        for i, row in enumerate(p.rows[idx + 1:], start=idx + 1):
            def cell(key, _row=row):
                j = cols.get(key)
                return _row[j] if j is not None and j < len(_row) else ""

            day = iso_date(cell("dt"))
            if not day:
                continue
            ccy = str(cell("currency") or "UAH").strip().upper() or "UAH"
            try:
                amount = parse_amount(cell("amount"), DEFAULT_SCALE.get(ccy, 2))
            except ValueError:
                continue
            at, on = booked_fields(day, time_of(cell("dt")), tz)
            rec = {"row_index": i, "booked_at": at, "booked_on": on,
                   "amount_minor": amount, "amount_raw": str(cell("amount")),
                   "currency": ccy, "counterparty_raw": str(cell("desc") or "").strip(),
                   "comment": None, "doc_ref": None, "mcc": None, "external_id": None,
                   "counterparty_iban": None, "counterparty_tax_id": None,
                   "op_amount_minor": None, "op_currency": None, "fx_rate_e8": None,
                   "fx_source": "none", "balance_after_minor": None}
            try:
                rec["balance_after_minor"] = parse_amount(cell("balance"),
                                                          DEFAULT_SCALE.get(ccy, 2))
            except ValueError:
                pass
            out.append(rec)
        return ParseResult(rows=out, period=period_of(out),
                           detected={"header_row": idx, "columns_mapped": cols})


PROFILE = _Generic()
