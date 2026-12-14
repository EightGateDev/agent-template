"""Wise: версії шляхів, SCA як нормальний шлях, float у грошах не існує."""
from decimal import Decimal

import pytest
import wise_client as wc

PROFILES = [{"id": 111, "type": "personal"}, {"id": 222, "type": "business"}]
BALANCES = [
    {"id": 9001, "currency": "EUR", "type": "STANDARD", "name": None,
     "investmentState": "NOT_INVESTED",
     "amount": {"value": Decimal("975.10"), "currency": "EUR"},
     "totalWorth": {"value": Decimal("975.10"), "currency": "EUR"}},
    {"id": 9002, "currency": "USD", "type": "SAVINGS", "name": "Подушка",
     "investmentState": "INVESTED",
     "amount": {"value": Decimal("100.00"), "currency": "USD"},
     "totalWorth": {"value": Decimal("112.30"), "currency": "USD"}},
]
STATEMENT = {"transactions": [
    {"type": "DEBIT", "date": "2026-03-01T08:47:05.832Z",
     "amount": {"value": Decimal("-24.90"), "currency": "EUR"},
     "totalFees": {"value": Decimal("0.35"), "currency": "EUR"},
     "runningBalance": {"value": Decimal("975.10"), "currency": "EUR"},
     "referenceNumber": "TRANSFER-123",
     "details": {"type": "CARD", "description": "Card transaction of 24.90 EUR",
                 "paymentReference": None,
                 "merchant": {"name": "SHOP", "city": "Kyiv", "country": "UA",
                              "category": "Groceries"}}}]}

MONEY_FIELDS = ("amount_minor", "commission_minor", "cashback_minor",
                "balance_after_minor", "op_amount_minor", "fx_rate_e8")


@pytest.fixture
def one_account(monkeypatch):
    monkeypatch.setattr(wc, "profiles", lambda: PROFILES)
    monkeypatch.setattr(wc, "balances", lambda pid: BALANCES[:1] if pid == 111 else [])


def test_endpoint_versions_are_pinned_constants():
    """Wise moved to calendar versioning (2026Q3, 2026Q4 …) where 'Latest' rolls
    forward every quarter. Pinning the legacy triple is the stable choice; a hardcoded
    2026Q3 silently ages out."""
    assert wc.PROFILES_PATH == "/v2/profiles"
    assert wc.BALANCES_PATH == "/v4/profiles/{profile_id}/balances"
    assert wc.STATEMENT_PATH == \
        "/v1/profiles/{profile_id}/balance-statements/{balance_id}/statement.json"
    assert wc.BASE_URL == "https://api.wise.com"


def test_amounts_are_parsed_as_decimal_not_float():
    """Wise sends JSON NUMBERS (-7.76), unlike PrivatBank and Binance which send
    strings. Plain json.loads makes it an IEEE double before we ever see it."""
    body = '{"amount": {"value": -7.76, "currency": "EUR"}}'
    assert isinstance(wc.loads(body)["amount"]["value"], Decimal)


def test_statement_interval_is_iso_with_milliseconds_and_a_literal_z():
    assert wc.iso_interval("2026-03-01") == "2026-03-01T00:00:00.000Z"
    assert wc.iso_interval("2026-03-31", end=True) == "2026-03-31T23:59:59.999Z"


def test_long_backfills_are_chunked_under_469_days():
    """Documented cap: intervalEnd - intervalStart <= 469 days."""
    chunks = wc.chunk_interval("2024-01-01", "2026-03-01")
    assert len(chunks) >= 2
    for a, b in chunks:
        from datetime import date
        assert (date.fromisoformat(b) - date.fromisoformat(a)).days <= 469


def test_chunks_cover_the_period_without_gaps_or_overlaps():
    from datetime import date, timedelta
    chunks = wc.chunk_interval("2024-01-01", "2026-03-01")
    assert chunks[0][0] == "2024-01-01" and chunks[-1][1] == "2026-03-01"
    for (_, prev_end), (nxt_start, _) in zip(chunks, chunks[1:]):
        assert date.fromisoformat(nxt_start) == date.fromisoformat(prev_end) + timedelta(days=1)


def test_flat_statement_type_is_requested():
    """FLAT puts fees on their own lines, which is what accounting wants; COMPACT is
    for a human print."""
    assert wc.STATEMENT_TYPE == "FLAT"


