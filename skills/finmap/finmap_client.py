#!/usr/bin/env python3
"""
Finmap API client — personal-finance read + safe category tagging.

Allowed endpoints (read-only + a single pre-authorized write):
  GET   /accounts?withBalances=true     → account balances
  POST  /operations/list                → operations list (POST = filter, NOT a write)
  GET   /categories/income              → income categories
  GET   /categories/expense             → expense categories
  PATCH /operations/expense/{id}        → assign a category (pre-authorized)

FORBIDDEN (hard-blocked in code):
  POST/DELETE /operations/income|expense|transfer — creating/deleting operations
  any other write besides the category PATCH

Per-client setup (see SETUP.md):
  - API key: env FINMAP_API_KEY  (or ~/.claude/channels/telegram/.env → FINMAP_API_KEY)
  - Auto-categorization rules are PER CLIENT: drop them in
    ~/.config/finmap/category_rules.json  (template ships with NONE).
Docs: https://api.finmap.online/
"""

import argparse
import json
import os
import re
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_URL = "https://api.finmap.online/v2.2"

_ALLOWED_CALLS = {
    ("GET",  "/accounts"),
    ("POST", "/operations/list"),
    ("GET",  "/categories/income"),
    ("GET",  "/categories/expense"),
}

# ── Auto-categorization rules — PER CLIENT, NOT shipped with the template ──────
# These map a keyword in an operation's text to a Finmap categoryId. They are
# specific to one person's accounts/categories, so the template ships EMPTY.
# Populate them per client in ~/.config/finmap/category_rules.json, e.g.:
#   [
#     {"keywords": ["VARUS", "NOVUS"], "categoryId": "<id>", "name": "Groceries"},
#     {"keywords": ["Uklon", "Bolt"],  "categoryId": "<id>", "name": "Taxi"}
#   ]
# Get the categoryId values from `finmap_client.py categories` once connected.
RULES_FILE = Path.home() / ".config" / "finmap" / "category_rules.json"

# Patterns to skip (never auto-categorize) — generic, safe defaults.
_SKIP_PATTERNS = [
    re.compile(r"\d{6}\*+\d*"),            # masked card numbers e.g. 414949****
    re.compile(r"На свою картку", re.I),
    re.compile(r"Переказ на картку", re.I),
    re.compile(r"На картку", re.I),
    re.compile(r"own card", re.I),
    re.compile(r"transfer", re.I),
]


def load_category_rules() -> list:
    """Load per-client rules from ~/.config/finmap/category_rules.json (or [])."""
    if not RULES_FILE.exists():
        return []
    try:
        raw = json.loads(RULES_FILE.read_text())
    except Exception as e:
        print(f"WARN: cannot read {RULES_FILE}: {e}", file=sys.stderr)
        return []
    rules = []
    for r in raw:
        kws = r.get("keywords") or []
        cid = r.get("categoryId") or r.get("cat_id") or ""
        name = r.get("name") or cid
        if kws and cid:
            rules.append((kws, cid, name))
    return rules


def load_key() -> str:
    key = os.environ.get("FINMAP_API_KEY")
    if key:
        return key.strip()
    env_path = Path.home() / ".claude/channels/telegram/.env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line.startswith("FINMAP_API_KEY="):
                key = line.split("=", 1)[1].strip()
                if key:
                    return key
    print(
        "ERROR: FINMAP_API_KEY not set. The client must provide their Finmap API "
        "key (env FINMAP_API_KEY or ~/.claude/channels/telegram/.env). See SETUP.md.",
        file=sys.stderr,
    )
    sys.exit(1)


def api_request(method: str, path: str, key: str, body: dict | None = None) -> dict | list:
    base_path = path.split("?")[0]
    method_upper = method.upper()

    allowed = (method_upper, base_path) in _ALLOWED_CALLS
    if not allowed and method_upper == "PATCH":
        allowed = base_path.startswith("/operations/expense/")
    if not allowed:
        raise RuntimeError(
            f"FORBIDDEN: {method} {path} — only read-only calls + category PATCH are allowed."
        )

    url = BASE_URL + path
    data = json.dumps(body).encode() if body else None
    # Rate limit: 10 req / 5 s, 120 / min. A month = several pages → on 429 wait `retryAfter` and retry.
    for attempt in range(6):
        req = urllib.request.Request(url, data=data, method=method_upper)
        req.add_header("apiKey", key)
        req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                raw = resp.read()
                return json.loads(raw) if raw.strip() else {}
        except urllib.error.HTTPError as e:
            body_text = e.read().decode()
            if e.code == 429 and attempt < 5:
                try:
                    wait = float(json.loads(body_text).get("retryAfter") or 5)
                except Exception:
                    wait = 5.0
                time.sleep(min(wait, 60) + 0.5)
                continue
            print(f"ERROR {e.code}: {body_text}", file=sys.stderr)
            sys.exit(1)


