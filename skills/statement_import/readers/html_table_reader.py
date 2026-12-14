"""HTML tables — the '.xls' that is really markup. Stdlib html.parser, no dependency."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from pathlib import Path


class _Tables(HTMLParser):
    def __init__(self):
        # convert_charrefs=True already turns &nbsp; & co into text, so the caller must
        # NOT unescape the source before feeding it — that would turn a literal
        # "&lt;table&gt;" inside a cell into a tag and eat the rest of the document.
        super().__init__(convert_charrefs=True)
        self.rows: list[list[str]] = []
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "tr":
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None and self._row is not None:
            self._row.append(re.sub(r"\s+", " ", "".join(self._cell)).strip())
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self.rows.append(self._row)
            self._row = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def read(path: Path, encoding: str = "utf-8", max_rows: int = 200) -> list[list[str]]:
    text = Path(path).read_bytes().decode(encoding, errors="replace")
    p = _Tables()
    p.feed(text)
    p.close()
    return p.rows[:max_rows]
