"""fin_reports — PDF і графіки. Головний тест: кирилиця робить round-trip, а не квадрати."""
import struct
import sys
import zlib

import pytest

import report

UA = "Звіт ФОП: приїжджають ґудзики, їжа, єдиний податок — 1 902,34 грн"


def test_font_registration_returns_a_cyrillic_family():
    assert report.register_cyrillic_font() == "DejaVuSans"


def test_pdf_renders_ukrainian_not_black_boxes(tmp_path):
    from pypdf import PdfReader
    out = report.render_pdf(tmp_path / "r.pdf", title="Тест", lines=[UA])
    got = PdfReader(str(out)).pages[0].extract_text()
    assert UA in got            # точний збіг, включно з ґ є і ї та тире
    assert "■" not in got       # режим відмови Helvetica


def test_pdf_table_keeps_ukrainian_headers(tmp_path):
    from pypdf import PdfReader
    out = report.render_pdf(tmp_path / "t.pdf", title="Підсумок", lines=[],
                            table=[["Категорія", "Сума"], ["Продукти", "1 902,34"]])
    got = PdfReader(str(out)).pages[0].extract_text()
    assert "Категорія" in got and "Продукти" in got


def test_text_after_the_table_lands_after_the_table(tmp_path):
    """Контракт для fin_docs: «Разом до сплати» підсумовує рядки, тож надрукований ПЕРЕД
    ними він хибний на папері, хоч тест «рядок присутній» і зелений."""
    from pypdf import PdfReader
    out = report.render_pdf(tmp_path / "inv.pdf", title="Рахунок", lines=["Постачальник: ФОП"],
                            table=[["№", "Послуга"], ["1", "Розробка"]],
                            lines_after=["Разом до сплати: 22 500,00 грн"])
    got = PdfReader(str(out)).pages[0].extract_text()
    assert got.index("Розробка") < got.index("Разом до сплати")


def test_the_slot_fin_docs_inspects_for_is_named_lines_after():
    """fin_docs робить inspect.signature(render_pdf) і мовчки деградує, якщо слоту немає."""
    import inspect
    assert "lines_after" in inspect.signature(report.render_pdf).parameters


def test_missing_font_raises_instead_of_silently_degrading(monkeypatch):
    """Фолбек на Helvetica НЕ прийнятний: він малює квадрати і не падає."""
    monkeypatch.setattr(report, "_DEJAVU_DIRS", ())
    monkeypatch.setitem(sys.modules, "matplotlib", None)   # `import matplotlib` -> ImportError
    with pytest.raises(RuntimeError, match="Cyrillic"):
        report.register_cyrillic_font()


def test_chart_has_no_missing_glyph_warnings(tmp_path, recwarn):
    out = report.render_chart("categories", {"Продукти": 190234, "Кафе": 45000,
                                             "Їжа на виніс": 12000}, tmp_path / "c.png")
    assert out.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    assert not [w for w in recwarn if "missing from font" in str(w.message)]


def test_cashflow_chart_accepts_ordered_months(tmp_path):
    out = report.render_chart("cashflow", {"2026-01": 120000, "2026-02": -45000,
                                           "2026-03": 300000}, tmp_path / "cf.png")
    assert out.exists() and out.stat().st_size > 1000


# ── зображення в документі (контракт для fin_docs, Задача 8) ─────────────────

def _png(path, width: int, height: int):
    """Мінімальний валідний RGB-PNG заданого розміру — без сторонніх пакетів."""
    raw = b"".join(b"\x00" + b"\x80\x40\x20" * width for _ in range(height))

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return struct.pack(">I", len(data)) + body + struct.pack(">I", zlib.crc32(body))

    path.write_bytes(b"\x89PNG\r\n\x1a\n"
                     + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw))
                     + chunk(b"IEND", b""))
    return path


def test_an_image_keeps_its_aspect_ratio(tmp_path):
    """reportlab з kind='direct' і height=None бере ПІКСЕЛЬНУ висоту оригіналу, а не
    пропорційну — кругла печатка виходить овалом. Пропорцію рахуємо самі."""
    src = _png(tmp_path / "stamp.png", 200, 100)
    flow = report._image_flowable({"path": str(src), "width_mm": 40})
    assert abs(flow.drawWidth / flow.drawHeight - 2.0) < 1e-6


def test_a_missing_image_stops_the_document(tmp_path):
    """Документ, який мовчки загубив підпис, гірший за той, що не зібрався."""
    with pytest.raises(FileNotFoundError):
        report.render_pdf(tmp_path / "d.pdf", title="Акт", lines=[],
                          images=[{"path": str(tmp_path / "nope.png")}])


def test_an_image_lands_in_the_document(tmp_path):
    from pypdf import PdfReader
    src = _png(tmp_path / "sig.png", 300, 120)
    out = report.render_pdf(tmp_path / "d.pdf", title="Акт", lines=["Підписано:"],
                            images=[{"path": str(src), "width_mm": 45,
                                     "caption": "Директор — І. Петренко"}])
    page = PdfReader(str(out)).pages[0]
    assert page.images or "/XObject" in page["/Resources"]
    assert "Петренко" in page.extract_text()
