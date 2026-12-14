"""Скіл у роботі: `balance` і `statement` мусять поводитись так
само після рефакторингів. Тут це перевіряється автоматично,
бо «я подивився на --help» не переживає наступного рефакторингу."""
import sys

import pytest

import monobank_client as mc

INFO = {"name": "Іван", "accounts": [
    {"id": "acc1", "balance": 1234567, "creditLimit": 0, "type": "black",
     "currencyCode": 980, "maskedPan": ["444444******4444"], "iban": "UA111"}], "jars": []}

TXNS = [{"id": "t1", "time": 1_772_000_000, "description": "SILPO", "amount": -24900,
         "currencyCode": 980, "hold": False},
        {"id": "t2", "time": 1_772_100_000, "description": "Зарплата", "amount": 5000000,
         "currencyCode": 980, "hold": False}]


def _main(monkeypatch, argv):
    monkeypatch.setattr(sys, "argv", ["monobank_client.py"] + argv)
    mc.main()


def test_balance_prints_the_same_table(monkeypatch, capsys):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: INFO)
    _main(monkeypatch, ["balance"])
    out = capsys.readouterr().out
    assert out.startswith("Monobank — Іван")
    assert "Рахунки:" in out and "Чорна •4444" in out and "id=acc1" in out


def test_statement_keeps_its_header_and_totals(monkeypatch, capsys):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: INFO)
    monkeypatch.setattr(mc, "statement", lambda *a, **k: TXNS)
    _main(monkeypatch, ["statement", "--days", "30"])
    out = capsys.readouterr().out
    assert "Виписка (30 дн.), рахунок acc1  (2 операцій)" in out
    assert "Надходження: +50,000.00 ₴" in out
    assert "Витрати:     -249.00 ₴" in out
    assert "── Операції ──" in out


def test_statement_still_clamps_days_to_31(monkeypatch, capsys):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: INFO)
    monkeypatch.setattr(mc, "statement", lambda *a, **k: [])
    _main(monkeypatch, ["statement", "--days", "45"])
    cap = capsys.readouterr()
    assert "обмежую до 31" in cap.err
    assert "Виписка (31 дн.)" in cap.out


def test_json_flag_still_comes_before_the_command(monkeypatch, capsys):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: INFO)
    _main(monkeypatch, ["--json", "balance"])
    assert capsys.readouterr().out.startswith('{"name": "Іван"')


def test_statement_accepts_the_new_from_and_to(monkeypatch, capsys):
    seen = {}

    def fake(token, account, frm, to=None):
        seen["window"] = (frm, to)
        return []

    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: INFO)
    monkeypatch.setattr(mc, "statement", fake)
    _main(monkeypatch, ["statement", "--from", "2026-03-01", "--to", "2026-03-05"])
    frm, to = seen["window"]
    assert to - frm == 5 * 86_400 - 1
    assert "Виписка (2026-03-01 — 2026-03-05)" in capsys.readouterr().out


def test_a_window_wider_than_the_api_allows_is_clamped(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: INFO)
    monkeypatch.setattr(mc, "statement",
                        lambda t, a, frm, to=None: seen.update(w=(frm, to)) or [])
    _main(monkeypatch, ["statement", "--from", "2025-01-01", "--to", "2026-01-01"])
    frm, to = seen["w"]
    assert to - frm == mc.MAX_WINDOW_SEC
    assert "обмежую вікно" in capsys.readouterr().err


def test_a_full_page_is_reported_as_incomplete(monkeypatch, capsys):
    """The printed path stays one call (61 s of sleep inside an agent turn reads as a
    hang) — so it has to SAY the number is partial instead of printing wrong totals."""
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: INFO)
    monkeypatch.setattr(mc, "statement", lambda *a, **k: [dict(TXNS[0], id=f"x{i}")
                                                         for i in range(500)])
    _main(monkeypatch, ["statement"])
    assert "НЕ вся виписка" in capsys.readouterr().err


def test_sync_is_a_subcommand(monkeypatch):
    called = {}
    monkeypatch.setattr(mc, "cmd_sync", lambda days, acc, js: called.update(
        days=days, acc=acc, js=js))
    _main(monkeypatch, ["sync", "--days", "7"])
    assert called == {"days": 7, "acc": None, "js": False}


def test_a_dead_token_keeps_its_exit_code_and_stderr(monkeypatch, capsys):
    """The CLI used to print this line and exit 2 from inside _api_get. It now raises
    and main() prints it — the client must not be able to tell the difference."""
    msg = "Monobank: токен недійсний або без доступу (403)."

    def boom(tok):
        raise mc.MonobankError("TOKEN_INVALID", msg, exit_code=2)

    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", boom)
    with pytest.raises(SystemExit) as ei:
        _main(monkeypatch, ["balance"])
    assert ei.value.code == 2
    assert capsys.readouterr().err.strip() == msg


def test_a_missing_token_keeps_its_message_and_exit_1(monkeypatch, capsys):
    monkeypatch.delenv("MONOBANK_TOKEN", raising=False)
    monkeypatch.setattr(mc.Path, "home", staticmethod(lambda: mc.Path("/nonexistent-home")))
    with pytest.raises(SystemExit) as ei:
        _main(monkeypatch, ["balance"])
    assert ei.value.code == 1
    err = capsys.readouterr().err
    assert err.startswith("ERROR: MONOBANK_TOKEN not set.")
    assert "https://api.monobank.ua/" in err


def test_printed_row_uses_local_time_and_the_account_currency(monkeypatch, capsys):
    """Рядок «14:45  -5 403,70 $» для покупки на 5 403,70 ₴ — користувач не впізнає свою транзакцію.

    Обидва поля були чужі: час рендерився в UTC, а гривнева `amount` підписувалась
    `currencyCode`, який у рядку виписки називає валюту ОПЕРАЦІЇ. Сума операції варта
    показу — але окремо, біля свого ж числа.
    """
    monkeypatch.setenv("AGENT_TIMEZONE", "Europe/Kyiv")
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: INFO)
    monkeypatch.setattr(mc, "statement", lambda *a, **k: [
        {"id": "t1", "time": 1_783_981_800, "description": "Claude", "amount": -540370,
         "operationAmount": -12000, "currencyCode": 840, "hold": False}])
    _main(monkeypatch, ["statement", "--days", "30"])
    out = capsys.readouterr().out
    assert "-5,403.70 ₴" in out, "гривневу суму підписано чужою валютою"
    assert "-5,403.70 $" not in out
    assert "(-120.00 $)" in out, "валютна сума операції має бути видима — окремо"
    # 2026-07-13T22:30:00Z → 14 липня 01:30 за Києвом: у UTC це ще ВЧОРА
    assert "07-14 01:30" in out, "час рендериться не в таймзоні агента"
    assert "07-13 22:30" not in out
