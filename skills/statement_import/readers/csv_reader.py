"""Delimited text. Encoding is decided by damage, not by hope."""
from __future__ import annotations

import csv
import io
from pathlib import Path

# utf-8-sig first: Excel writes a BOM and a bare utf-8 read leaves ﻿ glued to the
# first header cell, which breaks every header match in a way that looks like a bank
# format change. cp1251 second: it is the UA export default.
ENCODINGS = ("utf-8-sig", "cp1251", "utf-8", "cp1252")

DELIMITERS = ";,\t|"


def decode(path: Path) -> tuple[str, str]:
    """(text, encoding) — the candidate with the fewest replacement characters."""
    raw = Path(path).read_bytes()
    best, best_enc, best_bad = None, ENCODINGS[0], None
    for enc in ENCODINGS:
        text = raw.decode(enc, errors="replace")
        bad = text.count("�")
        if best_bad is None or bad < best_bad:
            best, best_enc, best_bad = text, enc, bad
        if bad == 0:
            break
    return best or "", best_enc


def sniff_delimiter(sample: str) -> str:
    """The delimiter, with a counting fallback the Sniffer needs more often than it looks.

    csv.Sniffer refuses (raises) on the shape every UA statement has: a title block with
    no delimiters at all above the table. Its consistency test sees ';' on only 3 of 5
    lines and gives up — so the fallback below is the NORMAL path for bank exports, not
    an edge case, and it must not be a `pass`.
    """
    try:
        return csv.Sniffer().sniff(sample, delimiters=DELIMITERS).delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in DELIMITERS}
        return max(counts, key=counts.get) if max(counts.values()) else ";"


def read(path: Path, max_rows: int = 200) -> tuple[list[list[str]], str, str]:
    text, enc = decode(path)
    delim = sniff_delimiter("\n".join(text.splitlines()[:20]))
    rows: list[list[str]] = []
    for i, row in enumerate(csv.reader(io.StringIO(text), delimiter=delim)):
        if i >= max_rows:
            break
        rows.append([c.strip() for c in row])
    return rows, enc, delim
