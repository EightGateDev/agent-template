"""Internal-transfer detection.

Moving 50 000 ₴ between your own cards is +50 000 of "income" to a naive
SUM(amount > 0). For a FOP near a tax-group limit that is the agent raising a false
alarm — or, worse, the client learning to discount its warnings.

Signals, in order of confidence:
  1. Two legs in the book: equal absolute amount, opposite signs, same currency,
     DIFFERENT own accounts, booked within ±1 day. Both get is_internal and a shared
     transfer_group.
  1b. The same across currencies: USD leaves one own account, UAH lands on another, and
     one of the legs names the other's amount as its operation amount. «Та сама сума» of
     a currency exchange is the same money measured twice.
  2. One leg only (the other bank is import-only): counterparty_iban equals one of the
     client's own accounts' IBANs. Marks the single leg internal, no group.
  2b. One leg only, the other side a product that can only be the client's own: a
     monobank jar whose title is one of the book's own jar accounts (money going INTO a
     jar needs the jar's statement to be silent that day — otherwise it was someone
     else's jar with the same name), or the client's deposit («Виплата депозиту»).
  3. One leg only, the other side outside the book entirely: the counterparty matches
     something the client CONFIRMED is themselves (`own_counterparties`) — a name, an
     IBAN, a card tail, or a keyword.
  4. Nothing fires but the row still looks like a transfer to self → `suggest()` returns
     it as a CANDIDATE. Never auto-marked: hiding real income is a worse failure than
     showing a transfer, so the client confirms once and signal 3 carries it forever.

The category «Переказ між рахунками» is a fifth door that lives in the schema: since V3
a trigger sets is_internal the moment a row is filed under it, whoever files it.

Signal 3 exists for the commonest real case: the client keeps ONE account in the book,
monobank's card statement carries no counterparty IBAN for a P2P push, and so every such
transaction gets is_internal=0 while "Перекази фізособам" sits at the top of the expenses.
Signals 1 and 2 are both structurally blind to that case.
"""
from __future__ import annotations

import re
import secrets
from datetime import date, timedelta

from ledgerlib.errors import LedgerError

MAX_LAG_DAYS = 1

# The one category that MEANS "moved between own accounts" — enforced by the V3 triggers
# in schema.py; kept here so Python code and tests name it the same way.
TRANSFER_CATEGORY = "Переказ між рахунками"

# «Часткове зняття банки «X»», «Виплата банки «X»» — money leaving a jar: only the jar's
# owner can take money out of it. «Округлення балансу «X»» — monobank's round-up feature,
# which only ever feeds the client's OWN jar. Either way the title names the client's jar.
_JAR_TITLE = re.compile(r"«([^»]+)»")
_JAR_OUTFLOW = re.compile(r"(зняття|виплата)\s+банки|округлення\s+балансу", re.IGNORECASE)
_JAR_TOPUP = re.compile(r"^\s*поповнення\s+«", re.IGNORECASE)

# The client's deposit is never in the book (monobank's API does not expose deposits), so
# both of its legs arrive as one-legged rows. Principal moving in or out is the client's
# own money; interest, tax and fees are not — they stay where they are.
_DEPOSIT_MOVE = re.compile(
    r"^\s*(виплата|повернення|відкриття|поповнення|розміщення|переказ\s+на|переказ\s+з|на|з)"
    r"\s+(власного\s+)?депозит", re.IGNORECASE)
_DEPOSIT_NOT_PRINCIPAL = re.compile(r"відсот|процент|комісі|податок|штраф", re.IGNORECASE)

# A P2P push has no merchant behind it. 4829/6012/6536/6537/6538/6540 are the money-transfer
# MCCs; a zero/NULL mcc on a named counterparty is the same shape arriving from an import.
P2P_MCC = (4829, 6012, 6536, 6537, 6538, 6540)

OWN_KINDS = ("name", "iban", "pan", "keyword")

