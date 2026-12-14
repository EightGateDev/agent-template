#!/usr/bin/env python3
"""
TickTick OAuth 2.0 — connect the user's TickTick account (tasks read/write).

Commands:
  url               — print the consent URL; the user opens it, signs into TickTick,
                      and copies the full address of the page it lands on
                      (http://localhost:8080/callback?code=... — the page itself
                      will not load, that is expected)
  exchange <url|code> — exchange the pasted URL (or bare code) for an access token
  refresh           — try to refresh using a stored refresh_token (TickTick usually
                      does NOT issue one — then just re-run url + exchange)
  status            — show current token validity

App creds come from YOUR TickTick app (register it at developer.ticktick.com):
  $TICKTICK_CLIENT_ID / $TICKTICK_CLIENT_SECRET   (or ~/.claude/channels/telegram/.env)
Tokens are stored in ~/.config/ticktick/tokens.json
"""
import base64
import json
import os
import sys
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path

AUTH_URL = "https://ticktick.com/oauth/authorize"
TOKEN_URL = "https://ticktick.com/oauth/token"
TOKENS_FILE = Path.home() / ".config" / "ticktick" / "tokens.json"

# Nothing listens on this address: after consent the browser shows "can't connect" and the
# address bar holds ?code=... — copy that whole URL back. It must be registered as the
# redirect URL on your TickTick app. Override with TICKTICK_REDIRECT_URI.
REDIRECT_URI = os.environ.get(
    "TICKTICK_REDIRECT_URI", "http://localhost:8080/callback"
)
SCOPE = os.environ.get("TICKTICK_SCOPE", "tasks:write tasks:read")


def _load_client() -> tuple[str, str]:
    cid = os.environ.get("TICKTICK_CLIENT_ID", "").strip()
    csec = os.environ.get("TICKTICK_CLIENT_SECRET", "").strip()
    if not (cid and csec):
        env_path = Path.home() / ".claude/channels/telegram/.env"
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if line.startswith("TICKTICK_CLIENT_ID=") and not cid:
                    cid = line.split("=", 1)[1].strip()
                elif line.startswith("TICKTICK_CLIENT_SECRET=") and not csec:
                    csec = line.split("=", 1)[1].strip()
    if not (cid and csec):
        print(
            "ERROR: TICKTICK_CLIENT_ID / TICKTICK_CLIENT_SECRET not set. Your TickTick "
            "app creds must be in env or ~/.claude/channels/telegram/.env. See SETUP.md.",
            file=sys.stderr,
        )
        sys.exit(1)
    return cid, csec


def save_tokens(data: dict) -> None:
    existing = json.loads(TOKENS_FILE.read_text()) if TOKENS_FILE.exists() else {}
    expires_in = int(data.get("expires_in", 15552000))  # TickTick default ~180 days
    out = {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or existing.get("refresh_token", ""),
        "scope": data.get("scope", existing.get("scope", SCOPE)),
        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat(),
    }
    TOKENS_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKENS_FILE.write_text(json.dumps(out, indent=2))
    TOKENS_FILE.chmod(0o600)


def load_tokens() -> dict:
    return json.loads(TOKENS_FILE.read_text()) if TOKENS_FILE.exists() else {}


def _token_post(form: dict) -> dict:
    cid, csec = _load_client()
    basic = base64.b64encode(f"{cid}:{csec}".encode()).decode()
    body = urllib.parse.urlencode(form).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    req.add_header("Authorization", f"Basic {basic}")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Token error {e.code}: {e.read().decode()[:300]}")
    if "access_token" not in data:
        raise RuntimeError(f"Token error: {data}")
    return data


def _extract_code(arg: str) -> str:
    arg = arg.strip()
    if "code=" in arg:
        parsed = urllib.parse.urlparse(arg)
        qs = urllib.parse.parse_qs(parsed.query or arg)
        if "code" in qs:
            return qs["code"][0]
    return urllib.parse.unquote(arg)


