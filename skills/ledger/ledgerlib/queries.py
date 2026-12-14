"""Read side of the ledger. Every number the agent ever says comes from here.

Three behavioural decisions live in this module rather than in the prompt, because a
prompt can be talked out of them:

1. `include_internal` defaults OFF for summary/cashflow/turnover (moving money between
   your own accounts is neither income nor spend) and ON for tx (the client asked to
   see transactions; hiding a real movement looks like a bug).
2. Rows with no FX rate are counted in `unconverted_count` and excluded from totals —
   never silently treated as zero.
3. There is NOT ONE tax threshold in this file. FOP group limits change every year;
   the agent reads them from tax.gov.ua at question time.
"""
from __future__ import annotations

from datetime import date, datetime, timezone

from ledgerlib import fx, money, timeutil
from ledgerlib.errors import LedgerError

_SCOPES = ("personal", "fop", "company")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def base_currency(conn) -> str:
    row = conn.execute("SELECT value FROM client_profile WHERE key='base_currency'").fetchone()
    return row[0] if row else "UAH"


def _scope_sql(scope: str, alias: str = "a") -> tuple[str, list]:
    if not scope or scope == "all":
        return "", []
    if scope not in _SCOPES:
        raise LedgerError("BAD_ARGS",
                          f"scope мусить бути одним з: personal, fop, company, all "
                          f"(отримав «{scope}»)")
    return f" AND {alias}.owner_scope = ?", [scope]


def q_accounts(conn, scope: str = "all", include_inactive: bool = False) -> dict:
    where, params = _scope_sql(scope)
    if not include_inactive:
        where += " AND a.active = 1"
    rows = conn.execute(
        f"SELECT * FROM accounts a WHERE 1=1{where} ORDER BY a.owner_scope, a.title", params
    ).fetchall()
    out = []
    for r in rows:
        scale = money.scale_of(conn, r["currency"])
        out.append({
            "account_id": r["id"], "source": r["source"], "title": r["title"],
            "scope": r["owner_scope"], "currency": r["currency"], "iban": r["iban"],
            "masked_pan": r["masked_pan"], "active": bool(r["active"]),
            "balance_minor": r["balance_minor"],
            "balance": (money.fmt_amount(r["balance_minor"], scale)
                        if r["balance_minor"] is not None else None),
            "balance_at": r["balance_at"], "last_synced_at": r["last_synced_at"],
        })
    return {"count": len(out), "accounts": out}


def q_balance(conn, scope: str = "all", live: dict | None = None,
              as_of: str | None = None) -> dict:
    accounts = q_accounts(conn, scope)["accounts"]
    if not accounts:
        raise LedgerError("NO_ACCOUNTS",
                          "У книзі немає рахунків для цього запиту. Підключи банк або "
                          "імпортуй виписку — тоді буде що показувати.", scope=scope)
    base = base_currency(conn)
    base_scale = money.scale_of(conn, base)
    today = date.today().isoformat()
    totals: dict[str, int] = {}
    total_base = 0
    unconverted = 0
    out = []
    for a in accounts:
        scale = money.scale_of(conn, a["currency"])
        src, stale, minor, at = "ledger", False, a["balance_minor"], a["balance_at"]
        if as_of:
            # Only correct when history is complete for that account — `ledger status`
            # exposes backfilled_to so the agent can qualify the answer.
            row = conn.execute(
                "SELECT COALESCE(SUM(amount_minor), 0) FROM tx WHERE account_id=? AND booked_on<=?",
                (a["account_id"], as_of)).fetchone()
            src, minor, at = "ledger-sum", int(row[0]), as_of
        elif live is not None:
            got = live.get(a["account_id"])
            if got:
                src, minor, at = "live", got["balance_minor"], got.get("balance_at") or _now()
            else:
                stale = True
        if minor is None:
            unconverted += 1
            continue
        totals[a["currency"]] = totals.get(a["currency"], 0) + minor
        # A BALANCE converts at today's rate, not at some historical one — and at the
        # client's own rate when they have named one for this currency.
        rate, _day, rsrc = fx.rate_for_day(conn, today, a["currency"], base)
        base_minor = None
        if rate is None:
            unconverted += 1
        else:
            base_minor = money.to_base_minor(minor, scale, base_scale, rate)
            total_base += base_minor
        out.append({
            "account_id": a["account_id"], "title": a["title"], "scope": a["scope"],
            "currency": a["currency"], "balance_minor": minor,
            "balance": money.fmt_amount(minor, scale), "balance_base_minor": base_minor,
            "balance_at": at, "stale": stale, "source": src, "fx_source": rsrc,
        })
    return {"as_of": as_of or _now(), "live": bool(live), "accounts": out,
            "totals_by_currency": totals, "total_base_minor": total_base,
            "unconverted_accounts": unconverted}


