"""fin_tax — CLI і те, що План 3 перевіряв вручну.

Кроки «перевір на порожньому сховищі» і «прогони з --json» у плані описані як ручні команди.
Тут вони тестами: саме на них ламався попередній скіл (глобальні прапорці після підкоманди
argparse віддає підпарсеру, і `rates --json` виходив із кодом 2).
"""
import ast
import subprocess
import sys
from pathlib import Path

import tax
from test_tax_rates import BASE_2026

SKILL = Path(__file__).resolve().parent
TAX_PY = SKILL / "tax.py"


def run(*args, db=None):
    """tax.py у власному процесі, з LEDGER_DB на тимчасовому файлі — ніколи не в HOME."""
    env = {"PATH": "", "LEDGER_DB": str(db) if db else "", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, str(TAX_PY), *args], capture_output=True,
                          text=True, encoding="utf-8", env=env, cwd=str(SKILL))


def _seeded(tmp_path):
    db = tmp_path / "ledger.db"
    conn = tax.connect(str(db))
    for key, value in BASE_2026.items():
        tax.set_rate(conn, 2026, key, value, "https://example.org/law", fetched_at="2026-07-29")
    conn.close()
    return db


# ── відмова замість вигаданого числа ─────────────────────────────────────────

def test_calc_on_an_empty_store_exits_3_and_prints_no_number(tmp_path):
    """§6.3 у виконуваній формі: жодного числа у stdout, а у stderr — готові команди."""
    result = run("calc", "--year", "2026", "--group", "3", "--income-minor", "100000",
                 db=tmp_path / "empty.db")
    assert result.returncode == 3
    assert result.stdout.strip() == ""
    assert "Немає актуальних значень" in result.stderr
    assert "tax.py set --year 2026 --key mzp_minor" in result.stderr


def test_rates_on_an_empty_store_reports_missing_not_zero(tmp_path):
    result = run("rates", "--year", "2026", "--json", db=tmp_path / "empty.db")
    assert result.returncode == 0
    report = __import__("json").loads(result.stdout)
    assert report["mzp_minor"] == {"value": None, "status": "missing", "fetched_at": None,
                                   "source_url": None, "method": None}
    assert "limit_g3_minor" not in report      # нема входів — нема виведеного значення


# ── глобальні прапорці ───────────────────────────────────────────────────────

def test_the_global_flags_are_accepted_after_the_subcommand(tmp_path):
    db = _seeded(tmp_path)
    after = run("calc", "--year", "2026", "--group", "3", "--income-minor", "12000000",
                "--json", db=db)
    before = run("--json", "calc", "--year", "2026", "--group", "3",
                 "--income-minor", "12000000", db=db)
    assert after.returncode == 0, after.stderr
    assert before.returncode == 0, before.stderr
    assert "\n" not in after.stdout.strip()    # --json => один рядок
    assert after.stdout == before.stdout


def test_the_db_flag_after_the_subcommand_is_not_ignored(tmp_path):
    """Спільний батьківський парсер із реальним default затирав би --db на корені."""
    db = _seeded(tmp_path)
    decoy = tmp_path / "decoy.db"
    result = run("rates", "--year", "2026", "--db", str(db), "--json", db=decoy)
    assert result.returncode == 0, result.stderr
    assert __import__("json").loads(result.stdout)["mzp_minor"]["value"] == 864700
    assert not decoy.exists()


# ── суми в нагадуваннях ──────────────────────────────────────────────────────

def test_the_monthly_reminder_states_ep_plus_vz_and_not_esv():
    """ЄСВ квартальний і має власну задачу — у місячній сумі його бути не може."""
    row = [r for r in tax.deadlines(2026, 2) if r["kind"] == "ep_vz_monthly"][0]
    assert tax.reminder_amount(BASE_2026, row, 2) == 259_410     # 1 729,40 + 864,70


def test_the_local_council_rate_reaches_the_monthly_reminder():
    row = [r for r in tax.deadlines(2026, 2) if r["kind"] == "ep_vz_monthly"][0]
    assert tax.reminder_amount(BASE_2026, row, 2, ep_override_minor=100_000) == 186_470


def test_a_group3_declaration_carries_no_invented_amount():
    row = [r for r in tax.deadlines(2026, 3) if r["kind"] == "declaration_ep"][0]
    assert tax.reminder_amount(BASE_2026, row, 3) is None


def test_the_human_amount_never_goes_through_a_float():
    assert tax._uah(570_702) == "5 707.02"
    assert tax._uah(1_009_104_900) == "10 091 049.00"
    assert tax._uah(1) == "0.01"


# ── аудит ────────────────────────────────────────────────────────────────────

def test_the_skill_is_pure_stdlib():
    """Книга і податки мусять відповідати навіть зі зламаним .venv агента."""
    tree = ast.parse(TAX_PY.read_text(encoding="utf-8"))
    modules = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            modules.add(node.module.split(".")[0])
    assert modules <= set(sys.stdlib_module_names), modules - set(sys.stdlib_module_names)


def test_money_never_leaves_the_box_only_comes_in():
    """Read-only на гроші: до податкових джерел ходимо GET-ом і без тіла запиту.

    `urlopen(url, body)` бере `data` ДРУГИМ ПОЗИЦІЙНИМ аргументом і мовчки стає POST-ом —
    тому перевіряються і kwargs, і кількість позиційних (пор. skills/_shared/no_write_guard.py).
    """
    source = TAX_PY.read_text(encoding="utf-8")
    tree = ast.parse(source)
    fetch = next(n for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef) and n.name == "_fetch")
    for call in ast.walk(fetch):
        if not isinstance(call, ast.Call):
            continue
        assert "data" not in {kw.arg for kw in call.keywords}
        if getattr(call.func, "attr", "") == "urlopen":
            assert len(call.args) <= 1, "другий позиційний аргумент urlopen — це тіло POST"
    for verb in ('"POST"', '"DELETE"', '"PATCH"'):
        assert verb not in source, f"{verb} у скілі, який лише читає гроші"
