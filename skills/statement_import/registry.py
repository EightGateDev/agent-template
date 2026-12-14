"""Profile selection — scored, never silent.

`auto` picks the single profile scoring >= 60. A tie or nothing above threshold fails
loudly with AMBIGUOUS_FORMAT / UNKNOWN_FORMAT and lists the candidates, because
guessing at a bank statement is the same failure mode as fabricating a number.
"""
from __future__ import annotations

from ledgerlib.errors import LedgerError

from profiles import (binance_csv, clientbank, generic_table, mono_csv, pdf_generic,
                      privat24_personal, ua_personal, wise_csv)

MIN_CONFIDENCE = 60

PROFILES = {p.name: p for p in (
    privat24_personal.PROFILE,
    clientbank.PRIVAT24_BUSINESS,
    clientbank.OSCHAD,
    mono_csv.PROFILE,
    ua_personal.SENSE,
    ua_personal.UNIVERSAL,
    wise_csv.PROFILE,
    binance_csv.TRANSACTIONS,
    binance_csv.TRADES,
    generic_table.PROFILE,
    pdf_generic.PROFILE,
)}

# Short names the agent (and the spec's §3.3 CLI listing) may pass. Aliases rather than
# renames: the spec writes `--profile privat|ощад|wise|binance|auto`, the canonical
# names are longer, and an agent taught by the spec must not collect an exit 2.
ALIASES = {
    "privat": "privat24_personal",
    "privat24": "privat24_personal",
    "privat_business": "privat24_business",
    "oschad": "oschad_clientbank",
    "ощад": "oschad_clientbank",
    "mono": "mono_csv",
    "monobank": "mono_csv",
    "sense": "sense_export",
    "сенс": "sense_export",
    "universal": "universal_export",
    "universalbank": "universal_export",
    "універсал": "universal_export",
    "wise": "wise_csv",
    "binance": "binance_transactions_csv",
    "binance_trades": "binance_trades_csv",
    "generic": "generic_table",
    "pdf": "pdf_generic",
}


def score_all(p) -> list[tuple[str, int]]:
    scored = [(name, prof.sniff(p)) for name, prof in PROFILES.items()]
    return sorted(scored, key=lambda kv: kv[1], reverse=True)


def choose(p, name: str = "auto"):
    if name and name != "auto":
        # casefold before the alias lookup: the agent types what the client said, and
        # "Ощад"/"Sense" must not be a different profile from "ощад"/"sense".
        key = ALIASES.get(str(name).strip().casefold(), name)
        if key not in PROFILES:
            raise LedgerError("BAD_ARGS",
                              f"Невідомий профіль «{name}». Доступні: "
                              f"{', '.join(sorted(PROFILES))}")
        return PROFILES[key]
    ranked = score_all(p)
    top, top_score = ranked[0]
    if top_score < MIN_CONFIDENCE:
        raise LedgerError(
            "UNKNOWN_FORMAT",
            "Не впізнав формат виписки. Надішли CSV або XLSX, або скажи банк — "
            "тоді запущу з явним --profile.",
            candidates=[{"profile": n, "score": s} for n, s in ranked[:3]])
    if len(ranked) > 1 and ranked[1][1] == top_score:
        raise LedgerError(
            "AMBIGUOUS_FORMAT",
            f"Формат підходить одразу під кілька профілів ({top}, {ranked[1][0]}). "
            f"Скажи, який банк, і я запущу з --profile.",
            candidates=[{"profile": n, "score": s} for n, s in ranked[:3]])
    return PROFILES[top]
