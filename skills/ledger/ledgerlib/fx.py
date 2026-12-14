"""NBU rates and the conversion ladder.

Endpoint (no key, no auth, plain urllib — verified live 2026-07-29):
  GET https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange?date=YYYYMMDD&json

Facts that shaped this module, each verified against the live service:
  * `rate` is UAH per ONE unit for every currency, JPY included (0.27672) — the legacy
    per-100 quoting is gone, so a special case here would be a 100x bug.
  * Omitting `valcode` returns ALL ~40 currencies for that day in ONE request, so we
    fetch whole days: 365 calls for a year of everything instead of 365 per currency.
  * Weekends have rates (checked Saturday 2026-07-04); public holidays may still gap,
    hence the lookback.
  * `valcode=btc` returns []. The NBU has no crypto. Crypto rows stay unconverted.
  * `special` is "N" or null and carries nothing we need.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from ledgerlib import money
from ledgerlib.errors import LedgerError

NBU_URL = "https://bank.gov.ua/NBUStatService/v1/statdirectory/exchange"
LOOKBACK_DAYS = 7
E8 = 10 ** 8


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_nbu_body(body: str) -> list[dict]:
    """Decode an NBU payload keeping `rate` as a Decimal.

    json.loads turns 44.8833 into an IEEE double before we ever see it; parse_float
    stops that at the door so no float exists anywhere in the money path.
    """
    data = json.loads(body, parse_float=Decimal)
    return [d for d in data if d.get("cc") and d.get("rate") is not None]


def fetch_nbu_day(day: str) -> list[dict]:
    """All currencies for one YYYY-MM-DD."""
    url = f"{NBU_URL}?date={day.replace('-', '')}&json"
    req = urllib.request.Request(url, method="GET")
    req.add_header("User-Agent", "finance-agent/1.0")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return parse_nbu_body(resp.read().decode("utf-8"))
    except urllib.error.URLError as e:
        raise LedgerError("NETWORK", f"НБУ недоступний ({e}). Курси за {day} не оновив.") from e


def store_nbu_day(conn, day: str, rows: list[dict]) -> int:
    """Write one day's rates as CCY→UAH. Returns how many rows were stored."""
    n = 0
    conn.execute("BEGIN")
    try:
        for r in rows:
            code = str(r["cc"]).upper()
            conn.execute(
                "INSERT INTO fx_rates (day, base, quote, rate_e8, source, fetched_at)"
                " VALUES (?,?,?,?,'nbu',?)"
                " ON CONFLICT(day, base, quote) DO UPDATE SET"
                "   rate_e8=excluded.rate_e8, fetched_at=excluded.fetched_at",
                (day, code, "UAH", money.rate_to_e8(r["rate"]), _now()),
            )
            n += 1
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return n


def _direct(conn, day: str, base: str, quote: str, lookback: int):
    row = conn.execute(
        "SELECT day, rate_e8, source FROM fx_rates"
        " WHERE base=? AND quote=? AND day<=? AND day>=? ORDER BY day DESC LIMIT 1",
        (base, quote, day, (date.fromisoformat(day) - timedelta(days=lookback)).isoformat()),
    ).fetchone()
    return (int(row["rate_e8"]), row["day"], row["source"]) if row else None


def lookup_rate(conn, day: str, base: str, quote: str,
                lookback: int = LOOKBACK_DAYS) -> tuple[int | None, str | None, str]:
    """Rate ladder: exact day → nearest earlier day within `lookback` → give up.

    Giving up means (None, None, 'none') and the row counts into `unconverted_count`
    in every aggregate. Never zero, never a guess.
    """
    if base == quote:
        return E8, day, "same"
    hit = _direct(conn, day, base, quote, lookback)
    if hit:
        return hit
    # Cross through UAH: rate(A→B) = rate(A→UAH) / rate(B→UAH), computed in Decimal.
    a = _direct(conn, day, base, "UAH", lookback)
    b = _direct(conn, day, quote, "UAH", lookback)
    if a and b:
        rate = (Decimal(a[0]) * Decimal(E8) / Decimal(b[0])).quantize(Decimal(1))
        return int(rate), min(a[1], b[1]), "nbu"
    return None, None, "none"


