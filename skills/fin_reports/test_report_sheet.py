"""fin_reports — Google Sheet через gog. Кома розділяє РЯДКИ, риска — КОМІРКИ."""
import report


def test_comma_in_a_cell_would_split_the_row_so_it_is_replaced():
    assert report.sanitize_cell('ТОВ "Ромашка", м. Київ') == 'ТОВ "Ромашка"; м. Київ'


def test_pipe_in_a_cell_would_split_the_cell_so_it_is_replaced():
    assert report.sanitize_cell("A|B") == "A;B"


def test_money_is_rendered_with_a_dot_never_a_comma():
    """1 902,34 у gog-рядку стало б двома рядками."""
    assert report.sanitize_cell(report._major(190234)) == "1902.34"


def test_matrix_serialisation_uses_pipes_for_cells_and_commas_for_rows():
    matrix = [["Дата", "Сума"], ["2026-03-01", "1902.34"]]
    assert report.matrix_to_gog_values(matrix) == "Дата|Сума,2026-03-01|1902.34"


def test_newlines_and_padding_are_flattened():
    assert report.sanitize_cell("  два\nрядки  ") == "два рядки"


def test_rows_to_matrix_keeps_the_integer_audit_column():
    rows = [{"booked_at": "2026-03-01T10:00:00Z", "account_id": "monobank:1",
             "counterparty_clean": "Сільпо", "category": "Продукти",
             "amount_minor": -190234, "currency": "UAH", "direction": "out", "comment": ""}]
    matrix = report.rows_to_matrix(rows)
    assert matrix[0] == [h for h, _ in report.COLUMNS]
    assert matrix[1][4] == "-1902.34"
    assert matrix[1][6] == "-190234"


def test_push_sheet_dry_run_builds_the_command_without_calling_gog(monkeypatch):
    seen = {}

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        class R:
            returncode = 0
            stdout = '{"spreadsheetId":"abc"}'
            stderr = ""
        return R()

    monkeypatch.setattr(report.subprocess, "run", fake_run)
    report.push_sheet([["A", "B"]], spreadsheet_id="abc", dry_run=True)
    assert seen["cmd"][:3] == ["gog", "sheets", "update"]
    assert "--dry-run" in seen["cmd"]
    assert "A|B" in seen["cmd"]


def test_a_created_sheet_is_filled_in_the_same_call(monkeypatch):
    """`--create` без наступного update — це порожня таблиця з правильною назвою."""
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        class R:
            returncode = 0
            stdout = '{"spreadsheetId":"NEW123"}'
            stderr = ""
        return R()

    monkeypatch.setattr(report.subprocess, "run", fake_run)
    out = report.push_sheet([["A", "B"]], title="Фінанси — березень")
    assert seen[0][:3] == ["gog", "sheets", "create"]
    assert seen[1][:4] == ["gog", "sheets", "update", "NEW123"]
    assert out["spreadsheetId"] == "NEW123"


def test_dry_run_does_not_create_a_real_spreadsheet(monkeypatch):
    """Репетиція, яка щоразу лишає в Drive клієнта нову порожню таблицю, — не репетиція.
    Перевірено живим gog: без цього прапорця `--create … --dry-run` створює справжній файл."""
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        class R:
            returncode = 0
            stdout = '{"dry_run": true}'      # gog --dry-run не повертає spreadsheetId
            stderr = ""
        return R()

    monkeypatch.setattr(report.subprocess, "run", fake_run)
    out = report.push_sheet([["A", "B"]], title="Фінанси — тест", dry_run=True)
    assert seen[0][:3] == ["gog", "sheets", "create"] and "--dry-run" in seen[0]
    assert "--dry-run" in seen[1]
    assert out["spreadsheetId"] == "DRY-RUN"


def test_a_cell_with_both_separators_survives_as_one_cell():
    """Типова ситуація з виписки: «ФОП Іваненко, м. Львів | договір 12»."""
    cell = report.sanitize_cell("ФОП Іваненко, м. Львів | договір 12")
    assert "," not in cell and "|" not in cell
    assert report.matrix_to_gog_values([[cell, "1"]]).count(",") == 0
