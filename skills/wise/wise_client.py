#!/usr/bin/env python3
"""Wise — read-only balances and multi-currency statements.

Endpoint versions are PINNED to the legacy triple, deliberately:
  GET /v2/profiles
  GET /v4/profiles/{id}/balances?types=STANDARD,SAVINGS
  GET /v1/profiles/{id}/balance-statements/{balanceId}/statement.json
Wise now also publishes calendar versions (/2026Q3/…) where "Latest" rolls forward
every quarter and breaking changes land at the bump. A hardcoded 2026Q3 silently ages
out on 1 Oct 2026; the legacy paths do not.
See docs.wise.com/guides/developer/global-versioning.

SCA (Strong Customer Authentication) is the NORMAL path, not an error branch:
  1. GET the statement.
  2. Wise answers 403 with `x-2fa-approval-result: REJECTED` and `x-2fa-approval: <ott>`.
  3. Sign the one-time token's ASCII bytes, RSA PKCS#1 v1.5 / SHA-256, base64.
  4. Repeat the IDENTICAL request adding `x-2fa-approval` and `X-Signature`.
Wise's docs: the extra authentication is needed once every 90 days, and viewing the
statement on the website counts too — so a 403 here is routine. The retry happens ONCE;
a second challenge means the key is not the one Wise holds, and that is reported as
SCA_REQUIRED rather than escaping as a bare exception through the sync loop.

⚠ Wise sends money as JSON NUMBERS, unlike PrivatBank and Binance which send strings.
Everything goes through loads() with parse_float=Decimal so a float never exists.

⚠ urllib rewrites header names with .title(), so `x-2fa-approval` leaves this box as
`X-2Fa-Approval`. HTTP field names are case-insensitive (RFC 9110 §5.1) and the
handshake works — noted here because it looks exactly like the bug when someone tcpdumps
the first live call. tests/test_sca_over_http.py pins the behaviour.

⚠ READ-ONLY BY CONSTRUCTION. The only HTTP verb in this module is GET, there is no
`data=` anywhere, and no transfer/quote/payment path is even spelled out. Checked
mechanically by tests/test_no_write_paths.py, not merely promised here.
"""
from __future__ import annotations

import argparse
import hashlib as _hashlib
import json
import os
import re as _re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ledger"))

import wise_sign  # noqa: E402

try:
    from ledgerlib.money import DEFAULT_SCALE
except ImportError:                                     # pragma: no cover
    DEFAULT_SCALE = {}

# Wise settles in ~45 currencies and ledgerlib.money.DEFAULT_SCALE knows 12. Guessing 2
# for the rest is not a rounding nit: a ₩1 000 balance stored at scale 2 is a hundred
# times the client's money. These are the ISO-4217 exponents for every non-2 currency
# Wise can hold. The permanent fix is a wider seed in ledgerlib — until then this map
# is layered UNDER it, so the ledger always wins where it has an opinion.
_ISO_MINOR_UNITS: dict[str, int] = {
    "BIF": 0, "CLP": 0, "DJF": 0, "GNF": 0, "ISK": 0, "JPY": 0, "KMF": 0, "KRW": 0,
    "PYG": 0, "RWF": 0, "UGX": 0, "VND": 0, "VUV": 0, "XAF": 0, "XOF": 0, "XPF": 0,
    "BHD": 3, "IQD": 3, "JOD": 3, "KWD": 3, "LYD": 3, "OMR": 3, "TND": 3,
}

# The ledger owns the dedup key. Recomputing it by hand is how an API sync and a CSV
# import of the same month end up under two different keys — a doubled turnover, which
# for a FOP near a tax-group limit is the worst lie we can tell. These local copies are
# the no-ledger fallback ONLY, and test_client.py asserts they still equal ledgerlib's.
_FOLD = str.maketrans({
    "і": "i", "І": "i", "о": "o", "О": "o", "а": "a", "А": "a", "е": "e", "Е": "e",
    "р": "p", "Р": "p", "с": "c", "С": "c", "х": "x", "Х": "x", "у": "y", "У": "y",
    "к": "k", "К": "k", "м": "m", "М": "m", "т": "t", "Т": "t", "в": "b", "В": "b",
    "н": "h", "Н": "h",
})


def _fb_norm(s) -> str:
    s = _re.sub(r"[^\w ]+", " ", (s or "").translate(_FOLD).upper(), flags=_re.UNICODE)
    return _re.sub(r"\s+", " ", s).strip()


def _fb_sha(*parts: str) -> str:
    return _hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _fb_base_api(source_family: str, account_id: str, external_id: str) -> str:
    return _fb_sha("v1", "id", source_family, account_id, str(external_id))


