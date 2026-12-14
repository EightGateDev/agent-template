#!/usr/bin/env python3
"""
Monobank personal API client — read-only balances + statement.

Official Monobank Personal API (https://api.monobank.ua/) — the client connects
their OWN personal token (X-Token). Read-only by nature: the personal API exposes
no write endpoints, so this skill can NEVER move money.

Built on the official endpoints and the stdlib `urllib` so the skill needs NO third-party package — it runs
on whatever python the agent invokes (no dependency on the per-agent .venv).

Endpoints used:
  GET /personal/client-info                     → accounts (id, balance, type, maskedPan) + jars
  GET /personal/statement/{account}/{from}[/{to}]  → transactions for one account

Hard limits (Monobank — enforced server-side):
  - 1 request / 60 s per endpoint  → responses are cached on disk for 60 s
  - statement window ≤ 31 days + 1 hour, ≤ 500 txns per call

Exactly 500 rows means TRUNCATED, not complete, and the truncation is invisible: no
error, no flag. The docs say so verbatim — «Якщо кількість транзакцій = 500, потрібно
зробити ще один запит, зменшивши час `to` до часу останнього платежу». `statement()`
does one call (that is the deployed CLI behaviour and it stays); `statement_paged()`
walks the whole window, and everything that feeds the ledger goes through it. A lost
transaction in the book is a wrong `turnover --scope fop` — i.e. a wrong tax warning.

Two faces, one module:
  - CLI (deployed on live agents, output unchanged): `balance`, `statement`, and the
    new `sync`.
  - Connector protocol for the ledger's sync worker: `probe()`, `accounts()`,
    `transactions(frm, to, account_id=None)` — the same three verbs every connector
    exposes, so `sync_worker.py` knows nothing bank-specific.

Token (the client's OWN, view-only): env MONOBANK_TOKEN,
or ~/.claude/channels/telegram/.env → MONOBANK_TOKEN=... (see SETUP.md).
A household with two Monobank owners (e.g. the client and the spouse) adds a second
token as MONOBANK_TOKEN_<NAME> (MONOBANK_TOKEN_WIFE=...): `sync` reads the accounts of
EVERY token into the one book, each account through its own token.
Amounts are in kopiykas (minor units); currencyCode 980 = UAH (ISO-4217).
Money stays INTEGER minor units end to end — the only division here is for printing.
"""

import argparse
import hashlib
import json
import os
import sys
import time
import urllib.request
import urllib.error
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _force_utf8() -> None:
    """Every user-facing string here is Ukrainian and `--json` is emitted with
    ensure_ascii=False. Under a systemd timer LANG is usually unset, stdout comes up as
    ASCII and the FIRST print kills the sync run with UnicodeEncodeError. Streams that
    are already UTF-8 (an agent shell, pytest's capture) are left untouched.
    """
    for stream in (sys.stdout, sys.stderr):
        if "utf" not in (getattr(stream, "encoding", "") or "utf-8").lower():
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:                                # noqa: BLE001
                pass


_force_utf8()

BASE_URL = "https://api.monobank.ua/personal"
CACHE_DIR = Path.home() / ".config" / "monobank" / "cache"
CACHE_TTL = 60  # seconds — matches Monobank's 1-request/60s rate limit

_CURRENCY = {980: "₴", 840: "$", 978: "€", 826: "£", 985: "zł"}
_ACCOUNT_TYPE = {
    "black": "Чорна", "white": "Біла", "platinum": "Platinum", "iron": "Iron",
    "yellow": "Жовта", "fop": "ФОП", "eAid": "єПідтримка",
}

# numeric ISO-4217 → alpha. Deliberately separate from _CURRENCY (which maps to a
# SYMBOL and is what fmt_amount prints) — repurposing that one would change the CLI's
# output for every deployed agent. The codes here are exactly the fiat currencies the
# ledger seeds into `currencies`, so an account mapped through this table can never
# fail the ledger's foreign key.
_CCY_ALPHA = {980: "UAH", 840: "USD", 978: "EUR", 826: "GBP", 985: "PLN",
              756: "CHF", 203: "CZK", 392: "JPY"}

MAX_WINDOW_SEC = 2_682_000   # 31 days + 1 hour, per the Monobank docs (NOT 31*86400)
PAGE = 500                   # max items per response, newest-first
MAX_PAGES = 64               # 32 000 txns for one account — a runaway walk, not a client