def _has_overrides_table(conn) -> bool:
    """False only on a book that has not reached schema V3 — never on a live one."""
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='fx_overrides'").fetchone() is not None


def tx_override(conn, tx_id) -> dict | None:
    """The client's rate for ONE operation, if they named one."""
    if tx_id is None or not _has_overrides_table(conn):
        return None
    r = conn.execute("SELECT * FROM fx_overrides WHERE tx_id = ? ORDER BY id DESC LIMIT 1",
                     (int(tx_id),)).fetchone()
    return dict(r) if r else None


def standing_override(conn, currency: str, day: str) -> dict | None:
    """The client's standing rate for `currency` on `day`. The newest one wins an overlap:
    «тепер рахуй по 46» said in October is a correction of «по 45» said in September."""
    if not _has_overrides_table(conn):
        return None
    r = conn.execute(
        "SELECT * FROM fx_overrides WHERE tx_id IS NULL AND currency = ?"
        " AND (valid_from IS NULL OR valid_from <= ?) AND (valid_to IS NULL OR valid_to >= ?)"
        " ORDER BY id DESC LIMIT 1", (currency, day, day)).fetchone()
    return dict(r) if r else None


def rate_for_day(conn, day: str, base: str, quote: str) -> tuple[int | None, str | None, str]:
    """lookup_rate() with the client's standing rate in front of the NBU.

    For figures that are not one operation — a balance converted at today's rate. A client
    who said «мій курс 45,20» expects it in «скільки в мене всього» too, not only in the
    history.
    """
    if base != quote and quote == _base_of(conn):
        ov = standing_override(conn, base, day)
        if ov:
            return int(ov["rate_e8"]), day, "client"
    return lookup_rate(conn, day, base, quote)


def _base_of(conn) -> str:
    row = conn.execute("SELECT value FROM client_profile WHERE key='base_currency'").fetchone()
    return row[0] if row else "UAH"


def convert_row(conn, row: dict, base_currency: str) -> None:
    """Fill amount_base_minor / base_currency / fx_rate_e8 / fx_rate_day / fx_source.

    Precedence, strongest first:
      1. the client's rate for THIS operation («мені міняли по 45,20»);
      2. an `fx_source == 'implied'` rate already on the row — when the bank named both
         currencies, that is the rate the money actually moved at, and a standing
         convention does not rewrite a real exchange;
      3. the client's standing rate for the currency and day («рахуй долар по 42»);
      4. the NBU ladder.
    """
    ccy = row["currency"]
    ov = tx_override(conn, row.get("id")) if ccy != base_currency else None
    standing = None
    if ov is None and ccy != base_currency and not (
            row.get("fx_source") == "implied" and row.get("fx_rate_e8")):
        standing = standing_override(conn, ccy, row["booked_on"])
    if ov or standing:
        rate = int((ov or standing)["rate_e8"])
        rate_day = row["booked_on"]
        src = "client"
    elif row.get("fx_source") == "implied" and row.get("fx_rate_e8"):
        rate = int(row["fx_rate_e8"])
        rate_day = row.get("fx_rate_day") or row["booked_on"]
        src = "implied"
    else:
        rate, rate_day, src = lookup_rate(conn, row["booked_on"], ccy, base_currency)
    row["base_currency"] = base_currency
    row["fx_rate_e8"] = rate
    row["fx_rate_day"] = rate_day
    row["fx_source"] = src
    if rate is None:
        row["amount_base_minor"] = None
        return
    row["amount_base_minor"] = money.to_base_minor(
        int(row["amount_minor"]), money.scale_of(conn, ccy),
        money.scale_of(conn, base_currency), rate,
    )


