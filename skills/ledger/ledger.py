#!/usr/bin/env python3
"""Ledger CLI — the ONLY place the finance agent gets a number from.

Pure stdlib, runs on the system python3. Every command prints exactly one JSON
envelope with --json (see ledgerlib/render.py) or a human table without it.

  ledger.py init | status
  ledger.py accounts  [--scope personal|fop|company|all] [--include-inactive]
  ledger.py balance   [--scope ...] [--live] [--as-of YYYY-MM-DD]
  ledger.py tx        --from ... --to ... [filters]
  ledger.py summary   (--period month|quarter|year [--date 2026-03|2026-Q1|2026]
                       | --from ... --to ...) --group category|counterparty|account|month|mcc
  ledger.py cashflow  --months N | --from ... --to ... [--bucket month|week|quarter]
  ledger.py turnover  --year YYYY [--scope fop] [--as-of ...]
  ledger.py categorize --pending [--limit N] | --tx-id N --category NAME
  ledger.py rule      list | add | remove | apply
  ledger.py fx        sync [--from ... --to ...] | backfill | missing [--from ... --to ...]
                      | override set (--currency CCY [--from D] [--to D] | --tx-id N)
                                     --rate R [--note "..."]
                      | override list | override clear --id N
  ledger.py transfers --pair [--since YYYY-MM-DD] | --suggest [--from ... --to ...]
                      | --own-list | --own-add KIND VALUE | --own-remove KIND VALUE
                      | --mark TX_ID [--not-internal]
  ledger.py export    --format csv|json --from ... --to ... [-o PATH]
  ledger.py profile   get KEY | set KEY VALUE | list
  ledger.py goal      set --kind spend_cap|save|income|target --amount N [--period ...]
                      | get | clear
  ledger.py budget    set CATEGORY AMOUNT | list | status [period flags]
  ledger.py cash      add AMOUNT [--direction out|in] [--date D] [--category C] [--comment T]
  ledger.py import    <file> [--profile ...] [--account ...] [--commit]
                      | --commit-batch <id> | --undo-batch <id>

`sync` registers in _build_parser() and dispatches from main() exactly like the commands
below.
"""
from __future__ import annotations

import argparse
import calendar
import csv
import json
import re
import secrets
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from ledgerlib import (db, fx, goals, importer, merchants, money, queries, render,  # noqa: E402
                       transfers, writes)
from ledgerlib.errors import LedgerError  # noqa: E402

# Every user-facing string here is Ukrainian and the envelope is emitted with
# ensure_ascii=False. On a piped stdout Python picks the locale encoding, which on a
# Windows dev box is cp1251 — the first «Книга порожня» would then die with a
# UnicodeEncodeError instead of printing. A utf-8 console, so this is a
# no-op there and a fix everywhere else.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):   # pragma: no cover — replaced stream in tests
        pass


def _today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


# ---------------------------------------------------------------- --period

_ANCHOR_MONTH = re.compile(r"^(\d{4})-(\d{2})$")
_ANCHOR_QUARTER = re.compile(r"^(\d{4})-?Q([1-4])$", re.IGNORECASE)
_ANCHOR_YEAR = re.compile(r"^(\d{4})$")


