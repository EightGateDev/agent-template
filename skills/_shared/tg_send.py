#!/usr/bin/env python3
"""Надіслати в Telegram зі скрипта або фонового виконавця — з дзеркалом у messages.db.

Для чого: виконавці (`skills/worker`) і таймери (`skills/scheduled`) працюють БЕЗ
Telegram-плагіна, тож `reply`-тула в них немає. Сирий виклик Bot API доставляє
повідомлення, але його не бачить ніхто, крім Telegram: журнал розмови (`messages.db`)
лишається без цього рядка. Тому тут одне і те саме місце робить обидві речі: шле і записує `out`-рядок через `hooks/tg_mirror.py` (ідемпотентно за
message_id).

    python3 skills/_shared/tg_send.py --chat <chat_id> --text "Готово: …"
    python3 skills/_shared/tg_send.py --chat <group_id> --thread <thread_id> --video clip.mp4 --caption "Підпис"
    python3 skills/_shared/tg_send.py --chat <chat_id> --file report.xlsx --caption "…"
    python3 skills/_shared/tg_send.py --chat <chat_id> --text-file /tmp/answer.md

Друкує JSON {ok, message_id}. Код виходу 1, якщо Telegram відмовив.

Той самий файл з тим самим підписом у той самий чат протягом DEDUP_MIN хвилин вдруге не
шлеться (друкує попередній message_id і "dedup": true; `--force` — слати все одно). Якщо відео вантажиться
понад 2 хв, Bash-виклик може відвалитись по таймауту, а модель — повторити команду, і файл прийшов би
двічі. Другий такий самий виклик тепер чекає на перший (flock) і бачить, що відео вже надіслано.
"""
import argparse
import hashlib
import json
import mimetypes
import os
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEDUP_MIN = 15


def _dedup_key(chat, thread, method, caption, path):
    st = os.stat(path)
    raw = "|".join(str(x) for x in (chat, thread or "", method, caption or "", os.path.realpath(path),
                                    st.st_size, int(st.st_mtime)))
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]


def _journal():
    return os.path.join(AGENT_DIR, "data", "tg_send_journal.jsonl")


def _recent(key):
    try:
        lines = open(_journal(), encoding="utf-8").read().splitlines()[-500:]
    except OSError:
        return None
    cutoff = time.time() - DEDUP_MIN * 60
    for ln in reversed(lines):
        try:
            d = json.loads(ln)
        except ValueError:
            continue
        if d.get("key") == key and d.get("t", 0) >= cutoff:
            return d
    return None


def _remember(key, message_id):
    try:
        with open(_journal(), "a", encoding="utf-8") as f:
            f.write(json.dumps({"key": key, "t": int(time.time()), "message_id": message_id}) + "\n")
    except OSError:
        pass


def env(key):
    v = os.environ.get(key)
    if v:
        return v
    try:
        for line in open(os.path.join(AGENT_DIR, ".env"), encoding="utf-8", errors="replace"):
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def _multipart(fields, file_field, path):
    boundary = "----tg" + uuid.uuid4().hex
    body = b""
    for k, v in fields.items():
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
    ctype = mimetypes.guess_type(path)[0] or "application/octet-stream"
    with open(path, "rb") as f:
        data = f.read()
    body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{file_field}\"; "
             f"filename=\"{os.path.basename(path)}\"\r\nContent-Type: {ctype}\r\n\r\n").encode() + data + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    return body, f"multipart/form-data; boundary={boundary}"


def call(token, method, fields, file_field=None, path=None, timeout=180):
    url = f"https://api.telegram.org/bot{token}/{method}"
    if path:
        body, ctype = _multipart(fields, file_field, path)
        req = urllib.request.Request(url, data=body, headers={"Content-Type": ctype})
    else:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(fields).encode())
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            return json.loads(e.read())
        except Exception:
            return {"ok": False, "description": f"HTTP {e.code}"}
    except Exception as e:
        return {"ok": False, "description": str(e)}


def mirror(chat, message_id, text):
    """Рядок `out` у messages.db — щоб журнал розмови бачив відправку."""
    hook = os.path.join(AGENT_DIR, "hooks", "tg_mirror.py")
    if not os.path.exists(hook):
        return
    try:
        subprocess.run([sys.executable, hook, "--chat", str(chat), "--message-id", str(message_id),
                        "--text", (text or "")[:4000]], capture_output=True, timeout=20,
                       env=dict(os.environ, HOME=AGENT_DIR))
    except Exception:
        pass


# -- Бібліотечний шлях: розсилки зі скриптів ------------------------------------

_TRANSIENT_HTTP = (408, 420, 429, 500, 502, 503, 504)
_RETRY_DELAYS = (3, 8, 20)