# A legal entity is never "me moving my own money". Without this, the biggest candidate
# could be «ФОП Прізвище Ім'я По-батькові» at 400 000 ₴ — several different suppliers
# sharing a surname, none of them the client. A
# candidate list where the top entries are obviously wrong teaches the client to skip the
# question entirely, which costs more than the missing detections.
#
# The exception is the client's OWN sole proprietorship: «ФОП <його прізвище>» IS him, and
# that case is caught by name_match, which looks at the profile name and is unaffected here.
ORG_MARKERS = ("ТОВ", "ТзОВ", "ПП", "АТ", "ПАТ", "ПрАТ", "КП", "ДП", "LLC", "LTD",
               "INC", "GMBH", "OOO", "ООО", "ФОП", "ФЛП", "ФГ", "БФ")


def _group_id() -> str:
    return "tg_" + secrets.token_hex(6)


_WORD = re.compile(r"[^0-9A-Za-zА-Яа-яЁёЇїІіЄєҐґ]+")


def norm_text(value: str | None) -> str:
    """Case-folded, punctuation-free, word-order-independent form of a counterparty.

    Banks quote the same person as «ФРАНКО ІВАН ІВАНОВИЧ», «Іван Франко» and «Франко І.І.»
    inside one statement, so comparing raw strings finds nothing. Sorting the tokens makes
    the first two identical; the third stays different on purpose — an initial is not a
    name, and fuzzy belongs in `suggest()`, where a human confirms it.
    """
    if not value:
        return ""
    toks = [t for t in _WORD.split(value.strip().upper()) if t]
    return " ".join(sorted(toks))


def looks_like_org(norm: str) -> bool:
    """Чи це юрособа/ФОП — за токенами, не за підрядком (щоб «ПАТрік» не став банком)."""
    return bool(set(norm.split()) & {m.upper() for m in ORG_MARKERS})


def norm_digits(value: str | None) -> str:
    """IBANs and card tails compared on digits and letters only, uppercased."""
    return re.sub(r"[^0-9A-Z]", "", (value or "").upper())


def _norm_for(kind: str, value: str) -> str:
    return norm_digits(value) if kind in ("iban", "pan") else norm_text(value)


# ---------------------------------------------------------------- own-counterparty list

def add_own(conn, kind: str, value: str, note: str | None = None) -> dict:
    """Record that this counterparty IS the client. Idempotent."""
    if kind not in OWN_KINDS:
        raise LedgerError("BAD_ARGS",
                          f"kind мусить бути name, iban, pan або keyword (отримав «{kind}»)")
    norm = _norm_for(kind, value)
    if not norm:
        raise LedgerError("BAD_ARGS", "Порожнє значення — нема що записувати.")
    conn.execute(
        "INSERT INTO own_counterparties (kind, value, norm, note) VALUES (?,?,?,?)"
        " ON CONFLICT(kind, norm) DO UPDATE SET value=excluded.value,"
        "   note=COALESCE(excluded.note, own_counterparties.note)",
        (kind, value, norm, note))
    return {"kind": kind, "value": value, "norm": norm}


def remove_own(conn, kind: str, value: str) -> int:
    cur = conn.execute("DELETE FROM own_counterparties WHERE kind=? AND norm=?",
                       (kind, _norm_for(kind, value)))
    return cur.rowcount


def list_own(conn) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT kind, value, norm, note, created_at FROM own_counterparties"
        " ORDER BY kind, norm").fetchall()]


def mark(conn, tx_id: int, internal: bool, source: str = "client") -> dict:
    """Set or clear is_internal on ONE row. The client's word beats every heuristic.

    «Це не переказ» has to stick. A row filed under the transfer category would get the
    flag straight back from the V3 trigger, and a rule for this counterparty would re-file
    it on the next apply — so the category is cleared and fenced as the client's call
    (category_source='client', which apply_rules never overrides). The row returns to the
    uncategorised queue, which is where an expense of unknown kind belongs.
    """
    row = conn.execute("SELECT id, is_internal, category FROM tx WHERE id=?",
                       (int(tx_id),)).fetchone()
    if row is None:
        raise LedgerError("NOT_FOUND", f"Операції #{tx_id} у книзі немає.")
    if not internal and row["category"] == TRANSFER_CATEGORY:
        conn.execute(
            "UPDATE tx SET is_internal=0, internal_source=NULL, category=NULL,"
            " category_source='client', updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now')"
            " WHERE id=?", (int(tx_id),))
    else:
        conn.execute(
            "UPDATE tx SET is_internal=?, internal_source=?,"
            " updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?",
            (1 if internal else 0, source if internal else None, int(tx_id)))
    return {"id": int(tx_id), "is_internal": 1 if internal else 0,
            "was_internal": int(row["is_internal"])}


