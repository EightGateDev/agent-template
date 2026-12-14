#!/usr/bin/env python3
"""PrivatBank AutoClient API v3.0.0 — read-only statements for FOP and company accounts.

⚠ The product spec says "формат обміну — XML". That is wrong and worth stating loudly:
AutoClient v3.0.0 is GET + JSON. The XML API is the DEAD merchant product at
api.privatbank.ua/p24api, a different thing entirely. Anyone who "fixes" this module to
speak XML will be talking to a service the client's key does not even belong to.

⚠ AutoClient never covers a private person's card. PrivatBank deliberately closed that;
for personal accounts the only Ukrainian bank with a direct API is monobank. When the
client asks about their personal Приват card, say so — do not fake it from a business
account.

Endpoints used (all GET, all probed live 2026-07-29 — a fake credential gets
`400 VE014 INVALID_TOKEN` from each, which is how we know the routes exist):
  /api/statements/settings                 — bank day state; call FIRST every cycle
  /api/statements/balance/interim          — balances as of right now (no date window)
  /api/statements/balance      ?acc&startDate&endDate&followId&limit
  /api/statements/transactions ?acc&startDate&endDate&followId&limit

Three things here are silent wrong-number bugs rather than crashes, which is why each
has a test of its own:
  1. The charset in the REQUEST Content-Type decides the RESPONSE charset. Without
     ";charset=utf8" the reply arrives cp1251 and every Ukrainian counterparty name
     lands in the ledger as mojibake — no error anywhere.
  2. Only PR_PR='r' (settled) rows may be ingested. An in-flight row ingested today and
     re-synced as settled tomorrow is the same payment counted twice, i.e. an inflated
     ФОП turnover and a wrong tax warning.
  3. Request dates use DASHES (DD-MM-YYYY), response dates use DOTS (DD.MM.YYYY). Mixing
     them gives either a parse error or a silently empty window.

Money is INTEGER minor units end to end. `SUM` arrives as a decimal STRING and is parsed
with Decimal — float("0.1") has no exact binary form and one lost cent per row is a wrong
turnover by the end of the year.

Credentials (the client's own, view-only): PRIVATBANK_ID + PRIVATBANK_TOKEN in env or
~/.claude/channels/telegram/.env. See SETUP.md — step 6 there restricts the key
bank-side to statements only, which is a stronger guarantee than anything our code
can promise.

Connector protocol shared with the other banks: `probe()`, `accounts()`,
`transactions(frm, to, account_id=None)` — `sync_worker.py` knows nothing bank-specific.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
try:
    from http_err import http_err_detail
except ImportError:                                    # pragma: no cover
    def http_err_detail(e):
        return f"HTTP {getattr(e, 'code', '?')}"

# Every user-facing string here is Ukrainian and `--json` is emitted with
# ensure_ascii=False, so a counterparty name is printed as-is. On a piped stdout Python
# picks the locale encoding — ascii under a bare `LC_ALL=C` cron — and the whole command
# then dies with UnicodeEncodeError instead of printing the statement. On a
# UTF-8 system this is a no-op and a fix everywhere else. Same guard as
# ledger.py.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):   # pragma: no cover — replaced stream in tests
        pass

BASE_URL = "https://acp.privatbank.ua"
PAGE_LIMIT = 100          # doc allows 500 on dated routes and recommends <=100
MAX_PAGES = 500           # hard stop: 500 pages x 100 = 50k rows is a runaway, not a FOP
MIN_GAP_SEC = 1.0         # no documented rate limit; be a good citizen anyway
SETTLED = "r"             # PR_PR: p in-flight · t reversed · r settled · n rejected

# The charset in the REQUEST Content-Type controls the RESPONSE charset. Probed live:
# without ";charset=utf8" the reply arrives as cp1251 and every Ukrainian counterparty
# name becomes mojibake in the ledger.
HEADERS_TEMPLATE = {
    "User-Agent": "finance-agent/1.0",
    "Content-Type": "application/json;charset=utf8",
}

# Minor-unit exponents. AutoClient is a FIAT-only business product (no crypto can ever
# appear here), so the rule is: 2 decimals unless the currency is one of the ISO-4217
# exceptions. Mirrors ledgerlib.money.DEFAULT_SCALE for every code both know — there is
# a test that compares them, because a scale that disagrees with the `currencies` row
# turns every base-currency conversion into a 100x error.
ZERO_DECIMAL = frozenset({"JPY", "KRW", "VND", "CLP", "ISK", "PYG", "RWF", "UGX",
                          "BIF", "DJF", "GNF", "KMF", "VUV", "XAF", "XOF", "XPF"})
THREE_DECIMAL = frozenset({"BHD", "IQD", "JOD", "KWD", "LYD", "OMR", "TND"})

_last_call = 0.0
_DEDUP_FN = None


class PrivatbankError(RuntimeError):
    """A failure the agent relays to the client verbatim.

    `code` is the LEDGER's vocabulary (ledgerlib.errors.ERROR_CODES) and there is a test
    pinning that: the sync worker branches on it — TOKEN_INVALID/AUTH_FAILED are shown
    to the client instead of being retried into silence, everything else is backed off.
    A code outside that set would be nursed as an unknown transient error forever.
    """

    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra


def load_creds() -> tuple[str, str]:
    """(id, token) — env first, then the agent's telegram .env."""
    cid = os.environ.get("PRIVATBANK_ID", "").strip()
    tok = os.environ.get("PRIVATBANK_TOKEN", "").strip()
    if not (cid and tok):
        env_path = Path.home() / ".claude/channels/telegram/.env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line.startswith("PRIVATBANK_ID=") and not cid:
                    cid = line.split("=", 1)[1].strip()
                elif line.startswith("PRIVATBANK_TOKEN=") and not tok:
                    tok = line.split("=", 1)[1].strip()
    if not (cid and tok):
        raise PrivatbankError(
            "TOKEN_INVALID",
            "Немає доступу до ПриватБанку: потрібні PRIVATBANK_ID і PRIVATBANK_TOKEN "
            "з Автоклієнта в Приват24 для бізнесу. Див. skills/privatbank/SETUP.md.")
    return cid, tok


