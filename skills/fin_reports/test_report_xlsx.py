"""fin_reports — XLSX. Файл мусить сходитись із книгою до копійки, а не «приблизно»."""
import argparse
import json

import pytest
from openpyxl import load_workbook

import report

ROWS = [
    {"booked_at": "2026-03-01T10:00:00Z", "account_id": "monobank:1", "counterparty_clean": "Сільпо",
     "counterparty_raw": "SILPO 0412 KYIV", "category": "Продукти", "amount_minor": -190234,
     "currency": "UAH", "direction": "out", "comment": "тижнева закупка"},
    {"booked_at": "2026-03-02T09:30:00Z", "account_id": "monobank:2", "counterparty_clean": "ТОВ Ромашка",
     "counterparty_raw": "TOV ROMASHKA", "category": "Дохід", "amount_minor": 4500000,
     "currency": "UAH", "direction": "in", "comment": ""},
]


def test_money_column_is_formatted_and_the_audit_column_stays_integer(tmp_path):
    out = report.build_xlsx(ROWS, tmp_path / "r.xlsx")
    ws = load_workbook(out).active
    assert ws["E1"].value == "Сума"
    assert ws["G1"].value == "amount_minor"
    assert abs(float(ws["E2"].value) + 1902.34) < 1e-9
    assert ws["G2"].value == -190234 and isinstance(ws["G2"].value, int)
    assert ws["E2"].number_format == "#,##0.00"


def test_dates_are_real_dates_not_strings(tmp_path):
    ws = load_workbook(report.build_xlsx(ROWS, tmp_path / "r.xlsx")).active
    assert ws["A2"].number_format == "DD.MM.YYYY"
    assert ws["A2"].value.year == 2026 and ws["A2"].value.month == 3


def test_header_is_frozen_and_columns_are_widened(tmp_path):
    ws = load_workbook(report.build_xlsx(ROWS, tmp_path / "r.xlsx")).active
    assert ws.freeze_panes == "A2"
    assert ws.column_dimensions["C"].width and ws.column_dimensions["C"].width > 10


def test_total_row_is_a_formula_not_a_precomputed_number(tmp_path):
    """Клієнт може відредагувати рядок — підсумок мусить перерахуватись сам."""
    ws = load_workbook(report.build_xlsx(ROWS, tmp_path / "r.xlsx")).active
    total_row = 2 + len(ROWS)
    assert ws.cell(row=total_row, column=5).value == "=SUM(E2:E3)"
    assert ws.cell(row=total_row, column=7).value == "=SUM(G2:G3)"


def test_signed_minor_survives_an_unsigned_ledger(tmp_path):
    rows = [{**ROWS[0], "amount_minor": 190234, "direction": "out"}]
    ws = load_workbook(report.build_xlsx(rows, tmp_path / "r.xlsx")).active
    assert ws["G2"].value == -190234


def test_empty_period_produces_a_valid_file_not_a_crash(tmp_path):
    """Порожній результат — це результат, а не привід вигадати рядки."""
    ws = load_workbook(report.build_xlsx([], tmp_path / "empty.xlsx")).active
    assert ws["A1"].value == "Дата"
    assert ws.max_row == 1


def test_the_clean_counterparty_from_the_cli_wins_over_the_bank_string(tmp_path):
    """`ledger tx --json` віддає ЗЛИТЕ поле `counterparty`; колонки `counterparty_clean`
    у виводі CLI немає взагалі. Скіл, що читає лише її, мовчки покаже клієнту
    «SILPO 0412 KYIV» замість «Сільпо» — і жодної помилки ніде."""
    row = {"booked_at": "2026-03-01T10:00:00Z", "counterparty": "Пузата Хата",
           "counterparty_raw": "PUZATA HATA", "amount_minor": -45000, "direction": "out"}
    ws = load_workbook(report.build_xlsx([row], tmp_path / "r.xlsx")).active
    assert ws["C2"].value == "Пузата Хата"


def test_a_fractional_amount_is_refused_not_rounded(tmp_path):
    """Гроші — цілі копійки. 190234.5 означає, що хтось нагорі вже поділив; тихо округлити
    це = змінити суму клієнта."""
    with pytest.raises(ValueError, match="дробові"):
        report.build_xlsx([{**ROWS[0], "amount_minor": -190234.5}], tmp_path / "r.xlsx")


# ── розпакування конверта ledger CLI ────────────────────────────────────────────
# Саме тут попередня редакція ламалась: вона шукала список у КОРЕНІ відповіді,
# а рядки лежать у data["txns"], і `report.py xlsx` не міг зібрати файл узагалі.

def _fake_proc(stdout: str, rc: int = 0):
    class R:
        returncode = rc
        stderr = ""
    R.stdout = stdout
    return R


OK_TX = json.dumps({
    "ok": True, "command": "tx", "generated_at": "2026-07-29T10:00:00Z",
    "base_currency": "UAH",
    "data": {"from": "2026-03-01", "to": "2026-03-31", "count": 1, "truncated": False,
             "sum_in_minor": 0, "sum_out_minor": -190234, "net_minor": -190234,
             "txns": [ROWS[0]]},
    "warnings": [],
}, ensure_ascii=False)

ERR_TX = json.dumps({
    "ok": False, "command": "tx", "generated_at": "2026-07-29T10:00:00Z",
    "error": {"code": "EMPTY_LEDGER", "message": "Книга порожня."},
}, ensure_ascii=False)


