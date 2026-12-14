"""Крайні випадки: гроші не за 2 знаки, зіпсований курсор, підміна scope,
кодування відповіді, і словник кодів помилок, спільний з книгою.

Кожен тест тут стереже реальний дефект, а не гіпотезу.
"""
import ast
import email.message
import io
import sys
import urllib.error
from decimal import Decimal
from pathlib import Path

import privatbank_client as pb
import pytest

from ledgerlib import dedup as led_dedup
from ledgerlib import errors as led_errors
from ledgerlib import money as led_money

SRC = Path(pb.__file__).resolve()

TXN_JPY = {"AUT_MY_ACC": "UA777", "AUT_CNTR_NAM": "Kabushiki", "CCY": "JPY",
           "PR_PR": "r", "SUM": "5000", "REF": "1", "REFN": "0", "TRANTYPE": "C",
           "DATE_TIME_DAT_OD_TIM_P": "01.03.2026 10:00:00"}


def _accounts(currency="UAH", ext="UA111"):
    return [{"id": "privatbank:" + ext, "external_id": ext, "currency": currency,
             "owner_scope": "fop", "title": "ФОП", "source": "privatbank"}]


def _one_page(monkeypatch, rows):
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    monkeypatch.setattr(pb, "_get", lambda path, params=None: {
        "status": "SUCCESS", "type": "transactions", "exist_next_page": False,
        "transactions": rows})


# ── гроші ────────────────────────────────────────────────────────────────────────

def test_a_zero_decimal_currency_is_not_multiplied_by_a_hundred(monkeypatch):
    """`.scaleb(2)` на кожну валюту — це ¥5000, записані як ¥50 000 у книзі.
    Масштаб живе у валюті (JPY 0), інакше книга і `currencies.scale` розходяться."""
    _one_page(monkeypatch, [TXN_JPY])
    monkeypatch.setattr(pb, "accounts", lambda: _accounts("JPY", "UA777"))
    assert pb.transactions("2026-03-01", "2026-03-31")[0]["amount_minor"] == 5000


def test_our_scale_table_agrees_with_the_ledgers(monkeypatch):
    for code in ("UAH", "USD", "EUR", "GBP", "PLN", "CHF", "CZK", "JPY"):
        assert pb.scale_of(code) == led_money.DEFAULT_SCALE[code], code


def test_our_amount_parser_agrees_with_the_ledgers():
    for raw, ccy in (("5000.00", "UAH"), ("0.01", "UAH"), ("-12.34", "USD"),
                     ("1 234,56", "UAH"), ("1,234.56", "USD"), ("5000", "JPY"),
                     ("0.005", "UAH")):
        assert pb.to_minor(raw, ccy) == led_money.parse_amount(raw, pb.scale_of(ccy)), raw


def test_amounts_round_half_up_instead_of_truncating():
    """int(Decimal('0.005').scaleb(2)) == 0 — тихо загублена копійка на кожному рядку."""
    assert pb.to_minor("0.005", "UAH") == 1
    assert pb.to_minor("-0.005", "UAH") == -1


def test_an_amount_is_never_a_float():
    """float('0.1') не має точного двійкового представлення — одна копійка на рядок."""
    assert isinstance(pb.to_minor("5000.00", "UAH"), int)
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    assert not [n for n in ast.walk(tree)
                if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "float"]


def test_a_missing_balance_does_not_crash_the_account_list(monkeypatch):
    """`Decimal(str(None))` кидає InvalidOperation — рахунок без balanceOut валив
    би весь `balance`, а не один рядок."""
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    monkeypatch.setattr(pb, "_get", lambda path, params=None: {
        "status": "SUCCESS", "exist_next_page": False,
        "balances": [{"acc": "UA111", "currency": "UAH", "nameACC": "ФОП"},
                     {"acc": "UA222", "currency": "UAH", "balanceOut": None,
                      "nameACC": "ФОП 2"}]})
    accs = pb.accounts()
    assert [a["balance_minor"] for a in accs] == [0, 0]


def test_a_garbage_amount_is_a_named_error_not_a_traceback():
    with pytest.raises(pb.PrivatbankError) as ei:
        pb.to_minor("п'ять тисяч", "UAH")
    assert ei.value.code == "PARSE_FAILED"


# ── ідентичність рядка ───────────────────────────────────────────────────────────

def test_dedup_base_is_the_ledgers_own_hash(monkeypatch):
    """Конектор не має власної версії ключа: якщо книга підніме _KEY_VERSION, а тут
    лишиться зашитий 'v1', наступний синк перезаллє всю історію як нову."""
    ext = "557091731|1"
    assert pb._dedup_base("privatbank:UA111", ext) == \
        led_dedup.dedup_base_api("privatbank", "privatbank:UA111", ext)