def _pace() -> None:
    global _last_call
    wait = MIN_GAP_SEC - (time.monotonic() - _last_call)
    if wait > 0:
        time.sleep(wait)
    _last_call = time.monotonic()


def _classify(detail: str) -> PrivatbankError:
    """AutoClient answers a bad token with HTTP 400 + VE014, not 401 — branching on the
    status code would classify a dead token as a generic failure and the sync worker
    would then back it off forever instead of telling the client to reissue it."""
    if "INVALID_TOKEN" in detail or "VE014" in detail:
        return PrivatbankError(
            "TOKEN_INVALID",
            "ПриватБанк: токен Автоклієнта недійсний. Попроси клієнта видати новий "
            "у Приват24 для бізнесу (Інтеграція → Отримати токен).")
    return PrivatbankError("AUTH_FAILED", f"ПриватБанк: {detail}")


def _decode(resp, raw: bytes) -> str:
    """Decode with the charset the bank actually declared.

    We pin utf8 in the request and the bank honours it, but if it ever stops honouring
    it the failure is mojibake in the client's ledger rather than an exception — so
    trust the response header when it says something and fall back to utf-8.
    """
    charset = None
    headers = getattr(resp, "headers", None)
    if headers is not None:
        try:
            charset = headers.get_content_charset()
        except Exception:                                   # noqa: BLE001
            charset = None
    try:
        return raw.decode(charset or "utf-8", errors="replace")
    except LookupError:                                     # unknown codec name
        return raw.decode("utf-8", errors="replace")


