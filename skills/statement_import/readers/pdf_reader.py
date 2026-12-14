"""PDF statements: words in, table rows out.

extract_words(), not extract_tables(). Lattice mode needs ruled lines (Ukrainian
BUSINESS statements usually have them, PERSONAL ones often do not) and stream mode
mis-splits whenever columns visually overlap — a documented pdfplumber failure mode
(jsvine/pdfplumber#912) in which extract_tables, extract_text AND extract_words all
degrade. Community guidance for statements specifically is to iterate raw words and
build the table yourself, which is what this module does:

  1. find the header line (the y-band covering the most expected header tokens)
  2. column x-bands = header words' [x0, x1], extended to the midpoints between them
  3. group words into rows by `top`, tolerance ~0.6 * median glyph height
  4. assign each word to the column containing its x-CENTRE (numbers are right-aligned)
  5. merge continuation lines: a line with no date AND NO AMOUNT is a wrap
  6. drop repeated per-page headers

Step 5 carries the whole module's risk. "No date" alone is not enough to call a line a
continuation: the "Всього" totals line also has no date, and merging it would both hide
the one number the checksum can be built from AND concatenate two amounts into one cell
("-249,00 -249,00"), which then fails to parse — so a real transaction would silently
vanish from the import. A dateless line that carries an amount is a summary line; the
profile's date filter drops it. A dateless line with no amount is a wrapped description.

Everything except first_page_words/all_words is a pure function on dicts, so it is
tested with real word geometry and no binary fixture.
"""
from __future__ import annotations

import re
from pathlib import Path
from statistics import median

from ledgerlib.errors import LedgerError

from profiles.base import header_score, norm_header

X_TOLERANCE = 1.5
Y_TOLERANCE = 2

# Field names any profile uses for "the money column". Looked up in the column map, not
# guessed from the text, so the continuation rule keys off the right cell.
AMOUNT_FIELDS = ("summa", "amount", "change", "сума")

_AMOUNTISH = re.compile(r"^[-+(−–—]?\s*\d[\d\s  .,']*\s*\)?$")


def looks_like_amount(text) -> bool:
    """Is this cell a number a bank would print in a money column?

    Deliberately shape-only (digits, separators, an accounting bracket): parsing it
    here would need a currency scale this module has no business knowing.
    """
    return bool(_AMOUNTISH.match(str(text or "").strip()))


def _open(path: Path):
    import pdfplumber                                   # venv-only dependency
    return pdfplumber.open(str(path))


def first_page_words(path: Path) -> tuple[list[dict], str]:
    with _open(path) as pdf:
        if not pdf.pages:
            return [], ""
        page = pdf.pages[0]
        words = page.extract_words(x_tolerance=X_TOLERANCE, y_tolerance=Y_TOLERANCE,
                                   keep_blank_chars=False)
        return words, (page.extract_text() or "")[:2000]


def all_words(path: Path) -> list[dict]:
    out: list[dict] = []
    with _open(path) as pdf:
        for n, page in enumerate(pdf.pages):
            for w in page.extract_words(x_tolerance=X_TOLERANCE, y_tolerance=Y_TOLERANCE,
                                        keep_blank_chars=False):
                w["page"] = n
                # `top` is page-relative; offset it so rows from page 2 sort after page 1.
                w["top"] = float(w["top"]) + n * 10_000
                w["bottom"] = float(w["bottom"]) + n * 10_000
                out.append(w)
    return out


def require_text(path: Path) -> list[dict]:
    """Words, or a loud failure. We do NOT OCR and we do NOT guess digits."""
    words = all_words(path)
    if not words:
        raise LedgerError(
            "PDF_NO_TEXT",
            "Виписка — скан без тексту. Розпізнати картинку я не можу і вигадувати "
            "цифри не буду: попроси в банку CSV або Excel.")
    return words