def test_the_offline_fallback_hash_matches_ledgerlib(monkeypatch):
    """Агент без скіла ledger усе одно рахує той самий ключ — інакше після встановлення
    книги вся історія переїхала б на інші ключі й задублювалась."""
    monkeypatch.setattr(pb, "_DEDUP_FN", None)
    # sys.modules[name] = None змушує `import name` кинути ImportError — рівно те, що
    # станеться на боксі без скіла ledger.
    monkeypatch.setitem(sys.modules, "ledgerlib.dedup", None)
    got = pb._dedup_base("privatbank:UA111", "557091731|1")
    assert got == led_dedup.dedup_base_api("privatbank", "privatbank:UA111", "557091731|1")


# ── коди помилок ─────────────────────────────────────────────────────────────────

def test_every_error_code_is_declared_in_the_ledger(monkeypatch):
    """Синк-воркер розгалужується по коду: TOKEN_INVALID/AUTH_FAILED показуються
    клієнту, решта відкладається на бекоф. Вигаданий код = вічний бекоф без слова."""
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    codes = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "PrivatbankError" \
                and node.args and isinstance(node.args[0], ast.Constant):
            codes.add(node.args[0].value)
    assert codes, "у модулі не знайдено жодного PrivatbankError(...) — тест сліпий"
    assert codes <= set(led_errors.ERROR_CODES), codes - set(led_errors.ERROR_CODES)


def test_a_bad_token_is_read_from_the_body_not_the_status_code(monkeypatch):
    """Автоклієнт віддає VE014 з HTTP 400, а не 401. Гілка по коду статусу
    класифікувала б мертвий токен як загальний збій — і воркер довічно ретраїв би."""
    body = b'{"status":"ERROR","message":"VE014 INVALID_TOKEN","requestId":"x"}'
    err = urllib.error.HTTPError("https://acp.privatbank.ua/api/statements/settings",
                                 400, "Bad Request", email.message.Message(),
                                 io.BytesIO(body))
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    monkeypatch.setattr(pb, "MIN_GAP_SEC", 0)
    monkeypatch.setattr(pb.urllib.request, "urlopen",
                        lambda req, timeout=None: (_ for _ in ()).throw(err))
    with pytest.raises(pb.PrivatbankError) as ei:
        pb.settings()
    assert ei.value.code == "TOKEN_INVALID"


def test_an_error_envelope_with_http_200_is_also_classified(monkeypatch):
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    monkeypatch.setattr(pb, "MIN_GAP_SEC", 0)

    class FakeResp:
        headers = None

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return '{"status":"ERROR","message":"VE014 INVALID_TOKEN"}'.encode("utf-8")

    monkeypatch.setattr(pb.urllib.request, "urlopen", lambda req, timeout=None: FakeResp())
    with pytest.raises(pb.PrivatbankError) as ei:
        pb.settings()
    assert ei.value.code == "TOKEN_INVALID"


# ── транспорт ────────────────────────────────────────────────────────────────────

def test_the_response_charset_header_wins_over_our_assumption(monkeypatch):
    """Ми пінимо utf8 у запиті, але якщо банк колись віддасть cp1251 — читаємо cp1251,
    а не кладемо в книгу «ÒÎÂ Ðîìàøêà»."""
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    monkeypatch.setattr(pb, "MIN_GAP_SEC", 0)
    payload = '{"status":"SUCCESS","settings":{"phase":"WRK","today":"ТОВ"}}'

    class FakeResp:
        headers = email.message.Message()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return payload.encode("cp1251")

    FakeResp.headers["Content-Type"] = "application/json;charset=windows-1251"
    monkeypatch.setattr(pb.urllib.request, "urlopen", lambda req, timeout=None: FakeResp())
    assert pb.settings()["today"] == "ТОВ"


def test_a_looping_pagination_cursor_stops(monkeypatch):
    """Банк, що віддає той самий next_page_id, інакше отримав би 500 запитів підряд —
    і ми повернули б ту саму сторінку 500 разів як «історію»."""
    calls = []

    def fake(path, params=None):
        calls.append(params)
        return {"status": "SUCCESS", "exist_next_page": True,
                "next_page_id": "same", "transactions": [dict(TXN_JPY, CCY="UAH")]}

    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    monkeypatch.setattr(pb, "_get", fake)
    out = pb.statements("2026-03-01", "2026-03-31")
    assert len(calls) == 2 and len(out) == 2


def test_only_get_is_ever_built():
    """Дублює no_write_guard з іншого боку: у модулі рівно один Request і він GET."""
    tree = ast.parse(SRC.read_text(encoding="utf-8"))
    requests = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
                and getattr(n.func, "attr", "") == "Request"]
    assert len(requests) == 1
    methods = {k.arg: k.value for k in requests[0].keywords}
    assert isinstance(methods["method"], ast.Constant) and methods["method"].value == "GET"


