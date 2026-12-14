#!/usr/bin/env python3
"""Read AI — the owner's meeting recordings, transcripts and summaries through the official
Read AI MCP server (https://api.read.ai/mcp), on the owner's own Read AI account.

Read AI's MCP has no key to paste: it is OAuth 2.1 + PKCE with dynamic client registration
(authorization server https://authn.read.ai/, scopes mcp:execute meeting:read). The owner talks
to the agent only in Telegram, so the login goes over two turns, like skills/silpo:
`connect` prints a login link (sent as an inline button), the owner logs in to Read AI and is
redirected to READAI_REDIRECT_URI (default http://localhost:8765/oauth2/callback — nothing has to
listen there, the page simply fails to open). The owner copies the full address from the browser's
address bar (it contains `?code=…&state=…`) and sends it to the agent; `connect --code` finishes
and makes a test call.

Usage:
  python3 skills/readai/handler.py status
      {"ok": true, "state": "ok", "tools": N}; exit 3 + "action": "connect" if not connected.
  python3 skills/readai/handler.py connect
      Step 1: {"auth_url": "..."} — send it to the owner as an inline button.
  python3 skills/readai/handler.py connect --code "<code or the full address>"
      Step 2: exchanges it, saves the token and lists the tools (test call).
  python3 skills/readai/handler.py tools                 # tool names + one line each
  python3 skills/readai/handler.py schema <tool>         # one tool's input schema
  python3 skills/readai/handler.py call <tool> '<json>'  # call a tool, prints its text result
  python3 skills/readai/handler.py disconnect            # forget the token on this box

Tokens: ~/.config/readai/credentials.json (0600), outside skills/ so a template rollout never wipes
them; never printed. Refresh is automatic and serialized by a file lock: Read AI rotates refresh
tokens, and two refreshes with the same token would invalidate the login.

Exit: 0 ok · 2 bad arguments · 3 not connected / login expired (run connect) · 5 Read AI error
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

MCP_URL = "https://api.read.ai/mcp"
AUTHN = "https://authn.read.ai"
AUTHORIZE_URL = AUTHN + "/oauth2/auth"
TOKEN_URL = AUTHN + "/oauth2/token"
REGISTER_URL = "https://api.read.ai/oauth/register"
SCOPES = "openid email offline_access mcp:execute meeting:read"
REDIRECT = os.environ.get("READAI_REDIRECT_URI") or "http://localhost:8765/oauth2/callback"
HOME = Path(os.environ.get("HOME") or Path.home())
STORE = HOME / ".config" / "readai"
CREDS = STORE / "credentials.json"
PENDING = STORE / "pending.json"
LOCK = STORE / ".lock"
PENDING_TTL = 15 * 60
AGENT_NAME = os.environ.get("AGENT_NAME") or HOME.name
UA = "agent-readai/1.0"


class Fail(Exception):
    def __init__(self, code: int, error: str, **extra):
        super().__init__(error)
        self.code, self.error, self.extra = code, error, extra


def _save(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _load(path: Path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return None


def http(url, data=None, headers=None, form=False, timeout=60):
    """(status, headers-lowercased, body). Test seam: tests replace it."""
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
    req = urllib.request.Request(url, data=body, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise Fail(5, f"network: {e}")


def _short(body: str) -> str:
    return " ".join((body or "").split())[:300]


# ── login ──────────────────────────────────────────────────────────────────────────────────────

def connect_start() -> dict:
    st, _, body = http(REGISTER_URL, {
        "client_name": f"Agent {AGENT_NAME}", "redirect_uris": [REDIRECT],
        "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
        "token_endpoint_auth_method": "none", "scope": SCOPES})
    if st >= 300:
        raise Fail(5, f"register {st}: {_short(body)}")
    client = json.loads(body)
    if not client.get("client_id"):
        raise Fail(5, "register: no client_id in the answer")
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(48)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(16)
    _save(PENDING, {"client": client, "verifier": verifier, "state": state, "at": time.time()})
    q = {"response_type": "code", "client_id": client["client_id"], "redirect_uri": REDIRECT,
         "scope": SCOPES, "code_challenge": challenge, "code_challenge_method": "S256",
         "state": state, "resource": MCP_URL}
    return {"ok": True, "auth_url": AUTHORIZE_URL + "?" + urllib.parse.urlencode(q),
            "next": "send auth_url as an inline button; then connect --code \"<what the owner sent>\""}


def _code_from(arg: str, pending: dict) -> str:
    arg = arg.strip()
    if "code=" in arg or arg.startswith("http"):
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(arg).query or arg.split("?", 1)[-1])
        if "error" in qs:
            raise Fail(3, f"Read AI returned {qs['error'][0]}: {(qs.get('error_description') or [''])[0]}",
                       action="connect")
        state = (qs.get("state") or [None])[0]
        if state and state != pending["state"]:
            raise Fail(3, "state mismatch — this address is from an older link; run connect again",
                       action="connect")
        code = (qs.get("code") or [""])[0]
    else:
        code = arg
    if not code:
        raise Fail(2, "no code in what was sent")
    return code


def connect_finish(arg: str) -> dict:
    p = _load(PENDING)
    if not p:
        raise Fail(3, "no login in progress — run connect first", action="connect")
    if time.time() - p.get("at", 0) > PENDING_TTL:
        raise Fail(3, "the login link expired — run connect again for a new one", action="connect")
    code = _code_from(arg, p)
    client = p["client"]
    data = {"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT,
            "client_id": client["client_id"], "code_verifier": p["verifier"], "resource": MCP_URL}
    if client.get("client_secret"):
        data["client_secret"] = client["client_secret"]
    st, _, body = http(TOKEN_URL, data, form=True)
    if st >= 300:
        raise Fail(3, f"token {st}: {_short(body)} — run connect again", action="connect")
    tok = json.loads(body)
    if not tok.get("access_token"):
        raise Fail(5, "token: no access_token in the answer")
    tok["client"], tok["obtained_at"] = client, time.time()
    _save(CREDS, tok)
    PENDING.unlink(missing_ok=True)
    names = [t.get("name") for t in Session().tools()]
    return {"ok": True, "connected": True, "refresh": bool(tok.get("refresh_token")),
            "tools": len(names), "tool_names": names}


def _access_token() -> str:
    STORE.mkdir(parents=True, exist_ok=True)
    with open(LOCK, "a") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        tok = _load(CREDS)
        if not tok:
            raise Fail(3, "Read AI is not connected", action="connect")
        exp = tok.get("obtained_at", 0) + int(tok.get("expires_in") or 3600) - 60
        if time.time() < exp:
            return tok["access_token"]
        if not tok.get("refresh_token"):
            raise Fail(3, "the login expired and there is no refresh token — run connect", action="connect")
        client = tok["client"]
        data = {"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                "client_id": client["client_id"], "resource": MCP_URL}
        if client.get("client_secret"):
            data["client_secret"] = client["client_secret"]
        st, _, body = http(TOKEN_URL, data, form=True)
        if st in (400, 401):
            raise Fail(3, f"refresh {st}: {_short(body)} — the owner has to log in again", action="connect")
        if st >= 300:
            raise Fail(5, f"refresh {st}: {_short(body)}")
        new = json.loads(body)
        new.setdefault("refresh_token", tok["refresh_token"])
        new["client"], new["obtained_at"] = client, time.time()
        _save(CREDS, new)
        return new["access_token"]


# ── MCP over streamable HTTP ───────────────────────────────────────────────────────────────────

def _parse(body: str, ctype: str):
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
        st, hdr, body = http(MCP_URL, msg, headers=h, timeout=180)
        self.sid = hdr.get("mcp-session-id", self.sid)
        if st == 401:
            raise Fail(3, "Read AI did not accept the login — run connect", action="connect")
        if st == 403:
            raise Fail(3, f"403 {_short(body)} — the login lacks a permission; run connect and allow all",
                       action="connect")
        if notify:
            return None
        if st >= 300:
            raise Fail(5, f"{method} {st}: {_short(body)}")
        res = _parse(body, hdr.get("content-type", ""))
        if res and "error" in res:
            raise Fail(5, f"{method}: {json.dumps(res['error'], ensure_ascii=False)[:600]}")
        return (res or {}).get("result") or {}

    def tools(self):
        return self._rpc("tools/list", {}).get("tools", [])

    def call(self, name, args):
        return self._rpc("tools/call", {"name": name, "arguments": args})


def status() -> dict:
    if not _load(CREDS):
        out = {"ok": False, "state": "not_connected", "action": "connect"}
        if _load(PENDING):
            out["pending_login"] = True
        raise Fail(3, "Read AI is not connected", **out)
    return {"ok": True, "state": "ok", "tools": len(Session().tools())}


def main(argv: list[str] | None = None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    if not a or a[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0 if a else 2
    cmd, rest = a[0], a[1:]
    try:
        if cmd == "status":
            out = status()
        elif cmd == "connect":
            if "--code" in rest:
                i = rest.index("--code")
                if i + 1 >= len(rest):
                    raise Fail(2, "--code needs a value")
                out = connect_finish(rest[i + 1])
            else:
                out = connect_start()
        elif cmd == "disconnect":
            CREDS.unlink(missing_ok=True)
            PENDING.unlink(missing_ok=True)
            out = {"ok": True, "connected": False}
        elif cmd == "tools":
            for t in Session().tools():
                first = (t.get("description") or "").strip().splitlines()
                print(f"- {t['name']}: {first[0][:200] if first else ''}")
            return 0
        elif cmd == "schema":
            if not rest:
                raise Fail(2, "schema <tool>")
            hit = [t for t in Session().tools() if t.get("name") == rest[0]]
            if not hit:
                raise Fail(2, f"no tool {rest[0]} — see `tools`")
            print(json.dumps(hit[0], ensure_ascii=False, indent=1))
            return 0
        elif cmd == "call":
            if not rest:
                raise Fail(2, "call <tool> '<json>'")
            try:
                args = json.loads(rest[1]) if len(rest) > 1 else {}
            except ValueError as e:
                raise Fail(2, f"arguments are not JSON: {e}")
            res = Session().call(rest[0], args)
            for c in res.get("content", []):
                print(c.get("text") if c.get("type") == "text" else json.dumps(c, ensure_ascii=False))
            if not res.get("content") and res.get("structuredContent") is not None:
                print(json.dumps(res["structuredContent"], ensure_ascii=False))
            return 1 if res.get("isError") else 0
        else:
            raise Fail(2, f"unknown command {cmd}")
    except Fail as e:
        print(json.dumps({"ok": False, "error": e.error, **e.extra}, ensure_ascii=False))
        return e.code
    print(json.dumps(out, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
