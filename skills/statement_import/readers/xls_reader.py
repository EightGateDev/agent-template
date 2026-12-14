"""Legacy BIFF .xls via xlrd 2.x.

xlrd 2.x reads .xls and NOTHING else — the format restriction is a feature here: it
removes any chance of an accidental xlsx path. Dates are serial numbers, so they go
through xldate_as_tuple with the book's datemode (which differs between Windows- and
Mac-authored workbooks).
"""
from __future__ import annotations

from pathlib import Path


def read(path: Path, max_rows: int = 200) -> tuple[list[list], list[str]]:
    import xlrd                                        # venv-only dependency

    book = xlrd.open_workbook(str(path))
    sheet = book.sheet_by_index(0)
    rows: list[list] = []
    for r in range(min(sheet.nrows, max_rows)):
        out = []
        for c in range(sheet.ncols):
            cell = sheet.cell(r, c)
            if cell.ctype == xlrd.XL_CELL_DATE:
                y, mo, d, h, mi, s = xlrd.xldate.xldate_as_tuple(cell.value, book.datemode)
                out.append(f"{y:04d}-{mo:02d}-{d:02d} {h:02d}:{mi:02d}:{s:02d}")
            else:
                out.append(cell.value)
        rows.append(out)
    return rows, list(book.sheet_names())