def _period_bounds(period: str, anchor: str | None, today: str) -> tuple[str, str]:
    """--period month|quarter|year [--date …] → (from, to), full calendar bounds.

    Spec §3.3 asks for `summary --period month|quarter|year`. --date pins WHICH period
    ("2026-03", "2026-Q1", "2026"); without it the period is the one CONTAINING today —
    not the previous one, because «скільки я витратив цього місяця» is the question
    people actually ask on the 12th.

    The bounds are always the FULL calendar period, never "…up to today". A month total
    that means one thing on the 3rd and another on the 30th is exactly the kind of
    number a client cannot reconcile with their bank, and `to` running past today costs
    nothing: BETWEEN on booked_on simply finds no rows there.

    A malformed anchor is an error, never a silent fall back to the current period —
    that would answer confidently about a period nobody asked for.
    """
    y, m = int(today[:4]), int(today[5:7])
    a = str(anchor).strip() if anchor else ""

    if period == "year":
        if a:
            mt = _ANCHOR_YEAR.match(a)
            if not mt:
                raise LedgerError("BAD_ARGS",
                                  f"--period year чекає --date YYYY (напр. 2026), а не «{a}».")
            y = int(mt.group(1))
        return f"{y}-01-01", f"{y}-12-31"

    if period == "quarter":
        q = (m + 2) // 3
        if a:
            mt = _ANCHOR_QUARTER.match(a)
            if not mt:
                raise LedgerError("BAD_ARGS",
                                  f"--period quarter чекає --date YYYY-Qn (напр. 2026-Q1), "
                                  f"а не «{a}».")
            y, q = int(mt.group(1)), int(mt.group(2))
        first, last = 3 * q - 2, 3 * q
        return f"{y}-{first:02d}-01", f"{y}-{last:02d}-{calendar.monthrange(y, last)[1]:02d}"

    if a:
        mt = _ANCHOR_MONTH.match(a)
        if not mt:
            raise LedgerError("BAD_ARGS",
                              f"--period month чекає --date YYYY-MM (напр. 2026-03), "
                              f"а не «{a}».")
        y, m = int(mt.group(1)), int(mt.group(2))
    # calendar.monthrange, not a 28/30/31 table: February 2028 has 29 days and a
    # hand-written table is how a leap year silently loses a day of turnover.
    return f"{y}-{m:02d}-01", f"{y}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"


# ---------------------------------------------------------------- commands

def cmd_init(conn, args) -> dict:
    ver = conn.execute("PRAGMA user_version").fetchone()[0]
    return {"db": str(db.db_path(args.db)), "schema_version": int(ver),
            "currencies": conn.execute("SELECT COUNT(*) FROM currencies").fetchone()[0],
            "categories": conn.execute("SELECT COUNT(*) FROM categories").fetchone()[0]}


def cmd_status(conn, args) -> dict:
    return queries.q_status(conn)


def cmd_accounts(conn, args) -> dict:
    return queries.q_accounts(conn, args.scope, args.include_inactive)


def cmd_balance(conn, args) -> dict:
    live = None
    if args.live:
        live = _live_balances(conn)
    return queries.q_balance(conn, args.scope, live=live, as_of=args.as_of)


def _live_balances(conn) -> dict:
    """Ask each connector for a fresh balance. A connector that fails is simply absent
    from the dict, which q_balance turns into stale:true — never into a made-up figure.

    Connectors are imported lazily: an agent with only monobank connected must not fail
    because the wise skill is not installed.
    """
    out: dict[str, dict] = {}
    skills = Path(__file__).resolve().parents[1]
    for skill, module in (("monobank", "monobank_client"), ("privatbank", "privatbank_client"),
                          ("binance", "binance_client"), ("wise", "wise_client")):
        d = skills / skill
        if not (d / f"{module}.py").exists():
            continue
        sys.path.insert(0, str(d))
        try:
            mod = __import__(module)
            for acc in mod.accounts():
                if acc.get("balance_minor") is not None:
                    out[acc["id"]] = {"balance_minor": acc["balance_minor"],
                                      "balance_at": acc.get("balance_at")}
        # SystemExit is deliberate: monobank_client.load_token() calls sys.exit(1) when
        # the client has not connected a token, and SystemExit is NOT an Exception —
        # without it here, `balance --live` would die instead of degrading to stale.
        except (Exception, SystemExit):
            continue        # stale:true is the honest outcome; see the docstring
    return out


def cmd_tx(conn, args) -> dict:
    return queries.q_tx(
        conn, args.frm, args.to, limit=args.limit, offset=args.offset,
        account=args.account, category=args.category, scope=args.scope,
        merchant=args.merchant, direction=args.direction, min_amount=args.min_amount,
        max_amount=args.max_amount, search=args.search,
        include_internal=not args.exclude_internal)


