#!/usr/bin/env python3
"""
Password manager — full custodianship of the owner's credentials via Bitwarden (the `bw` CLI).

⚠ HARD SECURITY RULES (enforced in this skill):
  - Passwords are NEVER printed to stdout — they would land in the agent's terminal / messages.db /
    mempalace. This skill MANAGES the vault (list / add / rotate / get-metadata) but never reveals a
    secret. To USE a credential, the owner opens Bitwarden. The agent stores, generates, rotates, reminds.
  - Auth (BW_CLIENTID / BW_CLIENTSECRET / BW_PASSWORD) lives ONLY in env; never logged. A box
    compromise exposes the whole vault — the owner accepts this when choosing full custodianship,
    so the Bitwarden account is DEDICATED to this registry and holds nothing else.
  - Rotation: the agent GENERATES + STORES a new password in the vault; the HUMAN applies it on the
    actual website (no browser automation). The skill prints "apply on site", never the new value.
  - Bitwarden's CLI generates the password into THIS process (unlike a server-side generator), so the
    value transits memory — that is fine; it is never print()ed, so it never reaches chat/logs.

Commands:
  list [--search Q]            → login titles + ids + usernames (no secrets)
  get <item>                   → title, username, url, updated (NO password)
  add "<title>" --username U [--url URL]
                               → create a login with a freshly GENERATED password (stored, not printed)
  rotate <item>                → generate a NEW password, store it, tell the human to apply on the site

Auth: Bitwarden API key + master password — set BW_CLIENTID, BW_CLIENTSECRET, BW_PASSWORD
(env or ~/.claude/channels/telegram/.env). Optional: BW_REGION=eu (or BW_SERVER=<self-host url>),
BW_FOLDER_ID. Requires the `bw` CLI installed. See SETUP.md.
"""
import argparse
import base64
import json
import os
import subprocess
import sys
from pathlib import Path

# These names match what the `bw` CLI itself reads (BW_CLIENTID/BW_CLIENTSECRET for --apikey login,
# BW_SESSION for unlocked calls) — zero mapping, the CLI picks them straight from the environment.
ENV_KEYS = ("BW_CLIENTID", "BW_CLIENTSECRET", "BW_PASSWORD", "BW_SERVER", "BW_REGION", "BW_FOLDER_ID")
REQUIRED = ("BW_CLIENTID", "BW_CLIENTSECRET", "BW_PASSWORD")
GEN_FLAGS = ["--length", "24", "-u", "-l", "-n", "-s"]  # 24 chars, all character classes


def _load_env() -> None:
    env_path = Path.home() / ".claude/channels/telegram/.env"
    file_vals = {}
    if env_path.exists():
        for line in env_path.read_text().splitlines():
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                file_vals[k.strip()] = v.strip().strip('"').strip("'")
    for k in ENV_KEYS:
        if not os.environ.get(k, "").strip() and file_vals.get(k):
            os.environ[k] = file_vals[k]
    missing = [k for k in REQUIRED if not os.environ.get(k, "").strip()]
    if missing:
        print(f"ERROR: {', '.join(missing)} not set. Provide the Bitwarden API key "
              f"(BW_CLIENTID/BW_CLIENTSECRET) + master password (BW_PASSWORD) in env. See SETUP.md.",
              file=sys.stderr)
        sys.exit(1)


def _run(args, stdin=None, check=True):
    """Run a `bw` command. On error prints STDERR only — stdout may carry an item JSON with a
    password, so it is NEVER echoed."""
    try:
        r = subprocess.run(["bw", *args, "--nointeraction"],
                           input=stdin, capture_output=True, text=True)
    except FileNotFoundError:
        print("ERROR: `bw` (Bitwarden CLI) not installed. See SETUP.md "
              "(`npm i -g @bitwarden/cli`, or download the standalone binary).", file=sys.stderr)
        sys.exit(1)
    if check and r.returncode != 0:
        print(f"ERROR (bw {args[0] if args else ''}): {r.stderr.strip()[:300]}", file=sys.stderr)
        sys.exit(1)
    return r


def _server_url() -> str:
    if os.environ.get("BW_SERVER", "").strip():
        return os.environ["BW_SERVER"].strip()
    if os.environ.get("BW_REGION", "").strip().lower() == "eu":
        return "https://vault.bitwarden.eu"
    return ""  # US default — no `config server` needed


