"""Мапінг monobank → книга: суми вже в мінорних одиницях, валюта операції невідома."""
import pytest

import monobank_client as mc

CLIENT_INFO = {
    "name": "Іван", "clientId": "c1",
    "accounts": [
        {"id": "acc1", "balance": 1234567, "creditLimit": 0, "type": "black",
         "currencyCode": 980, "maskedPan": ["444444******4444"], "iban": "UA111"},
        {"id": "accf", "balance": 900000, "creditLimit": 0, "type": "fop",
         "currencyCode": 980, "maskedPan": [], "iban": "UA222"},
    ],
    "jars": [{"id": "jar1", "title": "На відпустку", "currencyCode": 840,
              "balance": 50000, "goal": 100000}],
}

TXN = {"id": "ZuHWzqkKGVo=", "time": 1_772_000_000, "description": "SILPO 4521 KYIV UA",
       "mcc": 5411, "hold": False, "amount": -24900, "operationAmount": -600,
       "currencyCode": 980, "commissionRate": 0, "cashbackAmount": 249,
       "balance": 1234567, "comment": None, "counterName": "", "counterIban": "",
       "counterEdrpou": ""}


def test_accounts_map_fop_type_to_the_fop_scope(monkeypatch):
    """The only automatic personal/FOP split we get for free anywhere."""
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    accs = {a["id"]: a for a in mc.accounts()}
    assert accs["monobank:acc1"]["owner_scope"] == "personal"
    assert accs["monobank:accf"]["owner_scope"] == "fop"
    assert accs["monobank:acc1"]["currency"] == "UAH"
    assert accs["monobank:acc1"]["masked_pan"] == "444444******4444"
    assert accs["monobank:acc1"]["balance_minor"] == 1234567


def test_jars_are_accounts_too(monkeypatch):
    """The statement path takes «Ідентифікатор рахунку або банки» — jars are
    statement-able, so leaving them out loses real money movements."""
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    accs = {a["id"]: a for a in mc.accounts()}
    assert accs["monobank:jar1"]["title"] == "На відпустку"
    assert accs["monobank:jar1"]["currency"] == "USD"


def test_amounts_are_not_rescaled(monkeypatch):
    """monobank is the one source that needs NO decimal conversion — amount, balance,
    commissionRate and cashbackAmount are already int64 minor units."""
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged",
                        lambda tok, acc, frm, to, sleep=61: [TXN] if acc == "acc1" else [])
    rows = mc.transactions("2026-03-01", "2026-03-31", account_id="monobank:acc1")
    assert rows[0]["amount_minor"] == -24900
    assert rows[0]["cashback_minor"] == 249
    assert rows[0]["balance_after_minor"] == 1234567


def test_amount_is_labelled_with_the_ACCOUNT_currency(monkeypatch):
    """`amount` is what moved ON THE ACCOUNT, so only the account currency can label it.

    This test replaces one that asserted the opposite («currencyCode is the ACCOUNT's»),
    with a UAH-on-UAH fixture that could never expose the difference. The real cost:
    hryvnia charges were tagged USD and multiplied by the USD rate.
    """
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged", lambda *a, **k: [TXN])
    row = mc.transactions("2026-03-01", "2026-03-31", account_id="monobank:acc1")[0]
    assert row["currency"] == "UAH"          # the card, not the purchase
    assert row["op_amount_minor"] == -600
    assert row["fx_source"] == "none"


def test_foreign_purchase_keeps_hryvnia_as_hryvnia(monkeypatch):
    """The exact shape that broke a live client: $120 on a UAH card.

    monobank sends amount=−540370 (₴, what left the card), operationAmount=−12000 ($120)
    and currencyCode=840 (the OPERATION currency). Tagging amount with 840 makes the FX
    step multiply 5 403,70 ₴ by the USD rate → 241 930 ₴ for one subscription, on a card
    whose entire month was 200 837 ₴.
    """
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged", lambda *a, **k: [dict(
        TXN, description="Claude", amount=-540370, operationAmount=-12000,
        currencyCode=840)])
    row = mc.transactions("2026-03-01", "2026-03-31", account_id="monobank:acc1")[0]
    assert row["amount_minor"] == -540370
    assert row["currency"] == "UAH", "гривневу суму позначено валютою операції"
    assert row["op_amount_minor"] == -12000
    assert row["op_currency"] == "USD"
    # Never an invented rate: the book converts from booked_on, not from this ratio.
    assert row["fx_rate_e8"] is None and row["fx_source"] == "none"


