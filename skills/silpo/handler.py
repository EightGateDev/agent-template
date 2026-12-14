#!/usr/bin/env python3
"""Official Silpo MCP (https://mcp.silpo.ua/mcp) for the user's own Silpo account.

Usage:
  python3 skills/silpo/handler.py auth-start            # prints the login URL — send it as an inline button
  python3 skills/silpo/handler.py auth-finish "<url>"   # the address the user copied from the browser's address bar
  python3 skills/silpo/handler.py tools                 # list tools
  python3 skills/silpo/handler.py schema <tool>         # one tool's input schema
  python3 skills/silpo/handler.py call <tool> '<json>'  # call a tool, prints the result
  python3 skills/silpo/handler.py status
  python3 skills/silpo/handler.py history [--orders 30]  # what the user actually buys: online + in-store, read-only

OAuth 2.1 + PKCE with dynamic client registration. The user logs in with SMS on Silpo's page and is redirected to
SILPO_REDIRECT_URI (default http://localhost:8765/oauth2/callback; nothing listens there, the browser shows a
"can't reach this page" error, that is expected); the user copies the full address from the address bar and sends it to
the agent, and auth-finish takes the code from it. Tokens live in $AGENT_DIR/.config/silpo/
(0600) — outside skills/, so a template rollout never wipes them; refresh is automatic.
Docs: https://ai-factory.silpo.ua/docs/mcp.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://mcp.silpo.ua"
MCP_URL = BASE + "/mcp"
# Nothing has to listen here: the user copies the full address (with ?code=...&state=...) from the browser's address bar.
REDIRECT = os.environ.get("SILPO_REDIRECT_URI") or "http://localhost:8765/oauth2/callback"
AGENT_DIR = Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[2])
STORE = AGENT_DIR / ".config" / "silpo"          # not under skills/: a template rollout must not wipe tokens
TOKENS = STORE / "tokens.json"
PENDING = STORE / "pending.json"
AGENT_NAME = os.environ.get("AGENT_NAME") or AGENT_DIR.name
UA = "agent-silpo/1.0"


def _save(path, data):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def _http(url, data=None, headers=None, method=None, form=False, timeout=60):
    h = {"User-Agent": UA}
    h.update(headers or {})
    body = None
    if data is not None:
        if form:
            body = urllib.parse.urlencode(data).encode()
            h["Content-Type"] = "application/x-www-form-urlencoded"
        else:
            body = json.dumps(data).encode()
            h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, data=body, headers=h, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers), e.read().decode("utf-8", "replace")


def auth_start():
    st, _, body = _http(BASE + "/register", {
        "client_name": f"Agent {AGENT_NAME}", "redirect_uris": [REDIRECT],
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "none"})
    if st >= 300:
        sys.exit(f"ERROR: register {st}: {body[:400]}")
    client = json.loads(body)
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    _save(PENDING, {"client": client, "verifier": verifier, "state": state, "at": time.time()})
    q = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": REDIRECT,
         "code_challenge": challenge, "code_challenge_method": "S256", "state": state, "resource": MCP_URL}
    print(BASE + "/authorize?" + urllib.parse.urlencode(q))


def auth_finish(arg):
    p = _load(PENDING)
    if not p:
        sys.exit("ERROR: нема незавершеного входу, спершу auth-start")
    arg = arg.strip()
    if arg.startswith("http"):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(arg).query)
        if "error" in qs:
            sys.exit(f"ERROR: сервер повернув {qs.get('error')} {qs.get('error_description')}")
        code = (qs.get("code") or [None])[0]
        state = (qs.get("state") or [None])[0]
        if state and state != p["state"]:
            sys.exit("ERROR: state не збігається, почни auth-start заново")
    else:
        code = arg
    if not code:
        sys.exit("ERROR: у посиланні нема code")
    client = p["client"]
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": client["client_id"], "code_verifier": p["verifier"], "resource": MCP_URL}
    if client.get("client_secret"):
        data["client_secret"] = client["client_secret"]
    st, _, body = _http(BASE + "/token", data, form=True)
    if st >= 300:
        sys.exit(f"ERROR: token {st}: {body[:400]}")
    tok = json.loads(body)
    tok["client"] = client
    tok["obtained_at"] = time.time()
    _save(TOKENS, tok)
    os.remove(PENDING)
    print("OK: Сільпо підключено")


def _access_token():
    tok = _load(TOKENS)
    if not tok:
        sys.exit("ERROR: Сільпо не підключено (auth-start)")
    exp = tok.get("obtained_at", 0) + int(tok.get("expires_in") or 3600) - 60
    if time.time() > exp and tok.get("refresh_token"):
        client = tok["client"]
        data = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                "client_id": client["client_id"], "resource": MCP_URL}
        if client.get("client_secret"):
            data["client_secret"] = client["client_secret"]
        st, _, body = _http(BASE + "/token", data, form=True)
        if st >= 300:
            sys.exit(f"ERROR: refresh {st}: {body[:300]} - треба заново auth-start")
        new = json.loads(body)
        new.setdefault("refresh_token", tok["refresh_token"])
        new["client"], new["obtained_at"] = client, time.time()
        _save(TOKENS, new)
        tok = new
    return tok["access_token"]


def _parse(body, ctype):
    if "text/event-stream" in (ctype or ""):
        out = None
        for line in body.splitlines():
            if line.startswith("data:"):
                try:
                    msg = json.loads(line[5:].strip())
                except ValueError:
                    continue
                if "result" in msg or "error" in msg:
                    out = msg
        return out
    return json.loads(body) if body.strip() else None


class Session:
    def __init__(self):
        self.token = _access_token()
        self.sid = None
        self.n = 0
        self._rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                 "clientInfo": {"name": "agent", "version": "1.0"}})
        self._rpc("notifications/initialized", None, notify=True)

    def _rpc(self, method, params, notify=False):
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        if not notify:
            self.n += 1
            msg["id"] = self.n
        h = {"Authorization": "Bearer " + self.token, "Accept": "application/json, text/event-stream"}
        if self.sid:
            h["Mcp-Session-Id"] = self.sid
        st, hdr, body = _http(MCP_URL, msg, headers=h, timeout=120)
        hdr = {k.lower(): v for k, v in hdr.items()}
        self.sid = hdr.get("mcp-session-id", self.sid)
        if st == 401:
            sys.exit("ERROR: 401 - токен не прийнято, треба заново auth-start")
        if notify:
            return None
        if st >= 300:
            sys.exit(f"ERROR: {method} {st}: {body[:400]}")
        res = _parse(body, hdr.get("content-type"))
        if res and "error" in res:
            sys.exit(f"ERROR: {method}: {json.dumps(res['error'], ensure_ascii=False)[:600]}")
        return (res or {}).get("result")

    def call(self, name, args):
        return self._rpc("tools/call", {"name": name, "arguments": args})

    def tools(self):
        return self._rpc("tools/list", {}).get("tools", [])


# ── what the user actually buys (history) ────────────────────────────────────────────────────
# меню — з того, що людина справді їсть, а не «від балди». Лише читання: кошик не чіпаємо.

NONFOOD = ("пакет", "серветк", "папір", "паперов", "рушник", "засіб", "мило", "шампун", "гель для", "порошок",
           "губк", "батарейк", "корм для", "наповнювач", "підгузк", "прокладк", "зубн", "дезодорант", "фольга",
           "плівка", "свічк", "лампа", "запальничк", "пакунок", "капсули для прання", "ополіскувач", "освіжувач",
           "сигарет", "стік", "тампон", "бритв", "крем для", "засоби", "миття", "посуд", "контейнер", "сумка")
_SIZE = re.compile(r"\s*(\d+[.,]?\d*\s*(г|кг|мл|л|шт|%|g|kg|ml|l)\.?)(?=\s|$|,)", re.I)


def _sc(res):
    """structuredContent of a tool result, or JSON in its text block."""
    res = res or {}
    if isinstance(res.get("structuredContent"), dict):
        return res["structuredContent"]
    for c in res.get("content", []):
        if c.get("type") == "text":
            try:
                return json.loads(c["text"])
            except ValueError:
                pass
    return {}


def item_key(name: str) -> str:
    """«Молоко Яготинське 2,6% 900г» і «… 1л» — один продукт для звички: без розміру й відсотка."""
    s = _SIZE.sub("", str(name).replace("\xa0", " ").lower().replace("ʼ", "'").replace("’", "'"))
    return re.sub(r"\s+", " ", s).strip(" ,.-")


def is_food(name: str) -> bool:
    low = str(name).lower()
    return not any(w in low for w in NONFOOD)


def summarize(online: list, offline: list, restrictions: list, family: dict | None = None, top: int = 60) -> dict:
    """Звички з історії: продукт → у скількох покупках був і коли востаннє. Скасовані й прибрані позиції — геть."""
    seen, skipped, dates = {}, 0, []

    def add(name, day):
        nonlocal skipped
        if not name:
            return
        if not is_food(name):
            skipped += 1
            return
        k = item_key(name)
        row = seen.setdefault(k, {"name": name, "times": 0, "last": "", "_days": set()})
        if day not in row["_days"]:
            row["_days"].add(day)
            row["times"] += 1
        row["last"] = max(row["last"], day)

    n_on = n_off = 0
    for o in online:
        if "cancel" in str(o.get("status", "")).lower():
            continue
        n_on += 1
        day = str(o.get("createdAt", ""))[:10]
        dates.append(day)
        for p in o.get("products") or []:
            if not p.get("removed"):
                add(p.get("name"), day + "#on" + str(o.get("orderId", "")))
    for o in offline:
        n_off += 1
        day = str(o.get("createdAt", ""))[:10]
        dates.append(day)
        for p in o.get("products") or []:
            add(p.get("name") or (p.get("catalogProduct") or {}).get("name"), day + "#off" + str(n_off))
    items = sorted(seen.values(), key=lambda r: (r["times"], r["last"]), reverse=True)
    out_items = [{"name": r["name"], "times": r["times"], "last": r["last"][:10]} for r in items[:top]]
    fam = family or {}
    dates = [d for d in dates if d]
    return {"ok": True, "online_orders": n_on, "offline_orders": n_off,
            "period": {"from": min(dates), "to": max(dates)} if dates else None,
            "restrictions": [r.get("name") or r.get("slug") for r in restrictions if r.get("name") or r.get("slug")],
            "household": {"members": len(fam.get("members") or []), "children": len(fam.get("children") or []),
                          "pets": len(fam.get("pets") or [])} if fam else None,
            "items": out_items, "items_total": len(items), "nonfood_skipped": skipped}


def history(orders: int = 30) -> dict:
    s = Session()
    online = _sc(s.call("silpo_get_my_online_orders", {"limit": max(1, min(orders, 50))})).get("orders") or []
    offline, note = [], None
    cid = _sc(s.call("silpo_get_my_shopping_cart", {})).get("shoppingCartId")
    cart = _sc(s.call("silpo_get_shopping_cart_by_id", {"shoppingCartId": cid})).get("cart") if cid else None
    ship = ((cart or {}).get("shipments") or [{}])[0]
    slot = (cart or {}).get("timeslot") or {}
    if ship.get("branchId") and cart.get("deliveryType") and slot.get("start") and slot.get("end"):
        args = {"branchId": ship["branchId"], "deliveryType": cart["deliveryType"],
                "timeslotStart": slot["start"], "timeslotEnd": slot["end"], "limit": 10}
        for off in (0, 10):
            page = _sc(s.call("silpo_get_my_offline_orders", {**args, "offset": off}))
            offline += page.get("orders") or []
            if len(page.get("orders") or []) < 10:
                break
    else:
        note = "покупки в магазині не прочитано: у кошику Сільпо не вибрано адресу й слот"
    restrictions = _sc(s.call("silpo_get_my_food_restrictions", {})).get("restrictions") or []
    family = _sc(s.call("silpo_get_my_family", {}))
    out = summarize(online, offline, restrictions, family)
    if note:
        out["note"] = note
    return out


def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        return
    cmd = a[0]
    if cmd == "auth-start":
        auth_start()
    elif cmd == "auth-finish":
        auth_finish(a[1] if len(a) > 1 else sys.exit("ERROR: дай адресу зі сторінки або code"))
    elif cmd == "status":
        tok = _load(TOKENS)
        print("connected" if tok else "not connected", "| pending login" if _load(PENDING) else "")
    elif cmd == "tools":
        for t in Session().tools():
            first = (t.get("description") or "").strip().splitlines()
            print(f"- {t['name']}: {first[0][:160] if first else ''}")
    elif cmd == "schema":
        for t in Session().tools():
            if t["name"] == a[1]:
                print(json.dumps(t, ensure_ascii=False, indent=1))
    elif cmd == "history":
        ap = argparse.ArgumentParser(prog="handler.py history")
        ap.add_argument("--orders", type=int, default=30)
        print(json.dumps(history(ap.parse_args(a[1:]).orders), ensure_ascii=False))
    elif cmd == "call":
        args = json.loads(a[2]) if len(a) > 2 else {}
        res = Session().call(a[1], args)
        for c in (res or {}).get("content", []):
            print(c.get("text") if c.get("type") == "text" else json.dumps(c, ensure_ascii=False))
        if res and res.get("isError"):
            sys.exit(1)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
