"""fin_docs — рендер рахунку й акта. Реквізити обовʼязкові, кирилиця мусить вижити."""
import sys
from pathlib import Path

import pytest
from pypdf import PdfReader

import doc

REQUISITES = {
    "fop_full_name": "Шевченко Тарас Григорович",
    "fop_rnokpp": "1234567890",
    "fop_address": "м. Київ, вул. Хрещатик, 1",
    "fop_iban": "UA213223130000026007233566001",
    "fop_bank": "АТ КБ «ПриватБанк»",
    "fop_vat": "Без ПДВ",
}


@pytest.fixture
def conn(tmp_path):
    c = doc.connect(str(tmp_path / "ledger.db"))
    c.execute("CREATE TABLE IF NOT EXISTS client_profile(key TEXT PRIMARY KEY, value TEXT, "
              "updated_at TEXT)")
    for key, value in REQUISITES.items():
        c.execute("INSERT OR REPLACE INTO client_profile(key, value, updated_at) "
                  "VALUES(?,?,'2026-07-29')", (key, value))
    return c


def test_items_are_parsed_into_integer_minor_units():
    items = doc.parse_items("Розробка|посл.|1|15000,00;Підтримка|міс|2|3000")
    assert items[0]["price_minor"] == 1500000 and items[0]["sum_minor"] == 1500000
    assert items[1]["qty"] == "2" and items[1]["sum_minor"] == 600000


def test_fractional_quantity_still_lands_on_an_integer_sum():
    items = doc.parse_items("Консультація|год|1,5|2000,00")
    assert items[0]["sum_minor"] == 300000


def test_invoice_is_refused_without_requisites(tmp_path):
    bare = doc.connect(str(tmp_path / "bare.db"))
    bare.execute("CREATE TABLE IF NOT EXISTS client_profile(key TEXT PRIMARY KEY, value TEXT, "
                 "updated_at TEXT)")
    with pytest.raises(SystemExit):
        doc.issue_invoice(bare, "ТОВ Ромашка", doc.parse_items("Послуга|посл.|1|100"),
                          out_dir=str(tmp_path))


def test_the_refusal_names_every_missing_requisite_and_the_command_to_set_it(tmp_path, capsys):
    """Відмова мусить бути виконуваною: агент копіює рядок і питає клієнта рівно те, чого бракує."""
    bare = doc.connect(str(tmp_path / "bare.db"))
    bare.execute("CREATE TABLE IF NOT EXISTS client_profile(key TEXT PRIMARY KEY, value TEXT, "
                 "updated_at TEXT)")
    bare.execute("INSERT INTO client_profile(key,value,updated_at) "
                 "VALUES('fop_full_name','Шевченко Тарас Григорович','2026-07-29')")
    with pytest.raises(SystemExit):
        doc.require_requisites(bare)
    err = capsys.readouterr().err
    assert "fop_full_name" not in err                     # цей уже є — не проси вдруге
    for key in ("fop_rnokpp", "fop_address", "fop_iban", "fop_bank", "fop_vat"):
        assert f"ledger.py profile set {key}" in err


def test_a_missing_requisite_is_reported_even_when_the_renderer_is_gone(tmp_path, monkeypatch,
                                                                       capsys):
    """Порядок перевірок усередині issue_invoice — не косметика.

    Якщо рендерер резолвиться ПЕРШИМ, то на дереві без fin_reports кожен тест, що чекає
    SystemExit, зеленіє з неправильної причини, а клієнт чує «немає рендерера» замість
    «дай IBAN». Реквізити → підпис → рендерер, і все це до видачі номера.
    """
    def no_renderer():
        print("рендерера немає", file=sys.stderr)
        raise SystemExit(3)

    monkeypatch.setattr(doc, "_renderer", no_renderer)
    bare = doc.connect(str(tmp_path / "bare.db"))
    with pytest.raises(SystemExit):
        doc.issue_invoice(bare, "A", doc.parse_items("X|посл.|1|100"), out_dir=str(tmp_path))
    err = capsys.readouterr().err
    assert "ledger.py profile set fop_iban" in err
    assert "рендерера немає" not in err


def test_invoice_pdf_carries_iban_total_and_the_amount_in_words(conn, tmp_path):
    result = doc.issue_invoice(conn, "ТОВ «Ромашка»",
                               doc.parse_items("Розробка|посл.|1|15000,00"),
                               out_dir=str(tmp_path))
    assert result["number"] == 1 and result["total_minor"] == 1500000
    text = PdfReader(result["path"]).pages[0].extract_text()
    assert "UA213223130000026007233566001" in text
    assert "п'ятнадцять тисяч гривень" in text
    assert "Без ПДВ" in text
    assert "■" not in text


def test_act_inherits_the_invoice_and_prints_the_customer_signature_block(conn, tmp_path):
    inv = doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("Розробка|посл.|1|15000,00"),
                            out_dir=str(tmp_path))
    act = doc.issue_act(conn, invoice_no=inv["number"], out_dir=str(tmp_path))
    assert act["doc_ref"] == str(inv["number"])
    text = PdfReader(act["path"]).pages[0].extract_text()
    assert "посада" in text          # рядок підпису замовника друкується за замовчуванням
    assert "претензій" in text


