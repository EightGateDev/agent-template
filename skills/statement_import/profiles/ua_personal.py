"""Sense Bank and Universal Bank — personal statements.

Neither bank has an API for personal accounts (§4.1), so the exported file is the ONLY
source. Both export the shape everyone else does: a title block naming the bank and the
account, then a date / description / amount / currency / balance table.

That shape ALONE is generic_table, which is capped below MIN_CONFIDENCE on purpose and
therefore never wins `auto` — meaning that without these two profiles a Sense client
would get UNKNOWN_FORMAT on every statement they ever send. What lifts these above the
threshold is the BANK NAME in the title block, which every Ukrainian statement prints.
That is the honest signal: we are not claiming to know a column ORDER we have never
seen — every column goes through find_header_row — we are claiming to recognise whose
statement this is.

⚠ Universal Bank is monobank's ISSUING bank. Its name is printed on monobank's own
exports, so without the _is_monobank_export() guard every monobank CSV would sniff as
universal_export, land under source_family='universal', and then silently fail to
deduplicate against the monobank API sync — the same month counted twice.

A distinct source_family per bank rather than the shared 'import' for the same reason
oschad already has one: dedup_base_file takes the family, so two import-only banks
whose files land on one account_id would otherwise reconcile against each other.

The token lists are the union of what UA personal statements print. When a real export
from either bank arrives (Задача 20, Крок 4) it goes into tests/fixtures/ and pins
whatever the header text actually is — nothing here is held by memory.
"""
from __future__ import annotations

from ledgerlib.dedup import norm_text
from ledgerlib.money import DEFAULT_SCALE, parse_amount

from profiles.base import (ParseResult, Profile, booked_fields, find_header_row,
                           iso_date, period_of, time_of)

FIELDS = {
    "dt":       ["дата операції", "дата і час", "дата"],
    "desc":     ["опис операції", "опис", "деталі операції", "деталі", "призначення",
                 "контрагент"],
    "amount":   ["сума в валюті рахунку", "сума у валюті рахунку", "сума"],
    "currency": ["валюта"],
    "balance":  ["залишок"],
}

# MCC + cashback in one header is monobank's signature; no other UA personal statement
# prints both. See the module docstring for why this matters more than it looks.
_MONO_SIGNATURE = {"mcc": ["mcc"], "cashback": ["кешбек", "кешбэк"]}

MARKER_ROWS = 12          # how deep the title block can sit before the table starts


def _is_monobank_export(p) -> bool:
    _idx, cols = find_header_row(p.rows, _MONO_SIGNATURE)
    return len(cols) == 2


class _UaPersonal(Profile):
    engines = ("csv", "xlsx", "xls", "html")

    def __init__(self, name: str, source: str, family: str, markers: tuple[str, ...]):
        self.name = name
        self.source = source
        self.source_family = family
        # Markers go through the SAME folding as the haystack, so a Cyrillic/Latin
        # homoglyph in a bank's own name cannot make its statement unrecognisable.
        self.markers = tuple(m for m in (norm_text(x) for x in markers) if m)

    def _marker_hit(self, p) -> bool:
        """The bank's own name, from the title block above the table or a sheet name."""
        hay = " ".join([norm_text(str(c)) for row in p.rows[:MARKER_ROWS] for c in row]
                       + [norm_text(s) for s in (p.sheet_names or [])])
        return any(m in hay for m in self.markers)

    def sniff(self, p) -> int:
        if p.kind not in self.engines:
            return 0
        if _is_monobank_export(p):
            return 0
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0 or "dt" not in cols or "amount" not in cols:
            return 0
        if not self._marker_hit(p):
            return 0
        return min(45 + 9 * len(cols), 100)

    def parse(self, p, tz: str = "UTC") -> ParseResult:
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0:
            return ParseResult(errors=[f"не знайшов шапку виписки {self.source_family}"])
        out: list[dict] = []
        for i, row in enumerate(p.rows[idx + 1:], start=idx + 1):
            def cell(key, _row=row):
                j = cols.get(key)
                return _row[j] if j is not None and j < len(_row) else ""

            day = iso_date(cell("dt"))
            if not day:
                continue                    # title block, totals row, page footer
            ccy = str(cell("currency") or "UAH").strip().upper() or "UAH"
            scale = DEFAULT_SCALE.get(ccy, 2)
            try:
                amount = parse_amount(cell("amount"), scale)
            except ValueError:
                continue
            at, on = booked_fields(day, time_of(cell("dt")), tz)
            rec = {"row_index": i, "booked_at": at, "booked_on": on,
                   "amount_minor": amount, "amount_raw": str(cell("amount")),
                   "currency": ccy,
                   "counterparty_raw": str(cell("desc") or "").strip(),
                   "comment": None, "doc_ref": None, "mcc": None, "external_id": None,
                   "counterparty_iban": None, "counterparty_tax_id": None,
                   "op_amount_minor": None, "op_currency": None, "fx_rate_e8": None,
                   # No implied rate: unlike Privat24 personal, neither export names
                   # BOTH currencies, so there is nothing to derive a rate from and
                   # deriving one anyway would be a fabricated number.
                   "fx_source": "none", "balance_after_minor": None}
            try:
                rec["balance_after_minor"] = parse_amount(cell("balance"), scale)
            except ValueError:
                pass
            out.append(rec)
        return ParseResult(rows=out, period=period_of(out),
                           detected={"header_row": idx, "columns_mapped": cols,
                                     "bank": self.source_family})


SENSE = _UaPersonal("sense_export", "sense_export", "sense",
                    # "Альфа-Банк" is the former name; statements the client saved
                    # before the rebrand are still signed that way.
                    ("Сенс", "Sense", "Sensebank", "Альфа-Банк", "Alfa-Bank"))
UNIVERSAL = _UaPersonal("universal_export", "universal_export", "universal",
                        ("Універсал", "Universal"))
