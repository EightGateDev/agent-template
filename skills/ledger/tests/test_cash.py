"""`cash add`: готівка, якої не бачить жоден банк. Суми — цілі копійки замість float."""
import json

import ledger
from ledgerlib import db, transfers, writes


def _run(capsys, dbp, *argv):
    ledger.main(["--db", dbp, "--json", *argv])
    return json.loads(capsys.readouterr().out)


def test_a_cash_expense_lands_in_the_book_in_whole_kopiyky(tmp_path, capsys):
    dbp = str(tmp_path / "l.db")
    out = _run(capsys, dbp, "cash", "add", "0,29", "--date", "2026-09-25",
               "--category", "Продукти", "--comment", "хліб")
    assert out["ok"] and out["data"]["amount_minor"] == -29 and out["data"]["amount"] == "-0.29"
    conn = db.open_ledger(dbp)
    r = conn.execute("SELECT account_id, amount_minor, category, category_source, booked_on"
                     " FROM tx").fetchone()
    assert tuple(r) == ("manual:cash_personal", -29, "Продукти", "client", "2026-09-25")
    conn.close()


def test_two_identical_cash_entries_are_two_entries(tmp_path, capsys):
    """Дві кави по 60 ₴ за день — це 120 ₴, а не дублікат."""
    dbp = str(tmp_path / "l.db")
    _run(capsys, dbp, "cash", "add", "60", "--date", "2026-09-25")
    _run(capsys, dbp, "cash", "add", "60", "--date", "2026-09-25")
    conn = db.open_ledger(dbp)
    assert conn.execute("SELECT COUNT(*), SUM(amount_minor) FROM tx").fetchone()[:] == (2, -12_000)
    conn.close()


def test_bad_input_is_refused_not_guessed(tmp_path, capsys):
    dbp = str(tmp_path / "l.db")
    for argv in (["cash", "add", "сто"], ["cash", "add", "0"],
                 ["cash", "add", "10", "--date", "25.09"],
                 ["cash", "add", "10", "--category", "Нема такої"]):
        out = _run(capsys, dbp, *argv)
        assert not out["ok"] and out["error"]["code"] == "BAD_ARGS", argv


def test_an_atm_withdrawal_and_the_cash_it_became_are_one_transfer(tmp_path, capsys):
    """Банкомат −2 000 на картці + «cash add 2000 --direction in» = переказ собі;
    витратою готівка стане тоді, коли її потратять."""
    dbp = str(tmp_path / "l.db")
    _run(capsys, dbp, "cash", "add", "2000", "--direction", "in", "--date", "2026-09-25")
    conn = db.open_ledger(dbp)
    writes.upsert_account(conn, {"id": "monobank:a", "source": "monobank", "external_id": "a",
                                 "owner_scope": "personal", "title": "Чорна", "currency": "UAH",
                                 "iban": "UA1", "is_own": 1})
    writes.insert_api_rows(conn, [{
        "dedup_base": "atm", "source": "mono_api", "source_family": "monobank",
        "external_id": "atm", "account_id": "monobank:a", "booked_at": "2026-09-25T09:00:00Z",
        "booked_on": "2026-09-25", "amount_minor": -200_000, "currency": "UAH",
        "amount_base_minor": -200_000, "base_currency": "UAH", "fx_rate_e8": 10 ** 8,
        "fx_source": "same", "counterparty_raw": "Банкомат DN00", "mcc": 6011}])
    assert transfers.pair_internal(conn)["pairs"] == 1
    conn.close()