_TX_FROM = (" FROM tx t JOIN accounts a ON a.id = t.account_id"
            " LEFT JOIN merchants m ON m.id = t.merchant_id")

_TX_SELECT = ("SELECT t.*, a.title AS account_title, a.owner_scope AS scope,"
              " m.key AS merchant_key, m.display_name AS merchant_name" + _TX_FROM)


def _tx_where(frm, to, account=None, category=None, scope="all", merchant=None,
              direction=None, min_amount=None, max_amount=None, search=None,
              include_internal=True) -> tuple[str, list]:
    where, params = " WHERE t.booked_on BETWEEN ? AND ?", [frm, to]
    if account:
        where += " AND t.account_id = ?"
        params.append(account)
    if category:
        where += " AND t.category = ?"
        params.append(category)
    s_sql, s_par = _scope_sql(scope)
    where += s_sql
    params += s_par
    if merchant:
        where += " AND m.key = ?"
        params.append(merchant)
    if direction in ("in", "out"):
        where += " AND t.direction = ?"
        params.append(direction)
    if min_amount is not None:
        where += " AND ABS(t.amount_minor) >= ?"
        params.append(int(min_amount))
    if max_amount is not None:
        where += " AND ABS(t.amount_minor) <= ?"
        params.append(int(max_amount))
    if search:
        where += (" AND (t.counterparty_raw LIKE ? OR t.comment LIKE ?"
                  " OR t.counterparty_clean LIKE ?)")
        params += [f"%{search}%"] * 3
    if not include_internal:
        where += " AND t.is_internal = 0"
    return where, params


def q_tx(conn, frm: str, to: str, limit: int = 200, offset: int = 0, **filters) -> dict:
    filters.setdefault("include_internal", True)
    where, params = _tx_where(frm, to, **filters)
    total = conn.execute(f"SELECT COUNT(*){_TX_FROM}{where}", params).fetchone()[0]
    rows = conn.execute(
        f"{_TX_SELECT}{where} ORDER BY t.booked_at DESC, t.id DESC LIMIT ? OFFSET ?",
        params + [int(limit), int(offset)]).fetchall()
    sums = conn.execute(
        f"SELECT COALESCE(SUM(CASE WHEN t.amount_minor>0 THEN t.amount_base_minor END),0),"
        f" COALESCE(SUM(CASE WHEN t.amount_minor<0 THEN t.amount_base_minor END),0)"
        f"{_TX_FROM}{where}", params).fetchone()
    txns = []
    for r in rows:
        scale = money.scale_of(conn, r["currency"])
        txns.append({
            # booked_at goes out in the AGENT's timezone with its offset attached: this
            # is the field that reaches the client's eyes, and handing over the stored UTC
            # string as-is would show purchases hours early.
            # The stored value stays available under booked_at_utc for anything that
            # needs an absolute instant.
            "id": r["id"], "booked_at": timeutil.to_local_iso(r["booked_at"]),
            "booked_at_utc": r["booked_at"], "booked_on": r["booked_on"],
            "account_id": r["account_id"], "account_title": r["account_title"],
            "scope": r["scope"], "amount_minor": r["amount_minor"],
            "amount": money.fmt_amount(r["amount_minor"], scale), "currency": r["currency"],
            "amount_base_minor": r["amount_base_minor"], "fx_source": r["fx_source"],
            "direction": r["direction"], "counterparty_raw": r["counterparty_raw"],
            "counterparty": r["merchant_name"] or r["counterparty_clean"],
            "merchant_key": r["merchant_key"], "mcc": r["mcc"], "category": r["category"],
            "category_source": r["category_source"], "comment": r["comment"],
            "doc_ref": r["doc_ref"], "is_internal": r["is_internal"], "hold": r["hold"],
            "source": r["source"], "external_id": r["external_id"],
            "import_batch": r["import_batch"],
        })
    return {"from": frm, "to": to, "count": total,
            "truncated": total > len(rows) + int(offset),
            "sum_in_minor": int(sums[0]), "sum_out_minor": int(sums[1]),
            "net_minor": int(sums[0]) + int(sums[1]), "txns": txns}