def sync_days(conn, frm: str, to: str) -> dict:
    """Fetch and store every day in [frm, to]. One HTTP call per day, all currencies."""
    d, end = date.fromisoformat(frm), date.fromisoformat(to)
    days = fetched = stored = 0
    while d <= end:
        day = d.isoformat()
        days += 1
        have = conn.execute("SELECT COUNT(*) FROM fx_rates WHERE day=? AND source='nbu'",
                            (day,)).fetchone()[0]
        if not have:
            stored += store_nbu_day(conn, day, fetch_nbu_day(day))
            fetched += 1
        d += timedelta(days=1)
    return {"days": days, "fetched": fetched, "rates_stored": stored}


def backfill(conn) -> dict:
    """Recompute base amounts for rows that have none. Deliberate, never automatic."""
    base = conn.execute("SELECT value FROM client_profile WHERE key='base_currency'").fetchone()
    base_ccy = base[0] if base else "UAH"
    pending = conn.execute(
        "SELECT id, amount_minor, currency, booked_on, fx_rate_e8, fx_source"
        " FROM tx WHERE amount_base_minor IS NULL"
    ).fetchall()
    converted = 0
    conn.execute("BEGIN")
    try:
        for r in pending:
            row = dict(r)
            convert_row(conn, row, base_ccy)
            if row["amount_base_minor"] is None:
                continue
            conn.execute(
                "UPDATE tx SET amount_base_minor=?, base_currency=?, fx_rate_e8=?,"
                " fx_rate_day=?, fx_source=?, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')"
                " WHERE id=?",
                (row["amount_base_minor"], row["base_currency"], row["fx_rate_e8"],
                 row["fx_rate_day"], row["fx_source"], r["id"]),
            )
            converted += 1
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"pending": len(pending), "converted": converted,
            "still_unconverted": len(pending) - converted}


# ---------------------------------------------------------------- the client's own rate

_RECALC_COLS = "id, amount_minor, currency, booked_on, fx_rate_e8, fx_rate_day, fx_source"


def parse_rate(value) -> int:
    """«45,20» / «45.2» / 45.2 → rate_e8. A client types the comma; the book keeps an int."""
    text = str(value).strip().replace(" ", "").replace(" ", "").replace(",", ".")
    try:
        d = Decimal(text)
    except Exception as e:
        raise LedgerError("BAD_ARGS",
                          f"Курс має бути числом, як-от 45,20 (отримав «{value}»).") from e
    if not d.is_finite() or d <= 0:
        raise LedgerError("BAD_ARGS", f"Курс має бути більшим за нуль (отримав «{value}»).")
    return money.rate_to_e8(d)


def _rate_text(rate_e8: int) -> str:
    """rate_e8 → «45,2» for a human line. Display only, never arithmetic."""
    d = (Decimal(int(rate_e8)) / Decimal(E8)).normalize()
    return format(d, "f").replace(".", ",")


def _recompute(conn, rows) -> dict:
    """Re-run convert_row over `rows` and write what it decides.

    A row that carried the client's rate goes back through the whole precedence with its
    source reset, so clearing an override lands it on whatever is true now (the NBU, or
    another override) instead of keeping a rate nobody asked for any more.
    """
    base = _base_of(conn)
    changed = kept_bank = unconverted = 0
    for r in rows:
        row = dict(r)
        if row["currency"] == base:
            continue
        if row.get("fx_source") == "client":
            row["fx_source"], row["fx_rate_e8"] = "none", None
        convert_row(conn, row, base)
        if row["fx_source"] == "implied":
            kept_bank += 1
        if row["amount_base_minor"] is None:
            unconverted += 1
        conn.execute(
            "UPDATE tx SET amount_base_minor=?, base_currency=?, fx_rate_e8=?, fx_rate_day=?,"
            " fx_source=?, updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?",
            (row["amount_base_minor"], row["base_currency"], row["fx_rate_e8"],
             row["fx_rate_day"], row["fx_source"], row["id"]))
        changed += 1
    return {"recomputed": changed, "kept_bank_rate": kept_bank,
            "still_unconverted": unconverted}