class MonobankError(RuntimeError):
    """A named failure the caller can branch on instead of catching SystemExit.

    The CLI is deployed: it must keep printing the same line to stderr and exiting with
    the same code. So the failure is RAISED here and turned back into that exact
    print+exit in main() — while probe()/sync get a message they can actually show the
    client («твій токен monobank протух») instead of a swallowed SystemExit.
    """

    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    @property
    def exit_code(self) -> int:
        return int(self.extra.get("exit_code", 1))


def load_token() -> str:
    """Client's own Monobank token: env first, then the agent's telegram .env."""
    token = os.environ.get("MONOBANK_TOKEN")
    if token:
        return token.strip()
    env_path = Path.home() / ".claude/channels/telegram/.env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line.startswith("MONOBANK_TOKEN="):
                token = line.split("=", 1)[1].strip()
                if token:
                    return token
    raise MonobankError(
        "NO_TOKEN",
        "ERROR: MONOBANK_TOKEN not set. The client must provide their OWN Monobank "
        "personal token (env MONOBANK_TOKEN or ~/.claude/channels/telegram/.env). "
        "See SETUP.md — they get it at https://api.monobank.ua/.",
        exit_code=1,
    )


def extra_tokens() -> list[str]:
    """Every additional token, MONOBANK_TOKEN_<NAME>, in name order; env wins per name.

    One Monobank token sees one person's accounts. A household with two owners connects two
    tokens — MONOBANK_TOKEN and MONOBANK_TOKEN_WIFE — and a connector that read only the
    first would freeze the second owner's accounts while the agent kept quoting their
    stale balance as current. An extra token that fails never blocks the primary — see
    accounts().
    """
    found: dict[str, str] = {}
    env_path = Path.home() / ".claude/channels/telegram/.env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            k, _, v = line.strip().partition("=")
            if k.startswith("MONOBANK_TOKEN_") and v.strip():
                found[k] = v.strip().strip('"').strip("'")
    for k, v in os.environ.items():
        if k.startswith("MONOBANK_TOKEN_") and v.strip():
            found[k] = v.strip()
    try:
        primary = load_token()
    except MonobankError:
        primary = None
    out: list[str] = []
    for k in sorted(found):
        if found[k] != primary and found[k] not in out:
            out.append(found[k])
    return out


# account external id → the token that can read its statement. Filled by accounts().
_ACCOUNT_TOKEN: dict[str, str] = {}