def _resolve_period(args, default_period: str | None = None) -> tuple[str, str]:
    """(from, to) from either --period[--date] or the --from/--to pair.

    `default_period` lets a command that is meaningless without a window (budget status)
    fall back to the calendar month instead of making the agent spell it out every time.
    """
    if getattr(args, "period", None):
        return _period_bounds(args.period, getattr(args, "anchor", None), _today())
    if getattr(args, "frm", None) and getattr(args, "to", None):
        return args.frm, args.to
    if default_period:
        return _period_bounds(default_period, getattr(args, "anchor", None), _today())
    raise LedgerError("BAD_ARGS",
                      "Вкажи або --period month|quarter|year [--date …], "
                      "або --from і --to разом.")


def cmd_summary(conn, args) -> dict:
    frm, to = _resolve_period(args)
    return queries.q_summary(conn, frm, to, args.group, scope=args.scope,
                             direction=args.direction, top=args.top,
                             include_internal=args.include_internal)


def cmd_cashflow(conn, args) -> dict:
    if args.months:
        end = date.fromisoformat(_today())
        start = (end.replace(day=1) - timedelta(days=31 * (int(args.months) - 1))).replace(day=1)
        frm, to = start.isoformat(), end.isoformat()
    else:
        frm, to = args.frm, args.to
    if not (frm and to):
        raise LedgerError("BAD_ARGS", "Вкажи або --months N, або --from і --to.")
    return queries.q_cashflow(conn, frm, to, args.bucket, args.scope)


def cmd_turnover(conn, args) -> dict:
    return queries.q_turnover(conn, args.year, args.scope, args.as_of)


def cmd_categorize(conn, args) -> dict:
    if args.tx_id:
        if not args.category:
            raise LedgerError("BAD_ARGS", "--tx-id вимагає --category.")
        merchants.set_category(conn, args.tx_id, args.category, args.merchant_key)
        return {"tx_id": args.tx_id, "category": args.category, "category_source": "client"}
    return queries.q_categorize_pending(conn, args.limit)


def cmd_rule(conn, args) -> dict:
    if args.rule_cmd == "list":
        return {"rules": merchants.list_rules(conn)}
    if args.rule_cmd == "add":
        mid = merchants.upsert_rule(
            conn, args.merchant, category=args.category, display_name=args.display_name,
            what_is=args.what_is, ambiguous=args.ambiguous, client_rule=args.client_rule,
            source_urls=args.source_url or None)
        applied = merchants.apply_rules(conn)
        return {"merchant_id": mid, "applied": applied}
    if args.rule_cmd == "remove":
        return {"removed": merchants.remove_rule(conn, args.merchant)}
    return merchants.apply_rules(conn, since=args.since)


def cmd_fx(conn, args) -> dict:
    if args.fx_cmd == "backfill":
        return fx.backfill(conn)
    if args.fx_cmd == "missing":
        return fx.missing(conn, args.frm, args.to)
    if args.fx_cmd == "override":
        if args.ov_cmd == "set":
            if (args.currency is None) == (args.tx_id is None):
                raise LedgerError("BAD_ARGS",
                                  "Вкажи рівно одне: --currency (курс на період) або "
                                  "--tx-id (курс однієї операції).")
            if args.tx_id is not None and (args.frm or args.to):
                raise LedgerError("BAD_ARGS", "--from/--to не поєднуються з --tx-id.")
            return fx.set_override(conn, args.rate, currency=args.currency,
                                   tx_id=args.tx_id, frm=args.frm, to=args.to,
                                   note=args.note)
        if args.ov_cmd == "clear":
            return fx.clear_override(conn, args.id)
        return fx.list_overrides(conn)
    frm = args.frm or conn.execute(
        "SELECT COALESCE(MIN(booked_on), ?) FROM tx", (_today(),)).fetchone()[0]
    return fx.sync_days(conn, frm, args.to or _today())


