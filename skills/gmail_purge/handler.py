#!/usr/bin/env python3
"""Permanently delete messages that are ALREADY in the owner's Gmail trash (users.messages.batchDelete).

Moving mail to the trash works with the everyday Gmail token (gmail.modify). Deleting it for good does
not: Google allows batchDelete only with the full-mail permission `https://mail.google.com/`. That
permission is requested by a separate connection — a gog client named `gmail_purge` — so the
everyday Gmail/Calendar token (the `default` bucket) is never re-consented or replaced.

Safety: the skill only ever touches messages that carry the TRASH label (messages.list with
labelIds=TRASH). Inbox, archive and everything else are out of its reach. Without --apply it only counts.

Usage:
  python3 skills/gmail_purge/handler.py status [--account EMAIL]
      Connected? {"ok": true, "account": "...", "trash_total": N}; exit 3 + "action": "connect" if not.
  python3 skills/gmail_purge/handler.py connect --account EMAIL
      Step 1: prints {"auth_url": "..."} — send it to the owner as an inline button.
  python3 skills/gmail_purge/handler.py connect --account EMAIL --code "<full URL>"
      Step 2: the owner opens auth_url, allows access, and the browser lands on a localhost page that does not
      load; the full address from the address bar goes here. Exchanges it and checks the permission.
  python3 skills/gmail_purge/handler.py purge (--query "<Gmail search>" | --all) [--max N] [--apply]
      Without --apply: how many trashed messages match + a few samples (from, subject, date). Nothing deleted.
      With --apply: deletes those messages for good, 1000 per call; prints {"deleted": N}.
      --query is a normal Gmail search, applied INSIDE the trash only (e.g. "category:promotions older_than:1y").
      --all = the whole trash.

Exit: 0 ok · 2 bad arguments/config · 3 not connected or the permission is missing (run connect)
      · 5 Google error
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("HOME") or Path.home())
STATE_DIR = HOME / ".config" / "gmail_purge"
GOG_CLIENT = os.environ.get("GMAIL_PURGE_GOG_CLIENT", "gmail_purge")
SCOPE_FULL = "https://mail.google.com/"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
API = "https://gmail.googleapis.com/gmail/v1/users/me"
BATCH = 1000          # batchDelete accepts up to 1000 ids
SAMPLES = 3
RETRIES = 6


class Fail(Exception):
    def __init__(self, code: int, error: str, **extra):
        super().__init__(error)
        self.code, self.error, self.extra = code, error, extra


# --- gog -----------------------------------------------------------------------------------------

def gog_bin() -> str:
    for cand in (shutil.which("gog"), str(HOME / ".local/bin/gog"), "/usr/local/bin/gog"):
        if cand and os.access(cand, os.X_OK):
            return cand
    raise Fail(2, "gog не знайдено на сервері")


def gog_env() -> dict:
    env = dict(os.environ)
    if not env.get("GOG_KEYRING_PASSWORD"):
        pw = HOME / ".config" / "agent-mvp" / "keyring-password"
        if pw.is_file():
            env["GOG_KEYRING_PASSWORD"] = pw.read_text().strip()
    return env


def gog(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run([gog_bin(), *args], capture_output=True, text=True, timeout=timeout,
                          env=gog_env(), stdin=subprocess.DEVNULL)


def gog_config_path() -> Path:
    root = os.environ.get("GOG_HOME")
    return (Path(root) if root else HOME / ".config" / "gogcli") / "config.json"


def gog_account_client(account: str) -> str | None:
    try:
        return (json.loads(gog_config_path().read_text()).get("account_clients") or {}).get(account)
    except (OSError, ValueError):
        return None


def restore_account_client(account: str, before: str | None) -> None:
    """`gog auth add --client X` also makes X the account's default client in gog's config.json, and
    then every plain gog call (Gmail, Calendar, Drive) takes X's token (kb lesson_gog_auth_add_client_
    remaps_account). Put the account's previous client back."""
    p = gog_config_path()
    try:
        cfg = json.loads(p.read_text())
    except (OSError, ValueError):
        return
    ac = cfg.get("account_clients") or {}
    if ac.get(account) == before:
        return
    if before is None:
        ac.pop(account, None)
    else:
        ac[account] = before
    if ac:
        cfg["account_clients"] = ac
    else:
        cfg.pop("account_clients", None)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(p)