def _api_get(path: str, token: str, use_cache: bool = True) -> tuple[dict | list, bool]:
    """GET {BASE_URL}{path} with the X-Token header. Returns (data, from_cache).

    Caches successful responses for CACHE_TTL seconds so the agent can't trip
    Monobank's 1-request/60s limit by calling twice in a row.
    """
    # The token is part of the key: /client-info is the same path for every token, and a
    # second token served from the first one's cache would just see the first's accounts.
    key = hashlib.sha256(token.encode()).hexdigest()[:16] + path
    cache_file = CACHE_DIR / (hashlib.md5(key.encode()).hexdigest() + ".json")
    if use_cache and cache_file.exists() and (time.time() - cache_file.stat().st_mtime) < CACHE_TTL:
        try:
            return json.loads(cache_file.read_text()), True
        except Exception:
            pass  # corrupt cache → fall through to a live fetch

    req = urllib.request.Request(BASE_URL + path, method="GET")
    req.add_header("X-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        if e.code == 429:
            raise MonobankError(
                "RATE_LIMIT",
                "Monobank ліміт: 1 запит / 60 секунд. Зачекай хвилину і спробуй ще раз "
                "(баланс і виписка кешуються на 60с).", exit_code=2) from e
        if e.code == 403:
            raise MonobankError(
                "TOKEN_INVALID",
                "Monobank: токен недійсний або без доступу (403). Попроси клієнта видати "
                "новий персональний токен на https://api.monobank.ua/. Див. SETUP.md.",
                exit_code=2) from e
        raise MonobankError("HTTP_ERROR", f"ERROR {e.code}: {body}",
                            exit_code=1, status=e.code) from e
    except urllib.error.URLError as e:
        # No network / DNS / TLS. Without this the CLI dies in a traceback and probe()
        # cannot tell "monobank is unreachable" from "the client has no token".
        raise MonobankError(
            "NETWORK", f"Monobank: не вдалося звʼязатися з api.monobank.ua ({e.reason}).",
            exit_code=1) from e

    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_file.write_text(json.dumps(data))
    return data, False


def client_info(token: str) -> dict:
    data, _ = _api_get("/client-info", token)
    return data if isinstance(data, dict) else {}


def statement(token: str, account: str, frm: int, to: int | None = None) -> list:
    path = f"/statement/{account}/{int(frm)}" + (f"/{int(to)}" if to else "")
    data, _ = _api_get(path, token)
    return data if isinstance(data, list) else []


def statement_paged(token: str, account: str, frm: int, to: int, sleep: float = 61,
                    max_pages: int = MAX_PAGES) -> list:
    """Full statement for [frm, to], walking backwards per Monobank's documented protocol.

    The docs, verbatim: «Повертає 500 транзакцій з кінця, тобто від часу `to` до `from`.
    Якщо кількість транзакцій = 500, потрібно зробити ще один запит, зменшивши час `to`
    до часу останнього платежу, з відповіді.»

    So exactly 500 rows means TRUNCATED, not complete, and the truncation is invisible:
    no error, no flag. For a printed CLI that is cosmetic; for a ledger backfill it
    permanently loses transactions and produces a wrong `turnover --scope fop` — i.e.
    a wrong tax-limit warning.

    `to` is inclusive at both ends, so the boundary transaction repeats between pages;
    the `seen` set on `id` absorbs it. Each call is a separate hit on the 1-request/60s
    limit, hence the sleep — which is exactly why sync belongs in a systemd timer and
    never inside an agent turn.

    Two termination guards, because "walk until the cursor passes `frm`" is only true
    when the cursor actually moves: 500 rows sharing one timestamp would leave the
    cursor where it was and hammer the API forever. The cursor is therefore forced
    strictly downwards, and the walk is capped at `max_pages` with a loud complaint
    rather than a silent stop.
    """
    seen: set = set()
    out: list = []
    cursor = int(to)
    pages = 0
    while cursor > int(frm):
        rows = statement(token, account, frm, cursor)
        pages += 1
        for r in rows:
            if r.get("id") not in seen:
                seen.add(r.get("id"))
                out.append(r)
        if len(rows) < PAGE:
            break
        oldest = min(int(r.get("time", cursor)) for r in rows)
        cursor = oldest if oldest < cursor else cursor - 1
        if pages >= max_pages:
            print(f"Monobank: зупиняюсь після {pages} сторінок виписки — це вже "
                  f"{len(out)} операцій. Звузь період, інакше частина операцій "
                  f"не потрапить у книгу.", file=sys.stderr)
            break
        if cursor > int(frm) and sleep:
            print(f"(Monobank: ще одна сторінка виписки — чекаю {int(sleep)} с "
                  f"через ліміт 1 запит/60 с…)", file=sys.stderr)
            time.sleep(sleep)
    return out


def fmt_amount(kopecks: int, currency_code: int = 980) -> str:
    sym = _CURRENCY.get(currency_code, str(currency_code))
    sign = "+" if kopecks > 0 else ""
    return f"{sign}{kopecks / 100:,.2f} {sym}"


def _account_label(acc: dict) -> str:
    t = _ACCOUNT_TYPE.get(acc.get("type", ""), acc.get("type", "—"))
    pans = acc.get("maskedPan") or []
    tail = ("•" + pans[0][-4:]) if pans and pans[0] else (acc.get("iban", "")[-4:] or "")
    return f"{t} {tail}".strip()


def cmd_balance(token: str, as_json: bool):
    info = client_info(token)
    accounts = info.get("accounts", [])
    jars = info.get("jars", [])

    if as_json:
        print(json.dumps({"name": info.get("name"), "accounts": accounts, "jars": jars},
                         ensure_ascii=False))
        return

    name = info.get("name", "")
    print(f"Monobank{f' — {name}' if name else ''}")
    print()
    if not accounts:
        print("Немає рахунків (перевір токен).")
        return
    print("Рахунки:")
    for acc in accounts:
        cur = acc.get("currencyCode", 980)
        bal = acc.get("balance", 0)
        credit = acc.get("creditLimit", 0)
        own = bal - credit
        line = f"  {_account_label(acc):<20} {fmt_amount(bal, cur):>16}"
        if credit:
            line += f"   (власні {fmt_amount(own, cur)}, кредит {fmt_amount(credit, cur)})"
        print(line)
        print(f"    id={acc.get('id', '')}")
    if jars:
        print()
        print("Банки (jars):")
        for jar in jars:
            print(f"  {jar.get('title', '—'):<20} {fmt_amount(jar.get('balance', 0), jar.get('currencyCode', 980)):>16}")


def _pick_account(token: str, account: str | None) -> tuple[str, int]:
    """Resolve the account id + its currency. Defaults to the first UAH account."""
    info = client_info(token)
    accounts = info.get("accounts", [])
    if account:
        for acc in accounts:
            if acc.get("id") == account:
                return account, acc.get("currencyCode", 980)
        return account, 980  # unknown id — pass through, let the API validate
    uah = [a for a in accounts if a.get("currencyCode") == 980] or accounts
    if not uah:
        print("Немає рахунків для виписки (перевір токен).", file=sys.stderr)
        sys.exit(1)
    return uah[0].get("id", "0"), 980


def cmd_statement(token: str, days: int, account: str | None, as_json: bool,
                  frm_iso: str | None = None, to_iso: str | None = None):
    """Printed statement. ONE call, exactly as deployed — deliberately not paginated.

    Paging costs 61 s of sleep per extra page (the rate limit is per endpoint), which
    inside an agent turn reads as a hang. So the printed path keeps its single call and
    SAYS SO when it hits the 500-row ceiling instead of quietly printing wrong totals.
    The book is filled by `sync`, which does paginate and runs on a timer.
    """
    acc_id, cur = _pick_account(token, account)
    now = datetime.now(timezone.utc)
    if frm_iso:
        start = _iso_to_epoch(frm_iso)
        end = _iso_to_epoch(to_iso, end=True) if to_iso else int(now.timestamp())
        if end - start > MAX_WINDOW_SEC:
            print("(Monobank віддає максимум 31 добу за раз — обмежую вікно.)",
                  file=sys.stderr)
            start = end - MAX_WINDOW_SEC
        header = f"Виписка ({frm_iso} — {to_iso or 'сьогодні'})"
    else:
        if days > 31:
            print("(Monobank віддає максимум 31 день за раз — обмежую до 31.)", file=sys.stderr)
            days = 31
        start = int((now - timedelta(days=days)).timestamp())
        end = int(now.timestamp())
        header = f"Виписка ({days} дн.)"
    txns = statement(token, acc_id, start, end)
    if len(txns) >= PAGE:
        print(f"⚠ Monobank віддав рівно {PAGE} операцій — це НЕ вся виписка за період. "
              f"Звузь період або зроби `sync`, який добирає решту сторінок у книгу.",
              file=sys.stderr)

    if as_json:
        print(json.dumps({"account": acc_id, "from": start, "to": end, "txns": txns,
                          "truncated": len(txns) >= PAGE}, ensure_ascii=False))
        return

    print(f"{header}, рахунок {acc_id}  ({len(txns)} операцій)")
    print()
    if not txns:
        print("Операцій за період немає.")
        return

    income = sum(t.get("amount", 0) for t in txns if t.get("amount", 0) > 0)
    expense = sum(-t.get("amount", 0) for t in txns if t.get("amount", 0) < 0)
    print(f"Надходження: {fmt_amount(income, cur)}")
    print(f"Витрати:     {fmt_amount(-expense, cur)}")
    print(f"Разом:       {fmt_amount(income - expense, cur)}")
    print()
    print("── Операції ──")
    for t in txns:
        # Local time and the ACCOUNT's currency — both were wrong here, and this is the
        # screen the user reads. The row printed «14:45  -5 403,70 $» for a purchase made
        # at 17:45 that cost 5 403,70 ₴: the timestamp was rendered in UTC, and `amount`
        # (always in the account currency) was labelled with `currencyCode`, which on a
        # statement row names the OPERATION currency. The operation currency is worth showing,
        # as its own column, next to
        # its own amount, never as a label on somebody else's number.
        date = datetime.fromtimestamp(t.get("time", 0), tz=timezone.utc)
        stamp = date.astimezone(_agent_tz()).strftime("%m-%d %H:%M")
        desc = (t.get("description") or "").replace("\n", " ")[:38]
        amt = fmt_amount(t.get("amount", 0), cur)
        op_ccy = t.get("currencyCode")
        op = ""
        if op_ccy is not None and op_ccy != cur and t.get("operationAmount") is not None:
            op = f"  ({fmt_amount(t['operationAmount'], op_ccy)})"
        print(f"  {stamp}  {amt:>16}{op}  {desc}")


# ─────────────────────────── connector protocol ────────────────────────────
# probe() / accounts() / transactions() — the three verbs every connector in the
# finance stack exposes, so the ledger's sync worker knows nothing bank-specific.


def _agent_tz():
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(os.environ.get("AGENT_TIMEZONE") or "UTC")
    except Exception:                                        # noqa: BLE001
        return ZoneInfo("UTC")


def _iso_to_epoch(day: str, end: bool = False) -> int:
    """ISO date → epoch, read in the AGENT's timezone, not UTC.

    The ledger's `booked_on` is a local calendar day, so a window given as local dates
    has to be cut on local midnights. Reading them as UTC would drop the first hours of
    the first day and pull in hours of the day AFTER the window — for Kyiv, three hours
    of transactions filed under a month that was not asked for.
    """
    d = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=_agent_tz())
    return int((d + timedelta(days=1)).timestamp()) - 1 if end else int(d.timestamp())


