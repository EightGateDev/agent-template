"""np_client: the parts that decide WHAT gets sent to Nova Poshta.

Every API call goes through `np.call`, so the tests replace it with a recorder and assert on
the exact methods and payloads. The point is the write paths: a dry run must never reach
Counterparty.save / InternetDocument.save, and a real run must send the money fields the
owner asked for — a wrong AfterpaymentOnGoodsCost is a customer charged the wrong amount.
"""
import json
import sys
from datetime import date
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import np_client as np  # noqa: E402

DOCS = [
    {"SenderAddress": "wh18", "Sender": "snd", "ContactSender": "cs", "CitySender": "chn",
     "CitySenderDescription": "Чернігів", "SenderAddressDescription": "Відділення №18",
     "SendersPhone": "380930000012", "PayerType": "Recipient", "PaymentMethod": "Cash",
     "CargoType": "Parcel", "Description": "Товар", "Cost": "870.00", "AfterpaymentOnGoodsCost": "870.00",
     "OptionsSeat": [{"volumetricWidth": "60", "volumetricLength": "50", "volumetricHeight": "3", "weight": "3"}]},
    {"SenderAddress": "wh18", "Sender": "snd", "ContactSender": "cs", "CitySender": "chn",
     "SendersPhone": "380930000012", "PayerType": "Recipient", "PaymentMethod": "Cash",
     "CargoType": "Parcel", "Description": "Товар", "Cost": "200.00", "AfterpaymentOnGoodsCost": "0.00",
     "OptionsSeat": [{"volumetricWidth": "60", "volumetricLength": "50", "volumetricHeight": "3", "weight": "3"}]},
    {"SenderAddress": "wh18", "Sender": "snd", "ContactSender": "cs", "CitySender": "chn",
     "SendersPhone": "380930000012", "PayerType": "Recipient", "PaymentMethod": "Cash",
     "CargoType": "Parcel", "Description": "Товар", "Cost": "200.00", "AfterpaymentOnGoodsCost": "0.00",
     "OptionsSeat": [{"volumetricWidth": "50", "volumetricLength": "40", "volumetricHeight": "3", "weight": "2"}]},
    {"SenderAddress": "wh18", "Sender": "snd", "ContactSender": "cs", "CitySender": "chn",
     "SendersPhone": "380930000012", "PayerType": "Sender", "PaymentMethod": "NonCash",
     "CargoType": "Parcel", "Description": "Аксесуар", "Cost": "100.00", "AfterpaymentOnGoodsCost": "0.00",
     "OptionsSeat": [{"volumetricWidth": "40", "volumetricLength": "50", "volumetricHeight": "3", "weight": "2"}]},
    {"SenderAddress": "other", "Sender": "snd", "ContactSender": "cs", "CitySender": "chn",
     "SendersPhone": "380930000012", "Cost": "200.00", "OptionsSeat": []},
]


@pytest.fixture
def profile():
    return np.learn_profile(DOCS, "ФОП Тест", "Тест Тест")


@pytest.fixture
def agent_dir(tmp_path, monkeypatch, profile):
    monkeypatch.setattr(np, "DATA_DIR", tmp_path / "data" / "nova_poshta")
    monkeypatch.setattr(np, "PROFILE", tmp_path / "data" / "nova_poshta" / "profile.json")
    monkeypatch.setattr(np, "CREATED", tmp_path / "data" / "nova_poshta" / "created.jsonl")
    monkeypatch.setattr(np, "FILES_DIR", tmp_path / "files" / "nova_poshta")
    monkeypatch.setattr(np, "INTL_STATE", tmp_path / "data" / "nova_poshta" / "intl.json")
    np._write_private(np.PROFILE, json.dumps(profile, ensure_ascii=False))
    monkeypatch.setenv("NOVA_POSHTA_API_KEY", "SECRETKEY123")
    return tmp_path


