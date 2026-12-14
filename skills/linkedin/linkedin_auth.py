#!/usr/bin/env python3
"""
LinkedIn OAuth 2.0 — connect the member's LinkedIn account for POSTING (post-only).

Scope: openid profile w_member_social → publish posts/comments/likes on the member's behalf.
(These are LinkedIn's self-serve "Sign In" + "Share on LinkedIn" products — NO partner review.
DMs, feed reading, connections and analytics are partner-only and OUT of scope.)

Commands:
  url               — consent URL; the member opens it, authorizes, copies the
                      full address of the page it lands on (http://localhost:8080/callback?code=...;
                      the page itself will not load, that is expected)
  exchange <url|code> — exchange the URL (or bare code) for a token (also fetches the author URN)
  refresh           — refresh the access token (if a refresh_token was issued)
  status            — token validity + connected member

App creds = YOUR LinkedIn app (developer portal): $LINKEDIN_CLIENT_ID / $LINKEDIN_CLIENT_SECRET
(or ~/.claude/channels/telegram/.env).
Tokens + author URN stored in ~/.config/linkedin/tokens.json.
"""
import json
import os
import sys
import urllib.parse
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta
from pathlib import Path

AUTH_URL = "https://www.linkedin.com/oauth/v2/authorization"
TOKEN_URL = "https://www.linkedin.com/oauth/v2/accessToken"
USERINFO_URL = "https://api.linkedin.com/v2/userinfo"
TOKENS_FILE = Path.home() / ".config" / "linkedin" / "tokens.json"
REDIRECT_URI = os.environ.get("LINKEDIN_REDIRECT_URI", "http://localhost:8080/callback")
SCOPE = os.environ.get("LINKEDIN_SCOPE", "openid profile w_member_social")


def _load_client() -> tuple[str, str]:
    cid = os.environ.get("LINKEDIN_CLIENT_ID", "").strip()
    csec = os.environ.get("LINKEDIN_CLIENT_SECRET", "").strip()
    if not (cid and csec):
        env_path = Path.home() / ".claude/channels/telegram/.env"
        if env_path.exists():
            for line in env_path.read_text().splitlines():
                line = line.strip()
                if line.startswith("LINKEDIN_CLIENT_ID=") and not cid:
                    cid = line.split("=", 1)[1].strip()
                elif line.startswith("LINKEDIN_CLIENT_SECRET=") and not csec:
                    csec = line.split("=", 1)[1].strip()
    if not (cid and csec):
        print("ERROR: LINKEDIN_CLIENT_ID / LINKEDIN_CLIENT_SECRET not set (your LinkedIn app). See SETUP.md.",
              file=sys.stderr)
        sys.exit(1)
    return cid, csec


def load_tokens() -> dict:
    return json.loads(TOKENS_FILE.read_text()) if TOKENS_FILE.exists() else {}


def save_tokens(data: dict, author: str | None = None) -> None:
    existing = load_tokens()
    expires_in = int(data.get("expires_in", 5184000))  # ~60 days
    out = {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or existing.get("refresh_token", ""),
        "author": author or existing.get("author", ""),
        "scope": data.get("scope", existing.get("scope", SCOPE)),
        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat(),
    }
    TOKENS_FILE.parent.mkdir(parents=True, exist_ok=True)
    TOKENS_FILE.write_text(json.dumps(out, indent=2))
    TOKENS_FILE.chmod(0o600)


def _post_form(payload: dict) -> dict:
    body = urllib.parse.urlencode(payload).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        raise RuntimeError(f"Token error {e.code}: {e.read().decode()[:300]}")
    if "access_token" not in data:
        raise RuntimeError(f"Token error: {data}")
    return data


def _fetch_author(access_token: str) -> str:
    req = urllib.request.Request(USERINFO_URL)
    req.add_header("Authorization", f"Bearer {access_token}")
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            info = json.loads(r.read())
        sub = info.get("sub", "")
        return f"urn:li:person:{sub}" if sub else ""
    except Exception as e:
        print(f"WARN: could not fetch author URN (need openid+profile scope): {e}", file=sys.stderr)
        return ""