def _minor(value, default=None):
    """Monobank money fields are already int64 minor units — never rescale them.

    A float here is a bug, not a rounding question: the ledger's CHECK(typeof=...)
    would reject it three layers later with an opaque sqlite error, so it is named
    at the source instead.
    """
    if value is None or isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            raise MonobankError(
                "BAD_AMOUNT",
                f"Monobank повернув дробову суму {value!r} — у книгу пишуться лише цілі "
                f"мінорні одиниці (копійки). Це зміна API, а не округлення.")
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    raise MonobankError("BAD_AMOUNT", f"Monobank повернув суму нечислового типу: {value!r}")


def probe() -> tuple[bool, str]:
    """(reachable, human reason). What lets the agent say «твій токен monobank протух»
    instead of inventing a balance."""
    try:
        info = client_info(load_token())
    except MonobankError as e:
        return False, e.message
    except SystemExit:
        return False, "Monobank: не вдалося звернутись до API (див. лог)."
    except Exception as e:                                   # noqa: BLE001
        return False, f"Monobank: {e}"
    n = len(info.get("accounts", [])) + len(info.get("jars", []))
    if not n:
        return False, "Monobank: токен працює, але рахунків не видно."
    return True, f"Monobank: підключено, {n} рахунк(ів)/банок."