# ── scope, час, CLI ──────────────────────────────────────────────────────────────

def test_scope_env_cannot_smuggle_a_personal_account(monkeypatch):
    """PRIVATBANK_SCOPE=personal завела б обіг ТОВ у власні гроші клієнта і зламала
    б кожну цифру `--scope fop`, включно з попередженням про ліміт."""
    monkeypatch.setenv("PRIVATBANK_SCOPE", "personal")
    assert pb._scope() == "fop"
    monkeypatch.setenv("PRIVATBANK_SCOPE", "company")
    assert pb._scope() == "company"
    monkeypatch.setenv("PRIVATBANK_SCOPE", "")
    assert pb._scope() == "fop"


def test_an_unknown_timezone_falls_back_without_raising(monkeypatch):
    """План падав у except-гілці: ZoneInfo('UTC') теж потребує tz-бази, якої на
    голому боксі може не бути."""
    monkeypatch.setenv("AGENT_TIMEZONE", "Mars/Olympus_Mons")
    tz = pb._tz()
    assert tz is not None
    assert pb.datetime(2026, 3, 1, tzinfo=tz).utcoffset() is not None


def test_booked_on_is_the_banks_calendar_day(monkeypatch):
    monkeypatch.setenv("AGENT_TIMEZONE", "Europe/Kyiv")
    _one_page(monkeypatch, [dict(TXN_JPY, CCY="UAH",
                                 DATE_TIME_DAT_OD_TIM_P="01.03.2026 00:30:00")])
    monkeypatch.setattr(pb, "accounts", lambda: _accounts("UAH", "UA777"))
    row = pb.transactions("2026-03-01", "2026-03-31")[0]
    assert row["booked_on"] == "2026-03-01"
    assert row["booked_at"] == "2026-02-28T22:30:00Z"       # Kyiv → UTC


@pytest.mark.parametrize("argv", [["balance", "--json"], ["--json", "balance"]])
def test_json_is_accepted_before_and_after_the_subcommand(monkeypatch, capsys, argv):
    """index_skills показує `<balance|...> [--json]` — прапорець ПІСЛЯ команди.
    З root-only --json це був би exit 2 на задокументованому виклику."""
    monkeypatch.setattr(pb.sys, "argv", ["privatbank_client.py", *argv])
    monkeypatch.setattr(pb, "accounts", lambda: [
        dict(_accounts()[0], balance_minor=1234567, currency="UAH")])
    assert pb.main() == 0
    out = capsys.readouterr().out
    assert out.lstrip().startswith("{") and "1234567" in out


def test_the_human_table_prints_money_with_a_decimal_point(monkeypatch, capsys):
    monkeypatch.setattr(pb, "accounts", lambda: [
        dict(_accounts()[0], balance_minor=1234567, currency="UAH")])
    pb.cmd_balance(False)
    assert "12,345.67 UAH" in capsys.readouterr().out


def test_a_failed_command_exits_two_with_a_ukrainian_line(monkeypatch, capsys):
    monkeypatch.setattr(pb.sys, "argv", ["privatbank_client.py", "balance"])

    def boom():
        raise pb.PrivatbankError("TOKEN_INVALID", "ПриватБанк: токен недійсний.")

    monkeypatch.setattr(pb, "accounts", boom)
    assert pb.main() == 2
    assert "токен" in capsys.readouterr().err


def test_decimal_is_the_only_number_type_in_the_money_path():
    assert Decimal(pb.to_minor("1.00", "UAH")) == 100


def test_a_row_for_an_unknown_account_is_dropped_out_loud(monkeypatch, capsys):
    """tx.account_id — FOREIGN KEY, тож рядок по рахунку, якого немає в balances,
    записати неможливо. Але тихий пропуск — це діра в обігу, тому він у stderr."""
    _one_page(monkeypatch, [dict(TXN_JPY, CCY="UAH", AUT_MY_ACC="UA999")])
    monkeypatch.setattr(pb, "accounts", lambda: _accounts())
    assert pb.transactions("2026-03-01", "2026-03-31") == []
    assert "UA999" in capsys.readouterr().err


def test_the_account_filter_does_not_shout_about_other_accounts(monkeypatch, capsys):
    """Синк питає по одному рахунку за раз — чужі рядки це норма, не втрата."""
    _one_page(monkeypatch, [dict(TXN_JPY, CCY="UAH", AUT_MY_ACC="UA111")])
    monkeypatch.setattr(pb, "accounts", lambda: _accounts())
    assert pb.transactions("2026-03-01", "2026-03-31",
                           account_id="privatbank:UA222") == []
    assert capsys.readouterr().err == ""
