"""fin_docs — нумерація. Один номер = один документ, назавжди."""
import sqlite3

import pytest

import doc


def _conn(tmp_path):
    return doc.connect(str(tmp_path / "ledger.db"))


def test_numbers_run_sequentially_within_a_year(tmp_path):
    c = _conn(tmp_path)
    a = doc.issue_number(c, "invoice", "", 2026, client_name="A", total_minor=1000)
    b = doc.issue_number(c, "invoice", "", 2026, client_name="B", total_minor=2000)
    assert (a, b) == (1, 2)


def test_numbering_restarts_each_year_and_is_per_series(tmp_path):
    c = _conn(tmp_path)
    doc.issue_number(c, "invoice", "", 2026, client_name="A", total_minor=1)
    assert doc.issue_number(c, "invoice", "", 2027, client_name="A", total_minor=1) == 1
    assert doc.issue_number(c, "invoice", "EU", 2026, client_name="A", total_minor=1) == 1
    assert doc.issue_number(c, "act", "", 2026, client_name="A", total_minor=1) == 1


def test_a_cancelled_document_never_frees_its_number(tmp_path):
    """Перенумерація — це шлях до двох різних PDF з одним номером у пошті клієнта."""
    c = _conn(tmp_path)
    first = doc.issue_number(c, "invoice", "", 2026, client_name="A", total_minor=1000)
    doc.cancel(c, "invoice", "", 2026, first)
    assert doc.issue_number(c, "invoice", "", 2026, client_name="B", total_minor=2000) == 2


def test_two_sessions_cannot_take_the_same_number(tmp_path):
    """Номер видається під BEGIN IMMEDIATE — другий турн чекає або падає, але не дублює."""
    db = str(tmp_path / "ledger.db")
    holder, other = doc.connect(db), doc.connect(db)
    other.execute("PRAGMA busy_timeout = 100")
    holder.execute("BEGIN IMMEDIATE")
    with pytest.raises(sqlite3.OperationalError):
        doc.issue_number(other, "invoice", "", 2026, client_name="X", total_minor=1)
    holder.execute("ROLLBACK")
    assert doc.issue_number(other, "invoice", "", 2026, client_name="X", total_minor=1) == 1


def test_duplicate_number_is_rejected_by_the_schema(tmp_path):
    c = _conn(tmp_path)
    doc.issue_number(c, "invoice", "", 2026, client_name="A", total_minor=1)
    with pytest.raises(sqlite3.IntegrityError):
        c.execute("INSERT INTO documents(kind,series,year,number,issued_at,client_name,"
                  "total_minor,currency,status) VALUES('invoice','',2026,1,'2026-07-29','B',1,"
                  "'UAH','issued')")


def test_money_parsing_never_goes_through_float(tmp_path):
    assert doc.parse_money("1 500,00") == 150000
    assert doc.parse_money("1500.5") == 150050
    assert doc.parse_money("0,01") == 1
    assert doc.parse_money(1500) == 150000
