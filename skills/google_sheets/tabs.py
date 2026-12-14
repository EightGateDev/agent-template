#!/usr/bin/env python3
"""Вкладки Google-таблиці: список і повні копії вкладки (gog v0.12 цього не вміє).

  tabs.py list <spreadsheetId> [-a EMAIL]
  tabs.py duplicate <spreadsheetId> --from "<вкладка>" --names "А2,А3,…" [-a EMAIL] [--dry-run]
  tabs.py duplicate <spreadsheetId> --from "<вкладка>" --names-file names.txt [-a EMAIL] [--dry-run]
  tabs.py check-write <spreadsheetId> [-a EMAIL]

`check-write` — чи дасть Google записати в таблицю: кожен підключений акаунт, що її відкриває, робить
порожній запис (назва таблиці тією самою назвою, у самій таблиці нічого не міняється) і пише причину
відмови. «The caller does not have permission» у власника таблиці з повними правами — це акаунт поза
квотою місця Google (тоді до помилки дописується причина).

`duplicate` — це «Дублювати» з меню Google Таблиць (Sheets API duplicateSheet): копія несе ВСЕ —
формули, оформлення, випадаючі списки (перевірку даних), умовне форматування, об'єднані клітинки,
ширину колонок, закріплення. Нові вкладки стають одразу після вихідної, у порядку списку.
Назва, яка вже є в таблиці, пропускається (повторний запуск безпечний). Усі копії — одним запитом.
Після копіювання заповнюй відмінності як завжди: gog sheets update <id> "'А2'!B2" "…".

Доступ — той самий Google-вхід, що в gog: refresh-токен з `gog auth tokens export` → access token.
Без -a пробує кожен підключений акаунт, доки один не відкриє таблицю.
Лише stdlib (+ бінарник gog).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    if "utf" not in (getattr(_s, "encoding", "") or "utf-8").lower():
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

AGENT_DIR = Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[2])
DATA_DIR = AGENT_DIR / "data" / "google_sheets"
TOKEN_CACHE = DATA_DIR / "token.json"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://sheets.googleapis.com/v4/spreadsheets"
DRIVE_ABOUT = "https://www.googleapis.com/drive/v3/about?fields=storageQuota"
BATCH = 50  # duplicateSheet requests per batchUpdate


class SheetsError(Exception):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


def _private_write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def _gog_env() -> dict:
    """gog needs GOG_KEYRING_PASSWORD; outside the agent's own shell it lives only in .env."""
    env = dict(os.environ)
    if not env.get("GOG_KEYRING_PASSWORD"):
        try:
            for line in (AGENT_DIR / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("GOG_KEYRING_PASSWORD="):
                    env["GOG_KEYRING_PASSWORD"] = line.split("=", 1)[1].strip().strip("\"'")
        except OSError:
            pass
    return env


def _gog(*args: str, timeout: int = 40) -> str:
    try:
        r = subprocess.run(["gog", *args], capture_output=True, text=True, timeout=timeout, env=_gog_env())
    except FileNotFoundError:
        raise SheetsError("Немає gog — Google не підключено на цьому агенті.", 2) from None
    if r.returncode != 0:
        raise SheetsError(f"gog {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def accounts() -> list[str]:
    emails = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", _gog("auth", "list", "--plain"))
    emails = list(dict.fromkeys(emails))
    if not emails:
        raise SheetsError("Google-акаунт ще не підключено (gog auth list порожній) — "
                          "setup: cat skills/google_calendar/SETUP.md", 2)
    return emails


def _find_key(obj, key):
    if isinstance(obj, dict):
        if obj.get(key):
            return obj[key]
        for v in obj.values():
            hit = _find_key(v, key)
            if hit:
                return hit
    return None


def _oauth_client() -> tuple[str, str]:
    for p in (Path.home() / ".config/gogcli/credentials.json",
              Path.home() / ".config/agent-mvp/google-client.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        cid, sec = _find_key(d, "client_id"), _find_key(d, "client_secret")
        if cid and sec:
            return cid, sec
    raise SheetsError("Немає OAuth-клієнта Google (gogcli/credentials.json або ~/.config/agent-mvp/google-client.json) — створи його за skills/google_calendar/SETUP.md, розділ A.")


def _load_cache() -> dict:
    try:
        return json.loads(TOKEN_CACHE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def access_token(account: str) -> str:
    cache = _load_cache()
    c = cache.get(account) or {}
    if c.get("exp", 0) > time.time() + 120:
        return c["access_token"]
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tok-", dir=DATA_DIR)
    os.close(fd)
    try:
        _gog("auth", "tokens", "export", account, "--out", tmp, "--overwrite")
        refresh = _find_key(json.loads(Path(tmp).read_text(encoding="utf-8")), "refresh_token")
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if not refresh:
        raise SheetsError(f"У вході Google {account} немає refresh-токена — підключити Google ще раз.", 2)
    cid, sec = _oauth_client()
    req = urllib.request.Request(TOKEN_URL, data=urllib.parse.urlencode(
        {"client_id": cid, "client_secret": sec, "refresh_token": refresh, "grant_type": "refresh_token"}).encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            tok = json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        if "invalid_grant" in body:
            raise SheetsError(f"Google відкликав доступ {account} (invalid_grant) — підключити Google ще раз.", 2) from None
        raise SheetsError(f"Google OAuth {e.code}: {body[:300]}") from None
    at = tok.get("access_token")
    if not at:
        raise SheetsError("Google не видав access token.")
    cache[account] = {"access_token": at, "exp": time.time() + int(tok.get("expires_in") or 3000)}
    _private_write(TOKEN_CACHE, json.dumps(cache))
    return at


def quota_note(at: str) -> str:
    """Акаунт поза квотою місця → Google забороняє правити його таблиці й документи, а Sheets API каже лише
    «The caller does not have permission» (читання працює). Приклад: 272 ГБ при ліміті 15 ГБ."""
    try:
        req = urllib.request.Request(DRIVE_ABOUT, headers={"Authorization": f"Bearer {at}"})
        with urllib.request.urlopen(req, timeout=30) as r:
            q = json.loads(r.read() or b"{}").get("storageQuota") or {}
        usage, limit = int(q.get("usage") or 0), int(q.get("limit") or 0)
    except Exception:  # noqa: BLE001 — підказка, не діагноз: без неї лишається звичайна помилка
        return ""
    if not limit or usage < limit * 0.995:
        return ""
    gb = lambda n: f"{n / 1024 ** 3:.1f} ГБ"  # noqa: E731
    return (f" — Google-акаунт поза квотою місця: зайнято {gb(usage)} з {gb(limit)}. Поки так, Google не дає "
            "змінювати таблиці й документи, якими володіє цей акаунт, і створювати нові (читання працює). "
            "Це не доступ і не токен — перепідключення не допоможе. Звільнити місце чи повернути платний обсяг "
            "(Google One) вирішує власник; що займає — skills/google_drive/storage.py, якщо скіл є.")


def _call(method: str, url: str, at: str, body: dict | None = None) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Authorization": f"Bearer {at}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            msg = json.loads(raw)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            msg = raw[:300]
        if e.code == 403 and method != "GET" and "permission" in msg.lower():
            msg += quota_note(at)
        raise SheetsError(f"Sheets API {e.code}: {msg}", 4 if e.code in (403, 404) else 1) from None


def open_sheet(sid: str, account: str | None) -> tuple[str, str, list[dict]]:
    """(account, access token, tabs) — with -a only that account, else the first that opens the file."""
    url = f"{API}/{urllib.parse.quote(sid)}?fields=sheets.properties(sheetId,title,index)"
    tried = []
    for acct in ([account] if account else accounts()):
        at = access_token(acct)
        try:
            meta = _call("GET", url, at)
        except SheetsError as e:
            if e.code == 4 and not account:
                tried.append(acct)
                continue
            raise
        return acct, at, [s["properties"] for s in meta.get("sheets", [])]
    raise SheetsError(f"Жоден підключений акаунт ({', '.join(tried)}) не відкриває таблицю {sid}: "
                      "немає доступу або неправильний ID.", 4)


def plan_duplicates(tabs: list[dict], source: str, names: list[str]) -> tuple[dict, list[dict], list[str]]:
    """(source tab, duplicateSheet requests, skipped names). Pure — no network."""
    src = next((t for t in tabs if t["title"] == source), None)
    if src is None:
        src = next((t for t in tabs if t["title"].strip().casefold() == source.strip().casefold()), None)
    if src is None:
        raise SheetsError(f"Вкладки «{source}» немає. Є: " + ", ".join(t["title"] for t in tabs), 3)
    existing = {t["title"] for t in tabs}
    reqs, skipped, seen = [], [], set()
    for name in names:
        if name in existing or name in seen:
            skipped.append(name)
            continue
        seen.add(name)
        reqs.append({"duplicateSheet": {"sourceSheetId": src["sheetId"],
                                        "insertSheetIndex": src["index"] + 1 + len(reqs),
                                        "newSheetName": name}})
    return src, reqs, skipped


def _names(args) -> list[str]:
    raw = []
    if args.names:
        raw += args.names.split(",")
    if args.names_file:
        raw += Path(args.names_file).read_text(encoding="utf-8").splitlines()
    names = [n.strip() for n in raw if n.strip()]
    if not names:
        raise SheetsError("Дай назви нових вкладок: --names \"А2,А3\" або --names-file файл (по одній у рядку).", 3)
    for n in names:
        if len(n) > 100 or any(ch in n for ch in "[]*?:/\\"):
            raise SheetsError(f"Назва вкладки «{n}» не підійде Google: до 100 знаків і без [ ] * ? : / \\", 3)
    return names


def cmd_list(args) -> int:
    acct, _, tabs = open_sheet(args.spreadsheet, args.account)
    print(f"акаунт: {acct} · вкладок: {len(tabs)}")
    for t in sorted(tabs, key=lambda t: t["index"]):
        print(f"{t['index']}\t{t['sheetId']}\t{t['title']}")
    return 0


def cmd_duplicate(args) -> int:
    names = _names(args)
    acct, at, tabs = open_sheet(args.spreadsheet, args.account)
    src, reqs, skipped = plan_duplicates(tabs, args.source, names)
    if skipped:
        print(f"⏭ вже є, пропускаю ({len(skipped)}): " + ", ".join(skipped))
    if not reqs:
        print("Нічого створювати — усі назви вже є в таблиці.")
        return 0
    new_names = [r["duplicateSheet"]["newSheetName"] for r in reqs]
    if args.dry_run:
        print(f"[dry-run] акаунт {acct}: створив би {len(reqs)} копій вкладки «{src['title']}» "
              f"(з оформленням і випадаючими списками): " + ", ".join(new_names))
        return 0
    made = []
    for i in range(0, len(reqs), BATCH):
        res = _call("POST", f"{API}/{urllib.parse.quote(args.spreadsheet)}:batchUpdate", at,
                    {"requests": reqs[i:i + BATCH]})
        made += [r["duplicateSheet"]["properties"]["title"] for r in res.get("replies", []) if "duplicateSheet" in r]
    print(f"✅ створено {len(made)} копій вкладки «{src['title']}» з усім оформленням і випадаючими списками: "
          + ", ".join(made))
    print("Далі — заповнити відмінності: gog sheets update <id> \"'<вкладка>'!B2\" \"…\" "
          "і перевірити одну копію: gog sheets metadata <id>")
    return 0


def cmd_check_write(args) -> int:
    """No-op запис кожним акаунтом, що відкриває таблицю: 0 — хоч один пише, 4 — жоден."""
    sid = urllib.parse.quote(args.spreadsheet)
    ok, opened = [], 0
    for acct in ([args.account] if args.account else accounts()):
        try:
            at = access_token(acct)
            title = _call("GET", f"{API}/{sid}?fields=properties.title", at)["properties"]["title"]
        except SheetsError as e:
            print(f"· {acct}: не відкриває — {e}")
            continue
        opened += 1
        try:
            _call("POST", f"{API}/{sid}:batchUpdate", at, {"requests": [{"updateSpreadsheetProperties": {
                "properties": {"title": title}, "fields": "title"}}]})
        except SheetsError as e:
            print(f"❌ {acct}: читає, але запис не йде — {e}")
            continue
        ok.append(acct)
        print(f"✅ {acct}: запис у «{title}» працює")
    if not opened:
        raise SheetsError(f"Жоден підключений акаунт не відкриває таблицю {args.spreadsheet}.", 4)
    return 0 if ok else 4


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Вкладки Google-таблиці: список і повні копії.")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("list", "duplicate", "check-write"):
        s = sub.add_parser(name)
        s.add_argument("spreadsheet")
        s.add_argument("-a", "--account")
        if name == "duplicate":
            s.add_argument("--from", dest="source", required=True, help="назва вкладки-шаблону")
            s.add_argument("--names", help="назви нових вкладок через кому")
            s.add_argument("--names-file", help="файл: одна назва в рядку")
            s.add_argument("--dry-run", action="store_true")
    args = p.parse_args(argv)
    try:
        return {"list": cmd_list, "duplicate": cmd_duplicate, "check-write": cmd_check_write}[args.cmd](args)
    except SheetsError as e:
        print(f"❌ {e}", file=sys.stderr)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
