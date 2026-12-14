"""Спільні цеглинки профілів: шапка, дати, контрольна сума."""
import pytest
from profiles import base


def test_header_row_is_found_below_the_title_block(tmp_path):
    """Bank exports put an account/period block above the table — row 0 is almost
    never the header."""
    rows = [
        ["Виписка по рахунку UA123456789"],
        ["Період: 01.03.2026 - 31.03.2026"],
        [],
        ["Дата", "Призначення платежу", "Сума", "Контрагент"],
        ["01.03.2026", "Оплата", "-100,00", "ТОВ Х"],
    ]
    idx, cols = base.find_header_row(rows, {"dt": ["дата"], "nazn": ["призначення"],
                                            "summa": ["сума"], "namecor": ["контрагент"]})
    assert idx == 3
    assert cols == {"dt": 0, "nazn": 1, "summa": 2, "namecor": 3}


def test_header_matching_survives_a_latin_i_in_a_ukrainian_word():
    """monobank's own export header is 'Дата i час операції' with a LATIN i."""
    rows = [["Дата i час операцiї", "Сума в валютi картки"]]
    idx, cols = base.find_header_row(rows, {"dt": ["дата і час операції"],
                                            "summa": ["сума в валюті картки"]})
    assert idx == 0 and cols == {"dt": 0, "summa": 1}


def test_no_header_returns_minus_one():
    assert base.find_header_row([["a", "b"]], {"dt": ["дата"]})[0] == -1


@pytest.mark.parametrize("raw,expected", [
    ("01.03.2026", "2026-03-01"),
    ("01/03/2026", "2026-03-01"),
    ("2026-03-01", "2026-03-01"),
    ("01.03.2026 14:05", "2026-03-01"),
    ("01.03.2026 14:05:09", "2026-03-01"),
    ("2026-03-01 00:00:00", "2026-03-01"),
    ("1.3.2026", "2026-03-01"),
])
def test_iso_date(raw, expected):
    assert base.iso_date(raw) == expected


@pytest.mark.parametrize("raw", ["Всього", "", "—", "Разом за період", "31"])
def test_iso_date_refuses_non_dates(raw):
    """T12: a totals row parses as a row with no date. Dropping it is what keeps
    'Всього' out of the ledger as a transaction."""
    assert base.iso_date(raw) is None


def test_booked_fields_uses_the_agent_timezone_for_the_day():
    """A 01:30 Kyiv transaction stored as UTC lands on the previous day, and the month
    total is then wrong in a way that looks plausible."""
    at, on = base.booked_fields("2026-03-01", "01:30", "Europe/Kyiv")
    assert on == "2026-03-01"
    assert at == "2026-02-28T23:30:00Z"


def test_booked_fields_without_a_time_is_midday_local():
    """Date-only sources (PDF) must not drift across the boundary either way."""
    at, on = base.booked_fields("2026-03-01", None, "Europe/Kyiv")
    assert on == "2026-03-01" and at.startswith("2026-03-01T")


def test_an_unavailable_timezone_is_loud_not_a_silent_utc_fallback():
    """A missing tzdata used to fall back to UTC in silence — every 00:00-02:00 Kyiv
    transaction then books on the wrong DAY and the month total is quietly wrong.
    Refusing is the only honest answer, and the caller can still pass UTC on purpose."""
    from ledgerlib.errors import LedgerError
    with pytest.raises(LedgerError) as ei:
        base.booked_fields("2026-03-01", "01:30", "Mars/Olympus_Mons")
    assert ei.value.code == "BAD_ARGS"


def test_checksum_matches():
    rows = [{"amount_minor": -30000}, {"amount_minor": -44123}]
    cs = base.checksum(rows, stated_total_minor=-74123)
    assert cs == {"stated_total_minor": -74123, "parsed_total_minor": -74123, "match": True}


def test_checksum_mismatch_is_reported_not_swallowed():
    rows = [{"amount_minor": -30000}]
    cs = base.checksum(rows, stated_total_minor=-74123)
    assert cs["match"] is False


def test_checksum_without_a_stated_total_is_undecided():
    cs = base.checksum([{"amount_minor": -1}], stated_total_minor=None)
    assert cs["match"] is None


def test_running_balance_walk_catches_a_flipped_sign():
    """T15: `dk` polarity is bank-specific. If the reconstructed balance walks the
    wrong way, every sign in the file is inverted — better to refuse than to import."""
    good = [{"amount_minor": -100, "balance_after_minor": 900},
            {"amount_minor": -200, "balance_after_minor": 700}]
    bad = [{"amount_minor": 100, "balance_after_minor": 900},
           {"amount_minor": 200, "balance_after_minor": 700}]
    assert base.balance_walk_ok(good, opening_minor=1000) is True
    assert base.balance_walk_ok(bad, opening_minor=1000) is False


def test_period_of_reads_the_extremes_not_the_file_order():
    rows = [{"booked_on": "2026-03-31"}, {"booked_on": "2026-03-01"}]
    assert base.period_of(rows) == {"from": "2026-03-01", "to": "2026-03-31"}