_GROUPS = {
    "category":     ("COALESCE(t.category, '—')", "COALESCE(t.category, 'Без категорії')"),
    "counterparty": ("COALESCE(m.key, t.counterparty_clean, t.counterparty_raw, '—')",
                     "COALESCE(m.display_name, t.counterparty_clean, t.counterparty_raw, '—')"),
    "account":      ("t.account_id", "a.title"),
    "month":        ("substr(t.booked_on, 1, 7)", "substr(t.booked_on, 1, 7)"),
    "mcc":          ("COALESCE(CAST(t.mcc AS TEXT), '—')", "COALESCE(CAST(t.mcc AS TEXT), '—')"),
}


def q_summary(conn, frm: str, to: str, group: str, scope: str = "all",
              direction: str | None = None, top: int | None = None,
              include_internal: bool = False) -> dict:
    if group not in _GROUPS:
        raise LedgerError("BAD_ARGS",
                          f"group мусить бути одним з: {', '.join(_GROUPS)} (отримав «{group}»)")
    key_sql, label_sql = _GROUPS[group]
    where, params = _tx_where(frm, to, scope=scope, direction=direction,
                              include_internal=include_internal)
    rows = conn.execute(
        f"SELECT {key_sql} AS k, {label_sql} AS label, COUNT(*) AS n,"
        f" COALESCE(SUM(t.amount_base_minor), 0) AS s{_TX_FROM}{where}"
        f" GROUP BY k ORDER BY ABS(s) DESC", params).fetchall()
    extra = conn.execute(
        f"SELECT SUM(CASE WHEN t.amount_base_minor IS NULL THEN 1 ELSE 0 END),"
        f" SUM(CASE WHEN t.category IS NULL THEN 1 ELSE 0 END){_TX_FROM}{where}",
        params).fetchone()
    # Total over EVERY group, computed BEFORE --top slices: otherwise share_pct is a
    # share of the visible rows while reading as a share of spending.
    total = sum(int(r["s"]) for r in rows)
    if top:
        rows = rows[:int(top)]
    base = base_currency(conn)
    scale = money.scale_of(conn, base)
    out = [{"key": r["k"], "label": r["label"], "count": int(r["n"]),
            "sum_base_minor": int(r["s"]), "sum_base": money.fmt_amount(int(r["s"]), scale),
            "share_pct": round(abs(int(r["s"])) * 100.0 / abs(total), 1) if total else 0.0}
           for r in rows]
    data = {"from": frm, "to": to, "group": group, "direction": direction,
            "base_currency": base, "rows": out, "total_base_minor": total,
            "unconverted_count": int(extra[0] or 0), "uncategorised_count": int(extra[1] or 0)}
    if not include_internal:
        # What was left OUT, said next to what was counted. «Перекази собі — не витрата»
        # is only half an answer; the client compares with the bank app, and the agent can
        # only explain the gap if the size of it travels with the total.
        iw, ip = _tx_where(frm, to, scope=scope, direction=direction, include_internal=True)
        exc = conn.execute(
            f"SELECT COUNT(*),"
            f" COALESCE(SUM(CASE WHEN t.amount_minor<0 THEN t.amount_base_minor END),0),"
            f" COALESCE(SUM(CASE WHEN t.amount_minor>0 THEN t.amount_base_minor END),0)"
            f"{_TX_FROM}{iw} AND t.is_internal = 1", ip).fetchone()
        data["internal_excluded"] = {"count": int(exc[0]), "out_base_minor": int(exc[1]),
                                     "in_base_minor": int(exc[2])}
    return data


