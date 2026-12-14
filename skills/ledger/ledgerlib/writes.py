"""The only place a row enters `tx`.

Two doors, because the two sources have different guarantees:
  insert_api_rows  — dedup_base is an identity, so a conflict means "same transaction",
                     and a still-held row may legitimately have changed.
  insert_file_rows — dedup_base is content, so a conflict is decided by reconcile()
                     BEFORE the insert; the UNIQUE constraint is only the last line of
                     defence against the sync worker and an interactive import racing.
"""
from __future__ import annotations

import secrets
from datetime import datetime, timezone

from ledgerlib.dedup import reconcile
from ledgerlib.errors import LedgerError

TX_COLUMNS: tuple[str, ...] = (
    "dedup_base", "dedup_seq", "source", "source_family", "external_id", "account_id",
    "booked_at", "booked_on", "amount_minor", "currency", "amount_base_minor",
    "base_currency", "fx_rate_e8", "fx_rate_day", "fx_source", "op_amount_minor",
    "op_currency", "commission_minor", "cashback_minor", "balance_after_minor",
    "counterparty_raw", "counterparty_clean", "counterparty_iban", "counterparty_tax_id",
    "merchant_id", "mcc", "category", "category_source", "comment", "doc_ref",
    "is_internal", "transfer_group", "hold", "import_batch",
)

_DEFAULTS = {
    "dedup_seq": 0, "fx_source": "none", "commission_minor": 0, "cashback_minor": 0,
    "counterparty_raw": "", "is_internal": 0, "hold": 0,
}

_REQUIRED = ("dedup_base", "source", "source_family", "account_id",
             "booked_at", "booked_on", "amount_minor", "currency")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _values(row: dict) -> list:
    missing = [k for k in _REQUIRED if row.get(k) in (None, "")]
    if missing:
        raise LedgerError("BAD_ARGS", f"У рядку бракує полів: {', '.join(missing)}")
    return [row.get(c, _DEFAULTS.get(c)) for c in TX_COLUMNS]


_PLACEHOLDERS = ",".join("?" * len(TX_COLUMNS))
_COLS = ",".join(TX_COLUMNS)


def _assert_account_currency(conn, rows: list[dict]) -> None:
    """A transaction is denominated in ITS ACCOUNT's currency. Always.

    `amount_minor` means "what moved on this account", so the only honest label for it
    is that account's own currency; the currency the client was CHARGED in belongs to
    op_currency. A connector can break this — a hryvnia amount on a hryvnia card
    tagged USD from the row's `currencyCode` (which names the OPERATION currency) — and
    the FX step would then multiply real hryvnias by the USD rate. Nothing in the pipeline
    would object; the client would notice, because one merchant came out more expensive
    than the entire month. One SELECT per import is a cheap place to notice first.
    """
    want: dict[str, set] = {}
    for r in rows:
        acc, ccy = r.get("account_id"), r.get("currency")
        if acc and ccy:
            want.setdefault(acc, set()).add(ccy)
    if not want:
        return
    marks = ",".join("?" * len(want))
    have = dict(conn.execute(
        f"SELECT id, currency FROM accounts WHERE id IN ({marks})", list(want)).fetchall())
    bad = [(acc, sorted(ccys), have[acc]) for acc, ccys in want.items()
           if acc in have and ccys != {have[acc]}]
    if bad:
        detail = "; ".join(f"{a} — рядки у {'/'.join(c)}, рахунок у {h}" for a, c, h in bad)
        raise LedgerError(
            "CURRENCY_MISMATCH",
            f"Валюта операцій не збігається з валютою рахунку: {detail}. "
            "Найімовірніше конектор підставив валюту ОПЕРАЦІЇ замість валюти рахунку — "
            "тоді гривневі суми стають «валютними» й роздуваються курсом при перерахунку.")

# Only ever revise a row that was STILL HELD. A settled row is immutable, so a re-sync
# can never silently rewrite history.
_SQL_API = f"""
INSERT INTO tx ({_COLS}) VALUES ({_PLACEHOLDERS})
ON CONFLICT(dedup_base, dedup_seq) DO UPDATE SET
  amount_minor        = excluded.amount_minor,
  op_amount_minor     = excluded.op_amount_minor,
  balance_after_minor = excluded.balance_after_minor,
  commission_minor    = excluded.commission_minor,
  cashback_minor      = excluded.cashback_minor,
  booked_at           = excluded.booked_at,
  booked_on           = excluded.booked_on,
  hold                = excluded.hold,
  updated_at          = strftime('%Y-%m-%dT%H:%M:%SZ','now')
WHERE tx.hold = 1
"""

_SQL_FILE = f"INSERT INTO tx ({_COLS}) VALUES ({_PLACEHOLDERS}) ON CONFLICT DO NOTHING"