def test_currency_always_matches_the_account_it_belongs_to(monkeypatch):
    """Whatever monobank sends, a row can only be denominated in its own account.

    The ledger enforces this too (writes._assert_account_currency); pinning it at the
    connector as well means the mistake cannot even be constructed.
    """
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged", lambda tok, acc, frm, to, sleep=61: [
        dict(TXN, id=f"{acc}-1", currencyCode=840),
        dict(TXN, id=f"{acc}-2", currencyCode=978),
        dict(TXN, id=f"{acc}-3", currencyCode=980),
    ])
    by_account = {a["id"]: a["currency"] for a in mc.accounts()}
    for row in mc.transactions("2026-03-01", "2026-03-31"):
        assert row["currency"] == by_account[row["account_id"]], (
            f"{row['account_id']}: рядок у {row['currency']}, "
            f"рахунок у {by_account[row['account_id']]}")


def test_held_rows_are_flagged_not_dropped(monkeypatch):
    """Storing the hold flagged lets the write path revise the amount when it settles;
    dropping it would hide a real pending charge from the client for up to an hour."""
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged", lambda *a, **k: [dict(TXN, hold=True)])
    assert mc.transactions("2026-03-01", "2026-03-31",
                           account_id="monobank:acc1")[0]["hold"] == 1


def test_counterparty_falls_back_to_the_description(monkeypatch):
    """counterName/counterIban/counterEdrpou only appear on ФОП accounts. For personal
    cards the description is the only counterparty text there is."""
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged", lambda *a, **k: [TXN])
    row = mc.transactions("2026-03-01", "2026-03-31", account_id="monobank:acc1")[0]
    assert row["counterparty_raw"] == "SILPO 4521 KYIV UA"


def test_dedup_key_is_the_bank_id(monkeypatch):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged", lambda *a, **k: [TXN])
    row = mc.transactions("2026-03-01", "2026-03-31", account_id="monobank:acc1")[0]
    assert row["external_id"] == "ZuHWzqkKGVo="
    assert len(row["dedup_base"]) == 64
    assert row["source"] == "mono_api" and row["source_family"] == "monobank"


def test_probe_reports_a_dead_token_in_words(monkeypatch):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")

    def boom(tok):
        raise mc.MonobankError("TOKEN_INVALID", "Monobank: токен недійсний (403).")

    monkeypatch.setattr(mc, "client_info", boom)
    ok, msg = mc.probe()
    assert ok is False and "токен" in msg.lower()


def test_probe_ok(monkeypatch):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    ok, msg = mc.probe()
    assert ok is True and "3" in msg          # 2 accounts + 1 jar


# ── додано понад план ───────────────────────────────────────────────────────────

def test_the_dedup_key_is_byte_identical_to_the_ledgers_own(monkeypatch):
    """The connector recomputes the hash so it can run without the ledger installed.
    If the two formulas ever drift, a `sync` and a CSV import of the same month stop
    recognising each other and the book double-counts — with no error anywhere."""
    from ledgerlib import dedup

    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged", lambda *a, **k: [TXN])
    row = mc.transactions("2026-03-01", "2026-03-31", account_id="monobank:acc1")[0]
    assert row["dedup_base"] == dedup.dedup_base_api(
        "monobank", "monobank:acc1", "ZuHWzqkKGVo=")


def test_every_money_field_is_an_integer(monkeypatch):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged", lambda *a, **k: [TXN])
    row = mc.transactions("2026-03-01", "2026-03-31", account_id="monobank:acc1")[0]
    for field in ("amount_minor", "op_amount_minor", "commission_minor",
                  "cashback_minor", "balance_after_minor"):
        assert isinstance(row[field], int) and not isinstance(row[field], bool), field
    acc = mc.accounts()[0]
    assert isinstance(acc["balance_minor"], int)