_BUCKETS = {
    "month": "substr(t.booked_on, 1, 7)",
    "quarter": ("substr(t.booked_on, 1, 4) || '-Q' ||"
                " ((CAST(substr(t.booked_on, 6, 2) AS INTEGER) + 2) / 3)"),
    "week": "strftime('%Y-W%W', t.booked_on)",
}


def q_cashflow(conn, frm: str, to: str, bucket: str = "month", scope: str = "all") -> dict:
    if bucket not in _BUCKETS:
        raise LedgerError("BAD_ARGS",
                          f"bucket мусить бути month, week або quarter (отримав «{bucket}»)")
    where, params = _tx_where(frm, to, scope=scope, include_internal=False)
    rows = conn.execute(
        f"SELECT {_BUCKETS[bucket]} AS p,"
        f" COALESCE(SUM(CASE WHEN t.amount_minor>0 THEN t.amount_base_minor END),0) AS inc,"
        f" COALESCE(SUM(CASE WHEN t.amount_minor<0 THEN t.amount_base_minor END),0) AS exp,"
        f" SUM(CASE WHEN t.amount_base_minor IS NULL THEN 1 ELSE 0 END) AS nofx"
        f"{_TX_FROM}{where} GROUP BY p ORDER BY p", params).fetchall()
    out, closing, nofx = [], 0, 0
    for r in rows:
        net = int(r["inc"]) + int(r["exp"])
        closing += net
        nofx += int(r["nofx"] or 0)
        out.append({"period": r["p"], "in_base_minor": int(r["inc"]),
                    "out_base_minor": int(r["exp"]), "net_base_minor": net,
                    "closing_base_minor": closing})
    return {"bucket": bucket, "base_currency": base_currency(conn), "rows": out,
            "unconverted_count": nofx}


# The agent reads current limits from tax.gov.ua at question time. Nothing here.
_TURNOVER_NOTE = ("Ліміти груп ФОП НЕ зашиті в ledger — звір актуальні значення "
                  "на tax.gov.ua перед висновком.")