def cmd_transfers(conn, args) -> dict:
    """Five modes, one command. Default (no flag) stays --pair for older call sites."""
    if args.own_list:
        return {"own": transfers.list_own(conn)}
    if args.own_add:
        kind, value = args.own_add
        out = transfers.add_own(conn, kind, value, note=args.note)
        # Confirming "this is me" is only half the answer — the client expects the
        # history to change too, so re-run detection over the window right away.
        out["applied"] = transfers.pair_internal(conn, since=args.since)
        return out
    if args.own_remove:
        kind, value = args.own_remove
        return {"removed": transfers.remove_own(conn, kind, value),
                "kind": kind, "value": value}
    if args.mark is not None:
        return transfers.mark(conn, args.mark, internal=not args.not_internal)
    if args.suggest:
        return transfers.suggest(conn, frm=args.frm, to=args.to, limit=args.limit)
    return transfers.pair_internal(conn, since=args.since)


def cmd_goal(conn, args) -> dict:
    if args.goal_cmd == "set":
        return goals.set_goal(conn, args.kind, args.amount, period=args.period,
                              note=args.note, deadline=args.deadline)
    if args.goal_cmd == "clear":
        return goals.clear_goal(conn)
    return goals.describe_goal(conn)


def cmd_budget(conn, args) -> dict:
    if args.budget_cmd == "set":
        return goals.set_budget(conn, args.category, args.amount)
    if args.budget_cmd == "status":
        frm, to = _resolve_period(args, default_period="month")
        return goals.status(conn, frm, to, day=args.as_of)
    return goals.list_budget(conn)


_CASH_ACCOUNT_ID = "manual:cash_personal"


def cmd_cash(conn, args) -> dict:
    """Готівка, якої не бачить жоден банк: клієнт диктує її словами, агент записує тут.

    Щовечірнє питання «що було готівкою?» без цього лишалось би у голові моделі.
    Сума розбирається `money.parse_amount`, а не через float — «0,29» × 100 у
    float — це 28.999…, а в цій книзі float не заходить у грошовий шлях узагалі.

    Зняття в банкоматі (−X на картці) і `cash add X --direction in` того ж дня парування
    склеїть у переказ собі — готівка тоді рахується витратою один раз, коли її потратили.
    """
    if args.cash_cmd != "add":
        raise LedgerError("BAD_ARGS", "Єдина підкоманда — cash add.")
    booked_on = args.date or _today()
    try:
        date.fromisoformat(booked_on)
    except ValueError:
        raise LedgerError("BAD_ARGS", f"--date чекає YYYY-MM-DD, а не «{booked_on}».")
    try:
        amount = abs(money.parse_amount(args.amount, 2))
    except ValueError:
        raise LedgerError("BAD_ARGS", f"Не розпізнав суму: «{args.amount}».")
    if amount == 0:
        raise LedgerError("BAD_ARGS", "Сума нульова — записувати нічого.")
    if args.category:
        merchants._check_category(conn, args.category)
    amount_minor = -amount if args.direction == "out" else amount
    writes.upsert_account(conn, {
        "id": _CASH_ACCOUNT_ID, "source": "manual", "external_id": "cash_personal",
        "owner_scope": "personal", "title": "Готівка", "currency": "UAH",
        "is_own": 1, "active": 1,
    })
    external_id = "cash_" + secrets.token_hex(8)
    row = {
        "dedup_base": external_id, "source": "manual", "source_family": "manual",
        "external_id": external_id, "account_id": _CASH_ACCOUNT_ID,
        "booked_at": booked_on + "T12:00:00Z", "booked_on": booked_on,
        "amount_minor": amount_minor, "currency": "UAH",
        "amount_base_minor": amount_minor, "base_currency": "UAH",
        "fx_rate_e8": 100_000_000, "fx_rate_day": booked_on, "fx_source": "same",
        "counterparty_raw": args.comment or "Готівка", "category": args.category,
        "category_source": "client" if args.category else None,
        "comment": args.comment,
    }
    res = writes.insert_api_rows(conn, [row])
    return {"account_id": _CASH_ACCOUNT_ID, "booked_on": booked_on,
            "amount_minor": amount_minor, "amount": money.fmt_amount(amount_minor, 2),
            "category": args.category, **res}