def _extract_code(arg: str) -> str:
    arg = arg.strip()
    if "code=" in arg:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(arg).query or arg)
        if "code" in qs:
            return qs["code"][0]
    return urllib.parse.unquote(arg)


def get_access_token() -> str:
    """Return a usable access token, refreshing if expired and a refresh_token exists.
    Imported by linkedin_client.py."""
    t = load_tokens()
    if not t.get("access_token"):
        print("ERROR: LinkedIn not connected. Run: linkedin_auth.py url  then  exchange <code>", file=sys.stderr)
        sys.exit(1)
    try:
        expired = datetime.fromisoformat(t["expires_at"]) <= datetime.now(timezone.utc)
    except Exception:
        expired = False
    if expired and t.get("refresh_token"):
        cid, csec = _load_client()
        try:
            data = _post_form({"grant_type": "refresh_token", "refresh_token": t["refresh_token"],
                               "client_id": cid, "client_secret": csec})
            save_tokens(data)
            return data["access_token"]
        except Exception as e:
            print(f"WARN: refresh failed ({e}); using stored token (re-auth if it 401s).", file=sys.stderr)
    return t["access_token"]


def cmd_url() -> None:
    cid, _ = _load_client()
    params = {"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT_URI,
              "scope": SCOPE, "state": "linkedin"}
    print("[>] Open in a browser, sign into LinkedIn, allow access:")
    print(f"\n    {AUTH_URL}?{urllib.parse.urlencode(params)}\n")
    print("[*] The browser then lands on a localhost page that will not load — copy the full")
    print("    address from the address bar and run:")
    print("    python skills/linkedin/linkedin_auth.py exchange '<full url>'")


def cmd_exchange(code_arg: str) -> None:
    cid, csec = _load_client()
    code = _extract_code(code_arg)
    data = _post_form({"grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT_URI,
                       "client_id": cid, "client_secret": csec})
    author = _fetch_author(data["access_token"])
    save_tokens(data, author)
    print(f"[+] Connected. Token saved to {TOKENS_FILE}")
    print(f"    author: {author or 'UNKNOWN (userinfo failed — check openid/profile scope)'}")
    print(f"    refresh_token: {'present' if load_tokens().get('refresh_token') else 'none (re-auth ~every 60 days)'}")


def cmd_refresh() -> None:
    t = load_tokens()
    if not t.get("refresh_token"):
        print("[-] No refresh_token. Re-run: url + exchange.", file=sys.stderr)
        sys.exit(1)
    cid, csec = _load_client()
    data = _post_form({"grant_type": "refresh_token", "refresh_token": t["refresh_token"],
                       "client_id": cid, "client_secret": csec})
    save_tokens(data)
    print("[+] Token refreshed.")


def cmd_status() -> None:
    t = load_tokens()
    if not t:
        print("[-] Not connected. Run: linkedin_auth.py url")
        return
    exp = t.get("expires_at", "?")
    print(f"access_token:  ...{t['access_token'][-8:]}")
    print(f"author:        {t.get('author', '?')}")
    print(f"expires_at:    {exp}")
    print(f"refresh_token: {'present' if t.get('refresh_token') else 'none'}")
    try:
        secs = int((datetime.fromisoformat(exp) - datetime.now(timezone.utc)).total_seconds())
        print("STATUS: EXPIRED — re-auth (url + exchange)" if secs < 0 else f"STATUS: valid ~{secs // 86400} days")
    except Exception:
        pass


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: linkedin_auth.py {url|exchange <code>|refresh|status}", file=sys.stderr)
        sys.exit(2)
    c = sys.argv[1]
    if c == "url":
        cmd_url()
    elif c == "exchange":
        if len(sys.argv) < 3:
            print("usage: linkedin_auth.py exchange <code>", file=sys.stderr)
            sys.exit(2)
        cmd_exchange(" ".join(sys.argv[2:]))
    elif c == "refresh":
        cmd_refresh()
    elif c == "status":
        cmd_status()
    else:
        print("usage: linkedin_auth.py {url|exchange <code>|refresh|status}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
