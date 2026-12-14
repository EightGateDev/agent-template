"""Зондування: тип файлу вирішують магічні байти, кодування — кількість втрат."""
import probe


def _write(tmp_path, name, data, encoding=None):
    p = tmp_path / name
    if encoding:
        p.write_text(data, encoding=encoding)
    else:
        p.write_bytes(data)
    return p


def test_ole2_magic_wins_over_the_extension(tmp_path):
    p = _write(tmp_path, "statement.xlsx", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1rest")
    assert probe.sniff_kind(p) == "xls"


def test_zip_magic_is_xlsx(tmp_path):
    p = _write(tmp_path, "statement.xls", b"PK\x03\x04rest-of-a-zip")
    assert probe.sniff_kind(p) == "xlsx"


def test_html_renamed_to_xls_is_detected(tmp_path):
    """A well-known UA bank / 1C habit. Sent to xlrd it raises an opaque XLRDError."""
    p = _write(tmp_path, "vypyska.xls", "<html><body><table></table></body></html>",
               encoding="utf-8")
    assert probe.sniff_kind(p) == "html"


def test_pdf_magic(tmp_path):
    p = _write(tmp_path, "s.pdf", b"%PDF-1.7\nrest")
    assert probe.sniff_kind(p) == "pdf"


def test_plain_text_is_csv(tmp_path):
    p = _write(tmp_path, "s.csv", "a;b;c\n1;2;3\n", encoding="utf-8")
    assert probe.sniff_kind(p) == "csv"


def test_cp1251_is_decoded_without_replacement_chars(tmp_path):
    """cp1251 is the default in UA exports (Aval, Oschad, OTP, PUMB, Kredobank)."""
    p = _write(tmp_path, "s.csv", "Дата;Сума;Призначення\n01.03.2026;100,00;Оплата\n",
               encoding="cp1251")
    pr = probe.probe(p)
    assert pr.encoding == "cp1251"
    assert "�" not in "".join("".join(r) for r in pr.rows)
    assert pr.rows[0][0] == "Дата"


def test_utf8_bom_is_stripped(tmp_path):
    """Excel writes a BOM; without utf-8-sig the first header cell starts with \\ufeff
    and every header match silently fails."""
    p = _write(tmp_path, "s.csv", "Дата;Сума\n01.03.2026;1\n", encoding="utf-8-sig")
    pr = probe.probe(p)
    assert pr.rows[0][0] == "Дата"


def test_semicolon_delimiter_is_detected(tmp_path):
    """';' dominates UA exports because ',' is the decimal separator."""
    p = _write(tmp_path, "s.csv", "Дата;Сума;Опис\n01.03.2026;1 234,56;Тест\n",
               encoding="utf-8")
    pr = probe.probe(p)
    assert pr.delimiter == ";"
    assert pr.rows[1] == ["01.03.2026", "1 234,56", "Тест"]


def test_comma_delimiter_still_works(tmp_path):
    p = _write(tmp_path, "s.csv", "Date,Amount,Description\n2026-03-01,-24.90,Coffee\n",
               encoding="utf-8")
    assert probe.probe(p).delimiter == ","


def test_probe_reads_only_the_head(tmp_path):
    body = "Дата;Сума\n" + "".join(f"01.03.2026;{i}\n" for i in range(5000))
    p = _write(tmp_path, "s.csv", body, encoding="utf-8")
    assert len(probe.probe(p, max_rows=40).rows) == 40