def _fb_base_file(source_family: str, account_id: str, booked_on: str, amount_minor: int,
                  currency: str, counterparty_raw: str, purpose: str, doc_no: str) -> str:
    return _fb_sha("v1", "content", source_family, account_id, booked_on,
                   str(int(amount_minor)), currency, _fb_norm(counterparty_raw),
                   _fb_norm(purpose), _fb_norm(doc_no))


try:
    from ledgerlib.dedup import dedup_base_api as _base_api, dedup_base_file as _base_file
except ImportError:                                     # pragma: no cover
    _base_api, _base_file = _fb_base_api, _fb_base_file

BASE_URL = "https://api.wise.com"          # api.transferwise.com is identical and live
PROFILES_PATH = "/v2/profiles"
BALANCES_PATH = "/v4/profiles/{profile_id}/balances"
STATEMENT_PATH = "/v1/profiles/{profile_id}/balance-statements/{balance_id}/statement.json"
STATEMENT_TYPE = "FLAT"                    # fees on their own lines; COMPACT is for humans
MAX_INTERVAL_DAYS = 469                    # documented cap on intervalEnd - intervalStart
SOURCE = "wise_api"
SOURCE_FAMILY = "wise"                     # shared with a Wise CSV import — see _row()
DEFAULT_KEY_DIR = Path.home() / ".config" / "wise"


def key_dir() -> Path:
    """Where the RSA pair lives. WISE_KEY_DIR exists so a test never touches the box's."""
    return Path(os.environ.get("WISE_KEY_DIR") or DEFAULT_KEY_DIR)


class WiseError(RuntimeError):
    """A failure the agent relays verbatim. `code` is from ledgerlib.errors.ERROR_CODES."""

    def __init__(self, code: str, message: str, **extra):
        super().__init__(message)
        self.code = code
        self.message = message
        self.extra = extra

    def to_dict(self) -> dict:
        return {"code": self.code, "message": self.message, **self.extra}


class SCAChallenge(Exception):
    """403 carrying a one-time token — step 1 of the normal flow, not a failure."""

    def __init__(self, token: str):
        super().__init__("SCA challenge")
        self.token = token


def loads(body: str):
    """json.loads with money kept exact."""
    return json.loads(body, parse_float=Decimal)


def load_token() -> str:
    tok = os.environ.get("WISE_API_TOKEN", "").strip()
    if not tok:
        env_path = Path.home() / ".claude/channels/telegram/.env"
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.strip().startswith("WISE_API_TOKEN="):
                    tok = line.split("=", 1)[1].strip()
                    break
    tok = tok.strip("'\"")                 # a quoted .env value is otherwise sent verbatim
    if not tok:
        raise WiseError("TOKEN_INVALID",
                        "Немає токена Wise. Клієнт створює його у Settings → API tokens. "
                        "Див. skills/wise/SETUP.md.")
    return tok


def private_key_pem() -> str | None:
    p = key_dir() / "private.pem"
    return p.read_text(encoding="utf-8") if p.exists() else None


def _raw_get(url: str, headers: dict):
    req = urllib.request.Request(url, method="GET")
    for k, v in headers.items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            return loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 403 and e.headers.get("x-2fa-approval"):
            raise SCAChallenge(e.headers.get("x-2fa-approval")) from e
        body = e.read().decode("utf-8", errors="replace")
        if e.code == 401:
            raise WiseError("TOKEN_INVALID",
                            "Wise: токен недійсний або відкликаний (401). "
                            "Попроси клієнта створити новий у Settings → API tokens.") from e
        if e.code == 429:
            raise WiseError("RATE_LIMIT",
                            "Wise: забагато запитів (429). Зачекай хвилину.") from e
        raise WiseError("AUTH_FAILED", f"Wise HTTP {e.code}: {body[:300]}") from e
    except urllib.error.URLError as e:
        raise WiseError("NETWORK", f"Wise недоступний: {e}") from e