def cmd_export(conn, args) -> dict:
    if args.format == "xlsx":
        # Excel is fin_reports' job. Two writers would be two formats.
        print("ERROR: xlsx-експорт живе у скілі fin_reports, не в ledger. "
              "Використай --format csv і передай файл у fin_reports.", file=sys.stderr)
        sys.exit(2)
    data = queries.q_tx(conn, args.frm, args.to, limit=1_000_000, account=args.account,
                        scope=args.scope)
    out = Path(args.output) if args.output else Path(f"ledger_{args.frm}_{args.to}.{args.format}")
    if args.format == "json":
        out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        cols = ["id", "booked_on", "booked_at", "account_title", "scope", "amount",
                "currency", "amount_base_minor", "direction", "category",
                "counterparty", "counterparty_raw", "comment", "doc_ref",
                "is_internal", "source"]
        with out.open("w", newline="", encoding="utf-8-sig") as f:   # BOM: Excel + Cyrillic
            w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
            w.writeheader()
            for t in data["txns"]:
                w.writerow(t)
    return {"path": str(out), "format": args.format, "count": len(data["txns"])}


def cmd_import(conn, args) -> dict:
    """Preview by default. `--commit` and `--commit-batch` are the only writing paths,
    and both exist so the client's «так» happens BEFORE anything enters the book."""
    if args.commit_batch:
        return importer.commit(conn, args.commit_batch)
    if args.undo_batch:
        return importer.undo(conn, args.undo_batch)
    if not args.file:
        raise LedgerError("BAD_ARGS",
                          "Вкажи файл виписки, або --commit-batch <id>, або --undo-batch <id>.")
    out = importer.preview(conn, args.file, args.profile, args.account, args.scope)
    if args.commit:
        out |= importer.commit(conn, out["batch_id"])
    return out


def cmd_profile(conn, args) -> dict:
    if args.profile_cmd == "set":
        writes.set_profile(conn, args.key, args.value)
        return {"key": args.key, "value": args.value}
    if args.profile_cmd == "get":
        return {"key": args.key, "value": writes.get_profile(conn, args.key)}
    rows = conn.execute("SELECT key, value, updated_at FROM client_profile ORDER BY key").fetchall()
    return {"items": [dict(r) for r in rows]}


# ---------------------------------------------------------------- parser

def _globals_parent() -> argparse.ArgumentParser:
    """--json and --db, accepted BEFORE or AFTER the subcommand.

    argparse hands everything after the subcommand name to the subparser, so a global
    flag declared only on the root parser makes `ledger.py status --json` an exit-2
    "unrecognized arguments" — and that is the order a caller writes by reflex
    (`ledger.py tx --from … --json`). Declaring them on every subparser fixes it.

    default=SUPPRESS is what makes BOTH orders work: a subparser parses into a fresh
    namespace and copies every attribute it holds onto the parent's, so an ordinary
    default=False would overwrite a --json that was passed before the subcommand.
    SUPPRESS leaves the attribute unset when the flag is absent, so nothing is copied.
    """
    g = argparse.ArgumentParser(add_help=False)
    g.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                   help="one JSON envelope instead of a table")
    g.add_argument("--db", default=argparse.SUPPRESS,
                   help="ledger file (default $LEDGER_DB or <AGENT_DIR>/.config/ledger)")
    return g


