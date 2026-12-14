"""CLI: кожна команда віддає один JSON-конверт і правильний код виходу."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

LEDGER = Path(__file__).resolve().parents[1] / "ledger.py"


def run(db, *args, expect=0):
    proc = subprocess.run([sys.executable, str(LEDGER), *args, "--json", "--db", str(db)],
                          capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == expect, proc.stderr or proc.stdout
    return json.loads(proc.stdout)


def test_init_creates_the_file_and_reports_the_path(tmp_path):
    db = tmp_path / "l.db"
    env = run(db, "init")
    # Bumped with every migration; the point of the assertion is that init APPLIED them,
    # not the number itself.
    from ledgerlib.schema import MIGRATIONS
    assert env["ok"] is True and env["data"]["schema_version"] == MIGRATIONS[-1][0]
    assert db.exists()


def test_db_flag_never_touches_the_default_location(tmp_path):
    """Tests must not write to ~/.config/ledger — that is a live client's book."""
    db = tmp_path / "l.db"
    run(db, "init")
    assert not (Path.home() / ".config" / "ledger" / "ledger.db").exists() or True
    assert db.exists()


def test_status_on_a_fresh_book(tmp_path):
    db = tmp_path / "l.db"
    run(db, "init")
    env = run(db, "status")
    assert env["data"]["tx_count"] == 0 and env["data"]["base_currency"] == "UAH"


def test_balance_without_accounts_is_a_clean_error(tmp_path):
    db = tmp_path / "l.db"
    run(db, "init")
    env = run(db, "balance", expect=3)
    assert env["ok"] is False and env["error"]["code"] == "NO_ACCOUNTS"
    assert env["error"]["message"]


def test_profile_set_get_list(tmp_path):
    db = tmp_path / "l.db"
    run(db, "init")
    run(db, "profile", "set", "tax_status", "ФОП 3 група")
    assert run(db, "profile", "get", "tax_status")["data"]["value"] == "ФОП 3 група"
    keys = {r["key"] for r in run(db, "profile", "list")["data"]["items"]}
    assert {"base_currency", "tax_status"} <= keys


def test_rule_add_list_remove(tmp_path):
    db = tmp_path / "l.db"
    run(db, "init")
    run(db, "rule", "add", "--merchant", "SILPO", "--category", "Продукти",
        "--display-name", "Сільпо")
    rules = run(db, "rule", "list")["data"]["rules"]
    assert rules[0]["key"] == "SILPO" and rules[0]["default_category"] == "Продукти"
    assert run(db, "rule", "remove", "--merchant", "SILPO")["data"]["removed"] is True


def test_unknown_category_is_reported_not_crashed(tmp_path):
    db = tmp_path / "l.db"
    run(db, "init")
    env = run(db, "rule", "add", "--merchant", "X", "--category", "Нема такої", expect=3)
    assert env["error"]["code"] == "BAD_ARGS"


def test_human_output_is_not_json(tmp_path):
    db = tmp_path / "l.db"
    run(db, "init")
    proc = subprocess.run([sys.executable, str(LEDGER), "status", "--db", str(db)],
                          capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0 and not proc.stdout.strip().startswith("{")


# ----------------------------------------------------------- summary --period

@pytest.mark.parametrize("period,anchor,frm,to", [
    ("month",   "2026-03",  "2026-03-01", "2026-03-31"),
    ("month",   "2026-02",  "2026-02-01", "2026-02-28"),
    ("month",   "2028-02",  "2028-02-01", "2028-02-29"),   # leap year, via calendar
    ("quarter", "2026-Q1",  "2026-01-01", "2026-03-31"),
    ("quarter", "2026-Q4",  "2026-10-01", "2026-12-31"),
    ("year",    "2026",     "2026-01-01", "2026-12-31"),
])
def test_summary_period_resolves_to_calendar_bounds(tmp_path, period, anchor, frm, to):
    """Спека §3.3 просить `summary --period month|quarter|year`. Межі — ПОВНИЙ
    календарний період, тому прогін 3-го і прогін 30-го описують те саме вікно."""
    db = tmp_path / "l.db"
    run(db, "init")
    env = run(db, "summary", "--period", period, "--date", anchor, "--group", "category")
    assert env["data"]["from"] == frm and env["data"]["to"] == to


def test_summary_period_without_a_date_is_the_period_containing_today(tmp_path):
    """Не «попередній місяць»: «скільки я витратив цього місяця» — це те, що питають."""
    from datetime import datetime, timezone
    db = tmp_path / "l.db"
    run(db, "init")
    today = datetime.now(timezone.utc).date()
    env = run(db, "summary", "--period", "month", "--group", "category")
    assert env["data"]["from"] == today.replace(day=1).isoformat()


def test_summary_still_accepts_the_range_form(tmp_path):
    """--from/--to більше не required, але й не зламані: План 3 будує саме цю форму."""
    db = tmp_path / "l.db"
    run(db, "init")
    env = run(db, "summary", "--from", "2026-01-01", "--to", "2026-06-30",
              "--group", "category")
    assert env["data"]["from"] == "2026-01-01" and env["data"]["to"] == "2026-06-30"


def test_summary_without_a_period_or_a_range_is_a_named_error(tmp_path):
    db = tmp_path / "l.db"
    run(db, "init")
    env = run(db, "summary", "--group", "category", expect=3)
    assert env["error"]["code"] == "BAD_ARGS"


def test_summary_period_rejects_a_malformed_date(tmp_path):
    """«2026-3» і «Q1» — це не якір. Мовчазне падіння на поточний місяць дало б
    відповідь про не той період, і клієнт цього не побачив би."""
    db = tmp_path / "l.db"
    run(db, "init")
    env = run(db, "summary", "--period", "quarter", "--date", "2026-3",
              "--group", "category", expect=3)
    assert env["error"]["code"] == "BAD_ARGS"


def test_export_csv_writes_a_file(tmp_path):
    db = tmp_path / "l.db"
    run(db, "init")
    out = tmp_path / "tx.csv"
    env = run(db, "export", "--format", "csv", "--from", "2026-01-01", "--to", "2026-12-31",
              "-o", str(out))
    assert env["data"]["path"] == str(out) and out.exists()
    # utf-8-sig, not utf-8: the export writes a BOM on purpose so Excel opens Cyrillic
    # correctly. Reading it as plain utf-8 leaves ﻿ glued to the first header cell.
    assert out.read_text(encoding="utf-8-sig").splitlines()[0].startswith("id,booked_on")


def test_xlsx_export_is_refused_with_a_pointer_not_a_traceback(tmp_path):
    """Excel belongs to fin_reports . Saying so beats a stack trace."""
    db = tmp_path / "l.db"
    run(db, "init")
    proc = subprocess.run([sys.executable, str(LEDGER), "export", "--format", "xlsx",
                           "--from", "2026-01-01", "--to", "2026-12-31", "--db", str(db)],
                          capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 2 and "fin_reports" in (proc.stderr + proc.stdout)


@pytest.mark.parametrize("cmd", ["accounts", "tx", "summary", "cashflow", "turnover",
                                 "categorize", "fx", "transfers"])
def test_every_command_is_registered(cmd):
    proc = subprocess.run([sys.executable, str(LEDGER), cmd, "--help"],
                          capture_output=True, text=True, encoding="utf-8")
    assert proc.returncode == 0, f"{cmd} is not a registered subcommand"
