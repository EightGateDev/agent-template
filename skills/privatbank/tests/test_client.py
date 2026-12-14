"""ПриватБанк Автоклієнт: JSON (не XML), заголовки, стани проводки, пагінація."""
import privatbank_client as pb
import pytest

SETTINGS_OK = {"status": "SUCCESS", "type": "settings", "settings": {
    "phase": "WRK", "today": "30.03.2026 00:00:00", "lastday": "29.03.2026 00:00:00",
    "work_balance": "N", "server_date_time": "30.03.2026 12:03:51",
    "date_final_statement": "28.03.2026 00:00:00", "dates_without_oper_day": []}}

BALANCES = {"status": "SUCCESS", "type": "balances", "exist_next_page": False,
            "next_page_id": None, "balances": [
                {"acc": "UA111", "currency": "UAH", "balanceIn": "0.00",
                 "balanceOut": "12345.67", "nameACC": "ФОП Іваненко", "state": "a",
                 "turnoverDebt": "100.00", "turnoverCred": "200.00"}]}

TXN = {"AUT_MY_ACC": "UA111", "AUT_CNTR_ACC": "UA999", "AUT_CNTR_NAM": "ТОВ Ромашка",
       "AUT_CNTR_CRF": "12345678", "CCY": "UAH", "FL_REAL": "r", "PR_PR": "r",
       "NUM_DOC": "17", "DAT_KL": "01.03.2026", "OSND": "Оплата за послуги",
       "SUM": "5000.00", "SUM_E": "5000.00", "REF": "557091731", "REFN": "1",
       "TIM_P": "02:58", "DATE_TIME_DAT_OD_TIM_P": "01.03.2026 02:58:00",
       "TRANTYPE": "C", "ID": "557091731",
       "TECHNICAL_TRANSACTION_ID": "557091731_online"}


def _fake_get(monkeypatch, pages):
    seen = []

    def fake(path, params=None):
        seen.append((path, dict(params or {})))
        return pages[min(len(seen) - 1, len(pages) - 1)]

    monkeypatch.setattr(pb, "_get", fake)
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    return seen


def test_request_dates_use_dashes_response_dates_use_dots(monkeypatch):
    """A dash/dot mix-up gives either a parse error or a silently empty window."""
    seen = _fake_get(monkeypatch, [{"status": "SUCCESS", "type": "transactions",
                                    "exist_next_page": False, "transactions": [TXN]}])
    pb.statements("2026-03-01", "2026-03-31")
    assert seen[0][1]["startDate"] == "01-03-2026"
    assert seen[0][1]["endDate"] == "31-03-2026"
    assert pb.parse_pb_datetime("01.03.2026 02:58:00").year == 2026


def test_only_settled_transactions_are_ingested(monkeypatch):
    """PR_PR: p in-flight · t reversed · r settled · n rejected. Ingesting 'p' and
    re-syncing it later as 'r' double-counts turnover — the exact thing the release
    checklist's 'повторний імпорт не змінює обіг' is guarding."""
    rows = [dict(TXN, PR_PR=s, REF=f"r{i}") for i, s in enumerate("prtn")]
    _fake_get(monkeypatch, [{"status": "SUCCESS", "type": "transactions",
                             "exist_next_page": False, "transactions": rows}])
    out = pb.statements("2026-03-01", "2026-03-31")
    assert [r["REF"] for r in out] == ["r1"]


def test_pagination_follows_next_page_id(monkeypatch):
    page1 = {"status": "SUCCESS", "type": "transactions", "exist_next_page": True,
             "next_page_id": "620699370_online", "transactions": [TXN]}
    page2 = {"status": "SUCCESS", "type": "transactions", "exist_next_page": False,
             "next_page_id": None, "transactions": [dict(TXN, REF="557091732")]}
    seen = _fake_get(monkeypatch, [page1, page2])
    out = pb.statements("2026-03-01", "2026-03-31")
    assert len(out) == 2
    assert seen[1][1]["followId"] == "620699370_online"
    assert seen[0][1]["limit"] == 100


def test_end_of_day_batch_aborts_the_cycle(monkeypatch):
    """work_balance == 'Y' means the bank is running its end-of-day. Querying then is
    the difference between 'no data' and 'wrong data'."""
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    monkeypatch.setattr(pb, "_get", lambda path, params=None: {
        "status": "SUCCESS", "type": "settings",
        "settings": dict(SETTINGS_OK["settings"], work_balance="Y")})
    with pytest.raises(pb.PrivatbankError) as ei:
        pb.check_ready()
    assert ei.value.code == "RATE_LIMIT"


def test_non_working_phase_aborts_the_cycle(monkeypatch):
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    monkeypatch.setattr(pb, "_get", lambda path, params=None: {
        "status": "SUCCESS", "type": "settings",
        "settings": dict(SETTINGS_OK["settings"], phase="EOD")})
    with pytest.raises(pb.PrivatbankError):
        pb.check_ready()