def group_rows(words: list[dict], tolerance_ratio: float = 0.6) -> list[list[dict]]:
    """Cluster words into visual lines by their `top` coordinate."""
    if not words:
        return []
    tol = max(median(float(w.get("height", 9.0)) for w in words) * tolerance_ratio, 1.0)
    lines: list[list[dict]] = []
    for w in sorted(words, key=lambda w: (float(w["top"]), float(w["x0"]))):
        if lines and abs(float(w["top"]) - float(lines[-1][0]["top"])) <= tol:
            lines[-1].append(w)
        else:
            lines.append([w])
    return lines


def column_bands(header_words: list[dict]) -> list[tuple[float, float, int]]:
    """[(x_lo, x_hi, index)] — header boxes widened to the midpoints between them."""
    hs = sorted(header_words, key=lambda w: float(w["x0"]))
    bands = []
    for i, w in enumerate(hs):
        lo = float(w["x0"])
        hi = float(w["x1"])
        lo = (float(hs[i - 1]["x1"]) + lo) / 2 if i else lo - 40
        hi = (hi + float(hs[i + 1]["x0"])) / 2 if i + 1 < len(hs) else hi + 200
        bands.append((lo, hi, i))
    return bands


def _find_header_line(lines: list[list[dict]], tokens: dict[str, list[str]]):
    best, best_n, best_cols = None, 0, {}
    for line in lines[:60]:
        n, cols = header_score([w["text"] for w in line], tokens)
        if n > best_n:
            best, best_n, best_cols = line, n, cols
    if best is None or best_n * 2 < len(tokens):
        return None, 0, {}
    return best, best_n, best_cols


def _amount_col(cols: dict[str, int]) -> int | None:
    for f in AMOUNT_FIELDS:
        if f in cols:
            return cols[f]
    return None


def words_to_rows(words: list[dict], tokens: dict[str, list[str]]
                  ) -> tuple[list[list[str]], dict[str, int]]:
    """Words → (rows of cell strings, field→column-index map)."""
    lines = group_rows(words)
    header, _n, field_cols = _find_header_line(lines, tokens)
    if header is None:
        return [], {}
    header_sorted = sorted(header, key=lambda w: float(w["x0"]))
    bands = column_bands(header_sorted)
    # field_cols indexes into the header line as it was ORDERED when scored; re-map it
    # onto the x-sorted band order so callers get positions that match the cells.
    order = {id(w): i for i, w in enumerate(header_sorted)}
    cols = {f: order[id(header[i])] for f, i in field_cols.items() if i < len(header)}
    header_norm = {norm_header(w["text"]) for w in header}
    date_col = cols.get("dt", 0)
    amount_col = _amount_col(cols)

    rows: list[list[str]] = []
    for line in lines:
        if line is header:
            continue
        texts = {norm_header(w["text"]) for w in line}
        # A repeated per-page header: most of its words ARE the header's words.
        if len(texts & header_norm) >= max(2, len(header_norm) - 1):
            continue
        cells = [""] * len(bands)
        for w in sorted(line, key=lambda w: float(w["x0"])):
            centre = (float(w["x0"]) + float(w["x1"])) / 2
            for lo, hi, i in bands:
                if lo <= centre < hi:
                    cells[i] = (cells[i] + " " + w["text"]).strip()
                    break
        if not any(cells):
            continue
        if rows and not cells[date_col] and not _carries_money(cells, date_col, amount_col):
            # Continuation line: a wrap of the row above. Never touch the amount column.
            for i, c in enumerate(cells):
                if c and i != amount_col:
                    rows[-1][i] = (rows[-1][i] + " " + c).strip()
            continue
        rows.append(cells)
    return rows, cols


def _carries_money(cells: list[str], date_col: int, amount_col: int | None) -> bool:
    """Does this dateless line hold a figure? Then it is a totals line, not a wrap."""
    if amount_col is not None and amount_col < len(cells):
        return looks_like_amount(cells[amount_col])
    return any(looks_like_amount(c) for i, c in enumerate(cells) if i != date_col)
