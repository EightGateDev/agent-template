"""Курси: НБУ по днях, драбина з фолбеком, і чесний NULL замість вигаданого нуля."""
import json

from ledgerlib import db, fx, writes

# One verified NBU day (2026-07-15), trimmed. `rate` is a JSON float on the wire.
NBU_DAY = json.dumps([
    {"r030": 840, "txt": "Долар США", "rate": 44.8833, "cc": "USD",
     "exchangedate": "15.07.2026", "special": "N"},
    {"r030": 978, "txt": "Євро", "rate": 51.1984, "cc": "EUR",
     "exchangedate": "15.07.2026", "special": None},
    {"r030": 392, "txt": "Єна", "rate": 0.27672, "cc": "JPY",
     "exchangedate": "15.07.2026", "special": None},
])


def _conn(tmp_path):
    return db.open_ledger(str(tmp_path / "l.db"))


def test_store_nbu_day_keeps_the_rate_as_an_integer(tmp_path):
    conn = _conn(tmp_path)
    rows = fx.parse_nbu_body(NBU_DAY)
    assert fx.store_nbu_day(conn, "2026-07-15", rows) == 3
    r = conn.execute("SELECT rate_e8, source FROM fx_rates WHERE day='2026-07-15' AND base='USD'").fetchone()
    assert r[0] == 4_488_330_000 and r[1] == "nbu"
    assert conn.execute("SELECT typeof(rate_e8) FROM fx_rates LIMIT 1").fetchone()[0] == "integer"
    conn.close()


def test_nbu_rates_are_per_one_unit_including_jpy(tmp_path):
    """Checked live: JPY comes back 0.27672 — per 1 unit, not the legacy per-100
    quoting. No special case is needed and adding one would be a 100x bug."""
    conn = _conn(tmp_path)
    fx.store_nbu_day(conn, "2026-07-15", fx.parse_nbu_body(NBU_DAY))
    assert fx.lookup_rate(conn, "2026-07-15", "JPY", "UAH") == (27_672_000, "2026-07-15", "nbu")
    conn.close()


def test_same_currency_is_rate_one_without_a_lookup(tmp_path):
    conn = _conn(tmp_path)
    assert fx.lookup_rate(conn, "2026-07-15", "UAH", "UAH") == (10 ** 8, "2026-07-15", "same")
    conn.close()


def test_ladder_falls_back_to_the_nearest_earlier_day(tmp_path):
    conn = _conn(tmp_path)
    fx.store_nbu_day(conn, "2026-07-15", fx.parse_nbu_body(NBU_DAY))
    rate, day, src = fx.lookup_rate(conn, "2026-07-17", "USD", "UAH")
    assert rate == 4_488_330_000 and day == "2026-07-15" and src == "nbu"
    conn.close()


def test_ladder_gives_up_rather_than_guessing(tmp_path):
    """Beyond the lookback there is no rate. NULL + fx_source='none' is the honest
    answer; a zero would silently shrink every total that touches the row."""
    conn = _conn(tmp_path)
    fx.store_nbu_day(conn, "2026-07-15", fx.parse_nbu_body(NBU_DAY))
    assert fx.lookup_rate(conn, "2026-08-15", "USD", "UAH") == (None, None, "none")
    conn.close()


def test_crypto_has_no_nbu_rate_and_is_left_unconverted(tmp_path):
    """Verified: valcode=btc returns []. Do not back-value crypto from a table we
    do not have."""
    conn = _conn(tmp_path)
    row = {"amount_minor": 100_000_000, "currency": "BTC", "booked_on": "2026-07-15"}
    fx.convert_row(conn, row, "UAH")
    assert row["amount_base_minor"] is None and row["fx_source"] == "none"
    conn.close()


def test_convert_row_fills_the_denormalised_fields(tmp_path):
    conn = _conn(tmp_path)
    fx.store_nbu_day(conn, "2026-07-15", fx.parse_nbu_body(NBU_DAY))
    row = {"amount_minor": 10000, "currency": "USD", "booked_on": "2026-07-15"}
    fx.convert_row(conn, row, "UAH")
    assert row["amount_base_minor"] == 448833
    assert row["base_currency"] == "UAH"
    assert row["fx_rate_e8"] == 4_488_330_000
    assert row["fx_rate_day"] == "2026-07-15"
    assert row["fx_source"] == "nbu"
    conn.close()


def test_an_implied_rate_from_the_bank_is_not_overwritten(tmp_path):
    """When the source names BOTH currencies, the implied rate is the rate the client
    actually paid — better than the NBU's official one for that day."""
    conn = _conn(tmp_path)
    fx.store_nbu_day(conn, "2026-07-15", fx.parse_nbu_body(NBU_DAY))
    row = {"amount_minor": 10000, "currency": "USD", "booked_on": "2026-07-15",
           "fx_rate_e8": 4_500_000_000, "fx_source": "implied"}
    fx.convert_row(conn, row, "UAH")
    assert row["fx_rate_e8"] == 4_500_000_000 and row["fx_source"] == "implied"
    assert row["amount_base_minor"] == 450000
    conn.close()


def test_cross_rate_goes_through_uah(tmp_path):
    conn = _conn(tmp_path)
    fx.store_nbu_day(conn, "2026-07-15", fx.parse_nbu_body(NBU_DAY))
    rate, day, src = fx.lookup_rate(conn, "2026-07-15", "USD", "EUR")
    # 44.8833 / 51.1984 = 0.87665...
    assert 87_000_000 < rate < 88_500_000 and src == "nbu" and day == "2026-07-15"
    conn.close()


def test_backfill_only_touches_unconverted_rows(tmp_path):
    conn = _conn(tmp_path)
    fx.store_nbu_day(conn, "2026-07-15", fx.parse_nbu_body(NBU_DAY))
    writes.upsert_account(conn, {"id": "wise:usd", "source": "wise", "external_id": "usd",
                                 "title": "Wise USD", "currency": "USD"})
    writes.insert_api_rows(conn, [{
        "dedup_base": "b1", "source": "wise_api", "source_family": "wise",
        "external_id": "t1", "account_id": "wise:usd", "booked_at": "2026-07-15T10:00:00Z",
        "booked_on": "2026-07-15", "amount_minor": 10000, "currency": "USD",
    }])
    assert fx.backfill(conn)["converted"] == 1
    got = conn.execute("SELECT amount_base_minor, fx_source FROM tx").fetchone()
    assert got[0] == 448833 and got[1] == "nbu"
    assert fx.backfill(conn)["converted"] == 0
    conn.close()
