"""PDF: слова → рядки. Найтихіший клас багів у розборі виписок живе саме тут."""
import pytest
from readers import pdf_reader


def W(text, x0, top, height=9.0):
    return {"text": text, "x0": float(x0), "x1": float(x0) + 6.0 * len(text),
            "top": float(top), "bottom": float(top) + height, "height": height}


HEADER = [W("Дата", 30, 100), W("Призначення", 120, 100),
          W("Сума", 400, 100), W("Контрагент", 470, 100)]
TOKENS = {"dt": ["дата"], "nazn": ["призначення"], "summa": ["сума"],
          "namecor": ["контрагент"]}


def test_words_group_into_rows_by_vertical_position():
    words = HEADER + [
        W("01.03.2026", 30, 120), W("Оплата", 120, 120), W("-249,00", 400, 120),
        W("ТОВ", 470, 120),
        W("02.03.2026", 30, 140), W("Оренда", 120, 140), W("-1200,00", 400, 140),
        W("ФОП", 470, 140),
    ]
    rows, cols = pdf_reader.words_to_rows(words, TOKENS)
    assert cols == {"dt": 0, "nazn": 1, "summa": 2, "namecor": 3}
    assert rows[0][0] == "01.03.2026" and rows[0][2] == "-249,00"
    assert rows[1][1] == "Оренда"


def test_a_wrapped_description_merges_into_the_previous_row():
    """The single biggest source of silent corruption in statement parsing: a wrapped
    description becomes a second row, and either the amount column is empty (a lost
    transaction) or the text lands on the wrong payment."""
    words = HEADER + [
        W("01.03.2026", 30, 120), W("Оплата за", 120, 120), W("-249,00", 400, 120),
        W("послуги зв'язку", 120, 133),                    # continuation, no date
        W("02.03.2026", 30, 155), W("Оренда", 120, 155), W("-1200,00", 400, 155),
    ]
    rows, _ = pdf_reader.words_to_rows(words, TOKENS)
    assert len(rows) == 2
    assert rows[0][1] == "Оплата за послуги зв'язку"


def test_a_repeated_page_header_is_dropped():
    """Every page reprints the column header; without this filter one bogus row per
    page enters the ledger."""
    words = HEADER + [
        W("01.03.2026", 30, 120), W("Оплата", 120, 120), W("-249,00", 400, 120),
        W("Дата", 30, 300), W("Призначення", 120, 300), W("Сума", 400, 300),
        W("Контрагент", 470, 300),
        W("02.03.2026", 30, 320), W("Оренда", 120, 320), W("-1200,00", 400, 320),
    ]
    rows, _ = pdf_reader.words_to_rows(words, TOKENS)
    assert [r[0] for r in rows] == ["01.03.2026", "02.03.2026"]


def test_a_word_is_assigned_by_its_centre_not_its_left_edge():
    """Numbers are right-aligned: an amount's x0 often sits left of its own column."""
    words = HEADER + [W("01.03.2026", 30, 120), W("Оплата", 120, 120),
                      W("-1 234 567,89", 372, 120)]
    rows, cols = pdf_reader.words_to_rows(words, TOKENS)
    assert rows[0][cols["summa"]] == "-1 234 567,89"


def test_columns_extend_to_the_midpoint_between_neighbours():
    bands = pdf_reader.column_bands(HEADER)
    assert len(bands) == 4
    assert bands[0][0] < 30 and bands[0][1] > 30
    for (lo, hi, _i), (lo2, _hi2, _j) in zip(bands, bands[1:]):
        assert hi <= lo2 + 0.01


def test_no_header_found_returns_empty():
    assert pdf_reader.words_to_rows([W("привіт", 10, 10)], TOKENS) == ([], {})


def test_totals_row_survives_extraction_and_is_dropped_by_the_profile():
    """words_to_rows keeps it (it is a real line); the date filter in the profile is
    what stops 'Всього' entering the ledger as a transaction.

    A dateless line with an AMOUNT is a totals line, not a wrapped description — the
    difference matters twice over: merging it would both hide the totals row (so the
    checksum loses its only reference number) and glue two numbers into the amount cell
    of a real transaction, which then fails to parse and disappears from the import.
    """
    words = HEADER + [W("01.03.2026", 30, 120), W("Оплата", 120, 120),
                      W("-249,00", 400, 120),
                      W("Всього", 120, 160), W("-249,00", 400, 160)]
    rows, cols = pdf_reader.words_to_rows(words, TOKENS)
    assert any(r[1].startswith("Всього") for r in rows)
    assert rows[0][cols["summa"]] == "-249,00"      # the real row kept ONE amount


def test_scanned_pdf_detection_is_a_named_error(tmp_path, monkeypatch):
    from ledgerlib.errors import LedgerError
    monkeypatch.setattr(pdf_reader, "all_words", lambda path: [])
    try:
        pdf_reader.require_text(tmp_path / "scan.pdf")
    except LedgerError as e:
        assert e.code == "PDF_NO_TEXT"
    else:
        raise AssertionError("a scanned PDF must fail loudly, never be OCR-guessed")