def test_sca_403_is_the_normal_path_not_an_error(monkeypatch):
    """Wise answers the first statement call with 403 + x-2fa-approval. Treating that
    as a failure means never retrieving a statement at all."""
    calls = []

    def fake(url, headers):
        calls.append(dict(headers))
        if len(calls) == 1:
            raise wc.SCAChallenge("one-time-token-abc123")
        return STATEMENT

    monkeypatch.setattr(wc, "_raw_get", fake)
    monkeypatch.setattr(wc, "load_token", lambda: "tok")
    monkeypatch.setattr(wc, "private_key_pem", lambda: "PEM")
    monkeypatch.setattr(wc.wise_sign, "sign_sha256", lambda m, pem: "SIGNATURE==")
    out = wc._get("/v1/whatever")
    assert out == STATEMENT
    assert len(calls) == 2
    assert calls[1]["x-2fa-approval"] == "one-time-token-abc123"
    assert calls[1]["X-Signature"] == "SIGNATURE=="


def test_the_signed_retry_repeats_the_identical_request(monkeypatch):
    """Wise validates the retry against the ORIGINAL request; changing the URL or
    dropping the Authorization header turns the challenge into a 401 loop."""
    calls = []

    def fake(url, headers):
        calls.append((url, dict(headers)))
        if len(calls) == 1:
            raise wc.SCAChallenge("ott")
        return {}

    monkeypatch.setattr(wc, "_raw_get", fake)
    monkeypatch.setattr(wc, "load_token", lambda: "tok")
    monkeypatch.setattr(wc, "private_key_pem", lambda: "PEM")
    monkeypatch.setattr(wc.wise_sign, "sign_sha256", lambda m, pem: "SIG")
    wc._get("/v1/whatever", {"currency": "EUR", "skipme": None})
    assert calls[0][0] == calls[1][0] == "https://api.wise.com/v1/whatever?currency=EUR"
    assert calls[1][1]["Authorization"] == "Bearer tok"


def test_the_one_time_token_is_what_gets_signed(monkeypatch):
    signed = []
    monkeypatch.setattr(wc, "load_token", lambda: "tok")
    monkeypatch.setattr(wc, "private_key_pem", lambda: "PEM")
    monkeypatch.setattr(wc.wise_sign, "sign_sha256",
                        lambda m, pem: signed.append((m, pem)) or "SIG")

    calls = []

    def fake(url, headers):
        calls.append(1)
        if len(calls) == 1:
            raise wc.SCAChallenge("ott-42")
        return {}

    monkeypatch.setattr(wc, "_raw_get", fake)
    wc._get("/v1/whatever")
    assert signed == [(b"ott-42", "PEM")]


def test_a_missing_private_key_is_a_named_error(monkeypatch):
    monkeypatch.setattr(wc, "load_token", lambda: "tok")
    monkeypatch.setattr(wc, "private_key_pem", lambda: None)
    monkeypatch.setattr(wc, "_raw_get",
                        lambda url, headers: (_ for _ in ()).throw(wc.SCAChallenge("ott")))
    with pytest.raises(wc.WiseError) as ei:
        wc._get("/v1/whatever")
    assert ei.value.code == "SCA_REQUIRED"


def test_a_second_challenge_is_a_named_error_not_a_raw_exception(monkeypatch):
    """The retry is signed once. If Wise challenges again the key is not the one it
    holds — and an escaping SCAChallenge would blow past transactions_with_warnings
    (which catches WiseError only) and kill the whole sync instead of one account."""
    monkeypatch.setattr(wc, "load_token", lambda: "tok")
    monkeypatch.setattr(wc, "private_key_pem", lambda: "PEM")
    monkeypatch.setattr(wc.wise_sign, "sign_sha256", lambda m, pem: "SIG")
    monkeypatch.setattr(wc, "_raw_get",
                        lambda url, headers: (_ for _ in ()).throw(wc.SCAChallenge("ott")))
    with pytest.raises(wc.WiseError) as ei:
        wc._get("/v1/whatever")
    assert ei.value.code == "SCA_REQUIRED"
    assert "ключ" in ei.value.message.lower()


def test_every_error_code_is_one_the_ledger_declares():
    """the agent prompt branches on error.code, which only works if the set is
    closed. A code the ledger never heard of silently falls through that branch."""
    ledger_errors = pytest.importorskip("ledgerlib.errors")
    import ast
    from pathlib import Path
    tree = ast.parse((Path(wc.__file__)).read_text(encoding="utf-8"))
    used = {n.args[0].value for n in ast.walk(tree)
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "WiseError"
            and n.args and isinstance(n.args[0], ast.Constant)}
    assert used, "no WiseError(...) call found — did the constructor get renamed?"
    assert used <= ledger_errors.ERROR_CODES, used - ledger_errors.ERROR_CODES


def test_balances_use_total_worth_and_flag_investments(monkeypatch):
    """`amount` is available-to-spend, `totalWorth` includes what is invested. Showing
    the smaller number as 'скільки в тебе на Wise' understates the client's money."""
    monkeypatch.setattr(wc, "profiles", lambda: PROFILES)
    monkeypatch.setattr(wc, "balances", lambda pid: BALANCES if pid == 111 else [])
    accs = {a["id"]: a for a in wc.accounts()}
    assert accs["wise:111:9001"]["balance_minor"] == 97510
    assert accs["wise:111:9002"]["balance_minor"] == 11230        # totalWorth, not amount
    assert accs["wise:111:9002"]["invested"] is True


