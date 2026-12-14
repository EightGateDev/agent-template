"""Wise CSV export. Column list confirmed from Wise's published statement schema.

`TransferWise ID` is a real transaction id → class-A dedup, the same identity key the
API connector uses. The sign convention is derived from `Running Balance` deltas
rather than trusted from documentation: a self-checking source beats a documented one.
"""
from __future__ import annotations

from ledgerlib.money import DEFAULT_SCALE, parse_amount, rate_to_e8

from profiles.base import (ParseResult, Profile, booked_fields, find_header_row,
                           iso_date, period_of)

FIELDS = {
    "id":       ["transferwise id"],
    "dt":       ["date"],
    "amount":   ["amount"],
    "currency": ["currency"],
    "desc":     ["description"],
    "ref":      ["payment reference"],
    "balance":  ["running balance"],
    "ex_from":  ["exchange from"],
    "ex_to":    ["exchange to"],
    "ex_rate":  ["exchange rate"],
    "merchant": ["merchant"],
    "fees":     ["total fees"],
}


def _wise_date(raw) -> str | None:
    """Wise writes DD-MM-YYYY; iso_date only accepts dots, slashes and ISO."""
    return iso_date(str(raw or "").replace("-", ".")) or iso_date(raw)


class _WiseCsv(Profile):
    name = "wise_csv"
    source = "wise_csv"
    source_family = "wise"
    engines = ("csv", "xlsx", "html")

    def sniff(self, p) -> int:
        if p.kind not in self.engines:
            return 0
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0:
            return 0
        return min(20 + 8 * len(cols) + (25 if "id" in cols else 0), 100)

    def parse(self, p, tz: str = "UTC") -> ParseResult:
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0:
            return ParseResult(errors=["не знайшов шапку виписки Wise"])
        out = []
        for i, row in enumerate(p.rows[idx + 1:], start=idx + 1):
            def cell(key, _row=row):
                j = cols.get(key)
                return _row[j] if j is not None and j < len(_row) else ""

            day = _wise_date(cell("dt"))
            if not day:
                continue
            ccy = str(cell("currency") or "EUR").strip().upper()
            scale = DEFAULT_SCALE.get(ccy, 2)
            try:
                amount = parse_amount(cell("amount"), scale)
            except ValueError:
                continue
            at, on = booked_fields(day, None, tz)
            rec = {"row_index": i, "booked_at": at, "booked_on": on,
                   "amount_minor": amount, "amount_raw": str(cell("amount")),
                   "currency": ccy,
                   "external_id": str(cell("id") or "").strip() or None,
                   "counterparty_raw": (str(cell("merchant") or "").strip()
                                        or str(cell("desc") or "").strip()),
                   "comment": str(cell("ref") or "").strip() or None,
                   "doc_ref": None, "mcc": None, "counterparty_iban": None,
                   "counterparty_tax_id": None, "op_amount_minor": None,
                   "op_currency": None, "fx_rate_e8": None, "fx_source": "none",
                   "balance_after_minor": None, "commission_minor": 0}
            try:
                rec["balance_after_minor"] = parse_amount(cell("balance"), scale)
            except ValueError:
                pass
            try:
                rec["commission_minor"] = parse_amount(cell("fees"), scale)
            except ValueError:
                pass
            ex_from = str(cell("ex_from") or "").strip().upper()
            if ex_from and ex_from != ccy and str(cell("ex_rate")).strip():
                try:
                    rec["fx_rate_e8"] = rate_to_e8(str(cell("ex_rate")).replace(",", "."))
                    rec["op_currency"] = ex_from
                    rec["fx_source"] = "implied"
                except Exception:       # noqa: BLE001 — Decimal raises InvalidOperation
                    pass
            out.append(rec)
        return ParseResult(rows=out, period=period_of(out),
                           detected={"header_row": idx, "columns_mapped": cols})


PROFILE = _WiseCsv()
