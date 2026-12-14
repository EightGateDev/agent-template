"""fin_docs — CLI. Кожен рядок, який SKILL.md показує агентові, мусить справді працювати.

Головне, що тут стережеться: глобальні прапорці приймаються і ДО, і ПІСЛЯ підкоманди.
SKILL.md вчить `doc.py list --year 2026 --json` та `doc.py assets show --json`, а argparse
за замовчуванням віддає все після підкоманди сабпарсеру й виходить з кодом 2. Скіл, який
падає на власному прикладі з документації, агент вважає зламаним і більше не викликає.
"""
import json
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
DOC = HERE / "doc.py"
REQUISITES = {
    "fop_full_name": "Шевченко Тарас Григорович",
    "fop_rnokpp": "1234567890",
    "fop_address": "м. Київ, вул. Хрещатик, 1",
    "fop_iban": "UA213223130000026007233566001",
    "fop_bank": "АТ КБ «ПриватБанк»",
    "fop_vat": "Без ПДВ",
}


def run(db, *args):
    return subprocess.run([sys.executable, str(DOC), *args, "--db", str(db)],
                          capture_output=True, text=True, encoding="utf-8")


@pytest.fixture
def db(tmp_path):
    import doc
    path = tmp_path / "ledger.db"
    conn = doc.connect(str(path))
    for key, value in REQUISITES.items():
        conn.execute("INSERT OR REPLACE INTO client_profile(key, value, updated_at) "
                     "VALUES(?,?,'2026-07-29')", (key, value))
    conn.close()
    return path


def test_global_flags_are_accepted_after_the_subcommand(db):
    proc = run(db, "list", "--year", "2026", "--json")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == []


def test_global_flags_are_accepted_after_a_nested_subcommand(db):
    proc = run(db, "assets", "show", "--json")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout) == {"signature": None, "stamp": None}


def test_invoice_then_act_then_list(db, tmp_path):
    out = tmp_path / "docs"
    inv = run(db, "invoice", "--client", "ТОВ «Ромашка»",
              "--items", "Розробка|посл.|1|15000,00", "--basis", "Договір № 7",
              "--out-dir", str(out), "--json")
    assert inv.returncode == 0, inv.stderr
    number = json.loads(inv.stdout)["number"]
    act = run(db, "act", "--invoice-no", str(number), "--out-dir", str(out), "--json")
    assert act.returncode == 0, act.stderr
    assert json.loads(act.stdout)["doc_ref"] == str(number)
    rows = json.loads(run(db, "list", "--json").stdout)
    assert {r["kind"] for r in rows} == {"invoice", "act"}


def test_cancel_reports_that_the_number_stays_burned(db, tmp_path):
    run(db, "invoice", "--client", "A", "--items", "X|посл.|1|100",
        "--out-dir", str(tmp_path), "--json")
    proc = run(db, "cancel", "--kind", "invoice", "--number", "1", "--year", "2026", "--json")
    assert proc.returncode == 0, proc.stderr
    assert json.loads(proc.stdout)["cancelled"] == 1
    assert json.loads(run(db, "list", "--json").stdout)[0]["status"] == "cancelled"


def test_a_missing_requisite_exits_3_with_the_exact_command(tmp_path):
    proc = run(tmp_path / "bare.db", "invoice", "--client", "A",
               "--items", "X|посл.|1|100", "--out-dir", str(tmp_path))
    assert proc.returncode == 3
    assert "ledger.py profile set fop_iban" in proc.stderr


def test_a_malformed_item_spec_is_a_message_not_a_traceback(db, tmp_path):
    proc = run(db, "invoice", "--client", "A", "--items", "тільки назва",
               "--out-dir", str(tmp_path))
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr
    assert "назва|од|кількість|ціна" in proc.stderr


def test_assets_set_without_a_path_says_which_flag_is_missing(db):
    proc = run(db, "assets", "set")
    assert proc.returncode == 2
    assert "--signature" in proc.stderr


def _skill_md_commands():
    """Every `doc.py …` line SKILL.md shows the agent, as an argv list."""
    md = (HERE / "SKILL.md").read_text(encoding="utf-8").replace("\\\n", " ")
    return [shlex.split(line.strip())[2:] for line in md.splitlines()
            if line.strip().startswith("python skills/fin_docs/doc.py")]


def test_skill_md_actually_shows_commands():
    assert len(_skill_md_commands()) >= 5, "SKILL.md перестав показувати приклади"


@pytest.mark.parametrize("argv", _skill_md_commands(), ids=lambda a: " ".join(a[:2]))
def test_every_command_in_skill_md_parses(argv):
    """SKILL.md — це промпт. Рядок звідти, який виходить із кодом 2, агент викличе
    один раз, отримає argparse-помилку і вирішить, що скіл зламаний.

    Так у план і потрапив `--send-to`: SKILL.md його вчить, а CLI отримує аж у Задачі 13
    (tg_file_out). Хто додаватиме прапорець — додає і рядок сюди, у той самий комміт.
    """
    import doc
    doc._build_parser().parse_args(argv)
