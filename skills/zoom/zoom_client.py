#!/usr/bin/env python3
"""
Zoom client — create / list / get / delete meetings on the client's OWN Zoom account via
Server-to-Server OAuth (account-level, no per-user browser flow).

Commands (see `status` FIRST on any Zoom problem — it prints STATE=):
  status                          → STATE= line: ok · no_creds · bad_creds · no_scope · transient
  connect --account-id A --client-id C [--user EMAIL]   (Client Secret on stdin)
                                  → test the creds against Zoom, store them only if they work
  create "<topic>" [--start <ISO>] [--duration <min>] [--tz <TZ>] [--agenda "..."]
                                  → create a scheduled meeting; prints join_url + start_url
  list [--limit N]                → upcoming meetings
  get <meetingId>                 → one meeting's details (join_url, start_time)
  delete <meetingId>              → delete a meeting

Auth: the CLIENT's own Server-to-Server OAuth app (see SETUP.md). Stored by `connect` in
~/.config/zoom/credentials.json (600) {"account_id", "client_id", "client_secret", "user"};
without it, ZOOM_ACCOUNT_ID / ZOOM_CLIENT_ID / ZOOM_CLIENT_SECRET from env or
~/.claude/channels/telegram/.env (older installs).
A token is fetched fresh each run (1h, no refresh).
Docs: https://developers.zoom.us/docs/api/   (scope: meeting:write)

Tip: pair with google_calendar — create the Zoom meeting here, then put join_url into a
calendar event via the gog skill.
"""
import argparse
import base64
import hashlib
import json
import os
import sys
import urllib.parse
import urllib.request
import urllib.error
from pathlib import Path

OAUTH_URL = "https://zoom.us/oauth/token"
API = "https://api.zoom.us/v2"
CREDS_FILE = Path.home() / ".config" / "zoom" / "credentials.json"
ENV_NAMES = {"account_id": "ZOOM_ACCOUNT_ID", "client_id": "ZOOM_CLIENT_ID",
             "client_secret": "ZOOM_CLIENT_SECRET", "user": "ZOOM_USER"}


class ZoomError(RuntimeError):
    """Carries the HTTP status so callers branch on it instead of on message text."""

    def __init__(self, status: int, message: str):
        super().__init__(f"{status}: {message}")
        self.status = status
        self.message = message


def _env_file_value(name: str) -> str:
    env_path = Path.home() / ".claude/channels/telegram/.env"
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def load_creds() -> dict:
    stored = {}
    if CREDS_FILE.exists():
        try:
            stored = json.loads(CREDS_FILE.read_text()) or {}
        except Exception:
            stored = {}
    creds = {}
    for key, env in ENV_NAMES.items():
        # The file `connect` wrote wins: it is the only path that tested the creds first.
        creds[key] = (str(stored.get(key) or "").strip() or os.environ.get(env, "").strip()
                      or _env_file_value(env))
    return creds


def write_creds(creds: dict) -> Path:
    CREDS_FILE.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(CREDS_FILE.parent, 0o700)
    tmp = CREDS_FILE.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({k: creds.get(k, "") for k in ENV_NAMES}, f)
    os.replace(tmp, CREDS_FILE)
    os.chmod(CREDS_FILE, 0o600)
    return CREDS_FILE