def _get(path: str, params: dict | None = None):
    """GET with the transparent SCA retry. The ONLY HTTP verb in this module."""
    query = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
    url = f"{BASE_URL}{path}" + (f"?{query}" if query else "")
    headers = {"Authorization": f"Bearer {load_token()}", "Accept": "application/json"}
    try:
        return _raw_get(url, headers)
    except SCAChallenge as challenge:
        pem = private_key_pem()
        if not pem:
            raise WiseError(
                "SCA_REQUIRED",
                "Wise вимагає підпис ключем, а приватного ключа на боксі немає. "
                "Згенерую пару (`wise_client.py keygen`) і попрошу клієнта завантажити "
                "публічний ключ у Settings → API tokens → Manage public keys.") from challenge
        signed = dict(headers)
        signed["x-2fa-approval"] = challenge.token
        signed["X-Signature"] = wise_sign.sign_sha256(challenge.token.encode("ascii"), pem)
        try:
            return _raw_get(url, signed)
        except SCAChallenge as again:
            # A second challenge is not a loop to retry — Wise is saying the signature
            # did not match the public key it holds. Uncaught, this escapes as a bare
            # SCAChallenge through transactions_with_warnings (which only catches
            # WiseError) and kills the whole sync instead of degrading one account.
            raise WiseError(
                "SCA_REQUIRED",
                "Wise не прийняв підпис: наш публічний ключ у клієнта не завантажений "
                "або завантажений інший. Надішли йому ключ ще раз "
                "(`wise_client.py pubkey`) — Settings → API tokens → Manage public keys."
            ) from again


def iso_interval(day: str, end: bool = False) -> str:
    """Wise wants ISO-8601 UTC WITH milliseconds and a literal Z."""
    return f"{day}T23:59:59.999Z" if end else f"{day}T00:00:00.000Z"


def chunk_interval(frm: str, to: str) -> list[tuple[str, str]]:
    """Split [frm, to] into windows of at most MAX_INTERVAL_DAYS."""
    start, end = date.fromisoformat(frm), date.fromisoformat(to)
    out = []
    while start <= end:
        stop = min(start + timedelta(days=MAX_INTERVAL_DAYS - 1), end)
        out.append((start.isoformat(), stop.isoformat()))
        start = stop + timedelta(days=1)
    return out


def profiles() -> list[dict]:
    return _get(PROFILES_PATH) or []


def balances(profile_id: int) -> list[dict]:
    return _get(BALANCES_PATH.format(profile_id=profile_id),
                {"types": "STANDARD,SAVINGS"}) or []


def statement(profile_id: int, balance_id: int, currency: str, frm: str, to: str) -> dict:
    return _get(STATEMENT_PATH.format(profile_id=profile_id, balance_id=balance_id),
                {"currency": currency, "intervalStart": iso_interval(frm),
                 "intervalEnd": iso_interval(to, end=True), "type": STATEMENT_TYPE}) or {}


def _scale(ccy: str) -> int:
    code = (ccy or "").upper()
    if code in DEFAULT_SCALE:
        return DEFAULT_SCALE[code]
    return _ISO_MINOR_UNITS.get(code, 2)


def _minor(value, ccy: str) -> int:
    return int(Decimal(str(value)).scaleb(_scale(ccy)).quantize(Decimal(1),
                                                                rounding=ROUND_HALF_UP))


def _parse_dt(raw: str) -> datetime:
    """Wise stamps are '2026-03-01T08:47:05.832Z', but a date-only value has been seen
    in the wild on adjustments — [:19] on that produces '2026-03-01' and ValueError."""
    s = (raw or "").strip().replace("Z", "+00:00")
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        dt = datetime.strptime(s[:10], "%Y-%m-%d")
    return dt.astimezone(timezone.utc) if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def probe() -> tuple[bool, str]:
    try:
        profs = profiles()
        if not profs:
            return False, "Wise: токен працює, але профілів не видно."
        n = sum(len(balances(p["id"])) for p in profs)
    except WiseError as e:
        return False, e.message
    except Exception as e:                                  # noqa: BLE001
        return False, f"Wise: {e}"
    return True, f"Wise: підключено, {len(profs)} профіл(ів), {n} валютних рахунк(ів)."


def accounts() -> list[dict]:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    for prof in profiles():
        scope = "company" if prof.get("type") == "business" else "personal"
        for b in balances(prof["id"]):
            ccy = b["currency"]
            # totalWorth, not amount: `amount` is available-to-spend and understates a
            # balance whose money is invested. investmentState is reported alongside so
            # the agent can say WHY the two differ.
            worth = (b.get("totalWorth") or b.get("amount") or {}).get("value", 0)
            title = b.get("name") or f"Wise {ccy}" + (" (Jar)" if b.get("type") == "SAVINGS" else "")
            out.append({
                "id": f"wise:{prof['id']}:{b['id']}", "source": "wise",
                "external_id": f"{prof['id']}:{b['id']}", "owner_scope": scope,
                "title": title, "currency": ccy, "iban": None, "masked_pan": None,
                "is_own": 1, "balance_minor": _minor(worth, ccy), "balance_at": now,
                "invested": b.get("investmentState", "NOT_INVESTED") != "NOT_INVESTED",
            })
    return out


