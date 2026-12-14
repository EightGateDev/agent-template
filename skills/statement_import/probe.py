"""One look at the file before any profile is asked about it.

The reader is chosen by MAGIC BYTES, never by the extension: a file named .xls whose
first byte is '<' is an HTML table (a common UA bank / 1C export habit) and handing it
to xlrd produces an opaque XLRDError instead of a usable answer.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from readers import csv_reader, html_table_reader, xls_reader, xlsx_reader

OLE2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"     # BIFF .xls (also .doc, .msi …)
ZIP = b"PK\x03\x04"                            # .xlsx / .ods
PDF = b"%PDF"


@dataclass
class Probe:
    path: Path
    ext: str
    magic: bytes
    kind: str                                  # xls | xlsx | html | pdf | csv | unknown
    encoding: str | None = None
    delimiter: str | None = None
    rows: list[list] = field(default_factory=list)
    sheet_names: list[str] = field(default_factory=list)
    words: list[dict] = field(default_factory=list)
    text_head: str = ""


def _head(path: Path, n: int = 512) -> bytes:
    # `with`, not a bare open(): on CPython the handle would close on refcount drop, but
    # the parser also runs under the agent's own python and a leaked descriptor per file
    # is exactly the kind of thing that shows up as a mystery weeks later.
    with Path(path).open("rb") as f:
        return f.read(n)


def sniff_kind(path: Path) -> str:
    head = _head(path)
    if head.startswith(OLE2):
        return "xls"
    if head.startswith(ZIP):
        return "xlsx"
    if head.startswith(PDF):
        return "pdf"
    stripped = head.lstrip()[:200].lower()
    if stripped.startswith(b"<") and (b"<table" in stripped or b"<html" in stripped
                                      or b"<?xml" in stripped):
        return "html"
    try:
        head.decode("utf-8")
        return "csv"
    except UnicodeDecodeError:
        try:
            head.decode("cp1251")
            return "csv"
        except UnicodeDecodeError:
            return "unknown"


def probe(path: Path, max_rows: int = 200) -> Probe:
    path = Path(path)
    kind = sniff_kind(path)
    p = Probe(path=path, ext=path.suffix.lower(), magic=_head(path, 8), kind=kind)
    if kind == "csv":
        p.rows, p.encoding, p.delimiter = csv_reader.read(path, max_rows)
        p.text_head = "\n".join(p.delimiter.join(str(c) for c in r) for r in p.rows[:20])
    elif kind == "xlsx":
        p.rows, p.sheet_names = xlsx_reader.read(path, max_rows)
    elif kind == "xls":
        p.rows, p.sheet_names = xls_reader.read(path, max_rows)
    elif kind == "html":
        _text, p.encoding = csv_reader.decode(path)
        p.rows = html_table_reader.read(path, p.encoding, max_rows)
    elif kind == "pdf":
        from readers import pdf_reader          # imported here: pdfplumber is heavy
        p.words, p.text_head = pdf_reader.first_page_words(path)
    return p