def client_json_source() -> Path:
    """The owner's own Desktop OAuth client JSON (the one gog is set up with, skills/google_calendar/SETUP.md)."""
    override = os.environ.get("GMAIL_PURGE_OAUTH_CLIENT_JSON")
    for cand in ([Path(override)] if override else []) + [
            HOME / ".config/agent-mvp/google-client.json"]:
        if cand.is_file():
            return cand
    raise Fail(2, "немає OAuth-клієнта (~/.config/agent-mvp/google-client.json) — створи Desktop-клієнт за skills/google_calendar/SETUP.md")


def gog_client_path() -> Path | None:
    r = gog("auth", "credentials", "list", "--json")
    try:
        for c in json.loads(r.stdout).get("clients") or []:
            if c.get("client") == GOG_CLIENT and c.get("path"):
                return Path(c["path"])
    except (ValueError, AttributeError):
        pass
    p = HOME / ".config" / "gogcli" / f"credentials-{GOG_CLIENT}.json"
    return p if p.is_file() else None


def ensure_gog_client() -> Path:
    path = gog_client_path()
    if path and path.is_file():
        return path
    r = gog("auth", "credentials", "set", str(client_json_source()), "--client", GOG_CLIENT)
    path = gog_client_path()
    if r.returncode != 0 or not path:
        raise Fail(2, "не вдалося зареєструвати OAuth-клієнт у gog: " + (r.stderr or r.stdout).strip()[-300:])
    return path


def client_secret_pair() -> tuple[str, str]:
    path = gog_client_path()
    if not path:
        raise Fail(3, "остаточне видалення з кошика не підключено", action="connect")
    d = json.loads(path.read_text())
    d = d.get("installed") or d.get("web") or d
    if not d.get("client_id") or not d.get("client_secret"):
        raise Fail(2, f"у {path} немає client_id/client_secret")
    return d["client_id"], d["client_secret"]


# --- config / account ----------------------------------------------------------------------------

def load_cfg() -> dict:
    try:
        return json.loads((STATE_DIR / "config.json").read_text())
    except (OSError, ValueError):
        return {}


def save_cfg(cfg: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_DIR / "config.json.tmp"
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1))
    tmp.replace(STATE_DIR / "config.json")


def resolve_account(arg: str | None) -> str:
    if arg:
        return arg.strip()
    acc = load_cfg().get("account")
    if not acc:
        f = HOME / ".config" / "agent-mvp" / "google-account.txt"
        acc = f.read_text().strip() if f.is_file() else ""
    if not acc:
        raise Fail(2, "не знаю, який Google-акаунт — передай --account EMAIL")
    return acc


# --- HTTP ----------------------------------------------------------------------------------------

def http(method: str, url: str, *, data: bytes | None = None, headers: dict | None = None,
         timeout: int = 60) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read() or b""


def api_error(body: bytes) -> str:
    try:
        d = json.loads(body)
    except ValueError:
        return body.decode("utf-8", "replace")[:300]
    err = d.get("error")
    if isinstance(err, dict):
        reasons = ",".join(x.get("reason", "") for x in err.get("errors") or [] if x.get("reason"))
        return f"{err.get('message', '')} [{reasons}]".strip()
    return f"{err}: {d.get('error_description', '')}".strip(": ")