def _row(acc: dict, t: dict) -> dict:
    ccy = t["amount"]["currency"]
    at = _parse_dt(t.get("date"))
    details = t.get("details") or {}
    merchant = details.get("merchant") or {}
    ext = t.get("referenceNumber")
    amount_minor = _minor(t["amount"]["value"], ccy)
    counterparty = (merchant.get("name") or details.get("senderName")
                    or details.get("description") or "")
    reference = details.get("paymentReference")
    if ext:
        base = _base_api(SOURCE_FAMILY, acc["id"], str(ext))
    else:
        # ⚠ The documented field list has no per-transaction id. Until a real response
        # proves referenceNumber is always present, fall back to the ledger's CONTENT
        # key — the same function a Wise CSV import calls, so the two never double-count.
        base = _base_file(SOURCE_FAMILY, acc["id"], at.date().isoformat(), amount_minor,
                          ccy, counterparty, reference or "", str(details.get("type") or ""))
    fees = (t.get("totalFees") or {}).get("value", 0)
    running = (t.get("runningBalance") or {}).get("value")
    return {
        "dedup_base": base, "dedup_seq": 0, "source": SOURCE, "source_family": SOURCE_FAMILY,
        "external_id": str(ext) if ext else None, "account_id": acc["id"],
        "booked_at": at.strftime("%Y-%m-%dT%H:%M:%SZ"), "booked_on": at.date().isoformat(),
        "amount_minor": amount_minor, "currency": ccy,
        "op_amount_minor": None, "op_currency": None, "fx_rate_e8": None,
        "fx_source": "none", "commission_minor": _minor(fees, ccy), "cashback_minor": 0,
        "balance_after_minor": _minor(running, ccy) if running is not None else None,
        # Wise hands us the merchant classification the MCC guesswork tries to rebuild.
        "counterparty_raw": counterparty,
        "counterparty_iban": details.get("senderAccount"), "counterparty_tax_id": None,
        "mcc": None, "comment": reference,
        "doc_ref": str(ext) if ext else None, "hold": 0,
        "merchant_category": merchant.get("category"),
    }


def transactions_with_warnings(frm: str, to: str, account_id: str | None = None,
                               accs: list[dict] | None = None) -> tuple[list[dict], list[str]]:
    """Rows plus anything the agent must say out loud.

    Wise's own docs claim personal-token statements are unsupported outside
    US/CA/AU/NZ/SG/MY while its SCA sample exists precisely for UK/EEA statement
    reading. If statements really are blocked for this client, balances still work and
    Wise still exports CSV — so we degrade and SAY SO instead of going quiet.

    `accs` is passed in by cmd_sync, which already fetched them: re-fetching costs one
    /profiles plus one /balances per profile on every run, for nothing.
    """
    rows: list[dict] = []
    warnings: list[str] = []
    for acc in (accounts() if accs is None else accs):
        if account_id and acc["id"] != account_id:
            continue
        pid, bid = acc["external_id"].split(":")
        for a, b in chunk_interval(frm, to):
            try:
                data = statement(int(pid), int(bid), acc["currency"], a, b)
            except WiseError as e:
                warnings.append(
                    f"Wise {acc['currency']}: виписку через API отримати не вдалось "
                    f"({e.message}). Баланс бачу, історію — ні: попроси клієнта "
                    f"вивантажити CSV у Wise (Statements → Download) і кинути файл.")
                break
            for t in (data.get("transactions") or []):
                rows.append(_row(acc, t))
    return rows, warnings


def transactions(frm: str, to: str, account_id: str | None = None) -> list[dict]:
    return transactions_with_warnings(frm, to, account_id)[0]


def cmd_keygen(as_json: bool, public_only: bool = False):
    priv, pub = wise_sign.ensure_keypair(key_dir())
    if as_json:
        print(json.dumps({"private_key": str(priv), "public_key_pem": pub},
                         ensure_ascii=False))
        return
    if public_only:
        # `pubkey` is the thing you paste into the client's chat — printing the private
        # path next to it is how it ends up pasted too.
        print(pub)
        return
    print(f"Приватний ключ: {priv} (600, з боксу не виходить)")
    print("Публічний ключ — його треба надіслати клієнту, це НЕ секрет:\n")
    print(pub)


