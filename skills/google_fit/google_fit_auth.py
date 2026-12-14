#!/usr/bin/env python3
"""
Google Fit (Google Health) OAuth 2.0 — connect the user's Google account.

Commands:
  url               — print the consent URL; the user opens it, signs into Google,
                      and copies the full address of the page it lands on
                      (http://localhost:8080/callback?code=... — the page itself
                      will not load, that is expected)
  exchange <url|code> — exchange the pasted URL (or bare code) for tokens
  refresh           — force a token refresh using the stored refresh_token
  status            — show current token validity

Creds come from YOUR Google OAuth client (Desktop type):
  $GOOGLE_CLIENT_ID / $GOOGLE_CLIENT_SECRET, else ~/.config/agent-mvp/google-client.json
Tokens are stored in ~/.config/google_fit/tokens.json
"""
import json
import os
import subprocess
import sys
import urllib.parse
from datetime import datetime, timezone, timedelta
from pathlib import Path

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKENS_FILE = Path.home() / ".config" / "google_fit" / "tokens.json"

# Desktop-type OAuth clients accept any loopback redirect. Nothing listens there: after
# consent the browser shows "can't connect" and the address bar holds ?code=... — copy that
# whole URL back. Override with GOOGLE_FIT_REDIRECT_URI if your client uses another.
REDIRECT_URI = os.environ.get(
    "GOOGLE_FIT_REDIRECT_URI", "http://localhost:8080/callback"
)

# Read-only health scopes. Override GOOGLE_FIT_SCOPES (space-separated) to match EXACTLY
# what you enabled on the OAuth consent screen.
DEFAULT_SCOPES = (
    "https://www.googleapis.com/auth/fitness.activity.read "
    "https://www.googleapis.com/auth/fitness.heart_rate.read "
    "https://www.googleapis.com/auth/fitness.sleep.read "
    "https://www.googleapis.com/auth/fitness.body.read"
)
SCOPES = os.environ.get("GOOGLE_FIT_SCOPES", DEFAULT_SCOPES)

CLIENT_JSON_CANDIDATES = [
    Path.home() / ".config" / "agent-mvp" / "google-client.json",
    Path.home() / ".config" / "gogcli" / "google-client.json",
]


def load_client() -> dict:
    cid = os.environ.get("GOOGLE_CLIENT_ID", "").strip()
    csec = os.environ.get("GOOGLE_CLIENT_SECRET", "").strip()
    if cid and csec:
        return {"client_id": cid, "client_secret": csec}
    for path in CLIENT_JSON_CANDIDATES:
        if path.exists():
            raw = json.loads(path.read_text())
            node = raw.get("web") or raw.get("installed") or raw
            cid = node.get("client_id", "")
            csec = node.get("client_secret", "")
            if cid and csec:
                return {"client_id": cid, "client_secret": csec}
    print(
        "[-] Google OAuth client not found. Need $GOOGLE_CLIENT_ID/$GOOGLE_CLIENT_SECRET "
        "or ~/.config/agent-mvp/google-client.json",
        file=sys.stderr,
    )
    sys.exit(1)


def save_tokens(data: dict) -> None:
    existing = json.loads(TOKENS_FILE.read_text()) if TOKENS_FILE.exists() else {}
    expires_in = int(data.get("expires_in", 3600))
    out = {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or existing.get("refresh_token", ""),
        "scope": data.get("scope", existing.get("scope", SCOPES)),
        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat(),
    }
    TOKENS_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKENS_FILE.write_text(json.dumps(out, indent=2))
    TOKENS_FILE.chmod(0o600)


def load_tokens() -> dict:
    return json.loads(TOKENS_FILE.read_text()) if TOKENS_FILE.exists() else {}


def _post(payload: dict) -> dict:
    args = ["curl", "-s", "-X", "POST", TOKEN_URL,
            "-H", "Content-Type: application/x-www-form-urlencoded"]
    for k, v in payload.items():
        args += ["--data-urlencode", f"{k}={v}"]
    result = subprocess.run(args, capture_output=True, text=True)
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"Bad token response: {result.stdout[:200]}")
    if "error" in data:
        raise RuntimeError(f"Token error: {data}")
    return data


def _extract_code(arg: str) -> str:
    arg = arg.strip()
    if "code=" in arg:
        parsed = urllib.parse.urlparse(arg)
        query = parsed.query or arg
        qs = urllib.parse.parse_qs(query)
        if "code" in qs:
            return qs["code"][0]
    return urllib.parse.unquote(arg)


def cmd_url() -> None:
    client = load_client()
    params = {
        "client_id": client["client_id"],
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "scope": SCOPES,
        "access_type": "offline",
        "include_granted_scopes": "true",
        "prompt": "consent",
        "state": "google_fit",
    }
    url = AUTH_URL + "?" + urllib.parse.urlencode(params)
    print("[>] Open in a browser, sign into Google, allow access:")
    print(f"\n    {url}\n")
    print("[*] The browser then lands on a localhost page that will not load — copy the full")
    print("    address from the address bar and run:")
    print("    python skills/google_fit/google_fit_auth.py exchange '<full url>'")


def cmd_exchange(code_arg: str) -> None:
    client = load_client()
    code = _extract_code(code_arg)
    data = _post({
        "code": code,
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "redirect_uri": REDIRECT_URI,
        "grant_type": "authorization_code",
    })
    save_tokens(data)
    has_refresh = bool(load_tokens().get("refresh_token"))
    print(f"[+] Connected. Tokens saved to {TOKENS_FILE}")
    print(f"    refresh_token: {'present' if has_refresh else 'MISSING — re-run `url` (needs prompt=consent)'}")
    print(f"    scopes: {data.get('scope', SCOPES)}")


def cmd_refresh() -> None:
    client = load_client()
    tokens = load_tokens()
    if not tokens.get("refresh_token"):
        print("[-] No refresh_token. Run: google_fit_auth.py url", file=sys.stderr)
        sys.exit(1)
    data = _post({
        "refresh_token": tokens["refresh_token"],
        "client_id": client["client_id"],
        "client_secret": client["client_secret"],
        "grant_type": "refresh_token",
    })
    save_tokens(data)
    print("[+] Token refreshed.")


def cmd_status() -> None:
    tokens = load_tokens()
    if not tokens:
        print("[-] Not connected. Run: google_fit_auth.py url")
        return
    expires = tokens.get("expires_at", "?")
    print(f"access_token:  ...{tokens['access_token'][-8:]}")
    print(f"expires_at:    {expires}")
    print(f"refresh_token: {'present' if tokens.get('refresh_token') else 'MISSING'}")
    print(f"scopes:        {tokens.get('scope', '?')}")
    try:
        secs = int((datetime.fromisoformat(expires) - datetime.now(timezone.utc)).total_seconds())
        print("STATUS: EXPIRED — auto-refreshes on next call" if secs < 0
              else f"STATUS: valid for {secs // 60} min")
    except Exception:
        pass


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: google_fit_auth.py {url|exchange <code>|refresh|status}", file=sys.stderr)
        sys.exit(2)
    cmd = sys.argv[1]
    if cmd == "url":
        cmd_url()
    elif cmd == "exchange":
        if len(sys.argv) < 3:
            print("usage: google_fit_auth.py exchange <code>", file=sys.stderr)
            sys.exit(2)
        cmd_exchange(" ".join(sys.argv[2:]))
    elif cmd == "refresh":
        cmd_refresh()
    elif cmd == "status":
        cmd_status()
    else:
        print("usage: google_fit_auth.py {url|exchange <code>|refresh|status}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
