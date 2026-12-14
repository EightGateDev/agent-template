"""Two dedup strategies, because there are two different problems.

A) Sources that carry a transaction id (monobank `id`, PrivatBank REF+REFN, Binance
   trade/deposit/withdraw id, Wise TransferWise ID) dedup by IDENTITY. dedup_seq is
   always 0 and a re-sync is idempotent by construction.

B) File imports with no id dedup by MULTISET RECONCILIATION. A per-row "have I seen
   this hash?" test cannot work here: a re-imported month and two identical coffees
   produce literally the same query result. The answer is to stop asking a boolean
   and ask a COUNT — insert only the surplus of each identical-row group.

The residual risk, stated rather than hidden: if norm_text collapses two genuinely
different merchants that billed the same amount on the same day from the same account,
one row is swallowed. That costs one transaction. The opposite failure — a duplicated
month — inflates turnover, which for a FOP near a tax-group limit is a materially worse
lie. We choose the conservative side and `ledger import` prints `duplicates: N` in the
preview so the client sees the number before confirming.
"""
from __future__ import annotations

import hashlib
import re
from collections import Counter

# Cyrillic ↔ Latin homoglyphs. Ukrainian і U+0456 and Latin i U+0069 are visually
# identical and UA bank exports use them interchangeably — monobank's own CSV header
# reads "Дата i час операції" with a Latin i.
_FOLD = str.maketrans({
    "і": "i", "І": "i", "о": "o", "О": "o", "а": "a", "А": "a", "е": "e", "Е": "e",
    "р": "p", "Р": "p", "с": "c", "С": "c", "х": "x", "Х": "x", "у": "y", "У": "y",
    "к": "k", "К": "k", "м": "m", "М": "m", "т": "t", "Т": "t", "в": "b", "В": "b",
    "н": "h", "Н": "h",
})

_KEY_VERSION = "v1"   # bump + rehash in a migration when norm_text changes


def norm_text(s: str | None) -> str:
    """Fold a bank's free-text field to something two different exports agree on.

    Order matters twice, and both orderings are bugs that look like working code:

    * FOLD BEFORE UPPER. The table maps upper AND lower Cyrillic onto LOWERCASE Latin,
      so upper-then-fold leaves a Latin capital I untouched while folding a Cyrillic І
      to a lowercase i — the two spellings of "Дата i час" would then differ, which is
      the exact case this table exists for.
    * PUNCTUATION BECOMES A SPACE, not nothing. Dropping it glues "KYIV/UA" into
      "KYIVUA", which no other export of the same merchant ever produces, so the
      merchant key stops matching itself across two files.
    """
    s = (s or "").translate(_FOLD).upper()
    s = re.sub(r"[^\w ]+", " ", s, flags=re.UNICODE)
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def merchant_key(counterparty_raw: str) -> str:
    """Normalised merchant identity — the `merchants.key` column."""
    return norm_text(counterparty_raw)


def _sha(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def dedup_base_api(source_family: str, account_id: str, external_id: str) -> str:
    """Identity key. Two genuinely identical payments have different ids and never collide."""
    return _sha(_KEY_VERSION, "id", source_family, account_id, str(external_id))


def dedup_base_file(source_family: str, account_id: str, booked_on: str,
                    amount_minor: int, currency: str, counterparty_raw: str,
                    purpose: str, doc_no: str) -> str:
    """Content key for id-less sources.

    booked_on (the DATE) and never booked_at (the timestamp): the same transaction
    arrives with seconds from an API, minutes from a CSV and date-only from a PDF.
    source_family and never the concrete source: mono_api and mono_csv are one bucket.
    account_id is in the key: the same 500 ₴ on two cards is two transactions.
    """
    return _sha(_KEY_VERSION, "content", source_family, account_id, booked_on,
                str(int(amount_minor)), currency,
                norm_text(counterparty_raw), norm_text(purpose), norm_text(doc_no))


def reconcile(conn, rows: list[dict]) -> tuple[list[dict], int]:
    """Multiset difference: return (rows_to_insert, duplicate_count).

    Re-importing March: want[base] == have[base] for every row → nothing inserted,
    turnover unchanged. Two genuine identical coffees on the same day: want==2,
    have==0 → both inserted with dedup_seq 0 and 1. A March file imported after a
    Jan–Jun file: still want==have per base, because booked_on is IN the base, so
    `have` is inherently scoped to the same day.
    """
    want = Counter(r["dedup_base"] for r in rows)
    have: dict[str, int] = {}
    keys = list(want)
    # Chunked well under SQLITE_MAX_VARIABLE_NUMBER (32766 on 3.32+, but the ledger
    # file also gets copied to dev machines with older builds where it is 999).
    for i in range(0, len(keys), 900):
        chunk = keys[i:i + 900]
        q = ",".join("?" * len(chunk))
        have.update(dict(conn.execute(
            f"SELECT dedup_base, COUNT(*) FROM tx WHERE dedup_base IN ({q}) GROUP BY dedup_base",
            chunk).fetchall()))

    seen: Counter = Counter()
    to_insert: list[dict] = []
    dupes = 0
    for r in rows:
        base = r["dedup_base"]
        seen[base] += 1
        if seen[base] <= have.get(base, 0):
            dupes += 1
            continue
        r["dedup_seq"] = seen[base] - 1     # existing rows own seqs 0 … have-1
        to_insert.append(r)
    return to_insert, dupes
