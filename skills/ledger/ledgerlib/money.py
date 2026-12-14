"""Money arithmetic. Decimal in, int out, float never.

Imported by BOTH the ledger (system python3) and the statement parser (the per-agent
.venv python). It therefore takes a connection as an argument where it needs the
currency table and never imports the db layer itself.
"""
from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP

from ledgerlib.errors import LedgerError

# Canonical minor-unit exponents. Mirrored by the `currencies` seed in schema.py and
# checked against it by test_default_scale_matches_the_seeded_table. The parser reads
# THIS one, because it runs with no database in reach.
DEFAULT_SCALE: dict[str, int] = {
    "UAH": 2, "USD": 2, "EUR": 2, "GBP": 2, "PLN": 2, "CHF": 2, "CZK": 2,
    "JPY": 0,
    "BTC": 8, "ETH": 8, "USDT": 8, "USDC": 8, "BNB": 8,
}

_MINUS = {"−": "-", "–": "-", "—": "-"}   # −, –, —


def parse_amount(raw, scale: int) -> int:
    """Bank text / spreadsheet cell → signed minor units.

    Handles '1 234,56' (NBSP or thin-space thousands + comma decimal, the UA default),
    '1,234.56', '1234.56', '(1 234,56)' accounting negatives, the unicode minus, a
    trailing 'UAH'/'₴', and openpyxl's float cells.
    """
    if isinstance(raw, bool):
        raise ValueError(f"unparseable amount: {raw!r}")
    if isinstance(raw, int):
        return int(raw) if scale == 0 else int(Decimal(raw).scaleb(scale))
    if isinstance(raw, float):
        # repr() first: Decimal(249.00000000000003) keeps the binary error, and
        # openpyxl hands back exactly that for a cell that displays 249,00.
        raw = repr(raw)
    if isinstance(raw, Decimal):
        d = raw.scaleb(scale).quantize(Decimal(1), rounding=ROUND_HALF_UP)
        return int(d)

    s = str(raw).strip()
    for k, v in _MINUS.items():
        s = s.replace(k, v)
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    s = re.sub(r"[^\d,.\-]", "", s)          # strips NBSP, thin space, ₴, UAH, letters
    if "," in s and "." in s:                # the LAST separator is the decimal point
        s = s.replace(",", "") if s.rindex(".") > s.rindex(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    if not s or s in ("-", ".", "-."):
        raise ValueError(f"unparseable amount: {raw!r}")
    try:
        d = Decimal(s)
    except Exception as e:                    # noqa: BLE001 — Decimal raises InvalidOperation
        raise ValueError(f"unparseable amount: {raw!r}") from e
    d = d.scaleb(scale).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    return int(-d if neg else d)


def rate_to_e8(raw) -> int:
    """Exchange rate (string / Decimal / float) → rate * 1e8 as an int."""
    if isinstance(raw, float):
        raw = repr(raw)
    d = Decimal(str(raw)) if not isinstance(raw, Decimal) else raw
    return int((d * Decimal(10 ** 8)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def to_base_minor(amount_minor: int, src_scale: int, base_scale: int, rate_e8: int) -> int:
    """Exact integer conversion. No float ever enters the money path.

    rate_e8 = (units of base per 1 unit of src) * 1e8. The 10**(base_scale-src_scale)
    factor is what makes BTC(8dp) → UAH(2dp) correct.
    """
    num = Decimal(amount_minor) * Decimal(rate_e8) * (Decimal(10) ** (base_scale - src_scale))
    # ROUND_HALF_UP on Decimal rounds AWAY FROM ZERO, so income and expense round
    # symmetrically and a report's in/out totals stay consistent with its net.
    return int((num / Decimal(10 ** 8)).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def fmt_amount(minor: int, scale: int) -> str:
    """Minor units → a plain decimal string for display/JSON. Never used for maths."""
    if scale == 0:
        return str(int(minor))
    return str(Decimal(minor).scaleb(-scale).quantize(Decimal(1).scaleb(-scale)))


def scale_of(conn, code: str) -> int:
    """Minor-unit exponent for a currency, from the ledger's own table."""
    row = conn.execute("SELECT scale FROM currencies WHERE code = ?", (code,)).fetchone()
    if row is not None:
        return int(row[0])
    if code in DEFAULT_SCALE:
        return ensure_currency(conn, code)
    raise LedgerError(
        "UNKNOWN_CURRENCY",
        f"Невідома валюта «{code}» — я не знаю, скільки в ній знаків після коми, "
        f"і не вгадуватиму. Скажи, і я додам її в книгу.",
        currency=code,
    )


def ensure_currency(conn, code: str, scale: int | None = None, kind: str | None = None) -> int:
    """Register a currency (used when a connector meets a coin we have never seen).

    Crypto exchanges list thousands of tickers; refusing to import a real balance
    because we lack a row is worse than recording it at the exchange's own 8 dp.
    """
    if scale is None:
        scale = DEFAULT_SCALE.get(code, 8)
    if kind is None:
        # 0-3 decimals is the fiat range (JPY 0, most 2, KWD 3); 8 is what exchanges
        # report crypto at. Guessing wrong affects labelling only, never arithmetic.
        kind = "fiat" if scale <= 3 else "crypto"
    conn.execute(
        "INSERT OR IGNORE INTO currencies (code, num, scale, kind, symbol) VALUES (?,NULL,?,?,?)",
        (code, int(scale), kind, code),
    )
    return int(conn.execute("SELECT scale FROM currencies WHERE code=?", (code,)).fetchone()[0])


def to_minor(conn, value, currency: str) -> int:
    """parse_amount with the scale looked up in the ledger. The connectors' entry point."""
    return parse_amount(value, scale_of(conn, currency))