def cmd_balance(as_json: bool):
    accs = accounts()
    if as_json:
        print(json.dumps({"accounts": accs}, ensure_ascii=False))
        return
    if not accs:
        print("Wise: рахунків не видно (перевір токен: `wise_client.py check`).")
        return
    for a in accs:
        amount = Decimal(a["balance_minor"]).scaleb(-_scale(a["currency"]))
        line = f"  {a['title']:<24} {amount:>14} {a['currency']}"
        if a["invested"]:
            line += "   (частина інвестована)"
        print(line)


def cmd_statement(days: int, account: str | None, as_json: bool):
    end = datetime.now(timezone.utc).date()
    rows, warnings = transactions_with_warnings(
        (end - timedelta(days=days)).isoformat(), end.isoformat(), account)
    if as_json:
        print(json.dumps({"txns": rows, "warnings": warnings}, ensure_ascii=False))
        return
    print(f"{len(rows)} операцій за {days} дн.")
    for w in warnings:
        print(f"⚠ {w}")


def cmd_sync(days: int, as_json: bool):
    try:
        from ledgerlib import db as _db, money as _money, writes as _w
    except ImportError:
        print("ERROR: скіл ledger не встановлений — `sync` без нього не працює.",
              file=sys.stderr)
        return 1
    conn = _db.open_ledger()
    end = datetime.now(timezone.utc).date()
    start = end - timedelta(days=int(days))
    accs = accounts()
    for a in accs:
        # Register the currency with the exponent WE know. Left to itself the ledger
        # gives an unseen code 8 decimals ("it must be a coin"), and every KRW/JPY
        # figure it ever prints afterwards is wrong by orders of magnitude.
        _money.ensure_currency(conn, a["currency"], _scale(a["currency"]))
        _w.upsert_account(conn, {k: v for k, v in a.items() if k != "invested"})
    conn.commit()
    rows, warnings = transactions_with_warnings(start.isoformat(), end.isoformat(),
                                                accs=accs)
    for r in rows:
        r.pop("merchant_category", None)
        _money.ensure_currency(conn, r["currency"], _scale(r["currency"]))
    res = _w.insert_api_rows(conn, rows)
    conn.commit()
    conn.close()
    out = {"source": "wise", "window": {"from": start.isoformat(), "to": end.isoformat()},
           "fetched": len(rows), "warnings": warnings, **res}
    print(json.dumps(out, ensure_ascii=False) if as_json else
          f"Wise: {len(rows)} операцій, записано {res['inserted']}." +
          ("\n⚠ " + "\n⚠ ".join(warnings) if warnings else ""))
    return 0


def _globals_parent() -> argparse.ArgumentParser:
    """`--json` must work on BOTH sides of the subcommand.

    Declared once on the root and once per subparser with SUPPRESS as the subparser
    default, so `... --json statement` and `... statement --json` both parse and the
    second never overwrites the first with False. A typical live check runs
    `wise_client.py statement --days 7 --json`, which the root-only flag rejects with
    exit 2.
    """
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                   help="machine-readable output")
    return p


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Wise (read-only)")
    ap.add_argument("--json", action="store_true", help="machine-readable output")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name: str, **kw) -> argparse.ArgumentParser:
        # A FRESH parent per subparser: argparse shares Action objects between parsers
        # that list the same parent, and anything that rewrites .default later would
        # quietly kill SUPPRESS for all of them at once.
        return sub.add_parser(name, parents=[_globals_parent()], **kw)

    add("keygen", help="Generate the RSA pair and print the PUBLIC key")
    add("pubkey", help="Print the public key to send to the client")
    add("balance", help="Multi-currency balances")
    add("check", help="Probe the token and the SCA setup")
    st = add("statement", help="Transactions for a period")
    st.add_argument("--days", type=int, default=30)
    st.add_argument("--account", help="One account id from `balance` (default: all)")
    sy = add("sync", help="Write balances + statements into the ledger")
    sy.add_argument("--days", type=int, default=90)
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    as_json = getattr(args, "json", False)
    try:
        if args.cmd in ("keygen", "pubkey"):
            cmd_keygen(as_json, public_only=args.cmd == "pubkey")
        elif args.cmd == "balance":
            cmd_balance(as_json)
        elif args.cmd == "check":
            ok, msg = probe()
            print(msg)
            return 0 if ok else 2
        elif args.cmd == "statement":
            cmd_statement(args.days, args.account, as_json)
        else:
            return cmd_sync(args.days, as_json)
    except WiseError as e:
        print(json.dumps({"ok": False, "error": e.to_dict()}, ensure_ascii=False)
              if as_json else e.message, file=sys.stderr)
        return 2
    except wise_sign.KeygenUnavailable as e:
        print(str(e), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:                                   # pragma: no cover
        pass
    sys.exit(main())
