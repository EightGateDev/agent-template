"""`sync` наскрізно у СПРАВЖНЮ книгу — те, що не покривається тестами конектора.

Тести конектора працюють на підмінених `_get` і жодного разу не доводять рядок до SQLite.
Саме там живуть речі, які на моках виглядають правильно: FOREIGN KEY на `currencies`,
цілочисельність грошей у самих клітинках і головна обіцянка релізного чеклиста —
«повторний імпорт не змінює обіг».

HTTP тут теж підмінений (живих кредів у CI немає), але все після нього справжнє:
міграції, FK, CHECK typeof, дедуп.
"""
import json

import privatbank_client as pb
import pytest

SETTINGS = {"phase": "WRK", "today": "30.03.2026 00:00:00", "work_balance": "N"}

TXN = {"AUT_MY_ACC": "UA111", "AUT_CNTR_ACC": "UA999", "AUT_CNTR_NAM": "ТОВ Ромашка",
       "AUT_CNTR_CRF": "12345678", "CCY": "UAH", "PR_PR": "r", "NUM_DOC": "17",
       "DAT_KL": "01.03.2026", "OSND": "Оплата за послуги", "SUM": "5000.00",
       "REF": "557091731", "REFN": "1", "TRANTYPE": "C",
       "DATE_TIME_DAT_OD_TIM_P": "01.03.2026 02:58:00"}
TXN_OUT = dict(TXN, REF="557091732", TRANTYPE="D", SUM="1234.56",
               AUT_CNTR_NAM="СІЛЬПО", OSND="Купівля", AUT_CNTR_ACC="UA555")
TXN_PENDING = dict(TXN, REF="557091733", PR_PR="p", SUM="99999.00")


def _wire(monkeypatch, tmp_path, *, currency="UAH", rows=None, settings=None):
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    monkeypatch.setenv("AGENT_TIMEZONE", "Europe/Kyiv")
    monkeypatch.delenv("PRIVATBANK_SCOPE", raising=False)
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    calls = []

    def fake_get(path, params=None):
        calls.append(path)
        if "settings" in path:
            return {"status": "SUCCESS", "settings": settings or SETTINGS}
        if "balance" in path:
            return {"status": "SUCCESS", "exist_next_page": False, "balances": [
                {"acc": "UA111", "currency": currency, "balanceOut": "12345.67",
                 "nameACC": "ФОП Іваненко", "state": "a"}]}
        return {"status": "SUCCESS", "exist_next_page": False,
                "transactions": [dict(r, CCY=currency)
                                 for r in (rows if rows is not None else [TXN, TXN_OUT])]}

    monkeypatch.setattr(pb, "_get", fake_get)
    return calls


def _book(tmp_path):
    from ledgerlib import db
    return db.open_ledger(str(tmp_path / "ledger.db"))


def test_a_fop_statement_lands_in_the_book(monkeypatch, tmp_path, capsys):
    _wire(monkeypatch, tmp_path)
    pb.cmd_sync(31, True)
    out = json.loads(capsys.readouterr().out)
    assert out["source"] == "privatbank" and out["fetched"] == 2 and out["inserted"] == 2

    conn = _book(tmp_path)
    acc = conn.execute("SELECT * FROM accounts").fetchone()
    assert acc["id"] == "privatbank:UA111" and acc["owner_scope"] == "fop"
    assert acc["balance_minor"] == 1234567 and acc["iban"] == "UA111"

    rows = conn.execute("SELECT * FROM tx ORDER BY amount_minor").fetchall()
    assert [r["amount_minor"] for r in rows] == [-123456, 500000]
    assert [r["direction"] for r in rows] == ["out", "in"]
    assert rows[1]["external_id"] == "557091731|1"
    assert rows[1]["source"] == "privat_api" and rows[1]["source_family"] == "privatbank"
    assert rows[1]["counterparty_raw"] == "ТОВ Ромашка"
    assert rows[1]["booked_on"] == "2026-03-01"
    conn.close()


def test_a_second_sync_does_not_change_the_turnover(monkeypatch, tmp_path, capsys):
    """Релізний чеклист: «повторний імпорт не змінює обіг». REF+REFN — це identity,
    тому другий прогін має бути арифметично невидимим."""
    _wire(monkeypatch, tmp_path)
    pb.cmd_sync(31, True)
    capsys.readouterr()
    conn = _book(tmp_path)
    before = conn.execute("SELECT COUNT(*), SUM(amount_minor) FROM tx").fetchone()
    conn.close()

    pb.cmd_sync(31, True)
    second = json.loads(capsys.readouterr().out)
    assert second["inserted"] == 0 and second["updated"] == 0

    conn = _book(tmp_path)
    after = conn.execute("SELECT COUNT(*), SUM(amount_minor) FROM tx").fetchone()
    conn.close()
    assert tuple(after) == tuple(before)


def test_an_in_flight_row_never_reaches_the_book(monkeypatch, tmp_path, capsys):
    """PR_PR='p' сьогодні і 'r' завтра — це один платіж, порахований двічі."""
    _wire(monkeypatch, tmp_path, rows=[TXN, TXN_PENDING])
    pb.cmd_sync(31, True)
    assert json.loads(capsys.readouterr().out)["fetched"] == 1
    conn = _book(tmp_path)
    assert conn.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 1
    assert conn.execute("SELECT MAX(amount_minor) FROM tx").fetchone()[0] == 500000
    conn.close()


def test_every_money_cell_in_the_book_is_an_integer(monkeypatch, tmp_path, capsys):
    _wire(monkeypatch, tmp_path)
    pb.cmd_sync(31, True)
    capsys.readouterr()
    conn = _book(tmp_path)
    bad = conn.execute(
        "SELECT COUNT(*) FROM tx WHERE typeof(amount_minor) != 'integer'"
        " OR typeof(commission_minor) != 'integer'"
        " OR typeof(cashback_minor) != 'integer'").fetchone()[0]
    assert bad == 0
    assert conn.execute("SELECT COUNT(*) FROM accounts"
                        " WHERE typeof(balance_minor) != 'integer'").fetchone()[0] == 0
    conn.close()


def test_a_currency_the_ledger_never_seeded_does_not_break_the_foreign_key(
        monkeypatch, tmp_path, capsys):
    """`currencies` засіяно вісьмома фіатами. Рахунок ФОП у SEK інакше падає на
    «FOREIGN KEY constraint failed» — і синк цього джерела вмирає назавжди."""
    _wire(monkeypatch, tmp_path, currency="SEK")
    pb.cmd_sync(31, True)
    assert json.loads(capsys.readouterr().out)["inserted"] == 2
    conn = _book(tmp_path)
    cur = conn.execute("SELECT scale, kind FROM currencies WHERE code='SEK'").fetchone()
    assert cur is not None and cur["scale"] == 2 and cur["kind"] == "fiat"
    assert conn.execute("SELECT DISTINCT currency FROM tx").fetchone()[0] == "SEK"
    conn.close()


def test_the_end_of_day_batch_stops_the_sync_before_it_writes(monkeypatch, tmp_path):
    _wire(monkeypatch, tmp_path, settings=dict(SETTINGS, work_balance="Y"))
    with pytest.raises(pb.PrivatbankError) as ei:
        pb.cmd_sync(31, True)
    assert ei.value.code == "RATE_LIMIT"
    assert not (tmp_path / "ledger.db").exists()


def test_settings_is_asked_first_every_cycle(monkeypatch, tmp_path, capsys):
    calls = _wire(monkeypatch, tmp_path)
    pb.cmd_sync(31, True)
    capsys.readouterr()
    assert "settings" in calls[0]
