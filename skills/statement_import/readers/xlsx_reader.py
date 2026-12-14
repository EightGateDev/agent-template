"""OOXML spreadsheets via openpyxl.

read_only=True keeps a 50 000-row statement out of RAM; data_only=True is MANDATORY —
without it a formula cell yields the formula string instead of its value. Merged cells
only carry a value in their top-left cell under read_only, so the caller forward-fills
the account/period header block itself.
"""
from __future__ import annotations

from pathlib import Path


def read(path: Path, max_rows: int = 200) -> tuple[list[list], list[str]]:
    import openpyxl                                   # venv-only dependency

    wb = openpyxl.load_workbook(str(path), read_only=True, data_only=True)
    try:
        names = list(wb.sheetnames)
        ws = wb[names[0]]
        rows: list[list] = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i >= max_rows:
                break
            rows.append(["" if c is None else c for c in row])
        return rows, names
    finally:
        wb.close()