def upsert_account(conn, acc: dict) -> str:
    """Insert or refresh one account. Balance fields are only overwritten when given."""
    conn.execute(
        "INSERT INTO accounts (id, source, external_id, owner_scope, title, currency,"
        " iban, masked_pan, is_own, active, balance_minor, balance_at, last_synced_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT(id) DO UPDATE SET"
        "   title=excluded.title, currency=excluded.currency,"
        "   iban=COALESCE(excluded.iban, accounts.iban),"
        "   masked_pan=COALESCE(excluded.masked_pan, accounts.masked_pan),"
        "   owner_scope=excluded.owner_scope, active=excluded.active,"
        "   balance_minor=COALESCE(excluded.balance_minor, accounts.balance_minor),"
        "   balance_at=COALESCE(excluded.balance_at, accounts.balance_at),"
        "   last_synced_at=COALESCE(excluded.last_synced_at, accounts.last_synced_at)",
        (acc["id"], acc["source"], acc["external_id"], acc.get("owner_scope", "personal"),
         acc["title"], acc["currency"], acc.get("iban"), acc.get("masked_pan"),
         int(acc.get("is_own", 1)), int(acc.get("active", 1)),
         acc.get("balance_minor"), acc.get("balance_at"), acc.get("last_synced_at")),
    )
    return acc["id"]


def insert_api_rows(conn, rows: list[dict]) -> dict:
    """Idempotent write for id-bearing sources. Revises rows that were still on hold."""
    _assert_account_currency(conn, rows)
    inserted = updated = 0
    conn.execute("BEGIN")
    try:
        for row in rows:
            before = conn.total_changes
            conn.execute(_SQL_API, _values(row))
            if conn.total_changes == before:
                continue        # a settled row the guard refused to touch
            # lastrowid is only meaningful for a real INSERT; on the DO UPDATE branch
            # sqlite reports the existing rowid, so compare against what we just wrote.
            existing = conn.execute(
                "SELECT created_at, updated_at FROM tx WHERE dedup_base=? AND dedup_seq=?",
                (row["dedup_base"], row.get("dedup_seq", 0))).fetchone()
            if existing and existing["updated_at"]:
                updated += 1
            else:
                inserted += 1
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"inserted": inserted, "updated": updated}


def insert_file_rows(conn, rows: list[dict], batch_id: str) -> dict:
    """Reconcile against what the book already holds, then insert only the surplus."""
    _assert_account_currency(conn, rows)
    to_insert, dupes = reconcile(conn, rows)
    inserted = 0
    conn.execute("BEGIN")
    try:
        for row in to_insert:
            row["import_batch"] = batch_id
            before = conn.total_changes
            conn.execute(_SQL_FILE, _values(row))
            inserted += conn.total_changes - before
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    # A row lost to ON CONFLICT DO NOTHING means a concurrent writer got there first —
    # count it as a duplicate rather than reporting an insert that did not happen.
    dupes += len(to_insert) - inserted
    return {"inserted": inserted, "duplicates": dupes}


def new_batch_id() -> str:
    return "imp_" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "_" + secrets.token_hex(3)


def create_batch(conn, meta: dict) -> str:
    batch_id = meta.get("id") or new_batch_id()
    conn.execute(
        "INSERT INTO import_batches (id, file_name, file_sha256, profile, engine,"
        " account_id, period_from, period_to, parsed_count, status, created_at)"
        " VALUES (?,?,?,?,?,?,?,?,?, 'preview', ?)",
        (batch_id, meta.get("file_name"), meta.get("file_sha256"), meta.get("profile", "unknown"),
         meta.get("engine"), meta.get("account_id"), meta.get("period_from"),
         meta.get("period_to"), int(meta.get("parsed_count", 0)), _now()),
    )
    return batch_id


def finish_batch(conn, batch_id: str, status: str, counts: dict) -> None:
    conn.execute(
        "UPDATE import_batches SET status=?, parsed_count=?, inserted_count=?,"
        " duplicate_count=?, committed_at=? WHERE id=?",
        (status, int(counts.get("parsed", 0)), int(counts.get("inserted", 0)),
         int(counts.get("duplicates", 0)),
         _now() if status == "committed" else None, batch_id),
    )


def undo_batch(conn, batch_id: str) -> int:
    """Delete every row this batch wrote. The only honest recovery from a wrong --profile."""
    row = conn.execute("SELECT status FROM import_batches WHERE id=?", (batch_id,)).fetchone()
    if row is None:
        raise LedgerError("BATCH_NOT_FOUND", f"Батч {batch_id} не знайдено в книзі.",
                          batch_id=batch_id)
    conn.execute("BEGIN")
    try:
        before = conn.total_changes
        conn.execute("DELETE FROM tx WHERE import_batch = ?", (batch_id,))
        removed = conn.total_changes - before
        conn.execute("UPDATE import_batches SET status='undone' WHERE id=?", (batch_id,))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return removed


def set_profile(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO client_profile (key, value, updated_at) VALUES (?,?,?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, str(value), _now()),
    )


def get_profile(conn, key: str, default: str | None = None) -> str | None:
    row = conn.execute("SELECT value FROM client_profile WHERE key=?", (key,)).fetchone()
    return row[0] if row else default
