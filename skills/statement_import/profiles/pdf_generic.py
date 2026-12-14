"""PDF statements, any bank, via the word-geometry reader.

Column tokens are the union of what Ukrainian personal and business statements print.
Rows whose date cell does not parse are dropped, which is what keeps the 'Всього'
totals line out of the ledger — and the same line is used as the checksum first.
"""
from __future__ import annotations

import re

from ledgerlib.money import DEFAULT_SCALE, parse_amount

from profiles.base import (ParseResult, Profile, booked_fields, checksum, iso_date,
                           period_of, time_of)
from readers import pdf_reader

TOKENS = {
    "dt":      ["дата", "date"],
    "nazn":    ["призначення", "опис", "деталі", "description"],
    "summa":   ["сума", "amount"],
    "namecor": ["контрагент", "одержувач", "платник", "counterparty"],
    "balance": ["залишок", "balance"],
}

_TOTAL_RE = re.compile(r"^(всього|разом|обороти|итого|total)", re.IGNORECASE)


class _PdfGeneric(Profile):
    name = "pdf_generic"
    source = "pdf_generic"
    source_family = "import"
    engines = ("pdf",)

    def sniff(self, p) -> int:
        if p.kind != "pdf":
            return 0
        if not p.words:
            return 70          # a text-less PDF still belongs to us — to fail properly
        rows, cols = pdf_reader.words_to_rows(p.words, TOKENS)
        if not cols or "dt" not in cols or "summa" not in cols:
            return 30
        dated = sum(1 for r in rows if iso_date(r[cols["dt"]]))
        return min(60 + min(dated, 4) * 10, 100)

    def parse(self, p, tz: str = "UTC") -> ParseResult:
        words = pdf_reader.require_text(p.path)        # raises PDF_NO_TEXT on a scan
        rows, cols = pdf_reader.words_to_rows(words, TOKENS)
        if not cols or "dt" not in cols or "summa" not in cols:
            return ParseResult(errors=["не знайшов колонок «дата» і «сума» в PDF"])
        out: list[dict] = []
        stated_total = None
        for i, row in enumerate(rows):
            def cell(key, _row=row):
                j = cols.get(key)
                return _row[j] if j is not None and j < len(_row) else ""

            day = iso_date(cell("dt"))
            if not day:
                # T12: the totals line has no date. Use it as the checksum, then drop it.
                label = " ".join(c for c in row if c)
                if _TOTAL_RE.match(label.strip()) and stated_total is None:
                    try:
                        stated_total = parse_amount(cell("summa"), 2)
                    except ValueError:
                        pass
                continue
            try:
                amount = parse_amount(cell("summa"), DEFAULT_SCALE.get("UAH", 2))
            except ValueError:
                continue
            at, on = booked_fields(day, time_of(cell("dt")), tz)
            rec = {"row_index": i, "booked_at": at, "booked_on": on,
                   "amount_minor": amount, "amount_raw": cell("summa"), "currency": "UAH",
                   "counterparty_raw": cell("namecor") or cell("nazn"),
                   "comment": cell("nazn") or None, "doc_ref": None, "mcc": None,
                   "external_id": None, "counterparty_iban": None,
                   "counterparty_tax_id": None, "op_amount_minor": None,
                   "op_currency": None, "fx_rate_e8": None, "fx_source": "none",
                   "balance_after_minor": None}
            try:
                rec["balance_after_minor"] = parse_amount(cell("balance"), 2)
            except ValueError:
                pass
            out.append(rec)
        return ParseResult(rows=out, period=period_of(out),
                           checksum=checksum(out, stated_total),
                           detected={"engine": "pdfplumber-words", "columns_mapped": cols,
                                     "pages": len({w.get("page", 0) for w in words})})


PROFILE = _PdfGeneric()
