"""monobank's own CSV/XLSX export (the one the client mails themselves from the app).

Header text contains a LATIN i inside Ukrainian words ("Дата i час операції") — the
homoglyph folding in base.norm_header is what makes this match at all.

source_family is 'monobank', the same as the API connector, so importing the CSV for a
month already synced deduplicates against it instead of doubling it.
"""
from __future__ import annotations

from ledgerlib.money import DEFAULT_SCALE, parse_amount

from profiles.base import (ParseResult, Profile, booked_fields, find_header_row,
                           iso_date, period_of, time_of)

FIELDS = {
    "dt":       ["дата і час операції", "дата i час операції", "дата"],
    "desc":     ["опис операції", "опис"],
    "mcc":      ["mcc"],
    "amount":   ["сума в валюті картки", "сума у валюті картки"],
    "op_amount": ["сума в валюті операції", "сума у валюті операції"],
    "op_ccy":   ["валюта"],
    "commission": ["сума комісії", "комісія"],
    "cashback": ["кешбек", "кешбэк"],
    "balance":  ["залишок після операції", "залишок"],
}


class _MonoCsv(Profile):
    name = "mono_csv"
    source = "mono_csv"
    source_family = "monobank"
    engines = ("csv", "xlsx", "xls", "html")

    def sniff(self, p) -> int:
        if p.kind not in self.engines:
            return 0
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0:
            return 0
        score = 15 + 9 * len(cols)
        if "cashback" in cols and "mcc" in cols:
            score += 15          # cashback + MCC together is monobank's signature
        return min(score, 100)

    def parse(self, p, tz: str = "UTC") -> ParseResult:
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0:
            return ParseResult(errors=["не знайшов шапку виписки monobank"])
        header = [str(c) for c in p.rows[idx]]
        ccy = "UAH"
        if "amount" in cols and "(" in header[cols["amount"]]:
            ccy = header[cols["amount"]].split("(")[-1].strip(") ").upper() or "UAH"
        scale = DEFAULT_SCALE.get(ccy, 2)
        out = []
        for i, row in enumerate(p.rows[idx + 1:], start=idx + 1):
            def cell(key, _row=row):
                j = cols.get(key)
                return _row[j] if j is not None and j < len(_row) else ""

            day = iso_date(cell("dt"))
            if not day:
                continue
            try:
                amount = parse_amount(cell("amount"), scale)
            except ValueError:
                continue
            at, on = booked_fields(day, time_of(cell("dt")), tz)
            rec = {"row_index": i, "booked_at": at, "booked_on": on,
                   "amount_minor": amount, "amount_raw": str(cell("amount")),
                   "currency": ccy, "counterparty_raw": str(cell("desc") or "").strip(),
                   "comment": None, "doc_ref": None, "external_id": None,
                   "counterparty_iban": None, "counterparty_tax_id": None,
                   "op_amount_minor": None, "op_currency": None,
                   "fx_rate_e8": None, "fx_source": "none",
                   "commission_minor": 0, "cashback_minor": 0,
                   "balance_after_minor": None, "mcc": None}
            for key, field in (("commission", "commission_minor"),
                               ("cashback", "cashback_minor"),
                               ("balance", "balance_after_minor")):
                try:
                    rec[field] = parse_amount(cell(key), scale)
                except ValueError:
                    pass
            try:
                rec["mcc"] = int(str(cell("mcc")).strip())
            except (TypeError, ValueError):
                pass
            out.append(rec)
        return ParseResult(rows=out, period=period_of(out),
                           detected={"header_row": idx, "columns_mapped": cols,
                                     "card_currency": ccy})


PROFILE = _MonoCsv()