def test_a_fractional_amount_is_refused_not_rounded(monkeypatch):
    """If monobank ever returns 24900.5, the honest answer is a named error. Rounding
    it would put a made-up number in the book; passing it through would surface three
    layers later as an opaque sqlite CHECK failure."""
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged", lambda *a, **k: [dict(TXN, amount=-24900.5)])
    with pytest.raises(mc.MonobankError) as ei:
        mc.transactions("2026-03-01", "2026-03-31", account_id="monobank:acc1")
    assert ei.value.code == "BAD_AMOUNT"


def test_an_unsupported_currency_is_skipped_loudly_not_relabelled_uah(monkeypatch, capsys):
    """A TRY card recorded as UAH is a wrong number in every total the agent prints.
    The ledger seeds a fixed currency list, so the only honest options are «skip» and
    «guess the scale» — and guessing a scale is how money gets invented."""
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: dict(
        CLIENT_INFO,
        accounts=CLIENT_INFO["accounts"] + [
            {"id": "acctry", "balance": 100, "type": "white", "currencyCode": 949,
             "maskedPan": [], "iban": "UA333"}]))
    ids = [a["id"] for a in mc.accounts()]
    assert "monobank:acctry" not in ids
    assert "949" in capsys.readouterr().err


def test_the_window_is_cut_on_local_midnights(monkeypatch):
    """booked_on is a LOCAL day, so a window given in local dates has to be read in the
    agent's timezone. Reading it as UTC drops the first hours of the first day and pulls
    in hours of the day after the window."""
    monkeypatch.setenv("AGENT_TIMEZONE", "Europe/Kyiv")
    seen = {}
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)

    def fake(tok, acc, frm, to, sleep=61):
        seen["window"] = (frm, to)
        return []

    monkeypatch.setattr(mc, "statement_paged", fake)
    mc.transactions("2026-03-02", "2026-03-02", account_id="monobank:acc1")
    frm, to = seen["window"]
    assert to - frm == 86_399                      # exactly one local day
    assert frm == 1_772_402_400                    # 2026-03-02 00:00 Kyiv (UTC+2)


def test_an_unknown_account_is_an_error_not_an_empty_sync(monkeypatch):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    with pytest.raises(mc.MonobankError) as ei:
        mc.transactions("2026-03-01", "2026-03-31", account_id="monobank:nope")
    assert ei.value.code == "NO_SUCH_ACCOUNT"


def test_the_raw_id_from_balance_also_selects_an_account(monkeypatch):
    """`balance` prints `id=acc1`; the sync worker passes `monobank:acc1`. Both are the
    same account and both must work, or a client-typed --account syncs nothing."""
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "client_info", lambda tok: CLIENT_INFO)
    monkeypatch.setattr(mc, "statement_paged",
                        lambda tok, acc, frm, to, sleep=61: [TXN] if acc == "acc1" else [])
    rows = mc.transactions("2026-03-01", "2026-03-31", account_id="acc1")
    assert len(rows) == 1 and rows[0]["account_id"] == "monobank:acc1"


def test_probe_reports_a_real_403_in_words(monkeypatch):
    """The message probe() exists to produce has to survive the actual HTTP path, not
    just a hand-raised error in a test."""
    import urllib.error
    import urllib.request

    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "CACHE_TTL", 0)

    def boom(req, timeout=30):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {},
                                     __import__("io").BytesIO(b"{}"))

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    ok, msg = mc.probe()
    assert ok is False and "токен недійсний" in msg


def test_probe_reports_a_missing_token_instead_of_exiting(monkeypatch):
    monkeypatch.delenv("MONOBANK_TOKEN", raising=False)
    monkeypatch.setattr(mc.Path, "home", staticmethod(lambda: mc.Path("/nonexistent-home")))
    ok, msg = mc.probe()
    assert ok is False and "MONOBANK_TOKEN" in msg


# ── кілька токенів: MONOBANK_TOKEN + MONOBANK_TOKEN_<NAME>  ─────────────

WIFE_INFO = {
    "name": "Соня", "clientId": "c2",
    "accounts": [
        {"id": "accw", "balance": 67392769, "creditLimit": 0, "type": "fop",
         "currencyCode": 980, "maskedPan": [], "iban": "UA333"},
        {"id": "acc1", "balance": 1, "creditLimit": 0, "type": "black",
         "currencyCode": 980, "maskedPan": [], "iban": "UA111"},
    ],
    "jars": [],
}


