#!/usr/bin/env python3
"""Місце на Google Диску: скільки зайнято і чим (gog v0.12 цього не показує).

  storage.py [-a EMAIL] [--top 15] [--json]

Друкує ліміт і зайняте (Диск / кошик / Gmail і Фото), найбільші файли власника і найбільші файли
в кошику. Лише читання — нічого не видаляє і не змінює.

Коли потрібно: Google відповів `storageQuotaExceeded` («The user's Drive storage quota has been
exceeded») на копію, завантаження чи новий документ. Копія чужої таблиці лягає на місце ТОГО, хто
копіює, тобто на акаунт агента, навіть у чужій папці.

Доступ — той самий Google-вхід, що в gog (токен через skills/google_sheets/tabs.py).
Без -a показує кожен підключений акаунт. Лише stdlib (+ бінарник gog).
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "google_sheets"))
from tabs import SheetsError, access_token, accounts  # noqa: E402

API = "https://www.googleapis.com/drive/v3"
FOLDER = "application/vnd.google-apps.folder"


def human(n) -> str:
    n = float(n or 0)
    for unit in ("Б", "КБ", "МБ", "ГБ"):
        if n < 1024 or unit == "ГБ":
            return f"{n:.0f} {unit}" if unit in ("Б", "КБ") else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} ГБ"


def _get(path: str, at: str, params: dict) -> dict:
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {at}"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            msg = json.loads(raw)["error"]["message"]
        except (ValueError, KeyError, TypeError):
            msg = raw[:300]
        raise SheetsError(f"Drive API {e.code}: {msg}", 4 if e.code in (401, 403) else 1) from None


def biggest(at: str, trashed: bool, top: int) -> list[dict]:
    q = f"'me' in owners and trashed={'true' if trashed else 'false'} and mimeType != '{FOLDER}'"
    res = _get("files", at, {"q": q, "orderBy": "quotaBytesUsed desc", "pageSize": top,
                             "fields": "files(id,name,mimeType,quotaBytesUsed,modifiedTime)"})
    return [f for f in res.get("files", []) if int(f.get("quotaBytesUsed") or 0) > 0]


def report(account: str, top: int) -> dict:
    at = access_token(account)
    about = _get("about", at, {"fields": "storageQuota"}).get("storageQuota", {})
    return {"account": account, "quota": about,
            "files": biggest(at, False, top), "trash": biggest(at, True, top)}


def render(r: dict) -> str:
    q = r["quota"]
    usage, limit = int(q.get("usage") or 0), int(q.get("limit") or 0)
    drive, trash = int(q.get("usageInDrive") or 0), int(q.get("usageInDriveTrash") or 0)
    other = max(usage - drive, 0)
    lines = [f"акаунт: {r['account']}"]
    if limit:
        pct = usage * 100 / limit
        flag = " 🔴 МІСЦЯ НЕМАЄ — копії, завантаження й нові документи Google не створить" if usage >= limit * 0.995 else ""
        lines.append(f"зайнято {human(usage)} з {human(limit)} ({pct:.0f}%), вільно {human(max(limit - usage, 0))}{flag}")
    else:
        lines.append(f"зайнято {human(usage)}, ліміту немає (безлімітний акаунт)")
    lines.append(f"  Диск: {human(drive)} (з них у кошику {human(trash)}) · Gmail і Фото: {human(other)}")
    for title, files in (("Найбільші файли на Диску", r["files"]), ("Найбільші файли в кошику", r["trash"])):
        if not files:
            continue
        lines.append(f"{title}:")
        for f in files:
            lines.append(f"  {human(f.get('quotaBytesUsed')):>9}  {(f.get('modifiedTime') or '')[:10]}  "
                         f"{f.get('name')}  [{f.get('id')}]")
    if limit and usage >= limit * 0.9:
        lines.append("Що далі: показати власнику цей перелік; видаляти лише те, що він назве («так» на кожен "
                     "файл, gog drive delete <id> --no-input — у кошик). Кошик звільняє місце лише після "
                     "очищення, а Gmail і Фото чистить сам власник. Або власник докуповує місце в Google One.")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Скільки місця на Google Диску і що його займає (лише читання).")
    p.add_argument("-a", "--account")
    p.add_argument("--top", type=int, default=15)
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    try:
        reports = [report(a, max(1, min(args.top, 100))) for a in ([args.account] if args.account else accounts())]
    except SheetsError as e:
        print(f"❌ {e}", file=sys.stderr)
        return e.code
    if args.json:
        print(json.dumps(reports, ensure_ascii=False, indent=1))
    else:
        print("\n\n".join(render(r) for r in reports))
    return 0


if __name__ == "__main__":
    sys.exit(main())