def _own_patterns(conn) -> dict[str, set[str]]:
    out: dict[str, set[str]] = {k: set() for k in OWN_KINDS}
    for r in conn.execute("SELECT kind, norm FROM own_counterparties").fetchall():
        out[r["kind"]].add(r["norm"])
    return out


def _apply_own_list(conn, since: str | None) -> dict:
    """Signal 3. Row by row, because `keyword` is a substring test, not equality."""
    pats = _own_patterns(conn)
    if not any(pats.values()):
        return {"marked": 0, "by_kind": {}}
    where = " AND t.booked_on >= ?" if since else ""
    params: list = [since] if since else []
    rows = conn.execute(
        "SELECT t.id, t.counterparty_raw, t.counterparty_clean, t.counterparty_iban"
        " FROM tx t JOIN accounts a ON a.id = t.account_id"
        f" WHERE t.is_internal = 0 AND a.is_own = 1{where}", params).fetchall()
    by_kind: dict[str, int] = {}
    for r in rows:
        name_n = norm_text(r["counterparty_clean"] or r["counterparty_raw"])
        iban_n = norm_digits(r["counterparty_iban"])
        raw_n = norm_text(r["counterparty_raw"])
        hit = None
        if iban_n and iban_n in pats["iban"]:
            hit = "own_iban"
        elif name_n and name_n in pats["name"]:
            hit = "own_name"
        elif iban_n and any(p and iban_n.endswith(p) for p in pats["pan"]):
            hit = "own_pan"
        elif any(k and (k in raw_n or set(k.split()) <= set(raw_n.split()))
                 for k in pats["keyword"]):
            # norm_text SORTS tokens, so a multi-word keyword is contiguous in the raw text
            # only by luck: «Щоб не муляло очі» never matched «Часткове зняття банки «Щоб не
            # муляло очі»», because «ЧАСТКОВЕ» sorts between two of its words. Every word
            # present is the test; the substring stays for a keyword cut mid-word.
            hit = "own_keyword"
        if hit:
            conn.execute(
                "UPDATE tx SET is_internal=1, internal_source=?,"
                " updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?",
                (hit, r["id"]))
            by_kind[hit] = by_kind.get(hit, 0) + 1
    return {"marked": sum(by_kind.values()), "by_kind": by_kind}


# ---------------------------------------------------------------- detection

