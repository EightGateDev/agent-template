"""Імпорт: превʼю не пише, коміт пише те саме, повтор не подвоює обіг."""
import json

import pytest

from ledgerlib import db, importer, writes
from ledgerlib.errors import LedgerError

CLIENTBANK = (
    "ndoc;dt;acccli;namecli;okpocor;acccor;namecor;dk;summa;nazn;val\n"
    "17;01.03.2026;UA111;ФОП Іваненко;12345678;UA999;ТОВ Ромашка;1;5000,00;Оплата;UAH\n"
    "18;02.03.2026;UA111;ФОП Іваненко;87654321;UA888;ТОВ Лютик;0;1200,50;Оренда;UAH\n"
)


@pytest.fixture
def book(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))         # staging lands under tmp
    monkeypatch.setenv("AGENT_TIMEZONE", "Europe/Kyiv")
    return db.open_ledger(str(tmp_path / "l.db"))


@pytest.fixture
def statement(tmp_path):
    f = tmp_path / "vypyska_03.csv"
    f.write_text(CLIENTBANK, encoding="utf-8")
    return f


def test_preview_writes_nothing_to_tx(book, statement):
    out = importer.preview(book, statement)
    assert out["parsed"] == 2 and out["new"] == 2 and out["duplicates"] == 0
    assert book.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 0
    assert book.execute("SELECT status FROM import_batches").fetchone()[0] == "preview"


def test_preview_sample_is_what_the_agent_shows_the_client(book, statement):
    out = importer.preview(book, statement)
    assert out["period"] == {"from": "2026-03-01", "to": "2026-03-02"}
    assert len(out["sample"]) == 2
    assert out["by_month"] == [{"month": "2026-03", "count": 2,
                                "in_minor": 500000, "out_minor": -120050}]


def test_commit_writes_exactly_the_staged_rows(book, statement):
    out = importer.preview(book, statement)
    res = importer.commit(book, out["batch_id"])
    assert res["inserted"] == 2 and res["skipped_duplicates"] == 0
    assert book.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 2
    assert book.execute("SELECT status FROM import_batches").fetchone()[0] == "committed"


def test_reimporting_the_same_file_does_not_change_turnover(book, statement):
    importer.commit(book, importer.preview(book, statement)["batch_id"])
    before = book.execute("SELECT SUM(amount_minor) FROM tx").fetchone()[0]
    second = importer.preview(book, statement)
    assert second["new"] == 0 and second["duplicates"] == 2
    importer.commit(book, second["batch_id"])
    assert book.execute("SELECT SUM(amount_minor) FROM tx").fetchone()[0] == before
    assert book.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 2


def test_commit_recounts_duplicates_because_the_worker_may_have_raced(book, statement):
    """The sync worker can insert between preview and confirmation. Reporting the
    preview's numbers as if nothing moved would be a small, quiet lie."""
    out = importer.preview(book, statement)
    importer.commit(book, importer.preview(book, statement)["batch_id"])   # someone else got there
    res = importer.commit(book, out["batch_id"])
    assert res["inserted"] == 0 and res["skipped_duplicates"] == 2
    assert res["changed_since_preview"] == 2


def test_undo_removes_exactly_that_batch(book, statement):
    batch = importer.preview(book, statement)["batch_id"]
    importer.commit(book, batch)
    assert importer.undo(book, batch)["removed"] == 2
    assert book.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 0


def test_undo_leaves_a_second_batch_alone(book, statement, tmp_path):
    """`import_batch` is per-row, so an undo must not touch a month imported earlier."""
    other = tmp_path / "vypyska_04.csv"
    other.write_text(CLIENTBANK.replace("01.03.2026", "01.04.2026")
                     .replace("02.03.2026", "02.04.2026"), encoding="utf-8")
    first = importer.preview(book, statement)["batch_id"]
    importer.commit(book, first)
    second = importer.preview(book, other)["batch_id"]
    importer.commit(book, second)
    assert importer.undo(book, second)["removed"] == 2
    assert book.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 2


def test_committing_twice_is_refused(book, statement):
    batch = importer.preview(book, statement)["batch_id"]
    importer.commit(book, batch)
    with pytest.raises(LedgerError) as ei:
        importer.commit(book, batch)
    assert ei.value.code == "BATCH_NOT_FOUND"


def test_a_checksum_mismatch_blocks_the_commit(book, statement, monkeypatch):
    """Refusing beats importing: 'мої 143 рядки дають 741 230, а у виписці 745 100'
    is a true sentence the agent can say."""
    real = importer.run_parser

    def bent(path, profile, tz):
        payload = real(path, profile, tz)
        payload["checksum"] = {"stated_total_minor": -999999,
                               "parsed_total_minor": 379950, "match": False}
        return payload

    monkeypatch.setattr(importer, "run_parser", bent)
    out = importer.preview(book, statement)
    assert out["checksum"]["match"] is False
    with pytest.raises(LedgerError) as ei:
        importer.commit(book, out["batch_id"])
    assert ei.value.code == "CHECKSUM_MISMATCH"
    assert book.execute("SELECT COUNT(*) FROM tx").fetchone()[0] == 0
    assert book.execute("SELECT status FROM import_batches").fetchone()[0] == "failed"


def test_account_is_created_from_the_hint(book, statement):
    importer.commit(book, importer.preview(book, statement)["batch_id"])
    acc = book.execute("SELECT id, owner_scope, iban FROM accounts").fetchone()
    assert acc["id"].startswith("import:") and acc["iban"] == "UA111"