def test_dedup_key_is_ref_plus_refn(monkeypatch):
    """The official doc, verbatim: «Для ідентифікації унікальності платіжних інструкцій
    використовуйте конкатенацію полів REF+REFN». Not ID."""
    _fake_get(monkeypatch, [{"status": "SUCCESS", "type": "transactions",
                             "exist_next_page": False, "transactions": [TXN]}])
    monkeypatch.setattr(pb, "accounts", lambda: [
        {"id": "privatbank:UA111", "external_id": "UA111", "currency": "UAH",
         "owner_scope": "fop", "title": "ФОП", "source": "privatbank"}])
    row = pb.transactions("2026-03-01", "2026-03-31")[0]
    assert row["external_id"] == "557091731|1"
    assert row["source"] == "privat_api" and row["source_family"] == "privatbank"


def test_trantype_c_is_incoming_d_is_outgoing(monkeypatch):
    rows = [TXN, dict(TXN, TRANTYPE="D", REF="557091732")]
    _fake_get(monkeypatch, [{"status": "SUCCESS", "type": "transactions",
                             "exist_next_page": False, "transactions": rows}])
    monkeypatch.setattr(pb, "accounts", lambda: [
        {"id": "privatbank:UA111", "external_id": "UA111", "currency": "UAH",
         "owner_scope": "fop", "title": "ФОП", "source": "privatbank"}])
    out = pb.transactions("2026-03-01", "2026-03-31")
    assert [r["amount_minor"] for r in out] == [500000, -500000]


def test_amounts_come_from_decimal_strings_not_floats(monkeypatch):
    _fake_get(monkeypatch, [{"status": "SUCCESS", "type": "transactions",
                             "exist_next_page": False,
                             "transactions": [dict(TXN, SUM="0.01")]}])
    monkeypatch.setattr(pb, "accounts", lambda: [
        {"id": "privatbank:UA111", "external_id": "UA111", "currency": "UAH",
         "owner_scope": "fop", "title": "ФОП", "source": "privatbank"}])
    assert pb.transactions("2026-03-01", "2026-03-31")[0]["amount_minor"] == 1


def test_counterparty_fields_are_mapped(monkeypatch):
    _fake_get(monkeypatch, [{"status": "SUCCESS", "type": "transactions",
                             "exist_next_page": False, "transactions": [TXN]}])
    monkeypatch.setattr(pb, "accounts", lambda: [
        {"id": "privatbank:UA111", "external_id": "UA111", "currency": "UAH",
         "owner_scope": "fop", "title": "ФОП", "source": "privatbank"}])
    row = pb.transactions("2026-03-01", "2026-03-31")[0]
    assert row["counterparty_raw"] == "ТОВ Ромашка"
    assert row["counterparty_iban"] == "UA999"
    assert row["counterparty_tax_id"] == "12345678"
    assert row["comment"] == "Оплата за послуги"
    assert row["doc_ref"] == "17"


def test_accounts_are_never_personal(monkeypatch):
    """AutoClient is a business product: it covers FOP and company accounts, never a
    private person's card. Labelling them 'personal' would mix a client's own money
    into their FOP turnover."""
    _fake_get(monkeypatch, [BALANCES])
    accs = pb.accounts()
    assert accs[0]["owner_scope"] in ("fop", "company")
    assert accs[0]["id"] == "privatbank:UA111"
    assert accs[0]["balance_minor"] == 1234567


def test_charset_is_pinned_in_the_content_type():
    """Probed live: without ';charset=utf8' the RESPONSE comes back cp1251 and every
    Ukrainian counterparty name lands in the ledger as mojibake."""
    assert pb.HEADERS_TEMPLATE["Content-Type"] == "application/json;charset=utf8"


def test_client_id_goes_in_a_header_not_the_query(monkeypatch):
    """In the API, ?id= means 'a client inside a ПП group'. The doc: «у разі передання
    ID не в режимі групи також буде повернуто помилку 400», so as a query param it
    breaks every single request."""
    seen = {}

    class FakeResp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"status":"SUCCESS","type":"settings","settings":{}}'

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        return FakeResp()

    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))
    monkeypatch.setattr(pb, "MIN_GAP_SEC", 0)
    monkeypatch.setattr(pb.urllib.request, "urlopen", fake_urlopen)
    pb.settings()
    assert "id=" not in seen["url"]
    assert seen["headers"]["id"] == "id1"
    assert seen["headers"]["token"] == "tok1"
    assert seen["headers"]["content-type"] == "application/json;charset=utf8"


def test_probe_explains_a_bad_token(monkeypatch):
    monkeypatch.setattr(pb, "load_creds", lambda: ("id1", "tok1"))

    def boom(path, params=None):
        raise pb.PrivatbankError("TOKEN_INVALID",
                                 "ПриватБанк: токен недійсний (VE014 INVALID_TOKEN).")

    monkeypatch.setattr(pb, "_get", boom)
    ok, msg = pb.probe()
    assert ok is False and "токен" in msg.lower()