def send_message(chat_id, text, token=None, thread_id=None, delays=_RETRY_DELAYS):
    """Надіслати текст і повернути відповідь Bot API. Ніколи не кидає виняток.

    Навіщо окремо від `call()`: розсилка по списку -- це цикл, і один мережевий збій
    не має права вбивати решту (наприклад `TimeoutError: The read operation timed out`
    посеред циклу). Тут мережеві збої й 5xx/429 переживаємо самі, з паузами між спробами.

    УВАГА: таймаут читання не означає «не доставлено» -- Telegram міг прийняти
    повідомлення і не встигнути віддати відповідь, тож повтор здатен дати дубль.
    Для щоденних розсилок це свідомий розмін: дубль людина переживе,
    мовчазний пропуск (та ще й зламана решта розсилки) ні.
    """
    import time as _time
    token = token or env("TELEGRAM_BOT_TOKEN")
    if not token or not chat_id:
        return {"ok": False, "description": "no token or chat"}
    fields = {"chat_id": str(chat_id), "text": text}
    if thread_id:
        fields["message_thread_id"] = str(thread_id)
    last = {"ok": False, "description": "no attempt"}
    for i in range(len(delays) + 1):
        last = call(token, "sendMessage", fields)
        if last.get("ok"):
            return last
        desc = str(last.get("description") or "").lower()
        transient = (last.get("error_code") in _TRANSIENT_HTTP) or any(
            w in desc for w in ("timed out", "timeout", "temporarily", "reset by peer",
                                "connection", "bad gateway", "try again", "http 5"))
        if not transient or i >= len(delays):
            return last
        _time.sleep(delays[i])
    return last


def main():
    ap = argparse.ArgumentParser(description="Надіслати в Telegram + дзеркало в messages.db")
    ap.add_argument("--chat", required=True)
    ap.add_argument("--thread", default=None, help="message_thread_id (гілка форуму)")
    ap.add_argument("--reply-to", default=None)
    ap.add_argument("--text", default=None)
    ap.add_argument("--text-file", default=None)
    ap.add_argument("--caption", default=None)
    ap.add_argument("--photo", default=None)
    ap.add_argument("--video", default=None)
    ap.add_argument("--animation", default=None, help="gif/mp4-анімація через sendAnimation (крутиться, не документ)")
    ap.add_argument("--file", default=None, help="документ будь-якого типу")
    ap.add_argument("--force", action="store_true",
                    help=f"слати, навіть якщо цей самий файл щойно (≤ {DEDUP_MIN} хв) уже пішов у цей чат")
    a = ap.parse_args()

    token = env("TELEGRAM_BOT_TOKEN")
    if not token:
        sys.exit("⛔ немає TELEGRAM_BOT_TOKEN")
    text = a.text
    if a.text_file:
        text = open(a.text_file, encoding="utf-8").read()
    base = {"chat_id": a.chat}
    if a.thread:
        base["message_thread_id"] = a.thread
    if a.reply_to:
        base["reply_to_message_id"] = a.reply_to

    results = []
    media = [("sendPhoto", "photo", a.photo), ("sendVideo", "video", a.video),
              ("sendAnimation", "animation", a.animation), ("sendDocument", "document", a.file)]
    for method, field, path in media:
        if not path:
            continue
        if not os.path.exists(path):
            sys.exit(f"⛔ файлу немає: {path}")
        fields = dict(base)
        if a.caption:
            fields["caption"] = a.caption[:1024]
        if method == "sendVideo":
            fields["supports_streaming"] = "true"
        key = _dedup_key(a.chat, a.thread, method, a.caption, path)
        import fcntl                            # POSIX; модуль імпортують і на Windows-машині розробки
        lock = open(f"/tmp/tg_send_{key}.lock", "w")
        fcntl.flock(lock, fcntl.LOCK_EX)        # такий самий виклик поруч — чекаємо на нього
        try:
            prev = None if a.force else _recent(key)
            if prev:
                print(f"ℹ {os.path.basename(path)} уже надіслано в {a.chat} (message_id {prev.get('message_id')}) "
                      f"— вдруге не шлю; --force, якщо треба повторити", file=sys.stderr)
                results.append({"ok": True, "result": {"message_id": prev.get("message_id")}, "dedup": True})
                continue
            r = call(token, method, fields, field, path)
            results.append(r)
            if r.get("ok"):
                _remember(key, r["result"]["message_id"])
                mirror(a.chat, r["result"]["message_id"], a.caption or f"[{field}] {os.path.basename(path)}")
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            lock.close()
    if text:
        # Telegram обмежує 4096 символів — довге ріжемо по абзацах.
        chunks, cur = [], ""
        for para in text.split("\n"):
            if len(cur) + len(para) + 1 > 3900:
                chunks.append(cur)
                cur = ""
            cur += para + "\n"
        chunks.append(cur)
        for ch in chunks:
            if not ch.strip():
                continue
            r = call(token, "sendMessage", dict(base, text=ch.rstrip("\n")))
            results.append(r)
            if r.get("ok"):
                mirror(a.chat, r["result"]["message_id"], ch)
    if not results:
        sys.exit("⛔ нічого слати: дай --text / --text-file / --photo / --video / --file")
    ok = all(r.get("ok") for r in results)
    out = {"ok": ok, "message_id": [r.get("result", {}).get("message_id") for r in results if r.get("ok")],
           "error": [r.get("description") for r in results if not r.get("ok")]}
    if any(r.get("dedup") for r in results):
        out["dedup"] = True
    print(json.dumps(out, ensure_ascii=False))
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