# ------------------------------------------------------------------ pdf_generic

def test_pdf_generic_drops_the_totals_row_and_uses_it_as_the_checksum(monkeypatch):
    """End-to-end over the word geometry: two transactions, one 'Всього' line."""
    from profiles import pdf_generic

    words = [W("Дата", 30, 100), W("Призначення", 120, 100), W("Сума", 400, 100),
             W("Контрагент", 470, 100),
             W("01.03.2026", 30, 120), W("Оплата", 120, 120), W("-249,00", 400, 120),
             W("02.03.2026", 30, 140), W("Оренда", 120, 140), W("-1200,00", 400, 140),
             W("Всього", 120, 170), W("-1449,00", 400, 170)]
    monkeypatch.setattr(pdf_generic.pdf_reader, "require_text", lambda path: words)

    class P:
        kind = "pdf"
        path = "x.pdf"

    res = pdf_generic.PROFILE.parse(P(), tz="Europe/Kyiv")
    assert [r["amount_minor"] for r in res.rows] == [-24900, -120000]
    assert res.checksum == {"stated_total_minor": -144900,
                            "parsed_total_minor": -144900, "match": True}
    assert res.period == {"from": "2026-03-01", "to": "2026-03-02"}


def test_pdf_generic_refuses_a_pdf_without_the_two_columns_it_needs(monkeypatch):
    from profiles import pdf_generic
    monkeypatch.setattr(pdf_generic.pdf_reader, "require_text",
                        lambda path: [W("привіт", 10, 10)])

    class P:
        kind = "pdf"
        path = "x.pdf"

    res = pdf_generic.PROFILE.parse(P(), tz="UTC")
    assert res.rows == [] and res.errors


def test_pdf_generic_ignores_a_non_pdf(tmp_path):
    from profiles import pdf_generic

    class P:
        kind = "csv"
        words = []

    assert pdf_generic.PROFILE.sniff(P()) == 0


@pytest.mark.parametrize("text,expected", [
    ("-249,00", True), ("1 234,56", True), ("(1 200,00)", True), ("12345.67", True),
    ("Оплата", False), ("", False), ("послуги зв'язку", False), ("ТОВ Ромашка", False),
])
def test_amountish_recognises_a_number_and_not_a_word(text, expected):
    assert pdf_reader.looks_like_amount(text) is expected


# ------------------------------------------------- through the REAL decoder, not dicts

def _minimal_pdf(lines) -> bytes:
    """A one-page PDF written by hand.

    Everything above this line tests pure functions over word dicts I wrote myself —
    which proves the geometry logic and proves nothing about the keys pdfplumber
    actually hands back. This builds a real file (stdlib only; reportlab is a
    fin_reports dependency and has no business here) so `top`/`x0`/`x1`/`height` are
    pinned against the library instead of against my memory of its API.
    """
    content = ["BT", "/F1 10 Tf"]
    for text, x, y in lines:
        esc = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
        content.append(f"1 0 0 1 {x} {y} Tm ({esc}) Tj")
    content.append("ET")
    stream = "\n".join(content).encode("latin-1")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += str(i).encode() + b" 0 obj\n" + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 " + str(len(objs) + 1).encode() + b"\n0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += (b"trailer\n<< /Size " + str(len(objs) + 1).encode() + b" /Root 1 0 R >>\n"
            b"startxref\n" + str(xref).encode() + b"\n%%EOF\n")
    return bytes(out)


def test_a_real_pdf_goes_from_bytes_to_ledger_rows(tmp_path):
    pytest.importorskip("pdfplumber")
    import probe
    from profiles import pdf_generic

    f = tmp_path / "statement.pdf"
    f.write_bytes(_minimal_pdf([
        ("Date", 30, 700), ("Description", 120, 700), ("Amount", 400, 700),
        ("Balance", 480, 700),
        ("01.03.2026", 30, 680), ("Coffee", 120, 680), ("-249,00", 400, 680),
        ("900,00", 480, 680),
        # two words in one cell: the band assignment has to join them, not split the row
        ("02.03.2026", 30, 660), ("Rent shop", 120, 660), ("-1200,00", 400, 660),
        ("-300,00", 480, 660),
        ("Total", 120, 630), ("-1449,00", 400, 630),
    ]))
    p = probe.probe(f)
    assert p.kind == "pdf" and p.words        # magic bytes, then real extract_words
    assert pdf_generic.PROFILE.sniff(p) >= 60

    res = pdf_generic.PROFILE.parse(p, tz="Europe/Kyiv")
    assert [(r["booked_on"], r["amount_minor"]) for r in res.rows] == [
        ("2026-03-01", -24900), ("2026-03-02", -120000)]
    assert res.rows[1]["counterparty_raw"] == "Rent shop"
    assert res.rows[0]["balance_after_minor"] == 90000
    # The 'Total' line is dropped as a transaction and reused as the checksum.
    assert res.checksum == {"stated_total_minor": -144900,
                            "parsed_total_minor": -144900, "match": True}