def pair_internal(conn, since: str | None = None) -> dict:
    where = " AND t.booked_on >= ?" if since else ""
    params: list = [since] if since else []

    outs = conn.execute(
        f"SELECT t.id, t.account_id, t.booked_on, t.amount_minor, t.currency"
        f" FROM tx t JOIN accounts a ON a.id = t.account_id"
        f" WHERE t.amount_minor < 0 AND t.is_internal = 0 AND a.is_own = 1{where}"
        f" ORDER BY t.booked_on, t.id", params).fetchall()

    used_in: set[int] = set()
    pairs = 0
    conn.execute("BEGIN")
    try:
        for o in outs:
            d = date.fromisoformat(o["booked_on"])
            lo = (d - timedelta(days=MAX_LAG_DAYS)).isoformat()
            hi = (d + timedelta(days=MAX_LAG_DAYS)).isoformat()
            cands = conn.execute(
                "SELECT t.id FROM tx t JOIN accounts a ON a.id = t.account_id"
                " WHERE t.amount_minor = ? AND t.currency = ? AND t.is_internal = 0"
                "   AND a.is_own = 1 AND t.account_id != ? AND t.booked_on BETWEEN ? AND ?"
                " ORDER BY ABS(julianday(t.booked_on) - julianday(?)), t.id",
                (-int(o["amount_minor"]), o["currency"], o["account_id"], lo, hi,
                 o["booked_on"])).fetchall()
            # Each incoming leg is consumed at most once, so two identical transfers on
            # one day produce two pairs and never four.
            match = next((c["id"] for c in cands if c["id"] not in used_in), None)
            if match is None:
                continue
            used_in.add(match)
            gid = _group_id()
            conn.execute(
                "UPDATE tx SET is_internal=1, transfer_group=?, internal_source='pair',"
                " updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id IN (?,?)",
                (gid, o["id"], match))
            pairs += 1

        fx_pairs = _pair_across_currencies(conn, where, params, used_in)

        # Single-leg fallback via our own IBANs.
        before = conn.total_changes
        conn.execute(
            "UPDATE tx SET is_internal = 1, internal_source = 'iban',"
            " updated_at = strftime('%Y-%m-%dT%H:%M:%SZ','now')"
            " WHERE is_internal = 0 AND counterparty_iban IS NOT NULL"
            "   AND counterparty_iban IN (SELECT iban FROM accounts"
            "                             WHERE iban IS NOT NULL AND is_own = 1)"
            + (" AND booked_on >= ?" if since else ""), params)
        by_iban = conn.total_changes - before

        products = _apply_own_products(conn, since)
        own = _apply_own_list(conn, since)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    total_pairs = pairs + fx_pairs
    return {"pairs": total_pairs, "fx_pairs": fx_pairs,
            "rows_marked": total_pairs * 2 + by_iban + products["marked"] + own["marked"],
            "by_iban": by_iban, "by_own_product": products["marked"],
            "own_product_by_kind": products["by_kind"],
            "by_own_list": own["marked"], "own_by_kind": own["by_kind"]}


def _pair_across_currencies(conn, where: str, params: list, used_in: set[int]) -> int:
    """Signal 1b: a currency exchange between two own accounts.

    USD leaves the USD card and hryvnias land on the UAH card: the amounts differ, so the
    same-currency pass is blind to it. But one of the two legs carries the other's amount
    as its OPERATION amount (monobank puts the hryvnia equivalent on the USD leg), and that
    is exact — no rate tolerance, no guessing. The closest-in-time candidate wins, so two
    identical exchanges on one day still pair up one-to-one.
    """
    outs = conn.execute(
        "SELECT t.id, t.account_id, t.booked_on, t.booked_at, t.amount_minor, t.currency,"
        " t.op_amount_minor, t.op_currency"
        " FROM tx t JOIN accounts a ON a.id = t.account_id"
        f" WHERE t.amount_minor < 0 AND t.is_internal = 0 AND a.is_own = 1{where}"
        " ORDER BY t.booked_on, t.id", params).fetchall()
    pairs = 0
    for o in outs:
        d = date.fromisoformat(o["booked_on"])
        lo = (d - timedelta(days=MAX_LAG_DAYS)).isoformat()
        hi = (d + timedelta(days=MAX_LAG_DAYS)).isoformat()
        cands = conn.execute(
            "SELECT t.id FROM tx t JOIN accounts a ON a.id = t.account_id"
            " WHERE t.amount_minor > 0 AND t.is_internal = 0 AND a.is_own = 1"
            "   AND t.account_id != ? AND t.currency != ? AND t.booked_on BETWEEN ? AND ?"
            "   AND ((t.currency = ? AND t.amount_minor = ABS(?))"
            "     OR (t.op_currency = ? AND ABS(t.op_amount_minor) = ?))"
            " ORDER BY ABS(julianday(t.booked_at) - julianday(?)), t.id",
            (o["account_id"], o["currency"], lo, hi, o["op_currency"], o["op_amount_minor"],
             o["currency"], -int(o["amount_minor"]), o["booked_at"])).fetchall()
        match = next((c["id"] for c in cands if c["id"] not in used_in), None)
        if match is None:
            continue
        used_in.add(match)
        conn.execute(
            "UPDATE tx SET is_internal=1, transfer_group=?, internal_source='pair_fx',"
            " updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id IN (?,?)",
            (_group_id(), o["id"], match))
        pairs += 1
    return pairs