def _build_parser() -> argparse.ArgumentParser:
    common = _globals_parent()
    p = argparse.ArgumentParser(description="Ledger — the finance agent's book of record")
    # The root declares its OWN --json/--db with ordinary defaults instead of reusing
    # `common`. parents= shares the very same Action objects, and both set_defaults()
    # and a plain default on the root would rewrite .default on the shared action — the
    # subparsers would then stop suppressing and overwrite a flag given before the
    # subcommand with their own default. Two parsers, two sets of actions, no crosstalk.
    p.add_argument("--json", action="store_true", default=False,
                   help="one JSON envelope instead of a table")
    p.add_argument("--db", default=None,
                   help="ledger file (default $LEDGER_DB or <AGENT_DIR>/.config/ledger)")
    _sub = p.add_subparsers(dest="cmd", required=True)

    class sub:                      # noqa: N801 — a shim, not a type
        """add_parser() that always carries the global flags into the subcommand."""

        @staticmethod
        def add_parser(name, **kw):
            kw.setdefault("parents", [common])
            return _sub.add_parser(name, **kw)

    sub.add_parser("init", help="Create/migrate the ledger file")
    sub.add_parser("status", help="What the book holds and when it last synced")

    def scope(sp):
        sp.add_argument("--scope", default="all",
                        choices=["personal", "fop", "company", "all"])

    def period(sp):
        """The two accepted ways to name a window, identical on every command."""
        sp.add_argument("--from", dest="frm")
        sp.add_argument("--to")
        sp.add_argument("--period", choices=["month", "quarter", "year"])
        sp.add_argument("--date", dest="anchor", help="2026-03 | 2026-Q1 | 2026")

    def group(parent, dest):
        """Sub-subcommands (rule/fx/profile) need the global flags too: `rule add
        --merchant X --json` puts them on the innermost parser."""
        gs = parent.add_subparsers(dest=dest, required=True)
        orig = gs.add_parser

        def add_parser(name, **kw):
            kw.setdefault("parents", [common])
            return orig(name, **kw)

        gs.add_parser = add_parser
        return gs

    a = sub.add_parser("accounts", help="Connected accounts")
    scope(a)
    a.add_argument("--include-inactive", action="store_true")

    b = sub.add_parser("balance", help="Balances (ledger, or --live from the banks)")
    scope(b)
    b.add_argument("--live", action="store_true", help="ask the connectors for fresh figures")
    b.add_argument("--as-of", help="balance reconstructed from the book at that date")

    t = sub.add_parser("tx", help="Transactions")
    t.add_argument("--from", dest="frm", required=True)
    t.add_argument("--to", required=True)
    scope(t)
    t.add_argument("--account")
    t.add_argument("--category")
    t.add_argument("--merchant")
    t.add_argument("--direction", choices=["in", "out"])
    t.add_argument("--min-amount", type=int, dest="min_amount")
    t.add_argument("--max-amount", type=int, dest="max_amount")
    t.add_argument("--search")
    t.add_argument("--exclude-internal", action="store_true",
                   help="hide own-account transfers (shown by default)")
    t.add_argument("--limit", type=int, default=200)
    t.add_argument("--offset", type=int, default=0)

    s = sub.add_parser("summary", help="Grouped totals")
    # NOT required=True any more: the spec's form is --period. Either --period or the
    # --from/--to pair; cmd_summary raises BAD_ARGS when neither is given, so the error
    # arrives as an envelope the agent can relay instead of argparse's exit 2.
    s.add_argument("--from", dest="frm")
    s.add_argument("--to")
    s.add_argument("--period", choices=["month", "quarter", "year"],
                   help="calendar period; pin which one with --date")
    s.add_argument("--date", dest="anchor",
                   help="which period: 2026-03 | 2026-Q1 | 2026 (default: the one "
                        "containing today)")
    s.add_argument("--group", required=True,
                   choices=["category", "counterparty", "account", "month", "mcc"])
    scope(s)
    s.add_argument("--direction", choices=["in", "out"])
    s.add_argument("--top", type=int)
    s.add_argument("--include-internal", action="store_true",
                   help="count own-account transfers (excluded by default)")

    c = sub.add_parser("cashflow", help="In/out/net per period")
    c.add_argument("--months", type=int)
    c.add_argument("--from", dest="frm")
    c.add_argument("--to")
    c.add_argument("--bucket", default="month", choices=["month", "week", "quarter"])
    scope(c)

    tu = sub.add_parser("turnover", help="Gross incoming for a year (FOP tax limits)")
    tu.add_argument("--year", type=int, required=True)
    tu.add_argument("--scope", default="fop", choices=["personal", "fop", "company", "all"])
    tu.add_argument("--as-of")

    cat = sub.add_parser("categorize", help="Pending queue, or set one transaction")
    cat.add_argument("--pending", action="store_true")
    cat.add_argument("--limit", type=int, default=50)
    cat.add_argument("--tx-id", type=int, dest="tx_id")
    cat.add_argument("--category")
    cat.add_argument("--merchant-key", dest="merchant_key")

    r = sub.add_parser("rule", help="Merchant rules")
    rs = group(r, "rule_cmd")
    rs.add_parser("list")
    ra = rs.add_parser("add")
    ra.add_argument("--merchant", required=True)
    ra.add_argument("--category")
    ra.add_argument("--display-name", dest="display_name")
    ra.add_argument("--what-is", dest="what_is")
    ra.add_argument("--ambiguous", action="store_true")
    ra.add_argument("--client-rule", dest="client_rule")
    ra.add_argument("--source-url", action="append", dest="source_url")
    rr = rs.add_parser("remove")
    rr.add_argument("--merchant", required=True)
    rap = rs.add_parser("apply")
    rap.add_argument("--since")

    f = sub.add_parser("fx", help="Exchange rates")
    fs = group(f, "fx_cmd")
    fsy = fs.add_parser("sync")
    fsy.add_argument("--from", dest="frm")
    fsy.add_argument("--to")
    fs.add_parser("backfill")
    fmi = fs.add_parser("missing", help="operations with no rate, by currency, and why")
    fmi.add_argument("--from", dest="frm")
    fmi.add_argument("--to")
    fov = fs.add_parser("override", help="the client's own rate, over the NBU")
    fos = group(fov, "ov_cmd")
    fset = fos.add_parser("set")
    fset.add_argument("--rate", required=True, help="base currency per 1 unit, e.g. 45,20")
    fset.add_argument("--currency", help="a standing rate for this currency")
    fset.add_argument("--tx-id", dest="tx_id", type=int, help="the rate of ONE operation")
    fset.add_argument("--from", dest="frm", help="YYYY-MM-DD, default: open")
    fset.add_argument("--to", help="YYYY-MM-DD, default: open")
    fset.add_argument("--note")
    fos.add_parser("list")
    fcl = fos.add_parser("clear")
    fcl.add_argument("--id", type=int, required=True)

    tr = sub.add_parser("transfers", help="Own-account transfers: detect, confirm, correct")
    tr.add_argument("--pair", action="store_true", default=True)
    tr.add_argument("--since")
    tr.add_argument("--suggest", action="store_true",
                    help="counterparties that LOOK like the client themselves (asks, marks nothing)")
    tr.add_argument("--from", dest="frm", help="--suggest window start")
    tr.add_argument("--to", help="--suggest window end")
    tr.add_argument("--limit", type=int, default=25)
    tr.add_argument("--own-add", dest="own_add", nargs=2, metavar=("KIND", "VALUE"),
                    help="KIND = name|iban|pan|keyword; the client confirmed this is them")
    tr.add_argument("--own-remove", dest="own_remove", nargs=2, metavar=("KIND", "VALUE"))
    tr.add_argument("--own-list", dest="own_list", action="store_true")
    tr.add_argument("--note")
    tr.add_argument("--mark", type=int, metavar="TX_ID",
                    help="force ONE transaction internal (or --not-internal to undo)")
    tr.add_argument("--not-internal", dest="not_internal", action="store_true")

    e = sub.add_parser("export", help="Dump transactions")
    e.add_argument("--format", default="csv", choices=["csv", "json", "xlsx"])
    e.add_argument("--from", dest="frm", required=True)
    e.add_argument("--to", required=True)
    e.add_argument("--account")
    scope(e)
    e.add_argument("-o", "--output", dest="output")

    im = sub.add_parser("import", help="Import a bank statement (preview by default)")
    im.add_argument("file", nargs="?")
    im.add_argument("--profile", default="auto",
                    help="auto | privat24 | privat24_business | oschad | sense | "
                         "universal | mono | wise | binance | generic | pdf")
    im.add_argument("--account", help="target account id (default: from the statement)")
    im.add_argument("--scope", choices=["personal", "fop", "company"])
    im.add_argument("--commit", action="store_true", help="preview AND write, non-interactive")
    im.add_argument("--commit-batch", dest="commit_batch", help="write a previewed batch")
    im.add_argument("--undo-batch", dest="undo_batch", help="delete everything a batch wrote")

    gl = sub.add_parser("goal", help="The client's financial goal")
    gs = group(gl, "goal_cmd")
    gset = gs.add_parser("set")
    gset.add_argument("--kind", required=True, choices=list(goals.GOAL_KINDS))
    gset.add_argument("--amount", required=True)
    gset.add_argument("--period", default="month",
                      choices=["month", "quarter", "year", "once"])
    gset.add_argument("--note")
    gset.add_argument("--deadline", help="YYYY-MM-DD; required for --kind target")
    gs.add_parser("get")
    gs.add_parser("clear")

    bd = sub.add_parser("budget", help="Per-category monthly limits and how they are going")
    bs = group(bd, "budget_cmd")
    bset = bs.add_parser("set")
    bset.add_argument("category")
    bset.add_argument("amount", help="0 знімає ліміт")
    bs.add_parser("list")
    bstat = bs.add_parser("status")
    period(bstat)
    bstat.add_argument("--as-of", dest="as_of", help="YYYY-MM-DD (default: сьогодні)")

    ca = sub.add_parser("cash", help="Manual cash entries (no bank sees them)")
    cs = group(ca, "cash_cmd")
    cadd = cs.add_parser("add")
    cadd.add_argument("amount", help="сума, напр. 130 або 130,50")
    cadd.add_argument("--date", help="YYYY-MM-DD (default: сьогодні)")
    cadd.add_argument("--direction", choices=["in", "out"], default="out")
    cadd.add_argument("--category")
    cadd.add_argument("--comment")

    pr = sub.add_parser("profile", help="Client profile key/value store")
    ps = group(pr, "profile_cmd")
    pg = ps.add_parser("get")
    pg.add_argument("key")
    pst = ps.add_parser("set")
    pst.add_argument("key")
    pst.add_argument("value")
    ps.add_parser("list")
    return p


_HANDLERS = {
    "init": cmd_init, "status": cmd_status, "accounts": cmd_accounts, "balance": cmd_balance,
    "tx": cmd_tx, "summary": cmd_summary, "cashflow": cmd_cashflow, "turnover": cmd_turnover,
    "categorize": cmd_categorize, "rule": cmd_rule, "fx": cmd_fx, "transfers": cmd_transfers,
    "export": cmd_export, "profile": cmd_profile, "import": cmd_import,
    "goal": cmd_goal, "budget": cmd_budget, "cash": cmd_cash,
}


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    conn = None
    try:
        conn = db.open_ledger(args.db)
        data = _HANDLERS[args.cmd](conn, args)
        payload = render.envelope_ok(args.cmd, data, base_currency=queries.base_currency(conn))
    except LedgerError as e:
        payload = render.envelope_err(args.cmd, e)
    finally:
        if conn is not None:
            conn.close()
    return render.emit(args.cmd, payload, args.json)


if __name__ == "__main__":
    sys.exit(main())
