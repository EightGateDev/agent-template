"""Конверт відповіді — контракт, на який спирається промпт агента."""
import json

import pytest

from ledgerlib import render
from ledgerlib.errors import ERROR_CODES, LedgerError


def test_ok_envelope_shape():
    env = render.envelope_ok("balance", {"total_base_minor": 12345}, base_currency="UAH")
    assert env["ok"] is True
    assert env["command"] == "balance"
    assert env["base_currency"] == "UAH"
    assert env["data"] == {"total_base_minor": 12345}
    assert env["warnings"] == []
    assert env["generated_at"].endswith("Z")


def test_error_envelope_carries_a_declared_code_and_extras():
    err = LedgerError("MONOBANK_RATE_LIMIT",
                      "Monobank: 1 запит / 60 с. Наступна спроба о 12:04Z.",
                      retry_after_sec=187)
    env = render.envelope_err("sync", err)
    assert env["ok"] is False and env["command"] == "sync"
    assert env["error"] == {"code": "MONOBANK_RATE_LIMIT",
                            "message": "Monobank: 1 запит / 60 с. Наступна спроба о 12:04Z.",
                            "retry_after_sec": 187}


def test_undeclared_error_codes_are_rejected_at_construction():
    with pytest.raises(ValueError, match="undeclared"):
        LedgerError("MADE_UP_CODE", "boom")


def test_every_declared_code_is_non_empty_upper_snake():
    for code in ERROR_CODES:
        assert code and code == code.upper() and " " not in code


def test_emit_json_prints_one_line_and_returns_zero(capsys):
    rc = render.emit("balance", render.envelope_ok("balance", {"x": 1}), as_json=True)
    out = capsys.readouterr().out
    assert rc == 0
    assert len(out.strip().splitlines()) == 1
    assert json.loads(out)["ok"] is True


def test_emit_error_returns_a_nonzero_exit_code(capsys):
    env = render.envelope_err("tx", LedgerError("EMPTY_LEDGER", "Книга порожня."))
    rc = render.emit("tx", env, as_json=True)
    assert rc == 3
    assert json.loads(capsys.readouterr().out)["error"]["code"] == "EMPTY_LEDGER"


def test_human_output_shows_the_error_message_without_json(capsys):
    env = render.envelope_err("tx", LedgerError("EMPTY_LEDGER", "Книга порожня."))
    render.emit("tx", env, as_json=False)
    out = capsys.readouterr().out
    assert "Книга порожня." in out and "{" not in out


def test_render_table_balance():
    data = {"as_of": "2026-07-29T12:00:00Z", "live": True,
            "accounts": [{"account_id": "monobank:abc", "title": "Чорна", "scope": "personal",
                          "currency": "UAH", "balance": "12345.67", "stale": False,
                          "source": "live"}],
            "totals_by_currency": {"UAH": 1234567},
            "total_base_minor": 1234567, "unconverted_accounts": 0}
    out = render.render_table("balance", data)
    assert "Чорна" in out and "12345.67" in out


def test_render_table_falls_back_to_json_for_an_unknown_command():
    out = render.render_table("brand_new", {"a": 1})
    assert json.loads(out) == {"a": 1}


def test_warnings_survive_into_the_envelope():
    env = render.envelope_ok("summary", {}, warnings=["3 транзакції без курсу на дату"])
    assert env["warnings"] == ["3 транзакції без курсу на дату"]
