#!/usr/bin/env python3
"""Fathom meeting recordings: list them and fetch the video file itself (Fathom External API v1).

The meetings list gives titles, summaries, transcripts and links to watch — not the video. The video
comes from a separate async download: POST /recordings/{id}/download → poll → a signed mp4 URL that
lives ~24 h. This skill runs that whole loop and, with `send`, hands the file to tg_big_file (up to 2 GB).

The key is the owner's own Fathom API key (Fathom → Settings → API Access). It lives in
~/.config/fathom/credentials.json (600); an older ~/.config/fathom/api_key file is read too.

Usage:
  python3 skills/fathom/handler.py status
      STATE=ok / no_key / bad_key and how many recordings the key sees.
  printf %s '<key>' | python3 skills/fathom/handler.py connect
      Saves the key (stdin only, never printed) and checks it with a live call.
  python3 skills/fathom/handler.py list [--days 14] [--query "текст у назві"] [--limit 20]
      Recordings, newest first: recording_id, title, start, minutes, share_url.
  python3 skills/fathom/handler.py download <recording_id> [--wait 1200]
      Asks Fathom to prepare the video, waits, saves it under ~/fathom_downloads/.
      Prints {"ok": true, "path": "...", "size_mb": N}. Still preparing after --wait → exit 75,
      run the SAME command again later: it continues the same download, it does not start a new one.
  python3 skills/fathom/handler.py send <recording_id> --chat <chat_id> [--caption "…"] [--wait 1200] [--keep]
      download + tg_big_file --send. The local file is removed after a successful send (--keep keeps it).

Exit: 0 ok · 2 bad arguments · 3 no key / key rejected · 4 recording not found or no video
      · 5 Fathom/network/Telegram error · 6 no access to download this recording (limited share)
      · 7 file over Telegram's 2 GB · 8 not enough disk · 75 still preparing — repeat the same command
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("HOME") or Path.home())
CONF_DIR = HOME / ".config" / "fathom"
CREDS = CONF_DIR / "credentials.json"
LEGACY_KEY = CONF_DIR / "api_key"
PENDING = CONF_DIR / "downloads.json"
OUT_DIR = Path(os.environ.get("FATHOM_DOWNLOAD_DIR") or HOME / "fathom_downloads")
API = "https://api.fathom.ai/external/v1"
TG_MAX = 2000 * 1024 * 1024
TG_BIG_FILE = Path(__file__).resolve().parent.parent / "tg_big_file" / "handler.py"
POLL_S = 15


class Fail(Exception):
    def __init__(self, code: int, msg: str, **extra):
        super().__init__(msg)
        self.code, self.msg, self.extra = code, msg, extra


def out(obj: dict) -> None:
    print(json.dumps(obj, ensure_ascii=False))


# --- key -------------------------------------------------------------------------------------

def load_key() -> str | None:
    if CREDS.exists():
        try:
            k = (json.loads(CREDS.read_text()) or {}).get("api_key")
            if k:
                return k.strip()
        except (OSError, ValueError):
            pass
    if LEGACY_KEY.exists():
        k = LEGACY_KEY.read_text().strip()
        if k:
            return k
    return (os.environ.get("FATHOM_API_KEY") or "").strip() or None


def save_key(key: str) -> None:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    os.chmod(CONF_DIR, 0o700)
    tmp = CREDS.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"api_key": key, "saved_at": dt.datetime.now(dt.timezone.utc).isoformat()}, f)
    os.replace(tmp, CREDS)


# --- HTTP ------------------------------------------------------------------------------------

def http(method: str, path: str, key: str, body: dict | None = None, timeout: int = 60):
    """Returns (status, parsed json or text). Network errors → Fail(5)."""
    url = path if path.startswith("http") else API + path
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "X-Api-Key": key, "Content-Type": "application/json", "Accept": "application/json",
        "User-Agent": "agent-fathom/1"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                return r.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            raw = e.read()[:500].decode("utf-8", "replace")
            if e.code == 429 and attempt < 3:
                time.sleep(int(e.headers.get("Retry-After") or 10))
                continue
            return e.code, raw
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < 3:
                time.sleep(3)
                continue
            raise Fail(5, f"Fathom unreachable: {e}")
    return 429, "rate limited"


def need_key() -> str:
    key = load_key()
    if not key:
        raise Fail(3, "Fathom не підключено: немає ключа", state="no_key", action="connect")
    return key


def check(status: int, body, what: str):
    if status in (200, 201, 202):
        return body
    if status == 401:
        raise Fail(3, "Fathom відхилив ключ (401)", state="bad_key", action="connect")
    if status == 403:
        raise Fail(6, f"{what}: немає права завантажувати цей запис (Fathom 403 — запис поширено з обмеженим доступом)")
    if status == 404:
        raise Fail(4, f"{what}: не знайдено (404)")
    if status == 422:
        raise Fail(4, f"{what}: у запису немає відео/аудіо для завантаження (422)")
    raise Fail(5, f"{what}: Fathom {status}: {str(body)[:200]}")


# --- meetings --------------------------------------------------------------------------------

def iter_meetings(key: str, since: dt.datetime | None, max_pages: int = 20):
    params = {}
    if since:
        params["created_after"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
    cursor = None
    for _ in range(max_pages):
        q = dict(params)
        if cursor:
            q["cursor"] = cursor
        path = "/meetings" + ("?" + urllib.parse.urlencode(q) if q else "")
        body = check(*http("GET", path, key), "meetings")
        for m in body.get("items") or []:
            yield m
        cursor = body.get("next_cursor")
        if not cursor:
            return


def _ts(s: str | None) -> dt.datetime | None:
    if not s:
        return None
    try:
        return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None


def brief(m: dict) -> dict:
    start, end = _ts(m.get("recording_start_time")), _ts(m.get("recording_end_time"))
    return {
        "recording_id": m.get("recording_id"),
        "title": m.get("title") or m.get("meeting_title"),
        "start": m.get("recording_start_time") or m.get("created_at"),
        "minutes": round((end - start).total_seconds() / 60) if start and end else None,
        "share_url": m.get("share_url"),
        "url": m.get("url"),
    }


def find_meeting(key: str, rid: int, days: int = 120) -> dict | None:
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=days)
    for m in iter_meetings(key, since, max_pages=40):
        if m.get("recording_id") == rid:
            return m
    return None


# --- download --------------------------------------------------------------------------------

def _pending() -> dict:
    try:
        return json.loads(PENDING.read_text())
    except (OSError, ValueError):
        return {}


def _save_pending(d: dict) -> None:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    PENDING.write_text(json.dumps(d, ensure_ascii=False, indent=1))
    os.chmod(PENDING, 0o600)


def _file_of(body: dict) -> dict | None:
    return body.get("video") or body.get("audio")


def _fresh(entry: dict) -> bool:
    exp = _ts(entry.get("expires_at"))
    if exp:
        return exp - dt.datetime.now(dt.timezone.utc) > dt.timedelta(minutes=10)
    started = _ts(entry.get("requested_at"))
    return bool(started) and dt.datetime.now(dt.timezone.utc) - started < dt.timedelta(hours=20)


def prepare(key: str, rid: int, wait_s: int, _retry: bool = True) -> dict:
    """Returns the completed download payload (with video/audio url). Reuses a pending download_id."""
    pend = _pending()
    entry = pend.get(str(rid))
    if entry and not _fresh(entry):
        entry = None
    if not entry:
        body = check(*http("POST", f"/recordings/{rid}/download", key, {}), f"запис {rid}")
        entry = {"download_id": body["download_id"], "requested_at": dt.datetime.now(dt.timezone.utc).isoformat()}
        pend[str(rid)] = entry
        _save_pending(pend)
        if body.get("status") == "completed" and _file_of(body):
            return body
    deadline = time.monotonic() + max(wait_s, 0)
    while True:
        status, body = http("GET", f"/recordings/{rid}/downloads/{entry['download_id']}", key)
        if status == 404 and _retry:  # download forgotten on Fathom's side → start over once
            pend.pop(str(rid), None)
            _save_pending(pend)
            return prepare(key, rid, wait_s, _retry=False)
        body = check(status, body, f"запис {rid}")
        st = body.get("status")
        if st == "completed" and _file_of(body):
            entry["expires_at"] = _file_of(body).get("expires_at")
            pend[str(rid)] = entry
            _save_pending(pend)
            return body
        if st in ("failed", "expired"):
            pend.pop(str(rid), None)
            _save_pending(pend)
            if st == "expired" and _retry:
                return prepare(key, rid, wait_s, _retry=False)
            raise Fail(5, f"Fathom не зміг підготувати відео: {body.get('failure_reason') or st}")
        if time.monotonic() >= deadline:
            raise Fail(75, "Fathom ще готує відео — запусти ту саму команду пізніше (за 5–10 хв), вона продовжить",
                       state="processing", recording_id=rid)
        time.sleep(POLL_S)


def fetch(url: str, dest: Path, size: int | None) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and size and dest.stat().st_size == size:
        return dest
    free = shutil.disk_usage(dest.parent).free
    if size and free < size + 1024 ** 3:
        raise Fail(8, f"мало місця на диску: треба {size // 2**20} МБ + 1 ГБ запасу, вільно {free // 2**20} МБ")
    part = dest.with_suffix(dest.suffix + ".part")
    req = urllib.request.Request(url, headers={"User-Agent": "agent-fathom/1"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r, open(part, "wb") as f:
            shutil.copyfileobj(r, f, length=1024 * 1024)
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        part.unlink(missing_ok=True)
        raise Fail(5, f"не вдалося скачати файл з Fathom: {e}")
    if size and part.stat().st_size != size:
        got = part.stat().st_size
        part.unlink(missing_ok=True)
        raise Fail(5, f"файл скачався не повністю ({got} з {size} байт) — повтори команду")
    os.replace(part, dest)
    return dest


def download(key: str, rid: int, wait_s: int) -> dict:
    body = prepare(key, rid, wait_s)
    f = _file_of(body)
    size = f.get("file_size_bytes")
    ext = ".mp4" if "mp4" in (f.get("content_type") or "mp4") else (".m4a" if "audio" in (f.get("content_type") or "") else ".bin")
    dest = fetch(f["url"], OUT_DIR / f"fathom_{rid}{ext}", size)
    return {"ok": True, "recording_id": rid, "path": str(dest), "size_mb": round(dest.stat().st_size / 2**20, 1),
            "content_type": f.get("content_type"), "kind": "video" if body.get("video") else "audio"}


# --- commands --------------------------------------------------------------------------------

def cmd_status(a) -> int:
    key = load_key()
    if not key:
        print("STATE=no_key")
        out({"ok": False, "state": "no_key", "action": "connect"})
        return 3
    status, body = http("GET", "/meetings", key)
    if status == 401:
        print("STATE=bad_key")
        out({"ok": False, "state": "bad_key", "action": "connect"})
        return 3
    check(status, body, "meetings")
    items = body.get("items") or []
    print("STATE=ok")
    out({"ok": True, "state": "ok", "recent_recordings": len(items),
         "latest": brief(items[0]) if items else None})
    return 0


def cmd_connect(a) -> int:
    key = (sys.stdin.read() if not sys.stdin.isatty() else "").strip()
    if not key:
        raise Fail(2, "ключ передається лише через stdin: printf %s '<ключ>' | … connect")
    status, body = http("GET", "/meetings", key)
    if status == 401:
        out({"ok": False, "state": "bad_key", "error": "Fathom не прийняв ключ — перевір, що скопійовано повністю"})
        return 3
    check(status, body, "meetings")
    save_key(key)
    print("STATE=ok")
    out({"ok": True, "state": "ok", "recent_recordings": len(body.get("items") or [])})
    return 0


def cmd_list(a) -> int:
    key = need_key()
    since = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=a.days)
    q = (a.query or "").casefold()
    rows = []
    for m in iter_meetings(key, since):
        b = brief(m)
        if q and q not in (b["title"] or "").casefold():
            continue
        rows.append(b)
        if len(rows) >= a.limit:
            break
    out({"ok": True, "count": len(rows), "recordings": rows})
    return 0


def cmd_download(a) -> int:
    out(download(need_key(), a.recording_id, a.wait))
    return 0


def cmd_send(a) -> int:
    key = need_key()
    res = download(key, a.recording_id, a.wait)
    path = Path(res["path"])
    if path.stat().st_size > TG_MAX:
        raise Fail(7, f"файл {res['size_mb']} МБ — більше за 2 ГБ, Telegram такого не прийме; дай посилання на перегляд",
                   path=str(path))
    caption = a.caption
    if caption is None:
        m = find_meeting(key, a.recording_id)
        caption = (brief(m)["title"] if m else "") or ""
    cmd = [sys.executable, str(TG_BIG_FILE), "--send", str(path), "--chat", str(a.chat)]
    if caption:
        cmd += ["--caption", caption[:1024]]
    if a.dry_run:
        cmd.append("--dry-run")
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=a.send_timeout, stdin=subprocess.DEVNULL)
    last = (p.stdout.strip().splitlines() or [""])[-1]
    try:
        sent = json.loads(last)
    except ValueError:
        sent = {"ok": False, "error": (p.stderr or p.stdout)[-400:]}
    if p.returncode != 0 or not sent.get("ok"):
        out({"ok": False, "stage": "telegram", "path": str(path), "tg_big_file_exit": p.returncode, "tg": sent})
        return 5
    if not a.keep and not a.dry_run:
        path.unlink(missing_ok=True)
    out({"ok": True, "recording_id": a.recording_id, "size_mb": res["size_mb"], "dry_run": a.dry_run,
         "kept": str(path) if (a.keep or a.dry_run) else None, "telegram": sent})
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Fathom recordings: list and download the meeting video.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("connect")
    p = sub.add_parser("list")
    p.add_argument("--days", type=int, default=14)
    p.add_argument("--query")
    p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("download")
    p.add_argument("recording_id", type=int)
    p.add_argument("--wait", type=int, default=1200, help="seconds to wait for Fathom to prepare the video")
    p = sub.add_parser("send")
    p.add_argument("recording_id", type=int)
    p.add_argument("--chat", type=int, required=True)
    p.add_argument("--caption", default=None, help="default: the meeting title")
    p.add_argument("--wait", type=int, default=1200)
    p.add_argument("--keep", action="store_true", help="keep the local file after sending")
    p.add_argument("--dry-run", action="store_true", help="tg_big_file --dry-run: upload, send nothing")
    p.add_argument("--send-timeout", type=int, default=3600)
    a = ap.parse_args(argv)
    try:
        return {"status": cmd_status, "connect": cmd_connect, "list": cmd_list,
                "download": cmd_download, "send": cmd_send}[a.cmd](a)
    except Fail as e:
        out({"ok": False, "error": e.msg, **e.extra})
        return e.code


if __name__ == "__main__":
    sys.exit(main())