def _two_tokens(monkeypatch, wife=WIFE_INFO):
    monkeypatch.setattr(mc, "load_token", lambda: "tok")
    monkeypatch.setattr(mc, "extra_tokens", lambda: ["tok_wife"])

    def info(tok):
        if tok == "tok":
            return CLIENT_INFO
        if isinstance(wife, Exception):
            raise wife
        return wife

    monkeypatch.setattr(mc, "client_info", info)


def test_accounts_of_every_token_reach_the_book(monkeypatch):
    """The second owner's accounts froze because only MONOBANK_TOKEN was read."""
    _two_tokens(monkeypatch)
    accs = {a["id"]: a for a in mc.accounts()}
    assert "monobank:accw" in accs and accs["monobank:accw"]["owner_scope"] == "fop"
    # an account both tokens see is listed once, under the first token
    assert [a["id"] for a in mc.accounts()].count("monobank:acc1") == 1
    assert mc._ACCOUNT_TOKEN["acc1"] == "tok"


def test_each_account_is_read_with_its_own_token(monkeypatch):
    _two_tokens(monkeypatch)
    calls = []
    monkeypatch.setattr(mc, "statement_paged",
                        lambda tok, acc, frm, to, sleep=61: calls.append((tok, acc)) or [])
    mc.transactions("2026-10-01", "2026-10-21")
    assert ("tok_wife", "accw") in calls
    assert ("tok", "acc1") in calls and ("tok_wife", "acc1") not in calls


def test_a_dead_extra_token_does_not_stop_the_primary(monkeypatch, capsys):
    _two_tokens(monkeypatch, wife=mc.MonobankError("TOKEN_INVALID", "403"))
    ids = {a["id"] for a in mc.accounts()}
    assert "monobank:acc1" in ids and "monobank:accw" not in ids
    assert "додатковий токен" in capsys.readouterr().err


def test_extra_tokens_are_read_by_name_and_skip_the_primary(monkeypatch, tmp_path):
    monkeypatch.setattr(mc.Path, "home", lambda: tmp_path)
    env = tmp_path / ".claude/channels/telegram/.env"
    env.parent.mkdir(parents=True)
    pairs = (("MONOBANK_TOKEN", "tok"), ("MONOBANK_TOKEN_WIFE", "tw"),
             ("MONOBANK_TOKEN_OLD", "tok"))       # the old one repeats the primary
    env.write_text("".join(f"{k}{'='}{v}\n" for k, v in pairs))
    for k in [k for k in mc.os.environ if k.startswith("MONOBANK_TOKEN")]:
        monkeypatch.delenv(k)
    assert mc.load_token() == "tok"
    assert mc.extra_tokens() == ["tw"]


def test_the_cache_is_per_token(monkeypatch, tmp_path):
    """/client-info is one path for every token — a shared cache key would hand the
    second token the first one's accounts."""
    monkeypatch.setattr(mc, "CACHE_DIR", tmp_path)
    served = []

    class Resp:
        def __init__(self, body): self.body = body
        def read(self): return self.body
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def urlopen(req, timeout=30):
        tok = req.get_header("X-token")
        served.append(tok)
        return Resp(mc.json.dumps({"name": tok}).encode())

    monkeypatch.setattr(mc.urllib.request, "urlopen", urlopen)
    assert mc.client_info("a")["name"] == "a"
    assert mc.client_info("b")["name"] == "b"
    assert mc.client_info("a")["name"] == "a" and served == ["a", "b"]


def test_sync_from_backfills_an_older_window(monkeypatch):
    """An account frozen for months needs its old window pulled once, not only today-31."""
    import sys as _sys
    seen = {}
    monkeypatch.setattr(mc, "cmd_sync", lambda days, acc, js, frm_iso=None, to_iso=None:
                        seen.update(frm=frm_iso, to=to_iso))
    monkeypatch.setattr(_sys, "argv", ["monobank_client.py", "sync", "--from", "2026-08-06",
                                       "--to", "2026-09-05"])
    mc.main()
    assert seen == {"frm": "2026-08-06", "to": "2026-09-05"}