def _ccy_alpha(code, default: str | None = None) -> str | None:
    try:
        return _CCY_ALPHA.get(int(code), default)
    except (TypeError, ValueError):
        return default


def accounts() -> list[dict]:
    """Ledger-shaped account dicts for every card and jar of EVERY token.

    The primary token failing is the whole connector failing (raised, as before). An
    extra token failing is reported on stderr and skipped: its accounts simply keep
    their old `last_synced_at`, the rest of the book still moves.
    """
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    primary = load_token()
    infos = [(primary, client_info(primary))]
    for tok in extra_tokens():
        try:
            infos.append((tok, client_info(tok)))
        except MonobankError as e:
            print(f"Monobank: додатковий токен не відповів — його рахунки не оновлено. "
                  f"{e.message}", file=sys.stderr)

    def _add(raw: dict, ident: str, title: str, scope: str, iban, pan):
        if ident in _ACCOUNT_TOKEN and _ACCOUNT_TOKEN[ident] != token:
            return                              # one account seen by two tokens — once
        _ACCOUNT_TOKEN[ident] = token
        ccy = _ccy_alpha(raw.get("currencyCode", 980))
        if ccy is None:
            # Recording an unknown currency as UAH would silently mislabel real money
            # (and inflate a UAH total); inventing a currencies row would mean guessing
            # its scale. Skip it loudly instead — one visible gap beats a wrong number.
            print(f"Monobank: рахунок {ident} у валюті {raw.get('currencyCode')} "
                  f"книга поки не підтримує — пропускаю.", file=sys.stderr)
            return
        out.append({
            "id": "monobank:" + ident, "source": "monobank", "external_id": ident,
            "owner_scope": scope, "title": title, "currency": ccy,
            "iban": iban or None, "masked_pan": pan or None,
            "balance_minor": _minor(raw.get("balance")), "balance_at": now, "is_own": 1,
        })

    _ACCOUNT_TOKEN.clear()
    for token, info in infos:
        for acc in info.get("accounts", []):
            pans = acc.get("maskedPan") or []
            # `type == "fop"` is the only automatic personal/FOP split we get anywhere.
            _add(acc, acc["id"], _account_label(acc),
                 "fop" if acc.get("type") == "fop" else "personal",
                 acc.get("iban"), pans[0] if pans else None)
        for jar in info.get("jars", []):
            # The statement path takes «Ідентифікатор рахунку або банки», so jars move real
            # money and leaving them out loses it.
            _add(jar, jar["id"], jar.get("title") or "Банка", "personal", None, None)
    return out