def _standing_scope(conn, ccy: str, frm: str | None, to: str | None) -> list:
    """Rows a standing rate for `ccy` over [frm, to] can touch — minus the ones with their
    own single-operation override: about those the client was more specific."""
    where, params = " WHERE currency = ?", [ccy]
    if frm:
        where += " AND booked_on >= ?"
        params.append(frm)
    if to:
        where += " AND booked_on <= ?"
        params.append(to)
    where += " AND id NOT IN (SELECT tx_id FROM fx_overrides WHERE tx_id IS NOT NULL)"
    return conn.execute(f"SELECT {_RECALC_COLS} FROM tx{where}", params).fetchall()


def set_override(conn, rate, currency: str | None = None, tx_id: int | None = None,
                 frm: str | None = None, to: str | None = None,
                 note: str | None = None) -> dict:
    """Record the client's rate and re-convert everything it covers, in one transaction.

    `tx_id` → that one operation, whatever rate it had. Otherwise a standing rate for
    `currency` over [frm, to] (either end may stay open); a row whose bank named the real
    exchange rate keeps it and is counted in `kept_bank_rate`, so the agent can say so.
    """
    rate_e8 = parse_rate(rate)
    base = _base_of(conn)
    conn.execute("BEGIN")
    try:
        if tx_id is not None:
            row = conn.execute(f"SELECT {_RECALC_COLS} FROM tx WHERE id=?",
                               (int(tx_id),)).fetchone()
            if row is None:
                raise LedgerError("NOT_FOUND", f"Операції #{tx_id} у книзі немає.")
            if row["currency"] == base:
                raise LedgerError("BAD_ARGS", f"Операція #{tx_id} уже в {base} — курс до неї "
                                              f"не застосовується.")
            cur = conn.execute(
                "INSERT INTO fx_overrides (currency, rate_e8, tx_id, prev_rate_e8, prev_rate_day,"
                " prev_source, note) VALUES (?,?,?,?,?,?,?)",
                (row["currency"], rate_e8, int(tx_id), row["fx_rate_e8"], row["fx_rate_day"],
                 row["fx_source"], note))
            res = _recompute(conn, [row])
        else:
            ccy = (currency or "").strip().upper()
            if not ccy:
                raise LedgerError("BAD_ARGS", "Вкажи --currency (напр. USD) або --tx-id.")
            if ccy == base:
                raise LedgerError("BAD_ARGS",
                                  f"{ccy} — базова валюта книги, курс до неї не потрібен.")
            if not conn.execute("SELECT 1 FROM currencies WHERE code=?", (ccy,)).fetchone():
                raise LedgerError("UNKNOWN_CURRENCY",
                                  f"Валюти «{ccy}» у книзі немає — і операцій у ній теж.",
                                  currency=ccy)
            if frm and to and frm > to:
                raise LedgerError("BAD_ARGS", f"--from {frm} пізніше за --to {to}.")
            cur = conn.execute(
                "INSERT INTO fx_overrides (currency, rate_e8, valid_from, valid_to, note)"
                " VALUES (?,?,?,?,?)", (ccy, rate_e8, frm, to, note))
            res = _recompute(conn, _standing_scope(conn, ccy, frm, to))
        oid = cur.lastrowid
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"override": describe(conn, oid), **res}


def describe(conn, override_id: int) -> dict:
    r = conn.execute("SELECT * FROM fx_overrides WHERE id=?", (int(override_id),)).fetchone()
    if r is None:
        raise LedgerError("NOT_FOUND", f"Курсу клієнта #{override_id} у книзі немає.")
    d = {k: r[k] for k in ("id", "currency", "rate_e8", "valid_from", "valid_to", "tx_id",
                           "note", "created_at")}
    d["rate"] = _rate_text(d["rate_e8"])
    d["scope"] = (f"операція #{d['tx_id']}" if d["tx_id"] is not None else
                  f"{d['currency']}: {d['valid_from'] or 'від початку'} — "
                  f"{d['valid_to'] or 'без кінцевої дати'}")
    return d