def _own_jars(conn) -> dict[str, str]:
    """Title → account id of every jar the client owns. A monobank jar is an account with
    neither IBAN nor card; the bare default title «Банка» says nothing and is skipped."""
    return {r["title"].strip(): r["id"] for r in conn.execute(
        "SELECT id, title FROM accounts WHERE source = 'monobank' AND is_own = 1"
        " AND iban IS NULL AND masked_pan IS NULL").fetchall()
        if r["title"] and r["title"].strip() and r["title"].strip() != "Банка"}


def _apply_own_products(conn, since: str | None) -> dict:
    """Signal 2b: one-legged movements to and from the client's own jars and deposits.

    Typical case: «Часткове зняття банки «Назва банки»» for 88 000 ₴ sits in a month's
    income because that month was outside the jar's statement, and «Виплата депозиту»
    counts as income too. Neither can be anything but the client's own money coming home.
    """
    jars = _own_jars(conn)
    where = " AND t.booked_on >= ?" if since else ""
    params: list = [since] if since else []
    rows = conn.execute(
        "SELECT t.id, t.booked_on, t.counterparty_raw FROM tx t"
        " JOIN accounts a ON a.id = t.account_id"
        f" WHERE t.is_internal = 0 AND a.is_own = 1{where}",
        params).fetchall()
    first_seen: dict[str, str | None] = {}
    by_kind: dict[str, int] = {}
    for r in rows:
        raw = r["counterparty_raw"] or ""
        hit = None
        m = _JAR_TITLE.search(raw)
        title = m.group(1).strip() if m else None
        if title and title in jars:
            if _JAR_OUTFLOW.search(raw):
                hit = "own_jar"
            elif _JAR_TOPUP.search(raw):
                # A top-up of a jar CALLED like the client's may be a donation to somebody
                # else's jar with the same name. Where the jar's own statement covers the
                # day it would have produced the other leg and signal 1 would have paired
                # them — so only a day the statement does not reach is left to trust.
                acc = jars[title]
                if acc not in first_seen:
                    first_seen[acc] = conn.execute(
                        "SELECT MIN(booked_on) FROM tx WHERE account_id = ?", (acc,)).fetchone()[0]
                if first_seen[acc] is None or r["booked_on"] < first_seen[acc]:
                    hit = "own_jar"
        elif _DEPOSIT_MOVE.search(raw) and not _DEPOSIT_NOT_PRINCIPAL.search(raw):
            hit = "own_deposit"
        if hit:
            conn.execute(
                "UPDATE tx SET is_internal=1, internal_source=?,"
                " updated_at=strftime('%Y-%m-%dT%H:%M:%SZ','now') WHERE id=?", (hit, r["id"]))
            by_kind[hit] = by_kind.get(hit, 0) + 1
    return {"marked": sum(by_kind.values()), "by_kind": by_kind}


# ---------------------------------------------------------------- candidates

def _client_name_tokens(conn) -> set[str]:
    row = conn.execute(
        "SELECT value FROM client_profile WHERE key IN ('full_name','client_name')"
        " ORDER BY key LIMIT 1").fetchone()
    # A one-token profile name ("Іван") would match every Іван the client pays, so a
    # candidate needs at least two tokens to be worth asking about.
    toks = set(norm_text(row[0]).split()) if row else set()
    return toks if len(toks) >= 2 else set()


