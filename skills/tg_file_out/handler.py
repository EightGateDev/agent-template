#!/usr/bin/env python3
"""Send a FILE to Telegram — the last step of every report and every document.

Usage: python handler.py <chat_id> <path> [--caption "..."] [--as-document|--as-photo]
Env:   TELEGRAM_BOT_TOKEN (required)

Why this exists as its own skill: tg_voice_output does sendVoice behind an ElevenLabs TTS
call, nanobanana does sendPhoto behind an image generator, and the telegram plugin's `reply`
tool takes text only. A generated PDF report had nowhere to go — printing its path is, from
the user's chair, the same as producing nothing.

The messages.db mirror is not bookkeeping. Delivery ground truth is an `out`
row after an `in` row; any reply-tracking or catch-up logic reads it. An agent that answered
with a FILE and nothing else would look like an agent that stayed silent, and could be woken
again to answer a question it already answered.

Pure stdlib: no requests, no telegram library. The skill has to work on the system python3
even when a per-agent .venv is broken.
"""
import json
import mimetypes
import os
import sqlite3
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

# Telegram's own caps for a bot upload.
MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
MAX_PHOTO_BYTES = 10 * 1024 * 1024
# Charts and stamps go as photos so they are visible in the chat without a tap; everything
# else (pdf, xlsx, csv) goes as a document so it arrives byte-identical.
PHOTO_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp"}
# Telegram caps a caption at 1024 characters and answers 400 above it.
MAX_CAPTION_CHARS = 1024


class SendError(RuntimeError):
    """A failure the agent relays to the client as-is."""


def _multipart(fields: dict[str, str], file_field: str, filename: str,
               mime: str, blob: bytes) -> tuple[bytes, str]:
    boundary = f"----FinFileOut{uuid.uuid4().hex}"
    out = bytearray()
    for name, value in fields.items():
        out += (f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="{name}"\r\n\r\n'
                f"{value}\r\n").encode()
    out += (f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="{file_field}"; filename="{filename}"\r\n'
            f"Content-Type: {mime}\r\n\r\n").encode()
    out += blob
    out += f"\r\n--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


def _post(method: str, body: bytes, content_type: str) -> dict:
    req = urllib.request.Request(f"{TG_API}/{method}", data=body,
                                 headers={"Content-Type": content_type}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            result = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            detail = json.loads(e.read()).get("description", "")
        except Exception:
            pass
        raise SendError(f"Telegram відмовив ({e.code}): {detail or e.reason}") from e
    except urllib.error.URLError as e:
        raise SendError(f"Не достукався до Telegram: {e.reason}") from e
    if not result.get("ok"):
        raise SendError(f"Telegram відмовив: {result.get('description') or result}")
    return result


def _bot_username() -> str:
    try:
        with urllib.request.urlopen(f"{TG_API}/getMe", timeout=10) as r:
            return json.loads(r.read()).get("result", {}).get("username") or "bot"
    except Exception:
        return "bot"


def messages_db() -> Path:
    """Where the telegram plugin keeps its message log.

    $HOME first, expanduser second: on Windows expanduser ignores HOME entirely and answers
    USERPROFILE, so a test — or a developer running this by hand — would write into their own
    profile instead of the agent's. On the fleet the two agree and this is a no-op.
    """
    home = os.environ.get("HOME") or os.path.expanduser("~")
    return Path(home) / ".claude" / "channels" / "telegram" / "messages.db"


def _log_outbound(chat_id: str, text: str, message_id) -> None:
    """Mirror the plugin's outbound logging into messages.db.

    Best-effort by design — a logging failure must never swallow a delivered file. Same
    shape as tg_voice_output.handler._log_outbound, which solves the identical problem for
    sendVoice.
    """
    username = _bot_username()
    try:
        con = sqlite3.connect(str(messages_db()), timeout=5)
        con.execute(
            "INSERT INTO messages (chat_id,user_id,username,direction,text,ts,message_id) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(chat_id), "", username, "out", text, int(time.time() * 1000), message_id))
        con.commit()
        con.close()
    except Exception as e:
        sys.stderr.write(f"tg_file_out:log:sqlite: {e}\n")


def send_file(chat_id: str, path: str, caption: str = "",
              as_document: bool | None = None) -> dict:
    """Deliver one file to a chat. Returns {"method", "message_id", "bytes", "file"}."""
    if not BOT_TOKEN:
        raise SendError("TELEGRAM_BOT_TOKEN не заданий — файл нікуди відправляти.")
    src = Path(path).expanduser()
    if not src.is_file():
        raise SendError(f"Не знайшов файл {src}. Спершу згенеруй його, потім відсилай.")
    size = src.stat().st_size
    if size > MAX_DOCUMENT_BYTES:
        raise SendError(f"Файл {size // 1024 // 1024} МБ — завеликий для Telegram (ліміт "
                        f"50 МБ). Звузь період звіту або віддай CSV замість XLSX.")
    suffix = src.suffix.lower()
    photo = (suffix in PHOTO_SUFFIXES) if as_document is None else (not as_document)
    # A big image still has to ARRIVE. sendPhoto caps at 10 MB, sendDocument at 50 — so an
    # oversize chart degrades to an attachment instead of a refusal.
    if photo and size > MAX_PHOTO_BYTES:
        photo = False
    method, field = ("sendPhoto", "photo") if photo else ("sendDocument", "document")
    mime = mimetypes.guess_type(src.name)[0] or "application/octet-stream"
    fields = {"chat_id": str(chat_id)}
    if caption:
        fields["caption"] = caption[:MAX_CAPTION_CHARS]
    body, content_type = _multipart(fields, field, src.name, mime, src.read_bytes())
    result = _post(method, body, content_type)
    message_id = (result.get("result") or {}).get("message_id")
    _log_outbound(chat_id, f"📎 {src.name}" + (f" — {caption}" if caption else ""), message_id)
    return {"method": method, "message_id": message_id, "bytes": size, "file": str(src)}


def main() -> int:
    args = sys.argv[1:]
    if len(args) < 2:
        print('Usage: handler.py <chat_id> <path> [--caption "..."] [--as-document]',
              file=sys.stderr)
        return 2
    chat_id, path = args[0], args[1]
    caption, as_document = "", None
    rest = args[2:]
    while rest:
        flag = rest.pop(0)
        if flag == "--caption" and rest:
            caption = rest.pop(0)
        elif flag == "--as-document":
            as_document = True
        elif flag == "--as-photo":
            as_document = False
        else:
            print(f"Невідомий прапорець: {flag}", file=sys.stderr)
            return 2
    try:
        print(json.dumps(send_file(chat_id, path, caption, as_document), ensure_ascii=False))
    except SendError as e:
        print(str(e), file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    # Ukrainian on stderr dies with a UnicodeEncodeError on a cp1251 stdout; no-op on the fleet.
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):  # pragma: no cover
            pass
    sys.exit(main())