def q_turnover(conn, year: int, scope: str = "fop", as_of: str | None = None) -> dict:
    frm = f"{int(year)}-01-01"
    to = as_of or f"{int(year)}-12-31"
    where, params = _tx_where(frm, to, scope=scope, direction="in", include_internal=False)
    gross = int(conn.execute(
        f"SELECT COALESCE(SUM(t.amount_base_minor),0){_TX_FROM}{where}", params).fetchone()[0])
    by_month = [{"month": r[0], "gross_in_minor": int(r[1])} for r in conn.execute(
        f"SELECT substr(t.booked_on,1,7), COALESCE(SUM(t.amount_base_minor),0)"
        f"{_TX_FROM}{where} GROUP BY 1 ORDER BY 1", params).fetchall()]
    by_quarter = []
    for q in (1, 2, 3, 4):
        months = [m for m in by_month if (int(m["month"][5:7]) + 2) // 3 == q]
        if months:
            by_quarter.append({"q": q, "gross_in_minor": sum(m["gross_in_minor"] for m in months)})
    # What we excluded — this is the number the client will challenge with
    # "чому в тебе менше, ніж я бачу в банку?", so the agent must be able to answer it.
    exc_where, exc_params = _tx_where(frm, to, scope=scope, direction="in", include_internal=True)
    exc = conn.execute(
        f"SELECT COUNT(*), COALESCE(SUM(t.amount_base_minor),0)"
        f"{_TX_FROM}{exc_where} AND t.is_internal = 1", exc_params).fetchone()
    base = base_currency(conn)
    return {"year": int(year), "scope": scope, "currency": base, "as_of": to,
            "gross_in_minor": gross,
            "gross_in": money.fmt_amount(gross, money.scale_of(conn, base)),
            "by_quarter": by_quarter, "by_month": by_month,
            "excluded": {"internal_transfers_minor": int(exc[1]),
                         "internal_transfers_count": int(exc[0])},
            "note": _TURNOVER_NOTE}


def q_categorize_pending(conn, limit: int = 50) -> dict:
    """Uncategorised transactions grouped BY MERCHANT, not one row per transaction.

    Spec §5 pays for one web lookup per merchant, so the queue has to be shaped like
    the thing being paid for — otherwise the agent researches GLOVO 47 times.
    """
    total = conn.execute("SELECT COUNT(*) FROM tx WHERE category IS NULL").fetchone()[0]
    rows = conn.execute(
        "SELECT COALESCE(m.key, t.counterparty_clean, t.counterparty_raw) AS k,"
        " MIN(t.counterparty_raw) AS sample, COUNT(*) AS n,"
        " COALESCE(SUM(t.amount_base_minor),0) AS s, MIN(t.booked_on) AS first_seen,"
        " MAX(t.booked_on) AS last_seen, MAX(t.mcc) AS mcc,"
        " MAX(m.default_category) AS suggested, MAX(m.ambiguous) AS ambiguous"
        " FROM tx t LEFT JOIN merchants m ON m.id = t.merchant_id"
        " WHERE t.category IS NULL GROUP BY k ORDER BY ABS(s) DESC LIMIT ?",
        (int(limit),)).fetchall()
    groups = [{"merchant_key": r["k"], "counterparty_sample": r["sample"], "count": int(r["n"]),
               "sum_base_minor": int(r["s"]), "mcc": r["mcc"], "first_seen": r["first_seen"],
               "last_seen": r["last_seen"], "suggested_category": r["suggested"],
               "suggestion_source": "merchant" if r["suggested"] else None,
               "ambiguous": bool(r["ambiguous"])} for r in rows]
    return {"pending_count": int(total), "groups": groups}


def q_status(conn) -> dict:
    """What the book actually holds — the answer to «чому ти не бачиш моїх операцій»."""
    tx_count = conn.execute("SELECT COUNT(*) FROM tx").fetchone()[0]
    period = conn.execute("SELECT MIN(booked_on), MAX(booked_on) FROM tx").fetchone()
    accounts = conn.execute("SELECT COUNT(*) FROM accounts WHERE active=1").fetchone()[0]
    cursors = [dict(r) for r in conn.execute(
        "SELECT source, account_id, synced_to, backfilled_to, target_from, fail_count,"
        " next_attempt_at FROM sync_cursor").fetchall()]
    last = [dict(r) for r in conn.execute(
        "SELECT source, account_id, started_at, finished_at, status, inserted, updated, detail"
        " FROM sync_log ORDER BY id DESC LIMIT 10").fetchall()]
    return {
        "tx_count": int(tx_count), "accounts": int(accounts),
        "period": {"from": period[0], "to": period[1]},
        "uncategorised": conn.execute(
            "SELECT COUNT(*) FROM tx WHERE category IS NULL").fetchone()[0],
        "unconverted": conn.execute(
            "SELECT COUNT(*) FROM tx WHERE amount_base_minor IS NULL").fetchone()[0],
        "unconverted_by_currency": fx.missing(conn)["currencies"],
        # The hourly worker stamps accounts.last_synced_at and keeps its own state in
        # sync_state.json; sync_log and sync_cursor stay empty on a real book.
        # Without this field `status` read «жоден банк ще не синхронізувався» on a
        # book synced ten minutes ago — the exact answer the sync-health routine acts on.
        "last_synced_at": conn.execute(
            "SELECT MAX(last_synced_at) FROM accounts WHERE active=1").fetchone()[0],
        "client_rates": fx.list_overrides(conn)["overrides"],
        "base_currency": base_currency(conn), "cursors": cursors, "recent_syncs": last,
    }
