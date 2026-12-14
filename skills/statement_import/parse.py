#!/usr/bin/env python3
"""Statement file → JSON rows on stdout. NEVER touches the ledger file.

Runs under the per-agent .venv (openpyxl / xlrd / pdfplumber live there); `ledger
import` invokes it as a subprocess. Keeping the parser on the other side of a process
boundary is what makes a broken pdfplumber install degrade to "PDF не читаю, кинь CSV"
instead of taking `ledger balance` down with it.

  python parse.py <file> [--profile auto|<name>] [--tz Europe/Kyiv] [--json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ledger"))

import probe as probe_mod  # noqa: E402
import registry  # noqa: E402
from ledgerlib.errors import LedgerError  # noqa: E402

MAX_BYTES = 40 * 1024 * 1024

# Every message here is Ukrainian and the JSON goes out with ensure_ascii=False. The
# caller reads this process through a PIPE, so Python picks the locale encoding — cp1251
# on a dev box — and the first Cyrillic counterparty would die with UnicodeEncodeError,
# leaving `ledger import` with an empty stdout and nothing to explain. No-op where the locale is already utf-8.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):   # pragma: no cover — replaced stream in tests
        pass


def run(path: Path, profile_name: str, tz: str) -> dict:
    if not path.exists():
        raise LedgerError("BAD_ARGS", f"Файлу немає: {path}")
    size = path.stat().st_size
    if size > MAX_BYTES:
        raise LedgerError("FILE_TOO_LARGE",
                          f"Файл {size // 1024 // 1024} МБ — завеликий для розбору. "
                          f"Попроси виписку меншими періодами.")
    p = probe_mod.probe(path)
    prof = registry.choose(p, profile_name)
    res = prof.parse(p, tz=tz)
    if not res.rows and not res.errors:
        raise LedgerError("PARSE_FAILED",
                          f"Профіль {prof.name} не знайшов жодної транзакції у файлі. "
                          f"Схоже, це не та виписка або не той профіль.")
    return {
        "ok": True,
        "profile": prof.name,
        "source": prof.source,
        "source_family": prof.source_family,
        "engine": p.kind,
        "file_name": path.name,
        "file_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "detected": {"encoding": p.encoding, "delimiter": p.delimiter,
                     "sheet_names": p.sheet_names, **res.detected},
        "period": res.period,
        "account_hint": res.account_hint,
        "checksum": res.checksum,
        "parsed": len(res.rows),
        "rows": res.rows,
        "errors": res.errors,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Parse a bank statement into JSON rows")
    ap.add_argument("file")
    ap.add_argument("--profile", default="auto")
    ap.add_argument("--tz", default=os.environ.get("AGENT_TIMEZONE", "UTC"))
    ap.add_argument("--json", action="store_true", help="accepted for symmetry; always JSON")
    a = ap.parse_args(argv)
    try:
        out = run(Path(a.file), a.profile, a.tz)
    except LedgerError as e:
        print(json.dumps({"ok": False, "error": e.to_dict()}, ensure_ascii=False))
        return 3
    except ImportError as e:
        # A missing openpyxl/xlrd/pdfplumber is an environment problem, not a bad file.
        print(json.dumps({"ok": False, "error": {
            "code": "PARSER_UNAVAILABLE",
            "message": f"Не вистачає бібліотеки для цього формату ({e}). "
                       f"Попроси CSV — його читаю без залежностей."}}, ensure_ascii=False))
        return 3
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