_PAGE_SIZE = 100      # API max (limit > 100 → 400); we always page through to `total`
_MAX_PAGES = 200


def _local_tz():
    """Owner's zone: AGENT_TIMEZONE (env or ~/.env) → TZ → process-local. Boxes run in UTC."""
    import os
    from zoneinfo import ZoneInfo
    name = os.environ.get("AGENT_TIMEZONE") or ""
    if not name:
        for env_path in (Path.home() / ".env", Path.home() / ".claude/channels/telegram/.env"):
            try:
                for line in env_path.read_text().splitlines():
                    if line.strip().startswith("AGENT_TIMEZONE="):
                        name = line.split("=", 1)[1].strip().strip('"\'')
                        break
            except OSError:
                pass
            if name:
                break
    name = name or os.environ.get("TZ", "")
    try:
        return ZoneInfo(name) if name else datetime.now().astimezone().tzinfo
    except Exception:
        return datetime.now().astimezone().tzinfo


def _period(days: int, from_date: str | None, to_date: str | None) -> tuple[datetime, datetime]:
    """[start, end] in the owner's TZ: --from is 00:00, --to is 23:59:59.999 of that day."""
    tz = _local_tz()
    now = datetime.now(tz)
    start = datetime.strptime(from_date, "%Y-%m-%d").replace(tzinfo=tz) if from_date \
        else (now - timedelta(days=days)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = datetime.strptime(to_date, "%Y-%m-%d").replace(tzinfo=tz) + timedelta(days=1, milliseconds=-1) \
        if to_date else now
    return start, end


def _op_ms(op: dict) -> int | None:
    raw = op.get("date")
    if isinstance(raw, (int, float)):
        return int(raw)
    try:
        return int(datetime.fromisoformat(str(raw).replace("Z", "+00:00")).timestamp() * 1000)
    except Exception:
        return None


def list_operations(key: str, date_from: datetime, date_to: datetime) -> list:
    """All operations in [date_from, date_to], every page.

    API v2.2 filters by `startDate`/`endDate` (epoch ms) and pages with `limit`/`offset`
    (default limit 100). Unknown fields are silently ignored: the old `dateFrom`/`dateTo`
    returned the same latest 100 operations for ANY period.
    """
    start_ms = int(date_from.timestamp() * 1000)
    end_ms = int(date_to.timestamp() * 1000)
    ops: list = []
    offset = 0
    known_total = None
    empty_retries = 0
    for _ in range(_MAX_PAGES):
        if offset:
            time.sleep(0.6)  # stay under 10 req / 5 s
        result = api_request("POST", "/operations/list", key, {
            "startDate": start_ms, "endDate": end_ms,
            "limit": _PAGE_SIZE, "offset": offset,
        })
        batch = result if isinstance(result, list) \
            else result.get("list", result.get("data", result.get("operations", [])))
        total = result.get("total") if isinstance(result, dict) else None
        # Under burst load the API answers {"list": [], "total": 0} instead of 429 — not the end of data.
        if not batch and known_total and offset < known_total and empty_retries < 4:
            empty_retries += 1
            time.sleep(5)
            continue
        if total:
            known_total = total
        ops.extend(batch)
        offset += len(batch)
        if not batch or (offset >= total if isinstance(total, int) and total else len(batch) < _PAGE_SIZE):
            break
    if known_total and len(ops) < known_total:
        # Fail loud: partial data must never become a report's totals.
        print(f"ERROR: incomplete data — got {len(ops)} of {known_total} operations "
              f"(Finmap throttled). Retry in a minute.", file=sys.stderr)
        sys.exit(2)
    # Guard: if the API ever ignores the filter again, never report foreign dates as this period.
    inside = [o for o in ops if (_op_ms(o) is None) or start_ms <= _op_ms(o) <= end_ms]
    if len(inside) != len(ops):
        print(f"WARN: API returned {len(ops) - len(inside)} operations outside the period — dropped", file=sys.stderr)
    return inside


def format_amount(amount: float, currency: str = "UAH") -> str:
    symbols = {"UAH": "₴", "USD": "$", "EUR": "€", "PLN": "zł"}
    sym = symbols.get(currency, currency)
    sign = "+" if amount > 0 else ""
    return f"{sign}{amount:,.2f} {sym}"


def cmd_balance(key: str):
    result = api_request("GET", "/accounts?withBalances=true", key)
    accounts = result if isinstance(result, list) else result.get("data", [])

    print("Account balances:")
    print()
    total_uah = 0.0
    for acc in accounts:
        name = acc.get("label") or acc.get("name", "—")
        balance = float(acc.get("balance", 0))
        currency = acc.get("currencyId") or acc.get("currency", "UAH")
        bank = acc.get("bankName", "")
        label = f"{name}" + (f" ({bank})" if bank else "")
        print(f"  {label:<35} {format_amount(balance, currency)}")
        if currency == "UAH":
            total_uah += balance
    print()
    print(f"  Total (UAH): {format_amount(total_uah)}")


def cmd_operations(key: str, days: int, from_date: str | None, to_date: str | None,
                   category: str | None):
    date_from, date_to = _period(days, from_date, to_date)
    ops = list_operations(key, date_from, date_to)
    if category:
        needle = category.lower()
        ops = [o for o in ops if needle in _get_cat_name(o).lower()]

    if not ops:
        print("No operations for this period.")
        return

    print(f"Operations: {date_from.strftime('%Y-%m-%d')} → {date_to.strftime('%Y-%m-%d')}  ({len(ops)})")
    print()

    total_in = 0.0
    total_out = 0.0
    total_transfer = 0.0
    by_cat: dict[str, float] = {}

    for op in ops:
        # Totals in the company currency (UAH): `sum` is in the operation's own currency (EUR, USD…).
        amount = float(op.get("companyCurrencySum") if op.get("companyCurrencySum") is not None
                       else op.get("sum", op.get("amount", 0)))
        op_type = op.get("type", "")
        cat_name = _get_cat_name(op)
        if op_type == "transfer":
            total_transfer += abs(amount)
            continue
        is_expense = op_type == "expense" or amount < 0
        if is_expense:
            total_out += abs(amount)
            by_cat[cat_name] = by_cat.get(cat_name, 0) + abs(amount)
        else:
            total_in += abs(amount)

    print(f"Income:    {format_amount(total_in)}")
    print(f"Expenses:  {format_amount(total_out)}")
    print(f"Net:       {format_amount(total_in - total_out)}")
    if total_transfer:
        print(f"Transfers between accounts (not in totals): {format_amount(total_transfer)}")
    print()

    if by_cat:
        print("── Expenses by category ──")
        for cat_name, amt in sorted(by_cat.items(), key=lambda x: x[1], reverse=True):
            bar = "█" * min(int(amt / total_out * 20), 20) if total_out else ""
            print(f"  {cat_name:<28} {format_amount(amt):>15}  {bar}")
        print()

    print("── Operations ──")
    for op in ops:
        amount = float(op.get("sum", op.get("amount", 0)))
        currency = op.get("currencyId") or op.get("currency", "UAH")
        raw_date = op.get("date") or op.get("dateOfPayment") or op.get("createdAt", "")
        if isinstance(raw_date, (int, float)):
            import datetime as _dt
            date = _dt.datetime.fromtimestamp(raw_date / 1000, tz=_local_tz()).strftime("%Y-%m-%d")
        else:
            date = str(raw_date)[:10]
        desc = op.get("comment") or op.get("description", "")
        if not desc:
            cp = op.get("counterparty", {})
            desc = cp.get("name", "—") if isinstance(cp, dict) else str(cp)
        desc = str(desc or "—")[:40]
        cat_name = _get_cat_name(op)
        op_type = op.get("type", "")
        signed_amount = -abs(amount) if op_type == "expense" else abs(amount)
        print(f"  {date}  {format_amount(signed_amount, currency):>16}  {desc:<40}  [{cat_name}]")


def cmd_categories(key: str):
    income = api_request("GET", "/categories/income", key)
    expense = api_request("GET", "/categories/expense", key)

    inc_list = income if isinstance(income, list) else income.get("data", [])
    exp_list = expense if isinstance(expense, list) else expense.get("data", [])

    print("Income categories:")
    for c in inc_list:
        print(f"  + {c.get('name', '—')}   id={c.get('_id') or c.get('id', '')}")
    print()
    print("Expense categories:")
    for c in exp_list:
        print(f"  - {c.get('name', '—')}   id={c.get('_id') or c.get('id', '')}")


def _get_cat_name(op: dict) -> str:
    cat_name = op.get("categoryName") or ""
    if not cat_name or cat_name == "empty":
        cat = op.get("category", {})
        cat_name = (cat.get("name") if isinstance(cat, dict) else "") or "uncategorized"
    return cat_name


def _get_op_text(op: dict) -> str:
    parts = []
    for field in ("comment", "description"):
        v = op.get(field, "")
        if v:
            parts.append(str(v))
    cp = op.get("counterparty", {})
    if isinstance(cp, dict) and cp.get("name"):
        parts.append(cp["name"])
    elif isinstance(cp, str) and cp:
        parts.append(cp)
    return " ".join(parts)


def _is_uncategorized(op: dict) -> bool:
    cat_name = op.get("categoryName") or ""
    if cat_name and cat_name != "empty":
        return False
    cat = op.get("category", {})
    if isinstance(cat, dict):
        cid = cat.get("_id") or cat.get("id") or ""
        return not cid
    return True


def _match_rule(text: str, amount: float, rules: list) -> tuple[str, str] | None:
    upper = text.upper()
    for keywords, cat_id, cat_name in rules:
        for kw in keywords:
            if kw.upper() in upper:
                return cat_id, cat_name
    return None


def _should_skip(text: str) -> bool:
    for pat in _SKIP_PATTERNS:
        if pat.search(text):
            return True
    return False


def cmd_auto_categorize(key: str, days: int, from_date: str | None, to_date: str | None,
                        dry_run: bool = False):
    rules = load_category_rules()
    if not rules:
        print(
            "No category rules configured. Auto-categorization needs per-client rules in\n"
            f"  {RULES_FILE}\n"
            "Run `categories` to list this account's categoryId values, then build the rules.\n"
            "(Read-only commands balance / operations / categories work without rules.)",
            file=sys.stderr,
        )

    date_from, date_to = _period(days, from_date, to_date)
    ops = list_operations(key, date_from, date_to)

    expenses = [o for o in ops if o.get("type") == "expense"]
    uncategorized = [o for o in expenses if _is_uncategorized(o)]

    print(f"Period: {date_from.strftime('%Y-%m-%d')} → {date_to.strftime('%Y-%m-%d')}")
    print(f"Expenses: {len(expenses)}, uncategorized: {len(uncategorized)}")
    if dry_run:
        print("(dry-run: no PATCH performed)")
    print()

    patched = 0
    skipped = 0
    no_match = 0

    for op in uncategorized:
        op_id = op.get("_id") or op.get("id", "")
        amount = float(op.get("sum", op.get("amount", 0)))
        text = _get_op_text(op)
        raw_date = op.get("date") or op.get("dateOfPayment") or op.get("createdAt", "")
        if isinstance(raw_date, (int, float)):
            import datetime as _dt
            date_str = _dt.datetime.fromtimestamp(raw_date / 1000, tz=_local_tz()).strftime("%Y-%m-%d")
        else:
            date_str = str(raw_date)[:10]

        if _should_skip(text):
            print(f"  SKIP  {date_str}  {text[:40]}")
            skipped += 1
            continue

        match = _match_rule(text, amount, rules)
        if not match:
            print(f"  ???   {date_str}  {text[:40]}  [{format_amount(-amount)}]")
            no_match += 1
            continue

        cat_id, cat_name = match
        if dry_run:
            print(f"  DRY   {date_str}  {text[:40]}  → [{cat_name}]")
        else:
            api_request("PATCH", f"/operations/expense/{op_id}", key, {"categoryId": cat_id})
            print(f"  ✓     {date_str}  {text[:40]}  → [{cat_name}]")
            patched += 1

    print()
    print(f"Result: {patched} tagged, {skipped} skipped (transfers), {no_match} no rule")


def main():
    parser = argparse.ArgumentParser(description="Finmap API client (read + safe category tagging)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("balance", help="All account balances")

    ops = sub.add_parser("operations", help="Operations list + by-category summary")
    ops.add_argument("--days", type=int, default=30, help="Days back (default: 30)")
    ops.add_argument("--from", dest="from_date", help="YYYY-MM-DD")
    ops.add_argument("--to",   dest="to_date",   help="YYYY-MM-DD")
    ops.add_argument("--category", help="Filter by category")

    sub.add_parser("categories", help="List income + expense categories (with ids)")

    cat_cmd = sub.add_parser("categorize", help="Auto-tag expenses using per-client rules")
    cat_cmd.add_argument("--days", type=int, default=30, help="Days back (default: 30)")
    cat_cmd.add_argument("--from", dest="from_date", help="YYYY-MM-DD")
    cat_cmd.add_argument("--to",   dest="to_date",   help="YYYY-MM-DD")
    cat_cmd.add_argument("--dry-run", action="store_true", help="Show planned tags without writing")

    args = parser.parse_args()
    key = load_key()

    if args.cmd == "balance":
        cmd_balance(key)
    elif args.cmd == "operations":
        cmd_operations(key, args.days, args.from_date, args.to_date, args.category)
    elif args.cmd == "categories":
        cmd_categories(key)
    elif args.cmd == "categorize":
        cmd_auto_categorize(key, args.days, args.from_date, args.to_date, args.dry_run)


if __name__ == "__main__":
    main()
