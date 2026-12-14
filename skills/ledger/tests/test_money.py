"""Гроші: розбір банківського тексту і конвертація без жодного float."""
from decimal import Decimal

import pytest

from ledgerlib import db, money
from ledgerlib.errors import LedgerError


@pytest.mark.parametrize("raw,expected", [
    ("249,00", 24900),
    ("1 234,56", 123456),            # ordinary space thousands + comma decimal (UA default)
    ("1 234,56", 123456),       # NBSP thousands — what Excel actually writes
    ("1 234,56", 123456),       # thin space
    ("1,234.56", 123456),            # US grouping
    ("1234.56", 123456),
    ("-249.00", -24900),
    ("−249,00", -24900),        # unicode minus U+2212
    ("(1 234,56)", -123456),         # accounting negative
    ("249,00 UAH", 24900),
    ("249,00 ₴", 24900),
    ("0,01", 1),
    ("12", 1200),
])
def test_parse_amount_two_decimals(raw, expected):
    assert money.parse_amount(raw, 2) == expected


def test_parse_amount_respects_scale():
    assert money.parse_amount("12.00000000", 8) == 1_200_000_000   # BTC
    assert money.parse_amount("1500", 0) == 1500                   # JPY


def test_openpyxl_float_does_not_leak_binary_error():
    """openpyxl hands back 249.00000000000003 for a cell that displays 249,00.
    Decimal(float) preserves that error into the integer; Decimal(repr(float)) does not."""
    assert money.parse_amount(249.00000000000003, 2) == 24900
    assert money.parse_amount(0.1 + 0.2, 2) == 30


def test_parse_amount_rejects_garbage():
    for bad in ("", "—", "n/a", "-"):
        with pytest.raises(ValueError):
            money.parse_amount(bad, 2)


def test_rate_to_e8():
    assert money.rate_to_e8("44.8833") == 4_488_330_000
    assert money.rate_to_e8(Decimal("0.27672")) == 27_672_000


def test_to_base_minor_same_scale():
    # 100.00 USD at 44.8833 UAH/USD → 4488.33 UAH
    assert money.to_base_minor(10000, 2, 2, 4_488_330_000) == 448833


def test_to_base_minor_crosses_scales():
    """BTC has 8 decimals, UAH has 2. Without the 10**(base-src) factor a
    0.00000001 BTC row lands six orders of magnitude off."""
    # 1.00000000 BTC (=100_000_000 minor) at 2_000_000.00 UAH/BTC
    assert money.to_base_minor(100_000_000, 8, 2, 200_000_000_000_000) == 200_000_000


def test_to_base_minor_rounds_symmetrically():
    # 0.005 rounds away from zero in both directions — income and expense agree
    assert money.to_base_minor(1, 2, 2, 150_000_000) == 2
    assert money.to_base_minor(-1, 2, 2, 150_000_000) == -2


def test_fmt_amount():
    assert money.fmt_amount(-24900, 2) == "-249.00"
    assert money.fmt_amount(1500, 0) == "1500"
    assert money.fmt_amount(100_000_000, 8) == "1.00000000"


def test_scale_of_reads_the_table(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    assert money.scale_of(conn, "UAH") == 2
    assert money.scale_of(conn, "JPY") == 0
    assert money.scale_of(conn, "BTC") == 8
    conn.close()


def test_unknown_fiat_is_an_error_not_a_guess(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    with pytest.raises(LedgerError) as ei:
        money.scale_of(conn, "XYZ")
    assert ei.value.code == "UNKNOWN_CURRENCY"
    conn.close()


def test_ensure_currency_registers_a_new_coin(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    assert money.ensure_currency(conn, "SOL", scale=8, kind="crypto") == 8
    assert money.scale_of(conn, "SOL") == 8
    conn.close()


def test_default_scale_matches_the_seeded_table(tmp_path):
    """Two sources of truth for scale (the SQL seed and the Python fallback) are fine
    only while they agree — the parser reads the Python one with no DB in reach."""
    conn = db.open_ledger(str(tmp_path / "l.db"))
    seeded = dict(conn.execute("SELECT code, scale FROM currencies").fetchall())
    for code, scale in seeded.items():
        assert money.DEFAULT_SCALE[code] == scale, code
    conn.close()


def test_money_does_not_import_the_database_layer():
    """statement_import imports money.py under the venv python. It must not drag in
    db.py (and must never be tempted to open the ledger from the parser)."""
    src = (__import__("pathlib").Path(money.__file__)).read_text(encoding="utf-8")
    assert "import sqlite3" not in src
    assert "from ledgerlib import db" not in src
    assert "ledgerlib.db" not in src