class Recorder:
    """Stands in for np.call: answers by (model, method) and remembers what was sent."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, model, method, props=None, key=None):
        self.calls.append((model, method, props or {}))
        ans = self.answers.get((model, method), {"success": True, "data": []})
        return ans(props) if callable(ans) else ans

    def methods(self):
        return [(m, c) for m, c, _ in self.calls]

    def props(self, model, method):
        return next(p for m, c, p in self.calls if (m, c) == (model, method))


CITY = {"success": True, "data": [{"Addresses": [
    {"Present": "м. Одеса, Одеська обл.", "MainDescription": "Одеса", "DeliveryCity": "ods", "Warehouses": "2891"},
    {"Present": "м. Нова Одеса, Миколаївська обл.", "MainDescription": "Нова Одеса", "DeliveryCity": "nods",
     "Warehouses": "20"}]}]}
WH = {"success": True, "data": [{"Number": "141", "Ref": "wh141", "Description": "Відділення №141",
                                  "PlaceMaxWeightAllowed": "30", "WarehouseStatus": "Working"}]}
SAVED_CP = {"success": True, "data": [{"Ref": "rcp", "ContactPerson": {"data": [{"Ref": "rcontact"}]}}]}
SAVED_DOC = {"success": True, "data": [{"Ref": "docref", "IntDocNumber": "20450000000001",
                                         "CostOnSite": 93, "EstimatedDeliveryDate": "2026-10-08"}]}


def _rec(extra=None):
    answers = {("Address", "searchSettlements"): CITY, ("Address", "getWarehouses"): WH,
               ("Counterparty", "save"): SAVED_CP, ("InternetDocument", "save"): SAVED_DOC}
    answers.update(extra or {})
    return Recorder(answers)


CREATE = ["create", "--last", "Петренко", "--first", "Олена", "--phone", "068 123 45 67",
          "--city", "Одеса", "--warehouse", "141", "--size", "40x50"]


# ── pure helpers ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("raw,ok", [("0681234567", "380681234567"), ("+38 (068) 123-45-67", "380681234567"),
                                    ("681234567", "380681234567"), ("380681234567", "380681234567")])
def test_phone_normalized(raw, ok):
    assert np.normalize_phone(raw) == ok


@pytest.mark.parametrize("raw", ["12345", "+48 123 456 789", ""])
def test_bad_phone_is_refused_not_guessed(raw):
    with pytest.raises(np.NPError):
        np.normalize_phone(raw)


def test_latin_name_refused():
    with pytest.raises(np.NPError):
        np.check_name("Petrenko", "Прізвище")
    assert np.check_name("Петренко-Мельник", "Прізвище") == "Петренко-Мельник"
    assert np.check_name("Сонʼя", "Імʼя") == "Сонʼя"


def test_money_needs_exactly_one_mode(profile):
    with pytest.raises(np.NPError):
        np.money(None, False, None, profile)
    with pytest.raises(np.NPError):
        np.money("870", True, None, profile)
    assert np.money("870", False, None, profile) == ("870", "870")
    assert np.money(None, True, None, profile) == ("200", "")       # learned prepaid declared value
    assert np.money(None, True, "350", profile) == ("350", "")


def test_learn_picks_habits_from_history(profile):
    s, d = profile["sender"], profile["defaults"]
    assert s["address_ref"] == "wh18" and s["counterparty_ref"] == "snd" and s["phone"] == "380930000012"
    assert d["payer_type"] == "Recipient" and d["payment_method"] == "Cash" and d["description"] == "Товар"
    assert d["prepaid_cost"] == "200"
    # 60x50 seen twice; 50x40 and 40x50 are ONE box typed both ways — named by the painting size
    assert profile["presets"]["50x60"] == {"w": "60", "l": "50", "h": "3", "weight": "3", "seen": 2}
    assert profile["presets"]["40x50"] == {"w": "50", "l": "40", "h": "3", "weight": "2", "seen": 2}


def test_preset_names_stay_unique():
    taken = {"40x50"}
    assert np.preset_name("50", "40", "5", "4", taken) == "40x50-h5"
    taken.add("40x50-h3")
    assert np.preset_name("50", "40", "3", "3", taken) == "40x50-h3-3kg"


def test_size_preset_accepts_either_orientation(profile):
    seat = np.seat_from("60x50", None, None, profile)
    # width = менша сторона: 100×70 з width=100 НП відхиляє
    assert seat == {"volumetricWidth": "50", "volumetricLength": "60", "volumetricHeight": "3", "weight": "3"}
    assert np.seat_from("50х40", None, None, profile)["weight"] == "2"
    d = np.seat_from(None, "100x70x3", "6", profile)
    assert (d["volumetricWidth"], d["volumetricLength"]) == ("70", "100")
    with pytest.raises(np.NPError):
        np.seat_from("99x99", None, None, profile)
    assert np.seat_from(None, "50х40х3", "2,5", profile)["weight"] == "2.5"


def test_build_document_only_sends_afterpay_for_cod(profile):
    rcp = {"counterparty_ref": "r", "contact_ref": "c", "phone": "380681234567"}
    seat = np.seat_from("50x60", None, None, profile)
    cod = np.build_document(profile, rcp, "ods", "wh141", seat, "870", "870", None, None, None, date(2026, 10, 6))
    pre = np.build_document(profile, rcp, "ods", "wh141", seat, "200", "", None, None, None, date(2026, 10, 6))
    assert cod["AfterpaymentOnGoodsCost"] == "870" and cod["Cost"] == "870"
    assert "AfterpaymentOnGoodsCost" not in pre and pre["Cost"] == "200"
    assert cod["SenderAddress"] == "wh18" and cod["RecipientAddress"] == "wh141" and cod["DateTime"] == "06.10.2026"
    assert cod["ServiceType"] == "WarehouseWarehouse" and cod["OptionsSeat"] == [seat]


# ── command paths ────────────────────────────────────────────────────────────

def test_create_without_confirm_writes_nothing(agent_dir, monkeypatch, capsys):
    rec = _rec()
    monkeypatch.setattr(np, "call", rec)
    assert np.main(CREATE + ["--cod", "870"]) == 0
    out = capsys.readouterr().out
    assert "DRY-RUN" in out and "контроль оплати 870" in out
    assert ("Counterparty", "save") not in rec.methods()
    assert ("InternetDocument", "save") not in rec.methods()
    assert not np.CREATED.exists()


def test_create_confirm_sends_and_journals(agent_dir, monkeypatch, capsys):
    rec = _rec()
    monkeypatch.setattr(np, "call", rec)
    assert np.main(CREATE + ["--cod", "870", "--order", "A-1", "--confirm"]) == 0
    assert rec.methods()[-2:] == [("Counterparty", "save"), ("InternetDocument", "save")]
    cp = rec.props("Counterparty", "save")
    assert (cp["LastName"], cp["FirstName"], cp["Phone"]) == ("Петренко", "Олена", "380681234567")
    doc = rec.props("InternetDocument", "save")
    assert doc["Recipient"] == "rcp" and doc["ContactRecipient"] == "rcontact" and doc["CityRecipient"] == "ods"
    assert doc["AfterpaymentOnGoodsCost"] == "870" and doc["OptionsSeat"][0]["weight"] == "2"
    assert "20450000000001" in capsys.readouterr().out
    rows = np.journal_rows()
    assert rows[-1]["ttn"] == "20450000000001" and rows[-1]["order"] == "A-1"


def test_same_order_never_gets_a_second_ttn(agent_dir, monkeypatch, capsys):
    monkeypatch.setattr(np, "call", _rec())
    assert np.main(CREATE + ["--prepaid", "--order", "A-2", "--confirm"]) == 0
    rec = _rec()
    monkeypatch.setattr(np, "call", rec)
    assert np.main(CREATE + ["--prepaid", "--order", "A-2", "--confirm"]) == 2
    assert ("InternetDocument", "save") not in rec.methods()
    assert "уже є" in capsys.readouterr().out


def test_ambiguous_city_asks_instead_of_guessing(agent_dir, monkeypatch, capsys):
    two = {"success": True, "data": [{"Addresses": [
        {"Present": "с. Миколаївка, Сумська обл.", "MainDescription": "Миколаївка", "DeliveryCity": "a", "Warehouses": "1"},
        {"Present": "с. Миколаївка, Донецька обл.", "MainDescription": "Миколаївка", "DeliveryCity": "b", "Warehouses": "1"}]}]}
    rec = _rec({("Address", "searchSettlements"): two})
    monkeypatch.setattr(np, "call", rec)
    argv = [x if x != "Одеса" else "Миколаївка" for x in CREATE] + ["--prepaid", "--confirm"]
    assert np.main(argv) == 2
    assert "кілька варіантів" in capsys.readouterr().out
    assert ("Counterparty", "save") not in rec.methods()


def test_overweight_for_postomat_refused(agent_dir, monkeypatch):
    small = {"success": True, "data": [{"Number": "141", "Ref": "p", "Description": "Поштомат №141",
                                         "PlaceMaxWeightAllowed": "1", "WarehouseStatus": "Working"}]}
    rec = _rec({("Address", "getWarehouses"): small})
    monkeypatch.setattr(np, "call", rec)
    assert np.main(CREATE + ["--prepaid", "--confirm"]) == 2
    assert ("Counterparty", "save") not in rec.methods()


def test_delete_refuses_a_shipment_already_moving(agent_dir, monkeypatch, capsys):
    moving = {"success": True, "data": [{"Number": "2045", "StatusCode": "5", "Status": "Прямує до міста",
                                          "RefEW": "x"}]}
    rec = _rec({("TrackingDocument", "getStatusDocuments"): moving})
    monkeypatch.setattr(np, "call", rec)
    assert np.main(["delete", "2045", "--confirm"]) == 2
    assert ("InternetDocument", "delete") not in rec.methods()


def test_delete_created_needs_confirm_and_uses_the_document_ref(agent_dir, monkeypatch):
    # RefEW from tracking is all zeros for a draft — the document Ref comes from the list.
    fresh = {"success": True, "data": [{"Number": "2045", "StatusCode": "1",
                                        "RefEW": "00000000-0000-0000-0000-000000000000"}]}
    listing = {"success": True, "data": [{"IntDocNumber": "2045", "Ref": "doc-ref"}], "info": {"totalCount": 1}}
    rec = _rec({("TrackingDocument", "getStatusDocuments"): fresh, ("InternetDocument", "getDocumentList"): listing})
    monkeypatch.setattr(np, "call", rec)
    assert np.main(["delete", "2045"]) == 0
    assert ("InternetDocument", "delete") not in rec.methods()
    assert np.main(["delete", "2045", "--confirm"]) == 0
    assert rec.props("InternetDocument", "delete") == {"DocumentRefs": "doc-ref"}


def test_delete_prefers_the_ref_we_journaled_at_creation(agent_dir, monkeypatch):
    np.journal({"event": "created", "ttn": "2046", "ref": "journal-ref", "order": "X"})
    fresh = {"success": True, "data": [{"Number": "2046", "StatusCode": "1", "RefEW": "0"}]}
    rec = _rec({("TrackingDocument", "getStatusDocuments"): fresh})
    monkeypatch.setattr(np, "call", rec)
    assert np.main(["delete", "2046", "--confirm"]) == 0
    assert rec.props("InternetDocument", "delete") == {"DocumentRefs": "journal-ref"}
    assert np.ttn_for_order("X") is None


def test_status_never_prints_the_key(agent_dir, monkeypatch, capsys):
    rec = _rec({("Counterparty", "getCounterparties"): {"success": True, "data": [
        {"Description": "ФОП Тест", "OwnershipFormDescription": "ФОП"}]}})
    monkeypatch.setattr(np, "call", rec)
    assert np.main(["status"]) == 0
    out = capsys.readouterr().out
    assert "STATE=ok" in out and "SECRETKEY123" not in out


def test_no_key_state(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("NOVA_POSHTA_API_KEY", raising=False)
    monkeypatch.setattr(np, "AGENT_DIR", tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(np.Path, "home", staticmethod(lambda: tmp_path))
    assert np.main(["status"]) == 3
    assert "STATE=no_key" in capsys.readouterr().out


def test_bad_key_is_named(monkeypatch):
    monkeypatch.setattr(np, "_post", lambda payload, timeout=40: {"success": False, "errors": ["API key expired"]})
    monkeypatch.setenv("NOVA_POSHTA_API_KEY", "k")
    with pytest.raises(np.NPError) as e:
        np.call("Counterparty", "getCounterparties")
    assert e.value.code == 3 and "bad_key" in str(e.value)


def test_label_refuses_non_pdf(agent_dir, monkeypatch):
    class Resp:
        def __init__(self, body): self.body = body
        def read(self): return self.body
        def __enter__(self): return self
        def __exit__(self, *a): return False
    monkeypatch.setattr(np.urllib.request, "urlopen", lambda req, timeout=60: Resp(b"<html>not found</html>"))
    assert np.main(["label", "20450000000001"]) == 1
    monkeypatch.setattr(np.urllib.request, "urlopen", lambda req, timeout=60: Resp(b"%PDF-1.4 fake"))
    assert np.main(["label", "20450000000001"]) == 0
    assert (np.FILES_DIR / "marking_20450000000001.pdf").read_bytes().startswith(b"%PDF")


# ── international (Nova Post v.1.0) ──────────────────────────────────────────

UA18 = {"id": 11841, "number": "26/18", "name": "Відділення №18 (до 30 кг на одне місце): вул. П'ятницька, 49",
        "status": "Working"}
UA180 = {"id": 99, "number": "26/180", "name": "Відділення №180: вул. Інша, 1", "status": "Working"}
PRAHA_SMALL = {"id": 2007654, "name": "PRAHA 3", "address": "Francouzská 164/108", "status": "Working",
               "maxLengthPlaceRecipient": 1200, "maxWidthPlaceRecipient": 700, "maxHeightPlaceRecipient": 700,
               "maxWeightPlaceRecipient": 30000}
PRAHA_BIG = {"id": 1834946, "name": "PRAHA 2", "address": "Za Poříčskou Bránou 256/6", "status": "Working",
             "maxLengthPlaceRecipient": 1200, "maxWidthPlaceRecipient": 800, "maxHeightPlaceRecipient": 1800,
             "maxWeightPlaceRecipient": 30000}
CALC_SENDER = {"scheduledDeliveryDate": None, "services": [
    {"payerType": "Sender", "price": 950, "cost": 950, "currencyCode": "UAH", "deliveryTypeName": "standard",
     "recipientPayerFeesCustomsCost": 0, "senderPayerFeesCustomsCost": 0}], "messageForFeesCustomsCost": ""}
CALC_RECIPIENT = {"scheduledDeliveryDate": "2026-10-15T06:00:00.000000Z", "services": [
    {"serviceName": "Commission from declared value", "amount": 96.84, "cost": 0, "currencyCode": "CZK"},
    {"serviceName": "Parcel delivery (international, small)", "cost": 450, "currencyCode": "CZK"}]}


class IntlRecorder:
    def __init__(self, calc=CALC_SENDER, ua=(UA18, UA180), foreign=(PRAHA_SMALL, PRAHA_BIG), calc_error=None):
        self.calls, self.calc, self.ua, self.foreign, self.calc_error = [], calc, ua, foreign, calc_error

    def __call__(self, method, path, body=None, query=None, jwt=None, timeout=40):
        self.calls.append((method, path, body, query, jwt))
        if path == "/clients/authorization":
            return {"jwt": "JWT-1"}
        if path == "/divisions":
            return {"items": list(self.ua if query["countryCodes[]"] == "UA" else self.foreign)}
        if path == "/shipments/calculations":
            if self.calc_error:
                raise np.NPError(self.calc_error)
            return self.calc
        raise AssertionError(path)

    def bodies(self):
        return [b for m, p, b, q, j in self.calls if p == "/shipments/calculations"]


def test_intl_seat_preset_and_explicit(profile):
    s = np.intl_seat("80x100x3:6", profile)
    assert (s["l"], s["w"], s["h"], s["kg"]) == (100, 80, 3, 6)
    p = np.intl_seat("50x60", profile)
    assert (p["l"], p["w"], p["h"], p["kg"]) == (60, 50, 3, 3)
    with pytest.raises(np.NPError):
        np.intl_seat("80x100", profile)  # нема такого пресету і нема ваги — не вгадуємо
    with pytest.raises(np.NPError):
        np.intl_seat("80x100x3:кг", profile)


def test_intl_parcel_units_mm_grams_rounded():
    p = np.intl_parcel({"l": 100, "w": 80, "h": 3, "kg": 6.004}, 200)
    assert (p["length"], p["width"], p["height"]) == (1000, 800, 30)
    assert p["actualWeight"] == 6000 and p["volumetricWeight"] == 6000 and p["insuranceCost"] == 200


def test_intl_division_must_fit_every_seat():
    big = {"l": 100, "w": 80, "h": 3, "kg": 6}
    assert np.intl_pick_division([PRAHA_SMALL, PRAHA_BIG], [big]) == PRAHA_BIG
    assert np.intl_pick_division([PRAHA_SMALL], [big]) is None
    assert np.intl_pick_division([{**PRAHA_BIG, "status": "Closed"}], [big]) is None


def test_intl_quote_sums_only_charged_lines():
    q = np.intl_quote(CALC_RECIPIENT)
    assert q["total"] == 450 and q["currency"] == "CZK" and q["date"] == "15.10.2026"
    assert np.intl_quote(CALC_SENDER)["tariff"] == "standard"


def test_intl_price_one_parcel_per_shipment(agent_dir, monkeypatch, capsys):
    rec = IntlRecorder()
    monkeypatch.setattr(np, "_intl_http", rec)
    rc = np.main(["intl-price", "--country", "cz", "--city", "Praha", "--seat", "80x100x3:6",
                  "--seat", "50x60", "--seat", "40x50", "--combined"])
    out = capsys.readouterr().out
    assert rc == 0
    bodies = rec.bodies()
    assert len(bodies) == 4  # 3 окремі посилки + «одна коробка»
    assert all(len(b["parcels"]) == 1 for b in bodies)
    assert all(b["sender"] == {"countryCode": "UA", "divisionId": 11841} for b in bodies)  # №18, не №180
    assert all(b["recipient"] == {"countryCode": "CZ", "divisionId": 1834946} for b in bodies)
    assert all(b["payerType"] == "Sender" and "deliveryTypes" not in b for b in bodies)
    assert bodies[-1]["parcels"][0]["height"] == 90 and bodies[-1]["parcels"][0]["actualWeight"] == 11000
    assert "Разом за 3 окремих посилок: 2850 грн" in out and "одна коробка" in out
    assert "SECRETKEY123" not in out and "JWT-1" not in out
    # кеш відділення відправки: вдруге /divisions для UA не питаємо
    rec2 = IntlRecorder()
    monkeypatch.setattr(np, "_intl_http", rec2)
    np.main(["intl-price", "--country", "CZ", "--city", "Praha", "--seat", "40x50"])
    assert not any(q and q.get("countryCodes[]") == "UA" for m, p, b, q, j in rec2.calls)


def test_intl_price_refuses_ukraine_and_missing_city(agent_dir, monkeypatch):
    monkeypatch.setattr(np, "_intl_http", IntlRecorder())
    assert np.main(["intl-price", "--country", "UA", "--city", "Київ", "--seat", "40x50"]) == 2
    assert np.main(["intl-price", "--country", "CZ", "--seat", "40x50"]) == 2


def test_intl_price_reports_np_error_per_seat(agent_dir, monkeypatch, capsys):
    monkeypatch.setattr(np, "_intl_http", IntlRecorder(calc_error="❌ Nova Post (422): щось не так"))
    assert np.main(["intl-price", "--country", "CZ", "--city", "Praha", "--seat", "40x50"]) == 2
    assert "не пораховано: ❌ Nova Post (422): щось не так" in capsys.readouterr().out


def test_intl_no_access_state(monkeypatch):
    def deny(method, path, body=None, query=None, jwt=None, timeout=40):
        raise np.NPError("❌ Nova Post (401): Unauthorized", 3)
    monkeypatch.setattr(np, "_intl_http", deny)
    monkeypatch.setenv("NOVA_POSHTA_API_KEY", "k" * 32)
    with pytest.raises(np.NPError) as e:
        np.intl_jwt()
    assert "STATE=intl_no_access" in str(e.value)