def _get(path: str, params: dict | None = None) -> dict:
    """One GET against AutoClient. The ONLY HTTP verb in this module."""
    cid, token = load_creds()
    query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v not in (None, "")})
    url = f"{BASE_URL}{path}" + (f"?{query}" if query else "")
    req = urllib.request.Request(url, method="GET")
    for k, v in HEADERS_TEMPLATE.items():
        req.add_header(k, v)
    req.add_header("token", token)
    # `id` is a HEADER. As a query param it means "a client inside a ПП group" and the
    # doc is explicit: «у разі передання ID не в режимі групи також буде повернуто
    # помилку 400». Group accounts are out of scope for v1.
    req.add_header("id", cid)
    _pace()
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = _decode(resp, resp.read())
    except urllib.error.HTTPError as e:
        if getattr(e, "code", None) == 429:
            raise PrivatbankError(
                "RATE_LIMIT",
                "ПриватБанк просить зачекати (429). Спробую пізніше.") from e
        raise _classify(http_err_detail(e)) from e
    except urllib.error.URLError as e:
        raise PrivatbankError("NETWORK", f"ПриватБанк недоступний: {e}") from e
    try:
        data = json.loads(body, parse_float=Decimal)
    except ValueError as e:
        raise PrivatbankError(
            "PARSE_FAILED",
            "ПриватБанк відповів не JSON — можливо, змінився маршрут або в дорозі "
            "проксі.") from e
    if isinstance(data, dict) and data.get("status") == "ERROR":
        err = _classify(str(data.get("message") or data.get("code") or ""))
        err.extra["request_id"] = data.get("requestId")
        raise err
    return data