def test_a_business_profile_is_scoped_company(monkeypatch):
    monkeypatch.setattr(wc, "profiles", lambda: PROFILES)
    monkeypatch.setattr(wc, "balances", lambda pid: BALANCES[:1])
    scopes = {a["id"]: a["owner_scope"] for a in wc.accounts()}
    assert scopes["wise:111:9001"] == "personal"
    assert scopes["wise:222:9001"] == "company"


def test_transactions_map_merchant_and_reference(one_account, monkeypatch):
    monkeypatch.setattr(wc, "statement", lambda *a, **k: STATEMENT)
    rows = wc.transactions("2026-03-01", "2026-03-31")
    r = rows[0]
    assert r["amount_minor"] == -2490
    assert r["currency"] == "EUR"
    assert r["counterparty_raw"] == "SHOP"
    assert r["commission_minor"] == 35
    assert r["balance_after_minor"] == 97510
    assert r["source"] == "wise_api" and r["source_family"] == "wise"


def test_no_money_field_is_ever_a_float(one_account, monkeypatch):
    monkeypatch.setattr(wc, "statement", lambda *a, **k: STATEMENT)
    row = wc.transactions("2026-03-01", "2026-03-31")[0]
    for field in MONEY_FIELDS:
        assert row[field] is None or isinstance(row[field], int), field
        assert not isinstance(row[field], bool), field


def test_a_zero_decimal_currency_is_not_multiplied_by_a_hundred():
    """ledgerlib.money.DEFAULT_SCALE knows 12 currencies; Wise settles in ~45. Guessing
    2 for KRW would report a hundred times the client's money."""
    assert wc._minor(Decimal("1000"), "KRW") == 1000
    assert wc._minor(Decimal("1000"), "JPY") == 1000
    assert wc._minor(Decimal("10.5"), "KWD") == 10500
    assert wc._minor(Decimal("10.5"), "EUR") == 1050


def test_a_date_only_timestamp_does_not_crash(one_account, monkeypatch):
    """[:19] on '2026-03-01' yields '2026-03-01' and strptime dies on it."""
    stmt = {"transactions": [dict(STATEMENT["transactions"][0], date="2026-03-01")]}
    monkeypatch.setattr(wc, "statement", lambda *a, **k: stmt)
    row = wc.transactions("2026-03-01", "2026-03-31")[0]
    assert row["booked_on"] == "2026-03-01"
    assert row["booked_at"] == "2026-03-01T00:00:00Z"


def test_reference_number_becomes_the_dedup_identity_when_present(one_account, monkeypatch):
    monkeypatch.setattr(wc, "statement", lambda *a, **k: STATEMENT)
    assert wc.transactions("2026-03-01", "2026-03-31")[0]["external_id"] == "TRANSFER-123"


def test_without_a_reference_the_content_key_is_used(one_account, monkeypatch):
    """⚠ VERIFY AT IMPLEMENTATION: the documented field list has no per-transaction id.
    Until a real response proves referenceNumber is always there, fall back."""
    stmt = {"transactions": [dict(STATEMENT["transactions"][0])]}
    stmt["transactions"][0].pop("referenceNumber")
    monkeypatch.setattr(wc, "statement", lambda *a, **k: stmt)
    row = wc.transactions("2026-03-01", "2026-03-31")[0]
    assert row["external_id"] is None and len(row["dedup_base"]) == 64


def test_the_dedup_key_is_the_ledgers_own(one_account, monkeypatch):
    """A key computed here by hand instead of by ledgerlib is how the same March gets
    counted twice — once from the API, once from the client's CSV."""
    dedup = pytest.importorskip("ledgerlib.dedup")
    monkeypatch.setattr(wc, "statement", lambda *a, **k: STATEMENT)
    row = wc.transactions("2026-03-01", "2026-03-31")[0]
    assert row["dedup_base"] == dedup.dedup_base_api("wise", "wise:111:9001",
                                                     "TRANSFER-123")


def test_the_no_ledger_fallback_key_has_not_drifted():
    """wise_client keeps a local copy of the two key functions for a box without the
    ledger skill. A copy that quietly diverges is worse than no copy."""
    dedup = pytest.importorskip("ledgerlib.dedup")
    assert wc._fb_base_api("wise", "acc", "X-1") == dedup.dedup_base_api("wise", "acc", "X-1")
    args = ("wise", "acc", "2026-03-01", -2490, "EUR", "SHOP/Київ", "ref 7", "")
    assert wc._fb_base_file(*args) == dedup.dedup_base_file(*args)


