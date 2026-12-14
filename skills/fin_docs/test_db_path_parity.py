"""fin_docs, fin_tax і сама книга мусять знайти ОДИН і той самий файл.

Правило шляху живе в чотирьох місцях (ledgerlib/db.py, fin_docs/doc.py, fin_tax/tax.py і
systemd-юніт із Environment=HOME). Розходження не падає — воно тихо дає ДВІ книги: воркер
наповнює одну, документи нумеруються з другої. Цей тест тримає копії в лок-степі.
"""
import importlib.util
import sys
from pathlib import Path

import pytest

import doc

SKILLS = Path(__file__).resolve().parents[1]
# ledgerlib/db.py does `from ledgerlib.errors import ...`, so the BOOK's root has to be on the
# path before it is executed. Deliberately only in the test: fin_docs itself must not import
# ledgerlib — it talks to the book through SQL and the CLI, and that separation is the reason
# a broken venv cannot take the ledger down with it.
sys.path.insert(0, str(SKILLS / "ledger"))


def _ledger_db():
    path = SKILLS / "ledger" / "ledgerlib" / "db.py"
    if not path.exists():                      # pragma: no cover — ledger is installed alongside
        pytest.skip(f"книги немає на диску: {path}")
    spec = importlib.util.spec_from_file_location("_ledgerlib_db", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_fin_docs_matches_the_ledger(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path / "opt" / "agent"))
    monkeypatch.setenv("HOME", str(tmp_path / "home" / "fin_agent"))
    monkeypatch.delenv("LEDGER_DB", raising=False)
    expected = tmp_path / "opt" / "agent" / ".config" / "ledger" / "ledger.db"
    assert doc.db_path() == _ledger_db().db_path() == expected


def test_the_env_override_wins_in_both(tmp_path, monkeypatch):
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "explicit.db"))
    assert doc.db_path() == _ledger_db().db_path() == tmp_path / "explicit.db"


def test_the_explicit_path_still_wins_over_everything(tmp_path, monkeypatch):
    monkeypatch.setenv("LEDGER_DB", str(tmp_path / "env.db"))
    assert doc.db_path(str(tmp_path / "cli.db")) == tmp_path / "cli.db"


def test_home_is_used_only_when_agent_dir_is_absent(tmp_path, monkeypatch):
    """AGENT_DIR не задано — обидві реалізації однаково падають назад на HOME.

    На Linux це /opt/<agent> проти /home/<user>; на Windows Path.home() читає
    USERPROFILE, тому тест звіряє дві реалізації одна з одною, а не з літералом.
    """
    monkeypatch.delenv("AGENT_DIR", raising=False)
    monkeypatch.delenv("LEDGER_DB", raising=False)
    assert doc.db_path() == _ledger_db().db_path()
    assert doc.agent_home() == _ledger_db().ledger_home() == Path.home()