def fingerprint(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()[:12]


def _http(req: urllib.request.Request):
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            raw = r.read()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")[:300]
        raise ZoomError(e.code, body) from None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise ZoomError(0, f"network: {e}") from None


def fetch_token(creds: dict) -> dict:
    """POST account_credentials → {"access_token", "scope", ...}. Raises ZoomError."""
    basic = base64.b64encode(f"{creds['client_id']}:{creds['client_secret']}".encode()).decode()
    body = urllib.parse.urlencode({"grant_type": "account_credentials",
                                   "account_id": creds["account_id"]}).encode()
    req = urllib.request.Request(OAUTH_URL, data=body, method="POST")
    req.add_header("Authorization", f"Basic {basic}")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    data = _http(req)
    if "access_token" not in data:
        raise ZoomError(400, f"no access_token in reply: {str(data)[:200]}")
    return data


def can_write_meetings(scope: str) -> bool:
    # Classic scopes say `meeting:write` / `meeting:write:admin`; granular ones say
    # `meeting:write:meeting` / `meeting:write:meeting:admin`. Both contain the prefix.
    return "meeting:write" in (scope or "")


def classify(creds: dict) -> tuple:
    """(STATE, human explanation, access_token or ""). Branch on STATE, never on raw messages."""
    if not (creds.get("account_id") and creds.get("client_id") and creds.get("client_secret")):
        return "no_creds", ("Zoom not connected: no Account ID / Client ID / Client Secret stored. "
                            "The client creates a Server-to-Server OAuth app — SETUP.md step 1."), ""
    try:
        tok = fetch_token(creds)
    except ZoomError as e:
        if e.status in (400, 401, 403):
            return "bad_creds", (f"Zoom refused the credentials ({e.status}). Usually a typo in one of "
                                 "the three values, or the app is not ACTIVATED (Activation tab)."), ""
        return "transient", f"Zoom unreachable or erroring ({e.status}) — retry later.", ""
    if not can_write_meetings(tok.get("scope", "")):
        return "no_scope", ("Credentials work, but the app has no meeting:write scope — in the app "
                            "→ Scopes → add Meeting › create (meeting:write) and save. Nothing to resend."), ""
    return "ok", "Zoom connected: token issued with meeting:write.", tok["access_token"]


def probe(creds: dict | None = None) -> tuple:
    state, why, _ = classify(creds if creds is not None else load_creds())
    return state, why


def get_token() -> str:
    state, why, token = classify(load_creds())
    if state != "ok":
        print(f"STATE={state}\nERROR {why}", file=sys.stderr)
        sys.exit(1)
    return token


def api(method: str, path: str, token: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(API + path, data=data, method=method)
    req.add_header("Authorization", f"Bearer {token}")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        return _http(req)
    except ZoomError as e:
        print(f"ERROR {e.status}: {e.message}", file=sys.stderr)
        sys.exit(1)


def _user() -> str:
    return urllib.parse.quote(load_creds().get("user") or "me", safe="@")


def default_tz() -> str:
    return os.environ.get("AGENT_TIMEZONE") or os.environ.get("TZ") or "UTC"


def build_create_body(args) -> dict:
    body = {"topic": args.topic, "type": 2}  # 2 = scheduled meeting
    if args.start:
        s = args.start.strip()
        if len(s) == 16:  # YYYY-MM-DDTHH:MM -> add seconds
            s += ":00"
        body["start_time"] = s
        body["timezone"] = args.tz or default_tz()
    if args.duration:
        body["duration"] = args.duration
    if args.agenda:
        body["agenda"] = args.agenda
    return body


def cmd_create(token, args):
    res = api("POST", f"/users/{_user()}/meetings", token, build_create_body(args))
    print(f"[+] Created meeting {res.get('id', '')}: {res.get('topic', '')}")
    print(f"    start:     {res.get('start_time', '(no fixed time)')}  {res.get('timezone', '')}")
    print(f"    join_url:  {res.get('join_url', '')}")
    if res.get("password"):
        print(f"    passcode:  {res.get('password')}")
    print(f"    start_url: {res.get('start_url', '')[:90]}")


def cmd_list(token, limit):
    res = api("GET", f"/users/{_user()}/meetings?type=upcoming&page_size={limit}", token)
    mtgs = res.get("meetings", [])
    if not mtgs:
        print("No upcoming meetings.")
        return
    print(f"Upcoming meetings ({len(mtgs)}):")
    for m in mtgs:
        print(f"  {str(m.get('id','')):<12} {m.get('start_time', '(no time)'):<22} {m.get('topic', '')}")
        print(f"               {m.get('join_url', '')}")


def cmd_get(token, mid):
    m = api("GET", f"/meetings/{mid}", token)
    print(f"Meeting {m.get('id')}: {m.get('topic', '')}")
    print(f"  start: {m.get('start_time', '')}  duration: {m.get('duration', '')}min  tz: {m.get('timezone', '')}")
    print(f"  join_url:  {m.get('join_url', '')}")


def cmd_delete(token, mid):
    api("DELETE", f"/meetings/{mid}", token)
    print(f"[+] Deleted meeting {mid}")


def cmd_status() -> int:
    state, why = probe()
    print(f"STATE={state}")
    print(why)
    return 0 if state == "ok" else 1


def cmd_connect(args, stream=None) -> int:
    stream = stream if stream is not None else sys.stdin
    if stream.isatty():
        print("ERROR pipe the Client Secret on stdin: printf %s '<secret>' | python3 "
              "skills/zoom/zoom_client.py connect --account-id <A> --client-id <C>", file=sys.stderr)
        return 2
    secret = stream.read().strip()
    acct, cid = (args.account_id or "").strip(), (args.client_id or "").strip()
    if not secret or any(ch.isspace() for ch in secret):
        print("ERROR stdin holds no single Client Secret (empty, or it contains spaces)", file=sys.stderr)
        return 2
    if not acct or not cid or any(ch.isspace() for ch in acct + cid):
        print("ERROR --account-id and --client-id are required, without spaces", file=sys.stderr)
        return 2
    creds = {"account_id": acct, "client_id": cid, "client_secret": secret,
             "user": (args.user or "").strip()}
    state, why = probe(creds)
    why = why.replace(secret, "***")
    saved = state in ("ok", "no_scope")  # the creds authenticate: keep them
    print(f"STATE={state}")
    if saved:
        print(f"saved to {write_creds(creds)} (secret sha256 {fingerprint(secret)})")
    else:
        print(f"NOT saved (secret sha256 {fingerprint(secret)})")
    print(why)
    return 0 if state == "ok" else 1


def main(argv=None):
    p = argparse.ArgumentParser(description="Zoom Server-to-Server OAuth client (meetings)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="STATE= of the Zoom connection")
    pn = sub.add_parser("connect", help="Store the client's S2S creds (Client Secret on stdin)")
    pn.add_argument("--account-id", required=True)
    pn.add_argument("--client-id", required=True)
    pn.add_argument("--user", help="host email (default: the app owner, 'me')")
    pc = sub.add_parser("create", help="Create a scheduled meeting")
    pc.add_argument("topic")
    pc.add_argument("--start", help="ISO start, e.g. 2026-06-20T15:00:00 (omit = no fixed time)")
    pc.add_argument("--duration", type=int, help="duration in minutes")
    pc.add_argument("--tz", help="timezone (default $AGENT_TIMEZONE, else $TZ, else UTC)")
    pc.add_argument("--agenda")
    pl = sub.add_parser("list", help="Upcoming meetings")
    pl.add_argument("--limit", type=int, default=20)
    pg = sub.add_parser("get", help="Meeting details")
    pg.add_argument("meeting_id")
    pd = sub.add_parser("delete", help="Delete a meeting")
    pd.add_argument("meeting_id")
    args = p.parse_args(argv)
    if args.cmd == "status":
        return cmd_status()
    if args.cmd == "connect":
        return cmd_connect(args)
    token = get_token()
    if args.cmd == "create":
        cmd_create(token, args)
    elif args.cmd == "list":
        cmd_list(token, args.limit)
    elif args.cmd == "get":
        cmd_get(token, args.meeting_id)
    elif args.cmd == "delete":
        cmd_delete(token, args.meeting_id)
    return 0


if __name__ == "__main__":
    sys.exit(main())