def test_one_sided_act_needs_an_explicit_client_confirmation(conn, tmp_path):
    inv = doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("Розробка|посл.|1|100"),
                            out_dir=str(tmp_path))
    with pytest.raises(SystemExit):
        doc.issue_act(conn, invoice_no=inv["number"], one_sided=True, out_dir=str(tmp_path))
    conn.execute("INSERT OR REPLACE INTO client_profile(key,value,updated_at) "
                 "VALUES('act_one_sided_allowed','yes','2026-07-29')")
    act = doc.issue_act(conn, invoice_no=inv["number"], one_sided=True, out_dir=str(tmp_path))
    assert "посада" not in PdfReader(act["path"]).pages[0].extract_text()


def test_the_refused_one_sided_act_did_not_burn_a_number(conn, tmp_path):
    """Відмова мусить статись ДО issue_number, інакше в серії лишається дірка."""
    inv = doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|100"),
                            out_dir=str(tmp_path))
    with pytest.raises(SystemExit):
        doc.issue_act(conn, invoice_no=inv["number"], one_sided=True, out_dir=str(tmp_path))
    act = doc.issue_act(conn, invoice_no=inv["number"], out_dir=str(tmp_path))
    assert act["number"] == 1


def test_act_for_a_missing_invoice_is_refused(conn, tmp_path):
    with pytest.raises(SystemExit):
        doc.issue_act(conn, invoice_no=999, out_dir=str(tmp_path))


def test_act_for_a_cancelled_invoice_is_refused(conn, tmp_path):
    inv = doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|100"),
                            out_dir=str(tmp_path))
    doc.cancel(conn, "invoice", "", inv["year"], inv["number"])
    with pytest.raises(SystemExit):
        doc.issue_act(conn, invoice_no=inv["number"], out_dir=str(tmp_path))


def test_list_documents_shows_status_and_number(conn, tmp_path):
    doc.issue_invoice(conn, "A", doc.parse_items("X|посл.|1|100"),
                      issued_at="2026-03-01", out_dir=str(tmp_path))
    rows = doc.list_documents(conn, year=2026)
    assert rows[0]["kind"] == "invoice" and rows[0]["status"] == "issued"


def _recorder(captured, *, with_slot):
    """Fake render_pdf, with and without the post-table `lines_after` block."""
    if with_slot:
        def fake(out_path, title, lines, table=None, images=None, lines_after=None):
            captured.update(lines=lines, table=table, images=images, lines_after=lines_after)
            Path(out_path).write_bytes(b"%PDF-1.4\n")
            return Path(out_path)
    else:
        def fake(out_path, title, lines, table=None, images=None):
            captured.update(lines=lines, table=table, images=images, lines_after=None)
            Path(out_path).write_bytes(b"%PDF-1.4\n")
            return Path(out_path)
    return fake


def test_totals_are_printed_after_the_items_they_sum(conn, tmp_path, monkeypatch):
    """Рахунок, де «Разом до сплати» стоїть ВИЩЕ за перелік позицій, зіпсований.

    Тест не про наявність рядка, а про його МІСЦЕ: усі попередні перевірки шукали підрядок
    і зеленіли на документі з підсумком над таблицею.
    """
    captured = {}
    monkeypatch.setattr(doc, "_renderer", lambda: _recorder(captured, with_slot=True))
    doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|15000,00"),
                      out_dir=str(tmp_path))
    assert not any("Разом до сплати" in line for line in captured["lines"])
    assert any("Разом до сплати" in line for line in captured["lines_after"])
    assert any("Прописом" in line for line in captured["lines_after"])
    assert any("Підпис" in line for line in captured["lines_after"])
    assert any("Постачальник" in line for line in captured["lines"])   # шапка лишається вгорі


def test_the_act_signature_block_also_lands_after_the_table(conn, tmp_path, monkeypatch):
    captured = {}
    inv = doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|100"),
                            out_dir=str(tmp_path))
    monkeypatch.setattr(doc, "_renderer", lambda: _recorder(captured, with_slot=True))
    doc.issue_act(conn, invoice_no=inv["number"], out_dir=str(tmp_path))
    assert any("посада" in line for line in captured["lines_after"])
    assert any("претензій" in line for line in captured["lines_after"])


def test_an_older_renderer_without_the_slot_still_produces_a_document(conn, tmp_path,
                                                                     monkeypatch):
    """Деградація, а не падіння: підсумок повертається в тіло, документ виходить."""
    captured = {}
    monkeypatch.setattr(doc, "_renderer", lambda: _recorder(captured, with_slot=False))
    doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|15000,00"),
                      out_dir=str(tmp_path))
    assert captured["lines_after"] is None
    assert any("Разом до сплати" in line for line in captured["lines"])


# ── підпис і печатка (спека §7) ──────────────────────────────────────────────