def suggest(conn, frm: str | None = None, to: str | None = None,
            min_count: int = 2, limit: int = 25) -> dict:
    """Rows that look like transfers to self while nothing has confirmed it yet.

    Five shapes, strongest first. Each is a QUESTION for the client, never a decision:
    an auto-marked row that was really income vanishes from turnover, and a FOP close to
    a tax-group limit would never learn why. `confirm` on every candidate is the exact
    command that records the client's «так».

    `own_jar` is money taken out of a jar the book does not hold (a closed one, usually).
    Only the owner can empty a jar — but what went INTO it decides the answer: the client's
    own savings make it a transfer, donations collected for a cause make it income that
    will be spent on that cause (e.g. «Збір на допомогу», 180 299 ₴ in a month).
    """
    where = " AND t.booked_on BETWEEN ? AND ?" if (frm and to) else ""
    params: list = [frm, to] if (frm and to) else []
    name_toks = _client_name_tokens(conn)
    known = _own_patterns(conn)

    rows = conn.execute(
        "SELECT COALESCE(NULLIF(t.counterparty_clean,''), t.counterparty_raw) AS cp,"
        " MIN(t.counterparty_raw) AS raw,"
        " COUNT(*) AS n,"
        " SUM(CASE WHEN t.amount_minor<0 THEN 1 ELSE 0 END) AS n_out,"
        " SUM(CASE WHEN t.amount_minor>0 THEN 1 ELSE 0 END) AS n_in,"
        " COALESCE(SUM(CASE WHEN t.amount_minor<0 THEN t.amount_base_minor END),0) AS s_out,"
        " COALESCE(SUM(CASE WHEN t.amount_minor>0 THEN t.amount_base_minor END),0) AS s_in,"
        " MAX(COALESCE(t.mcc,0)) AS mcc"
        " FROM tx t JOIN accounts a ON a.id = t.account_id"
        f" WHERE t.is_internal = 0 AND a.is_own = 1 AND t.merchant_id IS NULL{where}"
        " GROUP BY 1 HAVING cp <> '' ORDER BY ABS(s_out) DESC", params).fetchall()

    out = []
    for r in rows:
        cp = r["cp"]
        n = norm_text(cp)
        if not n or n in known["name"]:
            continue
        toks = set(n.split())
        mcc = int(r["mcc"] or 0)
        p2p = mcc in P2P_MCC or mcc == 0
        raw = r["raw"] or cp
        jar = _JAR_TITLE.search(raw) if _JAR_OUTFLOW.search(raw) else None
        reason = why = None
        confirm = f'transfers --own-add name "{cp}"'
        if name_toks and toks & name_toks:
            reason, why = "name_match", "збігається з іменем клієнта"
        elif jar:
            title = jar.group(1).strip()
            reason = "own_jar"
            why = (f"гроші з банки «{title}» — вивести їх може лише власник. Якщо банку "
                   f"наповнював сам — це переказ собі; якщо збирав донати — це надходження")
            confirm = f'transfers --own-add keyword "{title}"'
        elif "депозит" in raw.lower():
            reason, why = "deposit", "рух між карткою і депозитом, який книга не бачить"
            confirm = f'transfers --own-add keyword "{cp}"'
        elif r["n_out"] and r["n_in"] and p2p:
            reason, why = "mirror", "гроші ходять в обидва боки з тією самою назвою"
        elif (p2p and not looks_like_org(n) and int(r["n"]) >= min_count
                and int(r["s_out"]) != 0):
            reason, why = "frequent_p2p", f"{int(r['n'])} переказів без мерчанта"
        if reason is None:
            continue
        out.append({
            "counterparty": cp, "norm": n, "reason": reason, "why": why, "confirm": confirm,
            "count": int(r["n"]), "count_out": int(r["n_out"]), "count_in": int(r["n_in"]),
            "sum_out_base_minor": int(r["s_out"]), "sum_in_base_minor": int(r["s_in"]),
        })
    order = {"name_match": 0, "own_jar": 1, "deposit": 2, "mirror": 3, "frequent_p2p": 4}
    out.sort(key=lambda c: (order[c["reason"]],
                            -max(abs(c["sum_out_base_minor"]), abs(c["sum_in_base_minor"]))))
    return {"from": frm, "to": to, "candidates": out[:limit], "total": len(out),
            "known_own": sum(len(v) for v in known.values()),
            "note": "Кандидати НЕ позначені. Спитай клієнта і на «так» виконай команду з "
                    "поля confirm кожного кандидата."}