def parse_pb_datetime(text: str) -> datetime:
    """Response dates are 'DD.MM.YYYY HH:MM:SS' with DOTS. Requests take DASHES."""
    text = (text or "").strip()
    for fmt in ("%d.%m.%Y %H:%M:%S", "%d.%m.%Y %H:%M", "%d.%m.%Y"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    raise PrivatbankError("PARSE_FAILED", f"ПриватБанк повернув незрозумілу дату: {text!r}")


def _req_date(iso_day: str) -> str:
    """ISO 'YYYY-MM-DD' → the API's 'DD-MM-YYYY'."""
    d = datetime.strptime(iso_day, "%Y-%m-%d")
    return d.strftime("%d-%m-%Y")


def scale_of(currency: str) -> int:
    """Minor-unit exponent for a currency AutoClient can hold."""
    code = (currency or "").strip().upper()
    if code in ZERO_DECIMAL:
        return 0
    if code in THREE_DECIMAL:
        return 3
    return 2


def to_minor(value, currency: str) -> int:
    """Bank decimal STRING → signed minor units. Decimal only, float never.

    ROUND_HALF_UP and not int(): int() truncates, so a bank that ever returns '0.005'
    would silently become 0 kopiyok instead of 1.
    """
    scale = scale_of(currency)
    s = str("0" if value in (None, "") else value).strip()
    s = s.replace(" ", "").replace(" ", "").replace(" ", "")
    if "," in s and "." in s:            # the LAST separator is the decimal point
        s = s.replace(",", "") if s.rindex(".") > s.rindex(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        s = s.replace(",", ".")
    try:
        d = Decimal(s)
    except InvalidOperation as e:
        raise PrivatbankError(
            "PARSE_FAILED", f"ПриватБанк повернув суму, яку я не розумію: {value!r}") from e
    return int(d.scaleb(scale).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def settings() -> dict:
    return (_get("/api/statements/settings") or {}).get("settings", {})


def check_ready() -> dict:
    """Call FIRST in every sync. Refuses to query mid-batch.

    phase != 'WRK' or work_balance == 'Y' means the bank is running its end-of-day.
    Querying then is the difference between "no data yet" and "wrong data", and only
    one of those is recoverable.
    """
    s = settings()
    if s.get("phase") != "WRK" or s.get("work_balance") == "Y":
        raise PrivatbankError(
            "RATE_LIMIT",
            "ПриватБанк саме закриває операційний день — виписка зараз неповна. "
            "Спробую за годину.", phase=s.get("phase"), work_balance=s.get("work_balance"))
    return s


def _paged(path: str, params: dict, key: str) -> list[dict]:
    """Walk exist_next_page / next_page_id until the bank says there is no more."""
    out: list[dict] = []
    follow = None
    seen_follow: set[str] = set()
    for _ in range(MAX_PAGES):
        page = _get(path, {**params, "limit": PAGE_LIMIT, "followId": follow})
        out.extend(page.get(key) or [])
        if not page.get("exist_next_page"):
            break
        follow = page.get("next_page_id")
        # A repeated cursor means the bank is looping us; without this we would hammer
        # it MAX_PAGES times and return the same page over and over as "history".
        if not follow or follow in seen_follow:
            break
        seen_follow.add(follow)
    return out


def balances(frm: str | None = None, to: str | None = None) -> list[dict]:
    params = {}
    if frm:
        params["startDate"] = _req_date(frm)
    if to:
        params["endDate"] = _req_date(to)
    route = "/api/statements/balance" if frm else "/api/statements/balance/interim"
    return _paged(route, params, "balances")


def statements(frm: str, to: str, acc: str | None = None) -> list[dict]:
    """Settled transactions for [frm, to]. Everything else is filtered out here."""
    rows = _paged("/api/statements/transactions",
                  {"startDate": _req_date(frm), "endDate": _req_date(to), "acc": acc},
                  "transactions")
    return [r for r in rows if str(r.get("PR_PR", "")).lower() == SETTLED]


def probe() -> tuple[bool, str]:
    try:
        s = settings()
    except PrivatbankError as e:
        return False, e.message
    except Exception as e:                                  # noqa: BLE001
        return False, f"ПриватБанк: {e}"
    if not s:
        return False, "ПриватБанк: відповідь без налаштувань — перевір ID і токен."
    return True, (f"ПриватБанк Автоклієнт: підключено (операційний день "
                  f"{s.get('today', '?')}, фаза {s.get('phase', '?')}).")


def _scope() -> str:
    """AutoClient is a business product. `company` when the client says so, else `fop`.

    Clamped on purpose: a typo (or a copied env line) saying `personal` would file the
    company's turnover as the owner's private money and quietly break every
    `--scope fop` figure, including the tax-limit warning.
    """
    want = os.environ.get("PRIVATBANK_SCOPE", "").strip().lower()
    return want if want in ("fop", "company") else "fop"


def accounts() -> list[dict]:
    """Live accounts + balances. Never cached: the sync worker WRITES what this returns
    into `accounts.balance_minor`, so a stale value here becomes a wrong balance in the
    book with a fresh timestamp on it."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for b in balances():
        acc = str(b.get("acc") or "").strip()
        if not acc:
            continue
        ccy = str(b.get("currency") or "UAH").upper()
        out.append({
            "id": "privatbank:" + acc, "source": "privatbank", "external_id": acc,
            "owner_scope": _scope(), "title": (b.get("nameACC") or f"Приват {acc[-4:]}"),
            "currency": ccy, "iban": acc if acc.upper().startswith("UA") else None,
            "masked_pan": None, "is_own": 1,
            "balance_minor": to_minor(b.get("balanceOut"), ccy),
            "balance_at": now,
        })
    return out


def _tz():
    """Timezone the bank's wall-clock timestamps are in.

    AGENT_TIMEZONE is the agent-wide knob (e.g. Europe/Kyiv) and the statement
    parser uses the same one, so the SAME payment imported from a CSV and synced from
    the API gets the same booked_at. The fallback is timezone.utc and NOT
    ZoneInfo("UTC"): zoneinfo needs the tz database, so on a box without it a
    ZoneInfo fallback would raise from inside the except block.
    """
    name = os.environ.get("AGENT_TIMEZONE") or "UTC"
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:                                       # noqa: BLE001
        return timezone.utc


def _dedup_base_api():
    """ledgerlib.dedup.dedup_base_api, resolved ONCE (a per-row sys.path.insert would
    grow the path by one entry per transaction)."""
    global _DEDUP_FN
    if _DEDUP_FN is None:
        ledger_dir = str(Path(__file__).resolve().parents[1] / "ledger")
        if ledger_dir not in sys.path:
            sys.path.insert(0, ledger_dir)
        try:
            from ledgerlib.dedup import dedup_base_api
            _DEDUP_FN = dedup_base_api
        except Exception:                                   # noqa: BLE001
            import hashlib

            def _fallback(source_family: str, account_id: str, external_id: str) -> str:
                return hashlib.sha256("|".join(
                    ("v1", "id", source_family, account_id, str(external_id))
                ).encode("utf-8")).hexdigest()

            _DEDUP_FN = _fallback
    return _DEDUP_FN


def _dedup_base(account_id: str, external_id: str) -> str:
    """Identity key, shared with the ledger.

    Uses ledgerlib.dedup when it is importable so that a bump of its _KEY_VERSION can
    never leave this connector hashing v1 while the book expects v2 — that divergence
    would re-insert the client's whole history as "new". The inline fallback is
    byte-identical to dedup_base_api() and exists only so `balance`/`statement` still
    work on an agent that has no ledger skill installed.
    """
    return _dedup_base_api()("privatbank", account_id, external_id)


def transactions(frm: str, to: str, account_id: str | None = None,
                 _accounts: list[dict] | None = None) -> list[dict]:
    """Settled rows mapped into ledger `tx` dicts.

    `_accounts` lets a caller that has ALREADY fetched the account list (cmd_sync) skip
    a second live balances call; the sync worker calls the plain three-argument form.
    """
    tz = _tz()
    by_ext = {a["external_id"]: a for a in (accounts() if _accounts is None else _accounts)}
    rows = []
    for t in statements(frm, to):
        ext_acc = str(t.get("AUT_MY_ACC") or "").strip()
        acc = by_ext.get(ext_acc)
        if acc is None:
            # The row belongs to an account the balances call did not return (closed
            # between the two calls, or a group-mode account we cannot see). It cannot
            # be written — tx.account_id is a FOREIGN KEY — but dropping it in silence
            # would be an invisible hole in the turnover, so it goes to stderr, which is
            # what the sync log captures.
            print(f"ПриватБанк: пропускаю операцію по невідомому рахунку {ext_acc}",
                  file=sys.stderr)
            continue
        if account_id and acc["id"] != account_id:
            continue
        local = parse_pb_datetime(t.get("DATE_TIME_DAT_OD_TIM_P") or t.get("DAT_KL"))
        local = local.replace(tzinfo=tz)
        ccy = str(t.get("CCY") or acc["currency"]).upper()
        # SUM is a decimal STRING — Decimal, never float().
        minor = to_minor(t.get("SUM", "0"), ccy)
        if str(t.get("TRANTYPE", "")).upper() == "D":
            minor = -abs(minor)
        else:
            minor = abs(minor)
        # Official instruction, verbatim: «Для ідентифікації унікальності платіжних
        # інструкцій використовуйте конкатенацію полів REF+REFN». Not ID: ID is the
        # bank's own row id and REFN is what distinguishes the legs of one instruction.
        ext = f"{t.get('REF')}|{t.get('REFN')}"
        rows.append({
            "dedup_base": _dedup_base(acc["id"], ext),
            "dedup_seq": 0, "source": "privat_api", "source_family": "privatbank",
            "external_id": ext, "account_id": acc["id"],
            "booked_at": local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "booked_on": local.date().isoformat(),
            "amount_minor": minor, "currency": ccy,
            "op_amount_minor": None, "op_currency": None,
            "fx_rate_e8": None, "fx_source": "none",
            "commission_minor": 0, "cashback_minor": 0, "balance_after_minor": None,
            "counterparty_raw": (t.get("AUT_CNTR_NAM") or "").strip(),
            "counterparty_iban": (t.get("AUT_CNTR_ACC") or "").strip() or None,
            "counterparty_tax_id": (t.get("AUT_CNTR_CRF") or "").strip() or None,
            "mcc": None, "comment": (t.get("OSND") or "").strip() or None,
            "doc_ref": (t.get("NUM_DOC") or "").strip() or None, "hold": 0,
        })
    return rows


def _fmt(minor: int, ccy: str) -> str:
    scale = scale_of(ccy)
    return f"{Decimal(minor).scaleb(-scale):,.{scale}f} {ccy}"


def cmd_balance(as_json: bool):
    accs = accounts()
    if as_json:
        print(json.dumps({"accounts": accs}, ensure_ascii=False))
        return
    print("ПриватБанк Автоклієнт — рахунки:")
    for a in accs:
        print(f"  {a['title']:<28} {_fmt(a['balance_minor'], a['currency']):>18}   {a['id']}")
    if not accs:
        print("  (жодного рахунку — інтеграція підключена, але рахунків не видно)")


def cmd_statement(days: int, frm: str | None, to: str | None, as_json: bool):
    end = to or datetime.now(timezone.utc).date().isoformat()
    start = frm or (datetime.fromisoformat(end) - timedelta(days=days)).date().isoformat()
    rows = transactions(start, end)
    if as_json:
        print(json.dumps({"from": start, "to": end, "txns": rows}, ensure_ascii=False))
        return
    print(f"Виписка {start} — {end} ({len(rows)} операцій)")
    for r in rows:
        print(f"  {r['booked_on']}  {_fmt(r['amount_minor'], r['currency']):>18}  "
              f"{(r['counterparty_raw'] or '')[:32]}")


def cmd_sync(days: int, as_json: bool):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ledger"))
    try:
        from ledgerlib import db as _db, money as _money, transfers as _tr, writes as _w
    except ImportError:
        print("ERROR: скіл ledger не встановлений — `sync` без нього не працює.",
              file=sys.stderr)
        sys.exit(1)
    check_ready()
    conn = _db.open_ledger()
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=int(days))
    accs = accounts()
    for a in accs:
        # accounts.currency and tx.currency are FOREIGN KEYs into `currencies`, and the
        # ledger only seeds eight fiat codes. A FOP with, say, a SEK account would
        # otherwise fail the insert with "FOREIGN KEY constraint failed". The scale is
        # passed explicitly: ensure_currency's own guess is 8 dp / crypto for anything
        # it does not know, which would divide every converted figure by 10^6.
        _money.ensure_currency(conn, a["currency"], scale=scale_of(a["currency"]),
                               kind="fiat")
        _w.upsert_account(conn, a)
    rows = transactions(start.isoformat(), end.isoformat(), _accounts=accs)
    for ccy in {r["currency"] for r in rows}:
        _money.ensure_currency(conn, ccy, scale=scale_of(ccy), kind="fiat")
    res = _w.insert_api_rows(conn, rows)
    _tr.pair_internal(conn, since=start.isoformat())
    conn.close()
    out = {"source": "privatbank", "window": {"from": start.isoformat(),
                                              "to": end.isoformat()},
           "fetched": len(rows), **res}
    print(json.dumps(out, ensure_ascii=False) if as_json else
          f"ПриватБанк: {len(rows)} операцій, записано {res['inserted']}.")


def _globals_parent() -> argparse.ArgumentParser:
    """--json accepted BEFORE or AFTER the subcommand.

    argparse hands the subparser everything after the command name, so a root-only
    --json makes the documented `privatbank_client.py balance --json` an exit-2 usage
    error. SUPPRESS is what stops the subparser from overwriting a root-level --json
    with its own False. A fresh parser per subcommand on purpose: `parents=` SHARES the
    Action objects, and anything that later rewrites their .default kills SUPPRESS.
    """
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                   help="machine-readable output")
    return p


def main() -> int:
    ap = argparse.ArgumentParser(description="PrivatBank AutoClient (read-only)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("balance", help="Account balances", parents=[_globals_parent()])
    st = sub.add_parser("statement", help="Settled transactions",
                        parents=[_globals_parent()])
    st.add_argument("--days", type=int, default=30)
    st.add_argument("--from", dest="frm")
    st.add_argument("--to")
    sy = sub.add_parser("sync", help="Write accounts + transactions into the ledger",
                        parents=[_globals_parent()])
    sy.add_argument("--days", type=int, default=31)
    args = ap.parse_args()
    as_json = getattr(args, "json", False)
    try:
        if args.cmd == "balance":
            cmd_balance(as_json)
        elif args.cmd == "statement":
            cmd_statement(args.days, args.frm, args.to, as_json)
        else:
            cmd_sync(args.days, as_json)
    except PrivatbankError as e:
        print(e.message, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