def list_overrides(conn) -> dict:
    ids = [r[0] for r in conn.execute("SELECT id FROM fx_overrides ORDER BY id").fetchall()]
    return {"overrides": [describe(conn, i) for i in ids]}


def clear_override(conn, override_id: int) -> dict:
    """Drop one client rate and put every row it covered back on the ladder.

    A single-operation override gives the row back the rate it had before — a bank's own
    exchange rate must not come back as the NBU just because the client changed their mind.
    """
    r = conn.execute("SELECT * FROM fx_overrides WHERE id=?", (int(override_id),)).fetchone()
    if r is None:
        raise LedgerError("NOT_FOUND", f"Курсу клієнта #{override_id} у книзі немає.")
    gone = describe(conn, override_id)
    conn.execute("BEGIN")
    try:
        conn.execute("DELETE FROM fx_overrides WHERE id=?", (int(override_id),))
        if r["tx_id"] is not None:
            if r["prev_source"] == "implied" and r["prev_rate_e8"]:
                conn.execute("UPDATE tx SET fx_source='implied', fx_rate_e8=?, fx_rate_day=?"
                             " WHERE id=?", (r["prev_rate_e8"], r["prev_rate_day"], r["tx_id"]))
            rows = conn.execute(f"SELECT {_RECALC_COLS} FROM tx WHERE id=?",
                                (r["tx_id"],)).fetchall()
        else:
            rows = [x for x in _standing_scope(conn, r["currency"], r["valid_from"],
                                               r["valid_to"])
                    if x["fx_source"] == "client"]
        res = _recompute(conn, rows)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"cleared": gone, **res}


def missing(conn, frm: str | None = None, to: str | None = None) -> dict:
    """Operations with no base amount, grouped by currency, each with WHY and what to do.

    Two holes look identical in a total and need opposite handling: the NBU publishes the
    currency but the book has no rate near that date (a sync gap — fixed without bothering
    the client), or the NBU does not publish it at all (crypto, exotic) — and then only the
    client can name a rate, so the agent has to ASK instead of borrowing one from memory.
    """
    where, params = " WHERE amount_base_minor IS NULL", []
    if frm:
        where += " AND booked_on >= ?"
        params.append(frm)
    if to:
        where += " AND booked_on <= ?"
        params.append(to)
    rows = conn.execute(
        f"SELECT currency, COUNT(*) AS n, MIN(booked_on) AS first, MAX(booked_on) AS last"
        f" FROM tx{where} GROUP BY currency ORDER BY n DESC", params).fetchall()
    any_nbu = conn.execute("SELECT 1 FROM fx_rates WHERE source='nbu' LIMIT 1").fetchone()
    out = []
    for r in rows:
        quoted = conn.execute("SELECT 1 FROM fx_rates WHERE base=? AND source='nbu' LIMIT 1",
                              (r["currency"],)).fetchone()
        if not any_nbu:
            reason, action = "no_rates_synced", "fx sync, потім fx backfill"
        elif quoted:
            reason, action = ("no_rate_near_date",
                              f"fx sync --from {r['first']} --to {r['last']}, потім fx backfill")
        else:
            reason, action = ("nbu_does_not_quote",
                              f"НБУ не публікує {r['currency']} — спитай у клієнта курс і "
                              f"запиши: fx override set --currency {r['currency']} --rate <курс>")
        out.append({"currency": r["currency"], "count": int(r["n"]), "first": r["first"],
                    "last": r["last"], "reason": reason, "action": action})
    return {"from": frm, "to": to, "currencies": out,
            "total": sum(c["count"] for c in out)}