def transactions(frm: str, to: str, account_id: str | None = None) -> list[dict]:
    """Ledger-shaped tx rows for [frm, to] (ISO dates). Paginated, so nothing is lost."""
    primary = load_token()
    # Both spellings of the id resolve: the sync worker passes the ledger id
    # ("monobank:acc1"), a human passes what `balance` printed (the raw one). Matching
    # only the first turns a typo-free `sync --account <id from balance>` into a silent
    # zero-row run.
    wanted = [a for a in accounts()
              if account_id in (None, a["id"], a["external_id"])]
    if account_id and not wanted:
        raise MonobankError(
            "NO_SUCH_ACCOUNT",
            f"Monobank: рахунку {account_id} немає серед рахунків цього токена. "
            f"Подивись `balance` — там усі id.")
    start, end = _iso_to_epoch(frm), _iso_to_epoch(to, end=True)
    # Both ends are INCLUSIVE local days, so "31 days back" spans 32 calendar days minus a
    # second — one second over Monobank's limit, and the whole call comes back as
    # `400 Period must be no more than 31 days`. The hourly sync used --days 31 by default
    # and would therefore fail on EVERY run. Clamping here rather than at each caller: this is the only
    # place that knows the real epoch span the API will see.
    if end - start > MAX_WINDOW_SEC:
        start = end - MAX_WINDOW_SEC
    rows: list[dict] = []
    for acc in wanted:
        ccy = acc["currency"]
        token = _ACCOUNT_TOKEN.get(acc["external_id"], primary)
        for t in statement_paged(token, acc["external_id"], start, end):
            at = datetime.fromtimestamp(int(t["time"]), tz=timezone.utc)
            local_day = at.astimezone(_agent_tz()).date().isoformat()
            ext = str(t.get("id"))
            rows.append({
                # Identical to ledgerlib.dedup.dedup_base_api("monobank", acc, ext) —
                # recomputed here so the connector stays importable without the ledger.
                # tests/test_ledger_mapping.py pins the two together.
                "dedup_base": hashlib.sha256(
                    "|".join(("v1", "id", "monobank", acc["id"], ext)).encode()).hexdigest(),
                "dedup_seq": 0, "source": "mono_api", "source_family": "monobank",
                "external_id": ext, "account_id": acc["id"],
                "booked_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "booked_on": local_day,
                # Already int64 minor units — monobank is the one source needing no
                # decimal conversion at all. Never divide except for display.
                # `amount` is ALWAYS in the ACCOUNT currency — that is what labels it.
                "amount_minor": _minor(t.get("amount"), 0),
                "currency": ccy,
                # `currencyCode` on a statement ROW is the OPERATION currency, NOT the
                # account's — the docs read the other way and that misreading corrupts
                # the numbers: a UAH card returned rows with 840/978,
                # the hryvnia `amount` got tagged USD, and the FX step then multiplied
                # 5 403,70 ₴ by 44,77 → a charge worth several times the card's whole month. Live proof it is the operation currency:
                # amount/operationAmount = 5403.70/120.00 = 45.03 ≈ the UAH/USD rate.
                "op_amount_minor": _minor(t.get("operationAmount")),
                "op_currency": _ccy_alpha(t.get("currencyCode")),
                "fx_rate_e8": None, "fx_source": "none",
                "commission_minor": _minor(t.get("commissionRate"), 0),
                "cashback_minor": _minor(t.get("cashbackAmount"), 0),
                "balance_after_minor": _minor(t.get("balance")),
                "counterparty_raw": (t.get("counterName") or t.get("description") or ""),
                "counterparty_iban": t.get("counterIban") or None,
                "counterparty_tax_id": t.get("counterEdrpou") or None,
                "mcc": t.get("mcc"), "comment": t.get("comment"),
                "doc_ref": t.get("invoiceId") or t.get("receiptId"),
                "hold": 1 if t.get("hold") else 0,
            })
    return rows