def test_rows_are_taken_from_data_txns(monkeypatch):
    monkeypatch.setattr(report.subprocess, "run", lambda *a, **k: _fake_proc(OK_TX))
    assert report._rows_for_period("2026-03-01", "2026-03-31")[0]["amount_minor"] == -190234


def test_an_error_envelope_stops_instead_of_writing_an_empty_file(monkeypatch, capsys):
    """exit 3 + валідний конверт. Мовчазний порожній звіт виглядав би як місяць без витрат."""
    monkeypatch.setattr(report.subprocess, "run", lambda *a, **k: _fake_proc(ERR_TX, rc=3))
    with pytest.raises(SystemExit) as ei:
        report._rows_for_period("2026-03-01", "2026-03-31")
    assert ei.value.code == 3
    assert "Книга порожня." in capsys.readouterr().err


def test_summary_buckets_read_sum_base_minor_and_label(monkeypatch):
    env = json.dumps({"ok": True, "command": "summary", "generated_at": "z",
                      "base_currency": "UAH", "warnings": [],
                      "data": {"from": "2026-03-01", "to": "2026-03-31", "group": "category",
                               "rows": [{"key": "Продукти", "label": "Продукти", "count": 2,
                                         "sum_base_minor": -190234, "sum_base": "-1902.34",
                                         "share_pct": 100.0}],
                               "total_base_minor": -190234}}, ensure_ascii=False)
    monkeypatch.setattr(report.subprocess, "run", lambda *a, **k: _fake_proc(env))
    data = report._ledger_data(["summary", "--period", "month", "--group", "category"])
    assert report._buckets(data, "summary") == {"Продукти": -190234}


def test_cashflow_buckets_read_period_and_net_base_minor(monkeypatch):
    env = json.dumps({"ok": True, "command": "cashflow", "generated_at": "z",
                      "base_currency": "UAH", "warnings": [],
                      "data": {"bucket": "month", "unconverted_count": 0,
                               "rows": [{"period": "2026-01", "in_base_minor": 1600000,
                                         "out_base_minor": -1231400, "net_base_minor": 368600,
                                         "closing_base_minor": 368600}]}}, ensure_ascii=False)
    monkeypatch.setattr(report.subprocess, "run", lambda *a, **k: _fake_proc(env))
    data = report._ledger_data(["cashflow", "--months", "12"])
    assert report._buckets(data, "cashflow") == {"2026-01": 368600}


def test_a_renamed_row_field_fails_loudly_instead_of_charting_zeroes(monkeypatch, capsys):
    env = json.dumps({"ok": True, "command": "summary", "generated_at": "z",
                      "base_currency": "UAH", "warnings": [],
                      "data": {"rows": [{"label": "Продукти", "sum_minor": -1}]}})
    monkeypatch.setattr(report.subprocess, "run", lambda *a, **k: _fake_proc(env))
    with pytest.raises(SystemExit):
        report._buckets(report._ledger_data(["summary"]), "summary")
    assert "sum_base_minor" in capsys.readouterr().err


def test_period_bounds_come_from_the_ledger_not_from_local_date_math(monkeypatch):
    """Календарну арифметику вміє `ledger summary --period` (План 2, Задача 9). Друга
    реалізація тут — це другий лютий 2028-го, який рано чи пізно розійдеться з першим."""
    env = json.dumps({"ok": True, "command": "summary", "generated_at": "z",
                      "base_currency": "UAH", "warnings": [],
                      "data": {"from": "2028-02-01", "to": "2028-02-29", "rows": []}})
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return _fake_proc(env)

    monkeypatch.setattr(report.subprocess, "run", fake_run)
    args = argparse.Namespace(period="month", anchor="2028-02", frm=None, to=None)
    frm, to, summary = report._bounds(args)
    assert (frm, to) == ("2028-02-01", "2028-02-29")
    assert summary is not None and "--period" in seen["cmd"]


def test_the_expense_breakdown_is_asked_for_expenses_only(monkeypatch):
    """Відомий дефект: без --direction найбільший стовпчик у «структурі витрат» —
    це ДОХІД клієнта. Обидві гілки (--period і --from/--to) мусять просити витрати."""
    env = json.dumps({"ok": True, "command": "summary", "generated_at": "z",
                      "base_currency": "UAH", "warnings": [],
                      "data": {"from": "2026-03-01", "to": "2026-03-31", "rows": []}})
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return _fake_proc(env)

    monkeypatch.setattr(report.subprocess, "run", fake_run)
    report._bounds(argparse.Namespace(period="month", anchor=None, frm=None, to=None))
    report._category_summary("2026-03-01", "2026-03-31")
    for cmd in seen:
        assert "--direction" in cmd and cmd[cmd.index("--direction") + 1] == "out"


def test_report_date_comes_from_the_local_day_not_the_utc_stamp():
    """Купівля о 01:00 за Києвом — це сьогодні, а не вчора.

    `booked_on` конектори рахують у таймзоні агента ще на вході; звіт раніше брав дату
    з `booked_at` (UTC) і зсував такі операції на день назад.
    """
    from datetime import date

    import report

    row = {"booked_at": "2026-03-01T22:30:00Z", "booked_on": "2026-03-02",
           "amount_minor": -1000, "currency": "UAH"}
    assert report._row_date(row) == date(2026, 3, 2)


def test_report_date_falls_back_to_the_stamp_when_the_day_is_missing():
    from datetime import date

    import report

    assert report._row_date({"booked_at": "2026-03-01T10:00:00Z"}) == date(2026, 3, 1)
    assert report._row_date({"booked_at": "2026-03-01T10:00:00Z",
                             "booked_on": ""}) == date(2026, 3, 1)