def get_access_token() -> str:
    """Return a usable access token, refreshing if expired and a refresh_token exists.
    Imported by ticktick_client.py."""
    tokens = load_tokens()
    if not tokens.get("access_token"):
        print("ERROR: TickTick not connected. Run: ticktick_auth.py url  then  exchange <code>",
              file=sys.stderr)
        sys.exit(1)
    try:
        expired = datetime.fromisoformat(tokens["expires_at"]) <= datetime.now(timezone.utc)
    except Exception:
        expired = False
    if expired and tokens.get("refresh_token"):
        try:
            data = _token_post({
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh_token"],
                "scope": tokens.get("scope", SCOPE),
            })
            save_tokens(data)
            return data["access_token"]
        except Exception as e:
            print(f"WARN: refresh failed ({e}); using stored token (re-auth if it 401s).",
                  file=sys.stderr)
    return tokens["access_token"]


def cmd_url() -> None:
    cid, _ = _load_client()
    params = {
        "client_id": cid,
        "scope": SCOPE,
        "response_type": "code",
        "redirect_uri": REDIRECT_URI,
        "state": "ticktick",
    }
    url = AUTH_URL + "?" + urllib.parse.urlencode(params)
    print("[>] Open in a browser, sign into TickTick, allow access:")
    print(f"\n    {url}\n")
    print("[*] The browser then lands on a localhost page that will not load — copy the full")
    print("    address from the address bar and run:")
    print("    python skills/ticktick/ticktick_auth.py exchange '<full url>'")


def cmd_exchange(code_arg: str) -> None:
    code = _extract_code(code_arg)
    data = _token_post({
        "grant_type": "authorization_code",
        "code": code,
        "scope": SCOPE,
        "redirect_uri": REDIRECT_URI,
    })
    save_tokens(data)
    has_refresh = bool(load_tokens().get("refresh_token"))
    print(f"[+] Connected. Token saved to {TOKENS_FILE}")
    print(f"    refresh_token: {'present' if has_refresh else 'NONE (TickTick norm) — re-run url+exchange when it expires (~6 months)'}")


def cmd_refresh() -> None:
    tokens = load_tokens()
    if not tokens.get("refresh_token"):
        print("[-] No refresh_token (TickTick usually doesn't issue one). Re-run: url + exchange.",
              file=sys.stderr)
        sys.exit(1)
    data = _token_post({
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "scope": tokens.get("scope", SCOPE),
    })
    save_tokens(data)
    print("[+] Token refreshed.")


def cmd_status() -> None:
    tokens = load_tokens()
    if not tokens:
        print("[-] Not connected. Run: ticktick_auth.py url")
        return
    expires = tokens.get("expires_at", "?")
    print(f"access_token:  ...{tokens['access_token'][-8:]}")
    print(f"expires_at:    {expires}")
    print(f"refresh_token: {'present' if tokens.get('refresh_token') else 'NONE (re-auth when expired)'}")
    print(f"scope:         {tokens.get('scope', '?')}")
    try:
        secs = int((datetime.fromisoformat(expires) - datetime.now(timezone.utc)).total_seconds())
        print("STATUS: EXPIRED — re-auth (url + exchange)" if secs < 0 else f"STATUS: valid for ~{secs // 86400} days")
    except Exception:
        pass


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: ticktick_auth.py {url|exchange <code>|refresh|status}", file=sys.stderr)
        sys.exit(2)
    cmd = sys.argv[1]
    if cmd == "url":
        cmd_url()
    elif cmd == "exchange":
        if len(sys.argv) < 3:
            print("usage: ticktick_auth.py exchange <code>", file=sys.stderr)
            sys.exit(2)
        cmd_exchange(" ".join(sys.argv[2:]))
    elif cmd == "refresh":
        cmd_refresh()
    elif cmd == "status":
        cmd_status()
    else:
        print("usage: ticktick_auth.py {url|exchange <code>|refresh|status}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
