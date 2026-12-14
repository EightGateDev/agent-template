"""The de-facto Ukrainian client-bank field set.

Oschadbank CorpLight's export format, which also shows up in iFOBS, Privat24-for-
business and 1C exchange files. One module, two Profile instances, because the field
set is identical and the only genuine difference is which bank produced it.

  ndoc document number · dt document date · acccli client IBAN · namecli client name
  okpocor counterparty EDRPOU · acccor counterparty IBAN · namecor counterparty name
  dk 0=debit 1=credit · summa amount · nazn payment purpose · val currency

⚠ `dk` polarity is BANK-SPECIFIC. CorpLight documents 0=debit/1=credit; other banks
invert it. It is a per-profile constant, and the running-balance walk (when the file
has one) is what catches a profile that got it backwards — importing every sign
inverted is worse than refusing.
"""
from __future__ import annotations

from ledgerlib.money import DEFAULT_SCALE, parse_amount

from profiles.base import (ParseResult, Profile, booked_fields, find_header_row,
                           iso_date, period_of, time_of)

FIELDS = {
    "ndoc":    ["ndoc", "номер документа", "№ док"],
    "dt":      ["dt", "дата документа", "дата"],
    "acccli":  ["acccli", "рахунок клієнта"],
    "namecli": ["namecli", "назва клієнта"],
    "okpocor": ["okpocor", "єдрпоу контрагента", "код контрагента"],
    "acccor":  ["acccor", "рахунок контрагента"],
    "namecor": ["namecor", "назва контрагента", "контрагент"],
    "dk":      ["dk", "д/к", "дебет/кредит"],
    "summa":   ["summa", "сума"],
    "nazn":    ["nazn", "призначення платежу", "призначення"],
    "val":     ["val", "валюта"],
}


class _ClientBank(Profile):
    source_family = "oschad"
    engines = ("csv", "xlsx", "xls", "html")

    def __init__(self, name: str, source: str, family: str, credit_is: str = "1",
                 auto: bool = True):
        self.name = name
        self.source = source
        self.source_family = family
        self.credit_flag = credit_is        # value of `dk` meaning MONEY IN
        # Two profiles over a BYTE-IDENTICAL field set would score identically and make
        # every client-bank file AMBIGUOUS_FORMAT. Only the generic one competes in
        # auto; the Privat variant is capped below the threshold and is reached with an
        # explicit --profile. That matters because the only thing the choice changes is
        # source_family, and getting it wrong means a later Privat API sync will not
        # dedup against these rows.
        self.auto = auto

    def sniff(self, p) -> int:
        if p.kind not in self.engines:
            return 0
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0:
            return 0
        score = 20 + 8 * len(cols)          # 11 fields fully matched → 108, capped
        if "dk" in cols and "nazn" in cols:
            score += 10                     # the pair that makes it client-bank, not generic
        return min(score, 100 if self.auto else 55)

    def parse(self, p, tz: str = "UTC") -> ParseResult:
        idx, cols = find_header_row(p.rows, FIELDS)
        if idx < 0:
            return ParseResult(errors=["не знайшов рядок-шапку клієнт-банку"])
        out: list[dict] = []
        for i, row in enumerate(p.rows[idx + 1:], start=idx + 1):
            def cell(key, _row=row):
                j = cols.get(key)
                return _row[j] if j is not None and j < len(_row) else ""

            day = iso_date(cell("dt"))
            if not day:
                continue                    # totals row, page header, blank
            ccy = str(cell("val") or "UAH").strip().upper() or "UAH"
            try:
                amount = parse_amount(cell("summa"), DEFAULT_SCALE.get(ccy, 2))
            except ValueError:
                continue
            incoming = str(cell("dk")).strip() == self.credit_flag
            amount = abs(amount) if incoming else -abs(amount)
            at, on = booked_fields(day, time_of(cell("dt")), tz)
            out.append({
                "row_index": i, "booked_at": at, "booked_on": on,
                "amount_minor": amount, "amount_raw": str(cell("summa")), "currency": ccy,
                "counterparty_raw": str(cell("namecor") or "").strip(),
                "counterparty_iban": str(cell("acccor") or "").strip() or None,
                "counterparty_tax_id": str(cell("okpocor") or "").strip() or None,
                "comment": str(cell("nazn") or "").strip() or None,
                "doc_ref": str(cell("ndoc") or "").strip() or None,
                "mcc": None, "external_id": None, "op_amount_minor": None,
                "op_currency": None, "fx_rate_e8": None, "fx_source": "none",
                "balance_after_minor": None,
            })
        hint = {}
        acc = next((str(r[cols["acccli"]]) for r in p.rows[idx + 1:]
                    if "acccli" in cols and len(r) > cols["acccli"] and r[cols["acccli"]]), "")
        if acc:
            hint = {"external_id": acc.strip(), "iban": acc.strip(),
                    "currency": out[0]["currency"] if out else "UAH",
                    "title": f"{self.source_family} {acc.strip()[-4:]}", "owner_scope": "fop"}
        return ParseResult(rows=out, period=period_of(out), account_hint=hint,
                           detected={"header_row": idx, "columns_mapped": cols})


OSCHAD = _ClientBank("oschad_clientbank", "oschad_clientbank", "oschad")
PRIVAT24_BUSINESS = _ClientBank("privat24_business", "privat24_business_csv", "privatbank",
                                auto=False)