def test_statements_blocked_for_the_region_degrades_to_balances(one_account, monkeypatch):
    """Wise's own docs say personal-token statements are unsupported outside
    US/CA/AU/NZ/SG/MY, and contradict themselves elsewhere. If it turns out to be
    true for this client, the product still works — Wise exports CSV and
    statement_import reads it — and the agent must SAY so, not go quiet."""
    def blocked(*a, **k):
        raise wc.WiseError("AUTH_FAILED", "Wise: statements not supported for this region")

    monkeypatch.setattr(wc, "statement", blocked)
    rows, warnings = wc.transactions_with_warnings("2026-03-01", "2026-03-31")
    assert rows == []
    assert any("виписк" in w.lower() and "csv" in w.lower() for w in warnings)


def test_one_dead_account_does_not_kill_the_others(monkeypatch):
    """A blocked EUR balance must not swallow the USD one — that is the difference
    between 'part of the history' and 'silence'."""
    monkeypatch.setattr(wc, "profiles", lambda: PROFILES[:1])
    monkeypatch.setattr(wc, "balances", lambda pid: BALANCES)

    def half(profile_id, balance_id, currency, frm, to):
        if currency == "EUR":
            raise wc.WiseError("AUTH_FAILED", "nope")
        return {"transactions": [dict(STATEMENT["transactions"][0],
                                      referenceNumber="USD-1",
                                      amount={"value": Decimal("-1.00"), "currency": "USD"})]}

    monkeypatch.setattr(wc, "statement", half)
    rows, warnings = wc.transactions_with_warnings("2026-03-01", "2026-03-31")
    assert [r["currency"] for r in rows] == ["USD"]
    assert len(warnings) == 1


def test_accounts_are_fetched_once_per_run(monkeypatch):
    """transactions_with_warnings() called accounts() itself, so a sync paid for
    /profiles + /balances twice on every run against a rate-limited API."""
    hits = []
    monkeypatch.setattr(wc, "profiles", lambda: hits.append(1) or PROFILES[:1])
    monkeypatch.setattr(wc, "balances", lambda pid: BALANCES[:1])
    monkeypatch.setattr(wc, "statement", lambda *a, **k: STATEMENT)
    accs = wc.accounts()
    wc.transactions_with_warnings("2026-03-01", "2026-03-31", accs=accs)
    assert len(hits) == 1


def test_probe_ok(monkeypatch):
    monkeypatch.setattr(wc, "profiles", lambda: PROFILES)
    monkeypatch.setattr(wc, "balances", lambda pid: BALANCES if pid == 111 else [])
    ok, msg = wc.probe()
    assert ok is True and "2" in msg


def test_probe_reports_a_dead_token(monkeypatch):
    def boom():
        raise wc.WiseError("TOKEN_INVALID", "Wise: токен недійсний (401).")

    monkeypatch.setattr(wc, "profiles", boom)
    ok, msg = wc.probe()
    assert ok is False and "токен" in msg.lower()


def test_probe_survives_a_balances_failure(monkeypatch):
    """probe() wrapped only profiles() in its try, so a 403 on balances came out as a
    traceback from the one command whose entire job is to report status."""
    monkeypatch.setattr(wc, "profiles", lambda: PROFILES)

    def boom(pid):
        raise wc.WiseError("AUTH_FAILED", "Wise HTTP 403")

    monkeypatch.setattr(wc, "balances", boom)
    ok, msg = wc.probe()
    assert ok is False and "403" in msg


def test_a_quoted_env_token_is_unquoted(monkeypatch):
    monkeypatch.setenv("WISE_API_TOKEN", '"tok-123"')
    assert wc.load_token() == "tok-123"


def test_json_is_accepted_on_both_sides_of_the_subcommand():
    """A typical live check runs `statement --days 7 --json`; a root-only flag
    answers that with argparse exit 2."""
    p = wc.build_parser()
    assert p.parse_args(["statement", "--days", "7", "--json"]).json is True
    assert p.parse_args(["--json", "statement", "--days", "7"]).json is True
    assert p.parse_args(["statement"]).json is False


def test_the_key_directory_is_overridable(monkeypatch, tmp_path):
    """Otherwise every keygen test writes into the box's real ~/.config/wise."""
    monkeypatch.setenv("WISE_KEY_DIR", str(tmp_path / "keys"))
    assert wc.key_dir() == tmp_path / "keys"
    assert wc.private_key_pem() is None


def test_pubkey_prints_only_the_public_half(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("WISE_KEY_DIR", str(tmp_path / "keys"))
    monkeypatch.setattr(wc.wise_sign, "ensure_keypair",
                        lambda d: (tmp_path / "keys" / "private.pem", "PUBPEM\n"))
    wc.cmd_keygen(as_json=False, public_only=True)
    out = capsys.readouterr().out
    assert out.strip() == "PUBPEM"
    assert "private.pem" not in out