def test_explicit_account_wins_over_the_hint(book, statement):
    writes.upsert_account(book, {"id": "privatbank:UA111", "source": "privatbank",
                                 "external_id": "UA111", "owner_scope": "fop",
                                 "title": "ФОП Приват", "currency": "UAH", "iban": "UA111"})
    out = importer.preview(book, statement, account_id="privatbank:UA111")
    importer.commit(book, out["batch_id"])
    assert book.execute("SELECT DISTINCT account_id FROM tx").fetchone()[0] == "privatbank:UA111"


def test_unknown_account_is_a_named_error(book, statement):
    with pytest.raises(LedgerError) as ei:
        importer.preview(book, statement, account_id="monobank:nope")
    assert ei.value.code == "ACCOUNT_NOT_FOUND"


def test_rows_get_their_base_amount_at_import_time(book, statement):
    importer.commit(book, importer.preview(book, statement)["batch_id"])
    row = book.execute("SELECT amount_base_minor, fx_source FROM tx LIMIT 1").fetchone()
    assert row[0] == 500000 and row[1] == "same"       # UAH book, UAH statement


def test_every_money_cell_written_by_an_import_is_an_integer(book, statement):
    """A float in amount_minor survives sqlite's typeof CHECK only until someone sums
    it; the parser hands over JSON numbers, so this is the boundary that has to hold."""
    importer.commit(book, importer.preview(book, statement)["batch_id"])
    bad = book.execute(
        "SELECT COUNT(*) FROM tx WHERE typeof(amount_minor) <> 'integer'"
        " OR (amount_base_minor IS NOT NULL AND typeof(amount_base_minor) <> 'integer')"
    ).fetchone()[0]
    assert bad == 0


def test_staging_file_holds_the_rows_the_client_saw(book, statement):
    out = importer.preview(book, statement)
    staged = importer.staging_dir() / f"{out['batch_id']}.json"
    data = json.loads(staged.read_text(encoding="utf-8"))
    assert len(data["rows"]) == 2 and data["file_sha256"] == out["file_sha256"]


def test_commit_ignores_the_file_and_uses_the_staged_rows(book, statement):
    """Re-parsing at commit time would let a file edited (or replaced) between the
    preview and the client's «так» silently change what was confirmed."""
    out = importer.preview(book, statement)
    statement.write_text("ndoc;dt;summa\n99;09.09.2026;1,00\n", encoding="utf-8")
    res = importer.commit(book, out["batch_id"])
    assert res["inserted"] == 2
    assert book.execute("SELECT SUM(amount_minor) FROM tx").fetchone()[0] == 500000 - 120050


def test_sweep_removes_expired_staging(book, statement, monkeypatch):
    out = importer.preview(book, statement)
    staged = importer.staging_dir() / f"{out['batch_id']}.json"
    import os
    import time
    old = time.time() - (importer.STAGING_TTL_DAYS + 1) * 86400
    os.utime(staged, (old, old))
    assert importer.sweep_staging() == 1
    assert not staged.exists()


def test_parser_failure_surfaces_its_own_error_code(book, tmp_path):
    junk = tmp_path / "todo.csv"
    junk.write_text("task,done\nbuy milk,no\n", encoding="utf-8")
    with pytest.raises(LedgerError) as ei:
        importer.preview(book, junk)
    assert ei.value.code == "UNKNOWN_FORMAT"


# ------------------------------------------------------------------ the CLI surface

LEDGER = __import__("pathlib").Path(__file__).resolve().parents[1] / "ledger.py"


def _cli(tmp_path, *args, expect=0):
    import os
    import subprocess
    import sys
    env = {**os.environ, "AGENT_DIR": str(tmp_path), "AGENT_TIMEZONE": "Europe/Kyiv"}
    proc = subprocess.run([sys.executable, str(LEDGER), "import", *args,
                           "--db", str(tmp_path / "cli.db"), "--json"],
                          capture_output=True, text=True, encoding="utf-8", env=env)
    assert proc.returncode == expect, proc.stderr or proc.stdout
    return json.loads(proc.stdout)


def test_cli_import_previews_without_writing(tmp_path, statement):
    out = _cli(tmp_path, str(statement))
    assert out["ok"] is True and out["command"] == "import"
    assert out["data"]["new"] == 2 and out["data"]["committed"] is False


def test_cli_import_commit_batch_then_undo(tmp_path, statement):
    batch = _cli(tmp_path, str(statement))["data"]["batch_id"]
    assert _cli(tmp_path, "--commit-batch", batch)["data"]["inserted"] == 2
    assert _cli(tmp_path, "--undo-batch", batch)["data"]["removed"] == 2


def test_cli_import_with_no_arguments_is_an_envelope_not_an_argparse_exit(tmp_path):
    """argparse's exit 2 prints usage to stderr, which the agent never sees. BAD_ARGS
    comes back inside the envelope with a sentence it can relay."""
    out = _cli(tmp_path, expect=3)
    assert out["ok"] is False and out["error"]["code"] == "BAD_ARGS"


def test_cli_import_prints_a_human_table_without_json(tmp_path, statement):
    import os
    import subprocess
    import sys
    env = {**os.environ, "AGENT_DIR": str(tmp_path), "AGENT_TIMEZONE": "Europe/Kyiv"}
    proc = subprocess.run([sys.executable, str(LEDGER), "import", str(statement),
                           "--db", str(tmp_path / "human.db")],
                          capture_output=True, text=True, encoding="utf-8", env=env)
    assert proc.returncode == 0, proc.stderr
    assert not proc.stdout.startswith("{")
    assert "дублів" in proc.stdout