def cmd_sync(days: int, account: str | None, as_json: bool,
             frm_iso: str | None = None, to_iso: str | None = None):
    """Write accounts + transactions into the ledger.

    The ledger import is LAZY and guarded: this skill is already deployed on a dozen
    agents that have no ledger, and `balance`/`statement` must keep working there.
    A missing ledger is a clear error for `sync` only, never an import-time crash.
    """
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ledger"))
    try:
        from ledgerlib import db as _db, transfers as _tr, writes as _w
    except ImportError:
        print("ERROR: скіл ledger не встановлений — `sync` без нього не працює. "
              "`balance` і `statement` працюють і так.", file=sys.stderr)
        sys.exit(1)
    conn = _db.open_ledger()
    to = datetime.now(_agent_tz()).date()
    frm = to - timedelta(days=min(int(days), 31))
    if frm_iso:
        # A backfill of an older window (an account that was not synced for months).
        # transactions() clamps it to Monobank's 31 days + 1 h, so one call = one month.
        frm = datetime.fromisoformat(frm_iso).date()
        to = datetime.fromisoformat(to_iso).date() if to_iso else frm + timedelta(days=30)
    accs = accounts()
    for acc in accs:
        _w.upsert_account(conn, acc)        # tx.account_id is a FK — accounts go first
    rows = transactions(frm.isoformat(), to.isoformat(), account_id=account)
    res = _w.insert_api_rows(conn, rows)
    _tr.pair_internal(conn, since=frm.isoformat())
    synced_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for acc in accs:
        _w.upsert_account(conn, dict(acc, last_synced_at=synced_at))
    conn.close()
    if as_json:
        print(json.dumps({"source": "monobank", "window": {"from": frm.isoformat(),
                                                           "to": to.isoformat()},
                          "fetched": len(rows), **res}, ensure_ascii=False))
    else:
        print(f"Monobank: {len(rows)} операцій, записано {res['inserted']}, "
              f"оновлено {res['updated']} ({frm} — {to}).")


def main():
    parser = argparse.ArgumentParser(description="Monobank personal API (read-only)")
    parser.add_argument("--json", action="store_true", help="machine-readable output")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("balance", help="Account balances + jars (from client-info)")

    st = sub.add_parser("statement", help="Transactions for one account (<=31 days)")
    st.add_argument("--days", type=int, default=30, help="Days back (default 30, max 31)")
    st.add_argument("--account", help="Account id (default: first UAH account)")
    st.add_argument("--from", dest="frm", help="ISO date (overrides --days)")
    st.add_argument("--to", help="ISO date (default: today)")

    sy = sub.add_parser("sync", help="Pull accounts + transactions into the ledger")
    sy.add_argument("--days", type=int, default=31)
    sy.add_argument("--account", help="Account/jar id (default: every account and jar)")
    sy.add_argument("--from", dest="frm", help="ISO date: backfill an older window (<=31 days)")
    sy.add_argument("--to", help="ISO date (default: --from + 30 days)")

    args = parser.parse_args()
    try:
        if args.cmd == "sync":
            if args.frm:
                cmd_sync(args.days, args.account, args.json, frm_iso=args.frm, to_iso=args.to)
            else:
                cmd_sync(args.days, args.account, args.json)
            return
        token = load_token()
        if args.cmd == "balance":
            cmd_balance(token, args.json)
        elif args.cmd == "statement":
            if args.account:                 # an account of an extra token reads with it
                accounts()
                token = _ACCOUNT_TOKEN.get(args.account, token)
            cmd_statement(token, args.days, args.account, args.json,
                          frm_iso=args.frm, to_iso=args.to)
    except MonobankError as e:
        # Same line on stderr and the same exit code the deployed CLI has always used —
        # the raise exists so probe()/sync can read the reason, not to change the CLI.
        print(e.message, file=sys.stderr)
        sys.exit(e.exit_code)


if __name__ == "__main__":
    main()