def _unlock() -> None:
    """Ensure logged in (API key) + unlocked; export BW_SESSION so later calls see the vault."""
    url = _server_url()
    if url:
        _run(["config", "server", url], check=False)  # idempotent
    try:
        status = json.loads(_run(["status"], check=False).stdout or "{}")
    except Exception:
        status = {}
    if status.get("status") == "unauthenticated":
        _run(["login", "--apikey"])  # reads BW_CLIENTID / BW_CLIENTSECRET from env
    sess = _run(["unlock", "--passwordenv", "BW_PASSWORD", "--raw"]).stdout.strip()
    if not sess:
        print("ERROR: could not unlock Bitwarden (wrong BW_PASSWORD?).", file=sys.stderr)
        sys.exit(1)
    os.environ["BW_SESSION"] = sess
    _run(["sync"], check=False)


def cmd_list(search):
    args = ["list", "items"]
    if search:
        args += ["--search", search]
    items = json.loads(_run(args).stdout or "[]")
    logins = [it for it in items if it.get("type") == 1]
    if not logins:
        print("No login items.")
        return
    print(f"Logins ({len(logins)}):")
    for it in logins:
        u = (it.get("login") or {}).get("username") or "—"
        print(f"  {it.get('id', '')}  {it.get('name', '—')}  ({u})")


def _get_item(item):
    r = _run(["get", "item", item], check=False)
    if r.returncode != 0:
        print(f"ERROR: {r.stderr.strip()[:200]} — if the name is ambiguous, pass an exact id from `list`.",
              file=sys.stderr)
        sys.exit(1)
    return json.loads(r.stdout)


def cmd_get(item):
    data = _get_item(item)
    login = data.get("login") or {}
    uris = login.get("uris") or []
    url = (uris[0].get("uri") if uris else "") or ""
    print(f"Title:    {data.get('name', '')}")
    print(f"Username: {login.get('username') or '—'}")
    print(f"URL:      {url or '—'}")
    print(f"Updated:  {data.get('revisionDate', '')}")
    print(f"Item id:  {data.get('id', '')}")
    print("Password: (hidden — open in Bitwarden to copy; never shown in chat/logs)")


def cmd_add(title, username, url):
    newpw = _run(["generate", *GEN_FLAGS]).stdout.strip()  # captured, NEVER printed
    item = {
        "organizationId": None, "folderId": os.environ.get("BW_FOLDER_ID") or None,
        "type": 1, "name": title, "notes": None, "favorite": False,
        "login": {"username": username, "password": newpw,
                  "uris": ([{"match": None, "uri": url}] if url else []), "totp": None},
    }
    b64 = base64.b64encode(json.dumps(item).encode()).decode()
    out = _run(["create", "item"], stdin=b64).stdout
    try:
        iid = json.loads(out).get("id", "")
    except Exception:
        iid = ""
    print(f"[+] Created login '{title}'{(' (' + iid + ')') if iid else ''} with a generated password "
          f"(stored in Bitwarden, not shown). Open Bitwarden to view/use it.")


def cmd_rotate(item):
    data = _get_item(item)
    iid = data.get("id", "")
    title = data.get("name", item)
    newpw = _run(["generate", *GEN_FLAGS]).stdout.strip()  # captured, NEVER printed
    data.setdefault("login", {})
    data["login"]["password"] = newpw
    b64 = base64.b64encode(json.dumps(data).encode()).decode()
    _run(["edit", "item", iid], stdin=b64)
    print(f"[+] Rotated '{title}': a new password was generated and stored in Bitwarden (not shown).")
    print("    ⚠ Apply it on the actual website yourself (open Bitwarden to copy). The agent does not log into sites.")


def main():
    p = argparse.ArgumentParser(description="Bitwarden custodian (never prints secrets)")
    sub = p.add_subparsers(dest="cmd", required=True)
    pl = sub.add_parser("list", help="List login titles + ids + usernames (no secrets)")
    pl.add_argument("--search")
    pg = sub.add_parser("get", help="Item metadata: title/username/url (NO password)")
    pg.add_argument("item")
    pa = sub.add_parser("add", help="Create a login with a generated password")
    pa.add_argument("title")
    pa.add_argument("--username", required=True)
    pa.add_argument("--url")
    pr = sub.add_parser("rotate", help="Generate + store a new password (human applies on site)")
    pr.add_argument("item")
    args = p.parse_args()
    _load_env()
    _unlock()
    if args.cmd == "list":
        cmd_list(args.search)
    elif args.cmd == "get":
        cmd_get(args.item)
    elif args.cmd == "add":
        cmd_add(args.title, args.username, args.url)
    elif args.cmd == "rotate":
        cmd_rotate(args.item)


if __name__ == "__main__":
    main()