def access_token(account: str) -> str:
    cid, secret = client_secret_pair()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix="tok-", dir=str(STATE_DIR))
    os.close(fd)
    try:
        r = gog("auth", "tokens", "export", account, "--client", GOG_CLIENT, "--out", tmp, "--overwrite")
        refresh = ""
        if r.returncode == 0:
            try:
                refresh = json.loads(Path(tmp).read_text()).get("refresh_token") or ""
            except ValueError:
                pass
    finally:
        Path(tmp).unlink(missing_ok=True)
    if not refresh:
        raise Fail(3, f"остаточне видалення з кошика не підключено для {account}", action="connect")
    body = urllib.parse.urlencode({"client_id": cid, "client_secret": secret, "refresh_token": refresh,
                                   "grant_type": "refresh_token"}).encode()
    code, out = http("POST", TOKEN_URL, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
    if code == 400 and b"invalid_grant" in out:
        raise Fail(3, "Google відкликав доступ (змінили пароль або прибрали доступ) — треба підключити знову",
                   action="connect")
    if code != 200:
        raise Fail(5, "Google не видав токен: " + api_error(out))
    return json.loads(out)["access_token"]


def granted_scopes(token: str) -> set[str]:
    code, out = http("GET", TOKENINFO_URL + "?" + urllib.parse.urlencode({"access_token": token}))
    if code != 200:
        return set()
    return set((json.loads(out).get("scope") or "").split())


def gmail(token: str, method: str, path: str, query: dict | None = None, body: dict | None = None) -> dict:
    url = f"{API}/{path}" + ("?" + urllib.parse.urlencode(query, doseq=True) if query else "")
    data = json.dumps(body).encode() if body is not None else None
    headers = {"Authorization": f"Bearer {token}"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    delay = 5
    for attempt in range(RETRIES):
        code, out = http(method, url, data=data, headers=headers)
        if code in (429, 500, 502, 503) or (code == 403 and b"rateLimitExceeded" in out):
            if attempt < RETRIES - 1:
                time.sleep(delay)
                delay = min(delay * 2, 60)
                continue
        if code == 403 and (b"insufficientPermissions" in out or b"ACCESS_TOKEN_SCOPE_INSUFFICIENT" in out):
            raise Fail(3, "бракує дозволу на остаточне видалення — підключи знову і постав усі галочки",
                       action="connect")
        if code >= 300:
            raise Fail(5, "Gmail: " + api_error(out))
        return json.loads(out) if out.strip() else {}
    raise Fail(5, "Gmail: забагато запитів, спробуй пізніше")


def check_ready(account: str) -> str:
    token = access_token(account)
    scopes = granted_scopes(token)
    if scopes and SCOPE_FULL not in scopes:
        raise Fail(3, "дозволу на остаточне видалення немає — підключи знову і постав усі галочки",
                   action="connect")
    return token


def trashed_ids(token: str, query: str, limit: int | None) -> list[str]:
    """Only messages with the TRASH label — labelIds filters on Google's side, q narrows inside it."""
    ids: list[str] = []
    page = None
    while True:
        q = {"labelIds": "TRASH", "includeSpamTrash": "true", "maxResults": 500}
        if query:
            q["q"] = query
        if page:
            q["pageToken"] = page
        d = gmail(token, "GET", "messages", q)
        ids += [m["id"] for m in d.get("messages") or []]
        page = d.get("nextPageToken")
        if not page or (limit and len(ids) >= limit):
            break
    return ids[:limit] if limit else ids


def sample(token: str, mid: str) -> dict:
    d = gmail(token, "GET", f"messages/{mid}",
              {"format": "metadata", "metadataHeaders": ["From", "Subject", "Date"]})
    h = {x["name"].lower(): x["value"] for x in (d.get("payload") or {}).get("headers") or []}
    return {"from": h.get("from", ""), "subject": h.get("subject", ""), "date": h.get("date", ""),
            "in_trash": "TRASH" in (d.get("labelIds") or [])}


# --- commands ------------------------------------------------------------------------------------

def cmd_status(a) -> dict:
    account = resolve_account(a.account)
    token = check_ready(account)
    total = gmail(token, "GET", "labels/TRASH").get("messagesTotal")
    return {"ok": True, "account": account, "trash_total": total}


def _auth_flags(account: str) -> list[str]:
    return ["auth", "add", account, "--client", GOG_CLIENT, "--services", "people",
            "--extra-scopes", SCOPE_FULL, "--remote", "--force-consent"]


def cmd_connect(a) -> dict:
    if not a.account:
        raise Fail(2, "connect потребує --account EMAIL (той Gmail, де кошик)")
    account = a.account.strip()
    ensure_gog_client()
    before = gog_account_client(account)
    if not a.code:
        r = gog(*_auth_flags(account), "--step", "1")
        restore_account_client(account, before)
        url = ""
        for line in (r.stdout or "").splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0] in ("auth_url", "url") and parts[1].startswith("https://"):
                url = parts[1].strip()
            elif line.strip().startswith("https://accounts.google.com/"):
                url = line.strip()
        if r.returncode != 0 or not url:
            raise Fail(5, "не вдалося отримати посилання: " + (r.stderr or r.stdout).strip()[-300:])
        return {"ok": True, "account": account, "auth_url": url,
                "next": "надішли auth_url кнопкою; власник відкриє його, дозволить доступ і пришле ПОВНУ адресу сторінки localhost, що не відкрилась → "
                        f"connect --account {account} --code \"<повний URL>\" (посилання живе ~5 хв, step 1 повторно не запускай)"}
    code = a.code.strip()
    if not code.startswith("http"):
        raise Fail(2, "--code має бути повною адресою зі сторінки, на яку Google перекинув після дозволу "
                      "(http://localhost…/?state=…&code=…), а не самим кодом")
    auth_url = code
    r = gog(*_auth_flags(account), "--step", "2", "--auth-url", auth_url)
    restore_account_client(account, before)
    if r.returncode != 0:
        raise Fail(5, "Google не прийняв код: " + (r.stderr or r.stdout).strip()[-300:] +
                   " — почни з connect без --code і надішли НОВЕ посилання")
    cfg = load_cfg()
    cfg.update({"account": account, "client": GOG_CLIENT, "connected_at": int(time.time())})
    save_cfg(cfg)
    return {**cmd_status(argparse.Namespace(account=account)), "connected": True}


def cmd_purge(a) -> dict:
    query = (a.query or "").strip()
    if not query and not a.all:
        raise Fail(2, "purge потребує --query \"<пошук Gmail>\" або --all (увесь кошик)")
    if query and a.all:
        raise Fail(2, "або --query, або --all")
    account = resolve_account(a.account)
    token = check_ready(account)
    ids = trashed_ids(token, query, a.max)
    out = {"ok": True, "account": account, "query": query or "(увесь кошик)", "matched": len(ids)}
    if not a.apply:
        out["samples"] = [sample(token, m) for m in ids[:SAMPLES]]
        out["note"] = "нічого не видалено; щоб видалити назавжди — та сама команда з --apply"
        return out
    deleted = 0
    for i in range(0, len(ids), BATCH):
        try:
            gmail(token, "POST", "messages/batchDelete", body={"ids": ids[i:i + BATCH]})
        except Fail as e:
            e.extra["deleted"] = deleted   # what is gone already; rerun the same command for the rest
            raise
        deleted += len(ids[i:i + BATCH])
    out["deleted"] = deleted
    return out


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Permanently delete messages that are already in Gmail trash")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status")
    s.add_argument("--account")
    c = sub.add_parser("connect")
    c.add_argument("--account")
    c.add_argument("--code")
    g = sub.add_parser("purge")
    g.add_argument("--query")
    g.add_argument("--all", action="store_true")
    g.add_argument("--max", type=int)
    g.add_argument("--apply", action="store_true")
    g.add_argument("--account")
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        out = {"status": cmd_status, "connect": cmd_connect, "purge": cmd_purge}[a.cmd](a)
        code = 0
    except Fail as e:
        out, code = {"ok": False, "error": e.error, **e.extra}, e.code
    except subprocess.TimeoutExpired:
        out, code = {"ok": False, "error": "gog не відповів вчасно"}, 5
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        out, code = {"ok": False, "error": f"мережа: {e}"}, 5
    print(json.dumps(out, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
