"""Merchant rules — the cache that makes categorisation affordable.

Spec §5: a new counterparty costs ONE web lookup, whose result lands here; every later
transaction from the same merchant is categorised from this table for free. The lookup
protocol itself (what to search, when to ask the client about an ambiguous merchant)
is the agent's prompt — this module is only storage and application.

apply_rules never touches a row whose category_source is 'client': when the client has
said "Glovo у мене = продукти", a later rule must not silently overrule them.
"""
from __future__ import annotations

import json

from ledgerlib.dedup import merchant_key
from ledgerlib.errors import LedgerError


def _check_category(conn, category: str | None) -> None:
    if category is None:
        return
    ok = conn.execute("SELECT 1 FROM categories WHERE name = ?", (category,)).fetchone()
    if not ok:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM categories ORDER BY sort").fetchall()]
        raise LedgerError("BAD_ARGS",
                          f"Категорії «{category}» немає. Доступні: {', '.join(names)}",
                          category=category)


def upsert_rule(conn, key: str, category: str | None = None, display_name: str | None = None,
                what_is: str | None = None, ambiguous: bool = False,
                client_rule: str | None = None, source_urls: list[str] | None = None,
                mcc_hint: int | None = None) -> int:
    """Create or refresh one merchant. `key` is normalised, so callers may pass raw text."""
    _check_category(conn, category)
    k = merchant_key(key)
    conn.execute(
        "INSERT INTO merchants (key, display_name, what_it_is, default_category, ambiguous,"
        " client_rule, source_urls, mcc_hint, resolved_at)"
        " VALUES (?,?,?,?,?,?,?,?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))"
        " ON CONFLICT(key) DO UPDATE SET"
        "   display_name=COALESCE(excluded.display_name, merchants.display_name),"
        "   what_it_is=COALESCE(excluded.what_it_is, merchants.what_it_is),"
        "   default_category=COALESCE(excluded.default_category, merchants.default_category),"
        "   ambiguous=excluded.ambiguous,"
        "   client_rule=COALESCE(excluded.client_rule, merchants.client_rule),"
        "   source_urls=COALESCE(excluded.source_urls, merchants.source_urls),"
        "   mcc_hint=COALESCE(excluded.mcc_hint, merchants.mcc_hint),"
        "   resolved_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')",
        (k, display_name, what_is, category, int(bool(ambiguous)), client_rule,
         json.dumps(source_urls, ensure_ascii=False) if source_urls else None, mcc_hint),
    )
    return int(conn.execute("SELECT id FROM merchants WHERE key=?", (k,)).fetchone()[0])


def list_rules(conn) -> list[dict]:
    out = []
    for r in conn.execute("SELECT * FROM merchants ORDER BY key").fetchall():
        d = dict(r)
        d["ambiguous"] = bool(d["ambiguous"])
        d["source_urls"] = json.loads(d["source_urls"]) if d["source_urls"] else []
        out.append(d)
    return out


def remove_rule(conn, key: str) -> bool:
    k = merchant_key(key)
    before = conn.total_changes
    conn.execute("UPDATE tx SET merchant_id = NULL WHERE merchant_id ="
                 " (SELECT id FROM merchants WHERE key = ?)", (k,))
    conn.execute("DELETE FROM merchants WHERE key = ?", (k,))
    return conn.total_changes > before


def apply_rules(conn, since: str | None = None) -> dict:
    """Link transactions to merchants by normalised counterparty, then categorise.

    Normalisation happens in Python (SQLite has no equivalent of norm_text and adding
    a custom function would only exist on the connection that registered it), so this
    walks the rows. At the volumes a personal ledger reaches that is milliseconds.
    """
    rules = {r["key"]: r for r in list_rules(conn)}
    if not rules:
        return {"linked": 0, "categorised": 0}
    where = " AND booked_on >= ?" if since else ""
    params: list = [since] if since else []
    rows = conn.execute(
        f"SELECT id, counterparty_raw, merchant_id, category, category_source"
        f" FROM tx WHERE 1=1{where}", params).fetchall()
    linked = categorised = 0
    conn.execute("BEGIN")
    try:
        for r in rows:
            rule = rules.get(merchant_key(r["counterparty_raw"] or ""))
            if not rule:
                continue
            if r["merchant_id"] != rule["id"]:
                conn.execute("UPDATE tx SET merchant_id=? WHERE id=?", (rule["id"], r["id"]))
                linked += 1
            # 'client' is the client's own decision and outranks any rule.
            if rule["default_category"] and r["category_source"] != "client" and (
                    r["category"] != rule["default_category"]):
                conn.execute(
                    "UPDATE tx SET category=?, category_source='rule', counterparty_clean=?,"
                    " updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?",
                    (rule["default_category"], rule["display_name"], r["id"]))
                categorised += 1
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"linked": linked, "categorised": categorised}


def set_category(conn, tx_id: int, category: str, merchant_key_hint: str | None = None) -> None:
    """The client's own answer. Marked 'client' so no later rule can overwrite it."""
    _check_category(conn, category)
    changed = conn.execute(
        "UPDATE tx SET category=?, category_source='client',"
        " updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?",
        (category, int(tx_id))).rowcount
    if not changed:
        raise LedgerError("BAD_ARGS", f"Транзакції #{tx_id} немає в книзі.", tx_id=tx_id)
    if merchant_key_hint:
        upsert_rule(conn, merchant_key_hint, category=category)
