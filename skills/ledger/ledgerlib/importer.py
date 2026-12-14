"""Statement import: parse (out of process) → stage → preview → commit → undo.

The parser lives in skills/statement_import and runs under the per-agent .venv, because
openpyxl/xlrd/pdfplumber are not stdlib. We reach it with subprocess, never with an
import: that process boundary is what keeps a broken pdfplumber install from taking
`ledger balance` down with it.

Import is DRY-RUN by default. The spec's flow requires a preview the client confirms,
and the safe default is the one that cannot double a turnover by accident.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from ledgerlib import db, fx, queries, writes
from ledgerlib.dedup import dedup_base_api, dedup_base_file, reconcile
from ledgerlib.errors import LedgerError

STAGING_TTL_DAYS = 7
PARSER_TIMEOUT_SEC = 120
SKILLS = Path(__file__).resolve().parents[2]          # …/skills
PARSER = SKILLS / "statement_import" / "parse.py"


def staging_dir() -> Path:
    d = db.ledger_home() / ".config" / "ledger" / "staging"
    d.mkdir(parents=True, exist_ok=True)
    return d


def venv_python() -> str:
    """The per-agent .venv interpreter, or ours if there is none.

    Falling back to sys.executable means CSV/HTML imports keep working on a box whose
    venv never got built; only the xlsx/xls/pdf paths then fail, and they fail with
    PARSER_UNAVAILABLE, which the agent can explain.
    """
    home = Path(os.environ.get("AGENT_DIR", Path.home()))
    for candidate in (home / ".venv" / "bin" / "python",          # Linux
                      home / ".venv" / "Scripts" / "python.exe"):  # dev box
        if candidate.exists():
            return str(candidate)
    return sys.executable


def run_parser(path: Path, profile: str, tz: str) -> dict:
    if not PARSER.exists():
        raise LedgerError("PARSER_UNAVAILABLE",
                          "Скіл statement_import не встановлений на цьому боксі — "
                          "імпорт виписок недоступний.")
    cmd = [venv_python(), str(PARSER), str(path), "--profile", profile, "--tz", tz, "--json"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                              timeout=PARSER_TIMEOUT_SEC)
    except subprocess.TimeoutExpired as e:
        raise LedgerError("PARSE_FAILED",
                          f"Розбір файлу не вклався у {PARSER_TIMEOUT_SEC} с. "
                          f"Спробуй виписку меншим періодом.") from e
    out = (proc.stdout or "").strip()
    if not out:
        raise LedgerError("PARSE_FAILED",
                          f"Парсер не повернув нічого (код {proc.returncode}). "
                          f"{(proc.stderr or '')[:300]}")
    try:
        payload = json.loads(out.splitlines()[-1])
    except json.JSONDecodeError as e:
        raise LedgerError("PARSE_FAILED", f"Парсер повернув не-JSON: {out[:300]}") from e
    if not payload.get("ok"):
        err = payload.get("error", {})
        raise LedgerError(err.get("code", "PARSE_FAILED"),
                          err.get("message", "Не вдалося розібрати файл."),
                          **{k: v for k, v in err.items() if k not in ("code", "message")})
    return payload


def resolve_account(conn, payload: dict, account_id: str | None = None,
                    scope: str | None = None) -> str:
    """Which account these rows belong to.

    Explicit --account wins. Otherwise the profile's account_hint creates (or reuses)
    an `import:<external_id>` account. With neither, we refuse rather than dump a
    statement into whatever account happens to exist.
    """
    if account_id:
        row = conn.execute("SELECT id FROM accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            known = [r[0] for r in conn.execute("SELECT id FROM accounts").fetchall()]
            raise LedgerError("ACCOUNT_NOT_FOUND",
                              f"Рахунку «{account_id}» у книзі немає. Є: "
                              f"{', '.join(known) or 'жодного'}.", account_id=account_id)
        return account_id
    hint = payload.get("account_hint") or {}
    ext = hint.get("external_id")
    if not ext:
        raise LedgerError("ACCOUNT_NOT_FOUND",
                          "У виписці не видно, до якого рахунку вона належить. "
                          "Скажи рахунок — і запущу з --account <id>.")
    acc_id = f"import:{ext}"
    writes.upsert_account(conn, {
        "id": acc_id, "source": "import", "external_id": str(ext),
        "owner_scope": scope or hint.get("owner_scope", "personal"),
        "title": hint.get("title") or f"Імпорт {ext}",
        "currency": hint.get("currency", "UAH"),
        "iban": hint.get("iban") or (ext if str(ext).upper().startswith("UA") else None),
        "masked_pan": hint.get("masked_pan"),
    })
    return acc_id


def to_ledger_rows(conn, payload: dict, account_id: str) -> list[dict]:
    """Parser rows → tx rows: add identity, source tags and the denormalised FX."""
    family = payload["source_family"]
    source = payload["source"]
    base = queries.base_currency(conn)
    out: list[dict] = []
    for r in payload["rows"]:
        row = dict(r)
        acc = account_id
        if row.get("account_suffix"):
            # Binance keeps one account per asset; the statement covers all of them.
            acc = f"{account_id}:{row['account_suffix']}"
            writes.upsert_account(conn, {
                "id": acc, "source": "import",
                "external_id": f"{account_id}:{row['account_suffix']}",
                "title": f"Binance {row['account_suffix']}", "currency": row["currency"],
                "owner_scope": "personal"})
        row["account_id"] = acc
        row["source"] = source
        row["source_family"] = family
        if row.get("external_id"):
            row["dedup_base"] = dedup_base_api(family, acc, row["external_id"])
        else:
            row["dedup_base"] = dedup_base_file(
                family, acc, row["booked_on"], row["amount_minor"], row["currency"],
                row.get("counterparty_raw") or "", row.get("comment") or "",
                row.get("doc_ref") or "")
        row["dedup_seq"] = 0
        row["category_source"] = None
        fx.convert_row(conn, row, base)
        row.pop("account_suffix", None)
        row.pop("amount_raw", None)
        row.pop("row_index", None)
        out.append(row)
    return out


def _by_month(rows: list[dict]) -> list[dict]:
    buckets: dict[str, dict] = {}
    for r in rows:
        b = buckets.setdefault(r["booked_on"][:7],
                               {"month": r["booked_on"][:7], "count": 0,
                                "in_minor": 0, "out_minor": 0})
        b["count"] += 1
        if r["amount_minor"] >= 0:
            b["in_minor"] += r["amount_minor"]
        else:
            b["out_minor"] += r["amount_minor"]
    return [buckets[k] for k in sorted(buckets)]


def sweep_staging() -> int:
    """Delete staged previews older than the TTL. Run on every preview."""
    cutoff = time.time() - STAGING_TTL_DAYS * 86400
    n = 0
    for f in staging_dir().glob("imp_*.json"):
        if f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)
            n += 1
    return n


def preview(conn, path, profile: str = "auto", account_id: str | None = None,
            scope: str | None = None) -> dict:
    """Parse, stage and describe. Writes an import_batches row and NOTHING to tx."""
    sweep_staging()
    path = Path(path)
    tz = os.environ.get("AGENT_TIMEZONE", "UTC")
    payload = run_parser(path, profile, tz)
    acc = resolve_account(conn, payload, account_id, scope)
    rows = to_ledger_rows(conn, payload, acc)
    _to_insert, dupes = reconcile(conn, [dict(r) for r in rows])
    batch = writes.create_batch(conn, {
        "file_name": payload["file_name"], "file_sha256": payload["file_sha256"],
        "profile": payload["profile"], "engine": payload["engine"], "account_id": acc,
        "period_from": payload["period"].get("from"), "period_to": payload["period"].get("to"),
        "parsed_count": len(rows),
    })
    (staging_dir() / f"{batch}.json").write_text(json.dumps({
        "batch_id": batch, "account_id": acc, "profile": payload["profile"],
        "file_sha256": payload["file_sha256"], "checksum": payload.get("checksum") or {},
        "rows": rows}, ensure_ascii=False), encoding="utf-8")
    expires = datetime.fromtimestamp(time.time() + STAGING_TTL_DAYS * 86400,
                                     tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"batch_id": batch, "file": payload["file_name"],
            "file_sha256": payload["file_sha256"], "profile": payload["profile"],
            "engine": payload["engine"], "account_id": acc,
            "detected": payload["detected"], "period": payload["period"],
            "parsed": len(rows), "new": len(rows) - dupes, "duplicates": dupes,
            "checksum": payload.get("checksum") or {}, "by_month": _by_month(rows),
            "sample": rows[:5], "errors": payload.get("errors", []),
            "expires_at": expires, "committed": False}


def commit(conn, batch_id: str) -> dict:
    """Write the STAGED rows — exactly the ones the client was shown."""
    staged = staging_dir() / f"{batch_id}.json"
    row = conn.execute("SELECT status FROM import_batches WHERE id=?", (batch_id,)).fetchone()
    if row is None or not staged.exists():
        raise LedgerError("BATCH_NOT_FOUND",
                          f"Превʼю {batch_id} не знайдено або воно вже застосоване. "
                          f"Зроби `import <файл>` ще раз.", batch_id=batch_id)
    if row["status"] != "preview":
        raise LedgerError("BATCH_NOT_FOUND",
                          f"Батч {batch_id} уже {row['status']} — повторний коміт "
                          f"подвоїв би операції.", batch_id=batch_id, status=row["status"])
    data = json.loads(staged.read_text(encoding="utf-8"))
    cs = data.get("checksum") or {}
    if cs.get("match") is False:
        writes.finish_batch(conn, batch_id, "failed", {"parsed": len(data["rows"])})
        raise LedgerError(
            "CHECKSUM_MISMATCH",
            f"Не імпортую: мої {len(data['rows'])} рядків дають "
            f"{cs.get('parsed_total_minor')}, а у виписці стоїть "
            f"{cs.get('stated_total_minor')}. Щось у розборі не так — "
            f"перевір файл або вкажи --profile явно.", **cs)
    before = len(data["rows"])
    res = writes.insert_file_rows(conn, data["rows"], batch_id)
    writes.finish_batch(conn, batch_id, "committed",
                        {"parsed": before, "inserted": res["inserted"],
                         "duplicates": res["duplicates"]})
    staged.unlink(missing_ok=True)
    return {"batch_id": batch_id, "inserted": res["inserted"],
            "skipped_duplicates": res["duplicates"],
            # Dedup counts are RECOMPUTED here: the sync worker may have inserted
            # between the preview and the confirmation, and reporting the preview's
            # numbers as if nothing moved would be a small, quiet lie.
            "changed_since_preview": res["duplicates"], "committed": True}


def undo(conn, batch_id: str) -> dict:
    """The only honest recovery from a wrong --profile."""
    removed = writes.undo_batch(conn, batch_id)
    return {"batch_id": batch_id, "removed": removed}