def _png(path, size=(120, 60)):
    """Найменший валідний PNG без залежностей — reportlab читає його розмір із IHDR."""
    import struct
    import zlib

    w, h = size
    raw = b"".join(b"\x00" + b"\xff\xff\xff" * w for _ in range(h))

    def chunk(tag, body):
        return (struct.pack(">I", len(body)) + tag + body
                + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF))

    path.write_bytes(
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b""))
    return path


def test_a_document_without_a_signature_still_prints_the_manual_line(conn, tmp_path):
    """Дефолт — рядок «Підпис ____». Порожній підпис НЕ підставляється картинкою нізвідки."""
    result = doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|100"),
                               out_dir=str(tmp_path))
    text = PdfReader(result["path"]).pages[0].extract_text()
    assert "Підпис" in text
    assert doc.show_assets(conn) == {"signature": None, "stamp": None}


def test_setting_a_signature_copies_it_into_the_agents_own_dir(conn, tmp_path, monkeypatch):
    """Клієнт кинув файл у Telegram → tg_file_reader --save-to /tmp/... → `assets set`.
    /tmp вичищається, тож файл треба СКОПІЮВАТИ до себе, а не запамʼятати шлях у нього."""
    monkeypatch.setenv("AGENT_DIR", str(tmp_path / "agent"))
    src = _png(tmp_path / "signature.png")
    saved = doc.set_asset(conn, "signature", str(src))
    stored = Path(saved["path"])
    assert stored.exists() and stored.parent == doc.assets_dir()
    src.unlink()                                   # /tmp прибрали
    assert Path(doc.show_assets(conn)["signature"]).exists()


def test_invoice_embeds_the_signature_and_stamp_when_configured(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path / "agent"))
    doc.set_asset(conn, "signature", str(_png(tmp_path / "sig.png")))
    doc.set_asset(conn, "stamp", str(_png(tmp_path / "stamp.png", size=(90, 90))))
    result = doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|100"),
                               out_dir=str(tmp_path))
    page = PdfReader(result["path"]).pages[0]
    xobjects = page["/Resources"].get("/XObject", {})
    images = [k for k, v in xobjects.items() if v.get_object()["/Subtype"] == "/Image"]
    assert len(images) == 2, f"у PDF мало бути два зображення, є {len(images)}"
    assert "Підпис ______" not in page.extract_text()   # ручний рядок замінено


def test_act_carries_the_same_signature(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path / "agent"))
    doc.set_asset(conn, "signature", str(_png(tmp_path / "sig.png")))
    inv = doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|100"),
                            out_dir=str(tmp_path))
    act = doc.issue_act(conn, invoice_no=inv["number"], out_dir=str(tmp_path))
    xobjects = PdfReader(act["path"]).pages[0]["/Resources"].get("/XObject", {})
    assert xobjects, "акт мусить нести той самий підпис, що й рахунок"


def test_a_non_image_is_refused_before_it_reaches_the_renderer(conn, tmp_path, monkeypatch):
    """reportlab на SVG/HEIC кидає виняток ПОСЕРЕД рендера — тобто після того, як номер
    документа вже видано й спалено. Відмовляти треба на вході."""
    monkeypatch.setenv("AGENT_DIR", str(tmp_path / "agent"))
    bad = tmp_path / "signature.svg"
    bad.write_text("<svg/>", encoding="utf-8")
    with pytest.raises(SystemExit):
        doc.set_asset(conn, "signature", str(bad))


def test_a_configured_but_deleted_signature_is_a_hard_error(conn, tmp_path, monkeypatch):
    """Мовчки надрукувати документ БЕЗ підпису, який клієнт вважає підписаним, — гірше
    за відмову: він відправить його замовнику й дізнається про це від замовника."""
    monkeypatch.setenv("AGENT_DIR", str(tmp_path / "agent"))
    doc.set_asset(conn, "signature", str(_png(tmp_path / "sig.png")))
    Path(doc.show_assets(conn)["signature"]).unlink()
    with pytest.raises(SystemExit):
        doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|100"),
                          out_dir=str(tmp_path))


def test_a_deleted_signature_does_not_burn_a_number_either(conn, tmp_path, monkeypatch):
    """Той самий інваріант, що й у односторонньому акті: відмова ДО видачі номера."""
    monkeypatch.setenv("AGENT_DIR", str(tmp_path / "agent"))
    doc.set_asset(conn, "signature", str(_png(tmp_path / "sig.png")))
    Path(doc.show_assets(conn)["signature"]).unlink()
    with pytest.raises(SystemExit):
        doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|100"),
                          out_dir=str(tmp_path))
    doc.clear_asset(conn, "signature")
    result = doc.issue_invoice(conn, "ТОВ «Ромашка»", doc.parse_items("X|посл.|1|100"),
                               out_dir=str(tmp_path))
    assert result["number"] == 1


def test_clear_removes_both_the_key_and_the_file(conn, tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path / "agent"))
    doc.set_asset(conn, "signature", str(_png(tmp_path / "sig.png")))
    stored = Path(doc.show_assets(conn)["signature"])
    assert doc.clear_asset(conn, "signature") is True
    assert not stored.exists() and doc.show_assets(conn)["signature"] is None
