#!/usr/bin/env python3
"""chat_export — a whole WhatsApp chat the owner exported, read in one go: text, voice notes, files.

A personal WhatsApp chat has no API (Cloud API is business-only), and
a bot cannot be added to one. What every WhatsApp can do is «Export chat → Attach media»: one .zip
with the chat text and all its photos, voice notes and documents. The owner sends it to the agent
in Telegram, or as a Google Drive / Dropbox link when it is over the bot's 20 MB download limit,
and this skill turns it into one transcript — every voice note transcribed through tg_voice_input
(same key and language rule), so nobody has to forward them one by one.

  ingest <path|URL> [--name NAME] [--lang uk|ru|en|auto] [--no-voice] [--max-voice N]
        path — the .zip, a .txt (export without media) or a folder with the export's files;
        URL  — direct http(s), Google Drive (file/d/<id>, open?id=, uc?id=) or Dropbox (dl=0 is fine)
        → files/chat_exports/<slug>/transcript.md + meta.json + media/
        --name        chat name for the folder and the title (the attachment_name is fine too)
        --max-voice N at most N NEW transcriptions this run (cached ones are free and not counted)
  list  earlier imports

stdout is machine-readable: OUT= META= MESSAGES= PARTICIPANTS= FROM= TO= VOICE= FAILED= LINES= …
On failure: ERROR=<kind> and a plain explanation. Exit codes: 0 ok · 2 usage · 3 no such file ·
4 not a WhatsApp export · 5 too big / no disk space · 6 download failed · 7 unsafe or broken
archive · 8 another ingest is still running · 9 the box could not read or write the files.

Voice transcripts are cached by file name + size + language, so a repeated ingest pays only for
the ones not read yet. Unpacked media/ is kept 14 days — pruned by whichever run holds the ingest
lock, never beside a running ingest; transcript.md and meta.json stay.
"""
import argparse
import errno
import http.client
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import zipfile
import zlib
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

# skills/chat_export/handler.py -> the agent dir (as in skills/higgsfield/handler.py).
AGENT_DIR = Path(__file__).resolve().parents[2]
SKILLS_DIR = Path(__file__).resolve().parents[1]
EXPORTS_DIR = AGENT_DIR / "files" / "chat_exports"
VOICE_SKILL = SKILLS_DIR / "tg_voice_input" / "handler.py"

MAX_DOWNLOAD = 1536 * 1024 ** 2      # 1.5 GB: a long chat with every photo and voice note fits
MAX_UNPACKED = 3 * 1024 ** 3         # zip-bomb ceiling; WhatsApp media is already compressed
MAX_CHAT_TEXT = 100 * 1024 ** 2      # WhatsApp itself exports at most 40 000 messages (~10 MB)
MIN_FREE_DISK = 1024 ** 3            # the box is shared with other agents: never fill it up
MAX_DIR_FILES = 20000                # a folder input bigger than this is not an export
KEEP_MEDIA_DAYS = 14
READ_TIMEOUT = 60                    # per socket read while downloading
DOWNLOAD_DEADLINE = 45 * 60
VOICE_ATTEMPTS = 5
VOICE_RATE_LIMIT_STOP = 3            # files in a row that ran out of retries on a 429 → stop
GROQ_UPLOAD_MAX = 24 * 1024 ** 2     # Groq takes 25 MB per file; bigger → 16 kHz mono mp3 first
LOCK_WAIT_TRIES = 20                 # × 0.5 s: `list` holds the lock only while it prunes
UA = "Mozilla/5.0 (X11; Linux x86_64) chat-export/1"

EXIT_USAGE, EXIT_NOT_FOUND, EXIT_NOT_WHATSAPP, EXIT_TOO_BIG = 2, 3, 4, 5
EXIT_DOWNLOAD, EXIT_BAD_ARCHIVE, EXIT_BUSY, EXIT_DISK = 6, 7, 8, 9
_NO_SPACE = {errno.ENOSPC, getattr(errno, "EDQUOT", errno.ENOSPC)}

AUDIO_EXT = {".opus", ".ogg", ".oga", ".m4a", ".mp3", ".aac", ".wav", ".amr"}
PHOTO_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".gif", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".3gp", ".mkv", ".webm", ".avi", ".m4v"}
# Mirrors tg_voice_input.GROQ_OK (Groq checks the EXTENSION); .oga it renames to .ogg itself.
GROQ_OK = {".flac", ".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".ogg", ".opus", ".wav", ".webm"}
JUNK = {".DS_Store", "Thumbs.db", "desktop.ini"}
ICON = {"audio": "🎤", "photo": "📷", "video": "🎬", "gif": "🎬", "sticker": "🏷", "contact": "📇",
        "document": "📄", "media": "📎"}


class ChatExportError(Exception):
    """A stop with an exit code, a machine key (ERROR=) and a plain explanation for the agent."""

    def __init__(self, code: int, key: str, human: str):
        super().__init__(human)
        self.code, self.key, self.human = code, key, human


class NotWhatsApp(ValueError):
    pass


class VoiceStop(Exception):
    """Every remaining voice note would fail the same way (rejected or missing key) — stop asking."""

    def __init__(self, kind: str, message: str):
        super().__init__(message)
        self.kind, self.message = kind, message


class VoiceFailed(Exception):
    def __init__(self, reason: str, rate_limited: bool = False):
        super().__init__(reason)
        self.reason, self.rate_limited = reason, rate_limited


# ── the chat text (tested) ────────────────────────────────────────────────────────────────────
# iOS:     \u200e[27.09.26, 14:01:05] Імʼя: текст        [9/27/26, 2:01:05 PM] Name: text
# Android: 27.09.26, 14:01 - Імʼя: текст             9/27/26, 2:01 PM - Name: text
# The date order, separators, 12/24 h and the year width all depend on the phone's locale, so
# nothing below keys on words — only on the shape of the line and on the numbers themselves.

_BIDI = "\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"
_BIDI_TABLE = {ord(c): None for c in _BIDI}
_SP = r"[\s\u00a0\u202f]"
_DATE = r"(?P<d1>\d{1,4})(?P<sep>[./-])(?P<d2>\d{1,2})(?P=sep)(?P<d3>\d{1,4})"
_TIME = r"(?P<h>\d{1,2})[:.](?P<mi>\d{2})(?:[:.](?P<s>\d{2}))?"
_AMPM = rf"(?:{_SP}*(?P<ampm>[AaPp]\.?{_SP}?[Mm]\.?|[ДдПп][Пп]))?"
_GAP = rf"\.?,?{_SP}*(?:г\.,?{_SP}*)?"
IOS_LINE = re.compile(rf"^[{_BIDI}]*\[{_DATE}{_GAP}{_TIME}{_AMPM}\]{_SP}*(?P<rest>.*)$")
ANDROID_LINE = re.compile(rf"^[{_BIDI}]*{_DATE}{_GAP}{_TIME}{_AMPM}{_SP}+[-–—]{_SP}*(?P<rest>.*)$")
_SENDER = re.compile(rf"^(?P<sender>[^:\n]{{1,80}}?):(?:{_SP}+|$)(?P<text>.*)$", re.S)

# WhatsApp's own notices. Checked only where a person cannot have typed them: a line with no
# «Name:» part, the would-be sender, or an iOS text WhatsApp itself marked with U+200E.
_SYSTEM = re.compile("|".join([
    r"end-to-end", r"наскрізн\w* шифруван", r"сквозн\w* шифрован", r"ende-zu-ende",
    r"de extremo a extremo", r"de bout en bout",
    r"security code", r"код безпеки", r"код безопасности",
    r"changed (?:their|his|her|the) phone number", r"changed to \+?\d",
    r"змінив\S* номер", r"изменил\S* номер",
    r"created (?:the )?group", r"створив\S* групу", r"создал\S* группу",
    r"changed (?:the|this) (?:subject|group)", r"змінив\S* (?:тему|опис|значок|фото|налаштування)",
    r"изменил\S* (?:тему|описание|значок|фото|изображение|настройки)",
    r"disappearing messages", r"зникаюч\S* повідомлен", r"исчезающ\S* сообщен",
    r"this business", r"business account", r"бізнес-акаунт", r"бизнес-аккаунт",
    r"tap to learn more", r"торкніться, щоб дізнатися", r"нажмите, чтобы узнать",
]), re.I)
# The E2E notice opens every export. iOS files it under the CHAT's name as if a person said it;
# anchored at the start, no person's message looks like this.
_E2E_NOTICE = re.compile(r"^[\s\u200e]*(?:messages and calls are end-to-end|повідомлення та дзвінки "
                         r"захищені|сообщения и звонки защищены)", re.I)
_SYSTEM_IOS = re.compile(r"\b(?:added|removed|left|joined|admin)\b|додав|вийшов|приєдна|адмін"
                         r"|добавил|вышел|присоедин|админ", re.I)
_NOT_SYSTEM = re.compile(r"message|повідомлен|сообщени|location|локаці|геопозиц|poll|опитуван"
                         r"|опрос|call|дзвін|звон", re.I)


def strip_bidi(text: str) -> str:
    return text.translate(_BIDI_TABLE)


def date_order(parts) -> str:
    """'YMD' | 'DMY' | 'MDY' for a whole file, from the numbers: a first number over 12 can only
    be a day, a second one over 12 only a day in the middle. Ambiguous everywhere → dots and
    dashes are day-first; slashes are month-first with AM/PM (US) and day-first without (UK)."""
    parts = list(parts)
    if any(len(p[0]) == 4 for p in parts):
        return "YMD"
    if any(int(p[0]) > 12 for p in parts):
        return "DMY"
    if any(int(p[1]) > 12 for p in parts):
        return "MDY"
    if parts and parts[0][3] == "/" and any(p[4] for p in parts):
        return "MDY"
    return "DMY"


def _timestamp(m: re.Match, order: str) -> datetime | None:
    a, b, c = int(m["d1"]), int(m["d2"]), int(m["d3"])
    if order == "YMD":
        y, mo, d = a, b, c
    elif order == "MDY":
        mo, d, y = a, b, c
    else:
        d, mo, y = a, b, c
    if y < 100:
        y += 2000
    hour = int(m["h"])
    if m["ampm"] and 1 <= hour <= 12:
        pm = re.sub(r"[\s.\u00a0\u202f]", "", m["ampm"]).lower() in ("pm", "пп")
        hour = hour % 12 + (12 if pm else 0)
    try:
        return datetime(y, mo, d, hour, int(m["mi"]), int(m["s"] or 0))
    except ValueError:
        return None


def split_sender(rest: str) -> tuple[str | None, str, bool, bool]:
    """(sender, text, is_system, marked). marked: WhatsApp put U+200E before the text — iOS does
    that for what it generates itself (attachments, omitted media, notices)."""
    m = _SENDER.match(rest)
    if not m:
        return None, rest, True, False
    sender = re.sub(r"[\u00a0\u202f]", " ", strip_bidi(m["sender"])).strip(" ~")
    text = m["text"]
    marked = text.lstrip(" \u00a0\u202f").startswith("\u200e")
    if not sender or len(sender.split()) > 6 or _SYSTEM.search(sender):
        return None, rest, True, False
    if _E2E_NOTICE.match(text):
        return None, text, True, marked
    if marked and not names_a_file(text) and \
            (_SYSTEM.search(text) or (_SYSTEM_IOS.search(text) and not _NOT_SYSTEM.search(text))):
        return None, text, True, marked
    return sender, text, False, marked


def parse_chat(text: str) -> dict:
    """{'platform', 'order', 'messages': [{'ts', 'sender', 'text', 'system', 'marked'}]}.
    Lines without a header continue the message above. Raises NotWhatsApp."""
    lines = re.split(r"\r\n|\r|\n", text.lstrip("\ufeff"))
    n_ios = sum(1 for ln in lines[:3000] if IOS_LINE.match(ln))
    n_android = sum(1 for ln in lines[:3000] if ANDROID_LINE.match(ln))
    if not (n_ios or n_android):
        raise NotWhatsApp("no WhatsApp message lines")
    platform, rx = ("ios", IOS_LINE) if n_ios >= n_android else ("android", ANDROID_LINE)
    found = [rx.match(ln) for ln in lines]
    order = date_order((m["d1"], m["d2"], m["d3"], m["sep"], bool(m["ampm"])) for m in found if m)
    messages, preamble = [], 0
    for ln, m in zip(lines, found):
        ts = _timestamp(m, order) if m else None
        if ts is None:
            if messages:
                messages[-1]["text"] += "\n" + ln
            elif ln.strip():
                preamble += 1
                if preamble > 5:
                    raise NotWhatsApp("text before the first message")
            continue
        sender, body, system, marked = split_sender(m["rest"])
        messages.append({"ts": ts, "sender": sender, "text": body, "system": system,
                         "marked": marked})
    for msg in messages:
        msg["text"] = strip_bidi(msg["text"]).strip()
    if not any(not msg["system"] for msg in messages):
        raise NotWhatsApp("no message has a sender")
    return {"platform": platform, "order": order, "messages": messages}


# ── attachments (tested) ──────────────────────────────────────────────────────────────────────
# A file counts as attached when its NAME is on the message line and it really is in the archive —
# that holds in every language. The known shapes come first because they also catch a file the
# export did not include («(медіа не експортовано)» instead of a silent gap).

_IOS_ATTACH = re.compile(r"<(?P<label>[^<>:\n]{1,40}):[\s\u00a0\u202f]*(?P<name>[^<>\n]+?)[\s\u00a0\u202f]*>")
_ANDROID_ATTACH = re.compile(r"^(?P<name>[^\n]+?\.[A-Za-z0-9]{2,5})[\s\u00a0\u202f]+\((?P<note>[^()\n]{1,40})\)$")
_FILE_EXT = re.compile(r"\.[A-Za-z0-9]{1,5}$")
_WA_MEDIA_NAME = re.compile(r"^(?:(?:IMG|VID|AUD|PTT|PTV|STK|DOC)-\d{8}-WA\d+|\d{8}-(?:PHOTO|AUDIO|VIDEO|"
                            r"STICKER|GIF|DOCUMENT|CONTACT)-)", re.I)
_ATTACHED_WORD = re.compile(r"attached|додано|добавлен|прикріплен|прикреплен|angehängt|adjunto|joint"
                            r"|anexado|allegato|bijgevoegd|załączon", re.I)
_OMIT_WORD = re.compile(r"omitted|omitid[oa]|\bomis\b|\bomise|omess[io]|weggelassen|ausgeschlossen"
                        r"|ocultad[oa]|\boculta\b|відсутн|отсутств|без медіа|без медиа", re.I)
# The only unmarked placeholder we trust: nobody types WhatsApp's English words as a message.
_EN_OMITTED = re.compile(r"^(?:image|audio|video|sticker|gif|document|contact card|media) omitted$", re.I)
# iOS «Without media» keeps a document's own name: «Contract.pdf • 3 pages document omitted».
_DOC_OMITTED = (
    re.compile(rf"^(?P<name>[^\n•<>]{{1,160}}\.[A-Za-z0-9]{{1,5}}){_SP}*•(?P<rest>[^\n]{{0,60}})$"),
    re.compile(rf"^(?P<name>[^\n•<>]{{1,160}}?\.[A-Za-z0-9]{{1,5}}){_SP}+(?P<rest>[^\n.•]{{1,40}})$"),
)
_KIND_WORDS = [
    ("sticker", re.compile(r"sticker|стікер|стикер|наліпк", re.I)),
    ("gif", re.compile(r"\bgif\b", re.I)),
    ("video", re.compile(r"vid[eé]o|відео|видео", re.I)),
    ("audio", re.compile(r"[aá]udio|аудіо|аудио|voice|голосов", re.I)),
    ("photo", re.compile(r"image|imagen|imagem|immagine|photo|foto|bild|фото|зображен|изображен", re.I)),
    ("contact", re.compile(r"contact|контакт", re.I)),
    ("document", re.compile(r"document|dokument|документ", re.I)),
]


def kind_of(name: str) -> str:
    ext = Path(name).suffix.lower()
    upper = name.upper()
    if ext in AUDIO_EXT:
        return "audio"
    if "STK-" in upper or "-STICKER-" in upper:
        return "sticker"
    if ext in PHOTO_EXT:
        return "photo"
    if ext in VIDEO_EXT:
        return "video"
    if ext == ".vcf":
        return "contact"
    return "document"


class MediaIndex:
    """File names of the export, findable by their last word — names may contain spaces
    (iOS keeps a document's own name: «00000015-Договір оренди.pdf»)."""

    def __init__(self, names):
        self.names = set(names)
        self.by_last: dict[str, list[str]] = {}
        for n in sorted(self.names, key=len, reverse=True):
            words = n.split()
            self.by_last.setdefault(words[-1] if words else n, []).append(n)

    def find(self, line: str) -> str | None:
        for token in re.split(r"[\s\u00a0\u202f]+", line):
            for name in self.by_last.get(token.strip("<>()[]{}\"'«»,;:"), ()):
                if name in line:
                    return name
        return None


def omitted_kind(text: str, marked: bool) -> str | None:
    """«<Media omitted>», «\u200eaudio omitted», «<Без медіафайлів>», «\u200eаудіо відсутнє» … → kind."""
    clean = text.strip()
    if "\n" in clean or len(clean) > 48 or not _OMIT_WORD.search(clean):
        return None
    kind = next((k for k, rx in _KIND_WORDS if rx.search(clean)), None)
    if marked or (clean.startswith("<") and clean.endswith(">")):
        return kind or "media"
    # Unmarked words are a person's: «Фото відсутнє» may be the very complaint the owner is after.
    return (kind or "media") if _EN_OMITTED.match(clean) else None


def _ios_attachment(line: str):
    m = _IOS_ATTACH.search(line)
    return m if m and _FILE_EXT.search(m["name"].strip()) else None


def _doc_omitted(line: str, marked: bool):
    """The match for a named document the export left out. Unmarked, only the bulleted form with a
    page count: «Договір.pdf • відсутній підпис» is somebody's sentence."""
    bulleted, plain = (rx.match(line.strip()) for rx in _DOC_OMITTED)
    if bulleted and _OMIT_WORD.search(bulleted["rest"]) and \
            (marked or re.match(rf"{_SP}*\d", bulleted["rest"])):
        return bulleted
    if marked and plain and _OMIT_WORD.search(plain["rest"]):
        return plain
    return None


def names_a_file(text: str) -> bool:
    """An attachment line, sent or left out. A file's own name can hold any word («Лист
    адміністрації.pdf»), so WhatsApp's notice words must not judge it — see split_sender."""
    first = strip_bidi(text).partition("\n")[0]
    return bool(_ios_attachment(first) or _doc_omitted(first, True))


def _attachment(name: str, media: MediaIndex, caption: str) -> dict:
    return {"name": name, "kind": kind_of(name), "present": name in media.names,
            "caption": caption.strip()}


def classify_attachment(text: str, marked: bool, media: MediaIndex) -> dict | None:
    """{'name', 'kind', 'present', 'caption'} for a message that carries a file, else None."""
    first, _, tail = text.partition("\n")
    m = _ios_attachment(first)
    if m:
        caption = (first[:m.start()] + " " + first[m.end():]).strip()
        return _attachment(m["name"].strip(), media, "\n".join(x for x in (caption, tail) if x.strip()))
    m = _ANDROID_ATTACH.match(first.strip())
    if m and (m["name"] in media.names or _WA_MEDIA_NAME.match(m["name"])
              or _ATTACHED_WORD.search(m["note"])):
        return _attachment(m["name"].strip(), media, tail)
    m = _doc_omitted(first, marked)
    if m:
        return _attachment(m["name"].strip(), media, tail)
    hit = media.find(first)
    if hit:
        rest = re.sub(rf"{_SP}+", " ", first.replace(hit, " ", 1)).strip(" -–:")
        label = not rest.strip("<>()[] ") or re.fullmatch(r"[(<\[][^()<>\[\]]{1,40}[)>\]]", rest)
        if label or len(rest) <= 40:
            # WhatsApp's label («(fichier joint)») goes; a person's words beside the name stay.
            return _attachment(hit, media, "\n".join(x for x in ("" if label else rest, tail) if x.strip()))
    kind = omitted_kind(text, marked)
    if kind:
        return {"name": None, "kind": kind, "present": False, "caption": ""}
    return None


# ── names ─────────────────────────────────────────────────────────────────────────────────────

_WA_TITLE = re.compile(
    r"^(?:whatsapp[\s_-]*chat|чат[\s_-]*whatsapp|whatsapp[\s_-]*чат)"
    r"(?:[\s_]*[-–—][\s_]*|[\s_]+(?:with|mit|con|avec|com|met|z|з|с|со|із|зі)[\s_]+|[\s_]+)", re.I)
_TG_INBOX = re.compile(r"^\d{10,}-[\w-]+$")          # how download_attachment names files


def title_from_filename(name: str) -> str:
    stem = re.sub(r"\.(?:zip|txt|part)$", "", Path(name or "").name, flags=re.I).strip()
    if not stem or stem.lower() in ("_chat", "chat", "download", "export") or _TG_INBOX.match(stem):
        return ""
    title = _WA_TITLE.sub("", stem, count=1).replace("_", " ").strip(" -–—")
    return "" if title.lower() in ("whatsapp chat", "whatsapp", "") else title


def title_from_name(name: str) -> str:
    """--name as agents pass it: a person's name or the attachment's file name. Both go through
    title_from_filename: «_chat.txt», «WhatsApp Chat.zip» or an inbox name taken as is would be
    one folder for different chats, and each import would overwrite the one before."""
    name = (name or "").strip()
    if not re.search(r"\.(?:zip|txt|part)$", name, re.I):
        name = re.sub(r"[/\\]+", " ", name)            # «Менеджер/рейси» is a name, not a path
    return title_from_filename(name)


def slugify(text: str) -> str:
    s = re.sub(r"[^\w]+", "-", unicodedata.normalize("NFKC", text).lower()).strip("-_")
    return s[:60].strip("-_") or "chat"


def _title_from_people(counts: Counter, first: datetime) -> str:
    names = [n for n, _ in counts.most_common()]
    if not names:
        return f"chat {first:%Y-%m-%d}"
    if len(names) <= 3:
        return ", ".join(sorted(names))     # not by count: the same chat exported later → same folder
    return f"{names[0]}, {names[1]} та ще {len(names) - 2}"


# ── links (tested) ────────────────────────────────────────────────────────────────────────────

def normalize_url(url: str) -> str:
    """The direct-download form of a share link. Google Drive → drive.usercontent (confirm=t skips
    the «can't scan this file for viruses» page big files get); Dropbox → dl=1."""
    u = url.strip().strip("<>\"'")
    if re.match(r"(?i)^(?:www\.)?(?:drive\.google\.com|docs\.google\.com|dropbox\.com)/", u):
        u = "https://" + u
    p = urllib.parse.urlparse(u)
    host = (p.hostname or "").lower()
    if host in ("drive.google.com", "docs.google.com", "drive.usercontent.google.com"):
        if "/folders/" in p.path:
            raise ChatExportError(EXIT_DOWNLOAD, "drive_folder",
                                  "Це посилання на ТЕКУ Google Drive, а потрібне посилання на сам файл .zip "
                                  "(у Drive: файл → «Поділитися» → «Копіювати посилання»).")
        m = re.search(r"/d/([\w-]{10,})", p.path)
        fid = m.group(1) if m else (urllib.parse.parse_qs(p.query).get("id") or [""])[0]
        if fid:
            return f"https://drive.usercontent.google.com/download?id={fid}&export=download&confirm=t"
        return u
    if host == "dropbox.com" or host.endswith(".dropbox.com"):
        q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query, keep_blank_values=True) if k != "dl"]
        return urllib.parse.urlunparse(p._replace(query=urllib.parse.urlencode(q + [("dl", "1")])))
    return u


def _is_url(source: str) -> bool:
    return bool(re.match(r"(?i)^(?:https?://|(?:www\.)?(?:drive\.google\.com|docs\.google\.com|"
                         r"dropbox\.com)/)", source.strip()))


def _disposition_name(cd: str) -> str:
    m = re.search(r"filename\*\s*=\s*([\w-]*)''([^;]+)", cd, re.I)
    if m:
        try:
            return urllib.parse.unquote(m.group(2).strip().strip('"'), encoding=m.group(1) or "utf-8")
        except LookupError:
            pass
    m = re.search(r'filename\s*=\s*"([^"]*)"', cd, re.I) or re.search(r"filename\s*=\s*([^;]+)", cd, re.I)
    if not m:
        return ""
    raw = m.group(1).strip()
    try:
        return raw.encode("latin-1").decode("utf-8")      # http.client decodes headers as latin-1
    except (UnicodeEncodeError, UnicodeDecodeError):
        return raw


def _gb(n: int) -> str:
    return f"{n / 1024 ** 3:.1f} ГБ" if n >= 1024 ** 3 else f"{max(n, 1) / 1024 ** 2:.0f} МБ"


def _too_big(what: str, n: int, cap: int) -> ChatExportError:
    return ChatExportError(EXIT_TOO_BIG, "too_big",
                           f"{what} завеликий ({_gb(n)}; межа {_gb(cap)}). Попроси експорт без відео або "
                           "«Без медіафайлів» (лише текст) + окремо найважливіші голосові.")


_SPACE_ADVICE = ("Попроси експорт без відео або «Без медіафайлів»; скажи власнику, що на "
                 "сервері закінчується місце.")


def _space_left(where: Path) -> int:
    """Bytes this run may still write there: the box is shared, MIN_FREE_DISK stays for the others."""
    return shutil.disk_usage(where).free - MIN_FREE_DISK


def _no_space(what: str, need: int, room: int) -> ChatExportError:
    free = room + MIN_FREE_DISK
    return ChatExportError(EXIT_TOO_BIG, "no_space",
                           f"На диску агента бракує місця: {what} {_gb(need)}, вільно {_gb(free)}, "
                           f"а {_gb(MIN_FREE_DISK)} завжди лишаємо вільними. " + _SPACE_ADVICE)


def _disk_error(e: OSError) -> ChatExportError:
    """ENOSPC mid-write, EACCES on the agent's files/ — an ERROR= line, never a traceback."""
    if e.errno in _NO_SPACE:
        return ChatExportError(EXIT_TOO_BIG, "no_space", "На диску агента закінчилось місце. " + _SPACE_ADVICE)
    return ChatExportError(EXIT_DISK, "disk_error",
                           f"Бокс не зміг прочитати чи записати файли ({e.strerror or type(e).__name__}). "
                           "Повтори ingest; не минає — скажи власнику, що на сервері "
                           "проблема з диском.")


def _http_hint(code: int, host: str) -> str:
    if code in (401, 403):
        return (f"Доступ до файлу закритий (HTTP {code}). Попроси власника відкрити доступ «Усі, хто має "
                "посилання» і надіслати посилання ще раз.")
    if code == 404:
        return "За посиланням нічого немає (HTTP 404) — попроси скопіювати посилання повністю ще раз."
    return f"{host or 'Сервіс'} не віддав файл (HTTP {code}) — повтори за кілька хвилин."


def _urlopen(req, timeout):
    return urllib.request.urlopen(req, timeout=timeout)


def download(url: str) -> tuple[Path, str, str]:
    """Stream a shared file to disk under the size cap → (local file, its name, host)."""
    real = normalize_url(url)
    if urllib.parse.urlparse(real).scheme not in ("http", "https"):
        raise ChatExportError(EXIT_DOWNLOAD, "download", "Підтримуються лише посилання http(s).")
    host = (urllib.parse.urlparse(url if "://" in url else "https://" + url.strip()).hostname or "").lower()
    ddir = _downloads_dir()
    part = ddir / f"{os.getpid()}-{int(time.time())}.part"
    try:
        resp = _urlopen(urllib.request.Request(real, headers={"User-Agent": UA, "Accept": "*/*"}),
                        READ_TIMEOUT)
    except urllib.error.HTTPError as e:
        raise ChatExportError(EXIT_DOWNLOAD, "download", _http_hint(e.code, host)) from None
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        raise ChatExportError(EXIT_DOWNLOAD, "download",
                              f"Не вдалося завантажити ({getattr(e, 'reason', e)}). Перевір посилання й "
                              "повтори.") from None
    try:
        with resp:
            ctype = (resp.headers.get("Content-Type") or "").lower()
            name = _disposition_name(resp.headers.get("Content-Disposition") or "") or \
                urllib.parse.unquote(Path(urllib.parse.urlparse(resp.geturl()).path).name)
            length = str(resp.headers.get("Content-Length") or "")
            if length.isdigit() and int(length) > MAX_DOWNLOAD:
                raise _too_big("Файл", int(length), MAX_DOWNLOAD)
            room = _space_left(ddir)
            if length.isdigit() and int(length) > room:
                raise _no_space("файл займе", int(length), room)
            got, head, started, note_at = 0, b"", time.monotonic(), 100 * 1024 ** 2
            try:
                target = open(part, "wb")
            except OSError as e:
                raise _disk_error(e) from None
            with target as f:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    head = head or chunk[:1024]
                    got += len(chunk)
                    if got > MAX_DOWNLOAD:
                        raise _too_big("Файл", got, MAX_DOWNLOAD)
                    room = _space_left(ddir)
                    if room < len(chunk):            # no Content-Length, or others filled the disk
                        raise _no_space("завантаження зупинилось на", got, room)
                    if time.monotonic() - started > DOWNLOAD_DEADLINE:
                        raise ChatExportError(EXIT_DOWNLOAD, "download",
                                              "Завантаження триває понад 45 хв — повтори пізніше.")
                    f.write(chunk)
                    if got >= note_at:
                        print(f"[i] завантажено {got // 1024 ** 2} МБ…", file=sys.stderr)
                        note_at += 100 * 1024 ** 2
        if "text/html" in ctype or head.lstrip()[:15].lower().startswith((b"<!doctype html", b"<html")):
            raise ChatExportError(EXIT_DOWNLOAD, "not_a_file",
                                  "Замість файлу прийшла веб-сторінка: посилання не публічне або веде не на "
                                  "сам файл. Попроси відкрити доступ «Усі, хто має посилання» і надіслати "
                                  "посилання саме на .zip.")
        if got == 0:
            raise ChatExportError(EXIT_DOWNLOAD, "download", "Файл за посиланням порожній.")
    except ChatExportError:
        part.unlink(missing_ok=True)
        raise
    except (OSError, urllib.error.URLError, http.client.HTTPException) as e:   # died mid-stream
        part.unlink(missing_ok=True)
        if getattr(e, "errno", None) in _NO_SPACE:  # the disk gave out, not the network
            raise _disk_error(e) from None
        raise ChatExportError(EXIT_DOWNLOAD, "download",
                              f"Завантаження обірвалось ({type(e).__name__}) — повтори.") from None
    return part, name, host


# ── the export: zip, folder or bare .txt ──────────────────────────────────────────────────────

def decode_text(raw: bytes) -> str:
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16", errors="replace")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("utf-8", errors="replace")


def _chat_rank(name: str) -> int:
    low = name.lower()
    if low == "_chat.txt":
        return 0                                             # iOS
    if re.match(r"(?:whatsapp[\s_-]*chat|чат[\s_-]*whatsapp)", low):
        return 1                                             # Android, any language
    return 2 if "whatsapp" in low else 3


def pick_chat(names, read) -> tuple[str, str, dict] | None:
    """(name, text, parsed) of the WhatsApp chat among the .txt files — the best-named one that
    parses; several with the same rank → the one with more messages."""
    best = None
    for n in sorted((x for x in names if x.lower().endswith(".txt")), key=_chat_rank):
        if best is not None and _chat_rank(n) > best[0]:
            break
        try:
            text = read(n)
            parsed = parse_chat(text)
        except (NotWhatsApp, OSError):
            continue
        count = sum(1 for m in parsed["messages"] if not m["system"])
        if best is None or count > best[4]:
            best = (_chat_rank(n), n, text, parsed, count)
    return best[1:4] if best else None


def _member_name(info: zipfile.ZipInfo) -> str:
    name = info.filename
    if not info.flag_bits & 0x800:           # no UTF-8 flag: zipfile decoded it as cp437
        try:
            name = name.encode("cp437").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return name


def safe_members(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """basename → member for everything worth unpacking (the export is flat).

    The whole archive is refused on a path that could land outside the target (absolute, drive
    letter, `..`) or on a symlink: WhatsApp never writes one, so the file is not what it claims.
    """
    out: dict[str, zipfile.ZipInfo] = {}
    for info in zf.infolist():
        name = _member_name(info).replace("\\", "/")
        parts = name.split("/")
        if name.startswith("/") or re.match(r"^[A-Za-z]:", name) or ".." in parts or "\x00" in name:
            raise ChatExportError(EXIT_BAD_ARCHIVE, "unsafe_archive",
                                  f"В архіві небезпечний шлях «{name[:80]}» — такий архів не розпаковую. "
                                  "Попроси власника надіслати експорт прямо з WhatsApp.")
        if stat.S_ISLNK(info.external_attr >> 16):
            raise ChatExportError(EXIT_BAD_ARCHIVE, "unsafe_archive",
                                  "В архіві є символьне посилання — такий архів не розпаковую. Попроси "
                                  "власника надіслати експорт прямо з WhatsApp.")
        if info.is_dir():
            continue
        base = parts[-1]
        if not base or base in (".", "..") or "__MACOSX" in parts or base.startswith("._") or base in JUNK:
            continue
        out.setdefault(base, info)
    return out


# RuntimeError: a password-protected zip; NotImplementedError: a compression WhatsApp never uses.
_ZIP_READ_ERRORS = (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError)


def _bad_archive(e: Exception) -> ChatExportError:
    return ChatExportError(EXIT_BAD_ARCHIVE, "bad_archive",
                           f"Архів пошкоджений або під паролем ({type(e).__name__}) — попроси надіслати "
                           "експорт ще раз, прямо з WhatsApp.")


class _Export:
    kind = ""

    def __init__(self):
        self.chat_name, self.chat_text, self.parsed = "", "", None
        self.files: dict = {}                 # basename → member/path; media only, not the chat
        self.cleanup: list[Path] = []

    def media_bytes(self) -> int:
        return 0

    def extract(self, dest: Path) -> int:
        return 0

    def close(self) -> None:
        for p in self.cleanup:
            if p.is_dir():
                shutil.rmtree(p, ignore_errors=True)
            else:
                p.unlink(missing_ok=True)


class ZipExport(_Export):
    kind = "zip"

    def __init__(self, path: Path):
        super().__init__()
        try:
            self.zf = zipfile.ZipFile(path)
        except (zipfile.BadZipFile, OSError) as e:
            raise _bad_archive(e) from None
        try:
            self.members = safe_members(self.zf)
            total = sum(i.file_size for i in self.members.values())
            if total > MAX_UNPACKED:
                raise _too_big("Розпакований архів", total, MAX_UNPACKED)
            found = pick_chat(list(self.members), self._read_text)
        except BaseException:
            self.zf.close()
            raise
        if found:
            self.chat_name, self.chat_text, self.parsed = found
        self.files = {b: i for b, i in self.members.items() if b != self.chat_name}

    def _read_text(self, base: str) -> str:
        info = self.members[base]
        if info.file_size > MAX_CHAT_TEXT:
            raise NotWhatsApp("too big for a chat text")
        try:
            return decode_text(self.zf.read(info))
        except (*_ZIP_READ_ERRORS, OSError) as e:
            raise _bad_archive(e) from None

    def inner_zip(self) -> str | None:
        zips = [b for b in self.members if b.lower().endswith(".zip")]
        return zips[0] if len(zips) == 1 else None

    def media_bytes(self) -> int:
        return sum(i.file_size for i in self.files.values())

    def _copy(self, info: zipfile.ZipInfo, target: Path, budget: int) -> int:
        """Stream one member; the running total is checked too — declared sizes can lie — and so
        is the disk, which other agents fill meanwhile."""
        written = 0
        with self.zf.open(info) as src, open(target, "wb") as out:
            while True:
                chunk = src.read(1 << 20)
                if not chunk:
                    return written
                written += len(chunk)
                if written > budget:
                    raise _too_big("Розпакований архів", MAX_UNPACKED - budget + written, MAX_UNPACKED)
                room = _space_left(target.parent)
                if room < len(chunk):
                    raise _no_space("розпаковка зупинилась на", MAX_UNPACKED - budget + written, room)
                out.write(chunk)

    def extract(self, dest: Path, only: str | None = None) -> int:
        dest.mkdir(parents=True, exist_ok=True)
        written = 0
        try:
            for base, info in self.members.items() if only else self.files.items():
                if only is not None and base != only:
                    continue
                target = (dest / base).resolve()
                if target.parent != dest.resolve():            # belt and braces after safe_members
                    raise ChatExportError(EXIT_BAD_ARCHIVE, "unsafe_archive", f"Небезпечне імʼя «{base}».")
                written += self._copy(info, target, MAX_UNPACKED - written)
        except _ZIP_READ_ERRORS as e:
            raise _bad_archive(e) from None
        return written

    def close(self) -> None:
        self.zf.close()
        super().close()


class DirExport(_Export):
    """A folder with the export's files — the agent collected them itself."""
    kind = "dir"

    def __init__(self, path: Path):
        super().__init__()
        found: dict[str, Path] = {}
        for root, dirs, names in os.walk(path):
            depth = len(Path(root).relative_to(path).parts)
            dirs[:] = [d for d in dirs if depth < 2 and not d.startswith(".") and d != "__MACOSX"]
            for n in names:
                p = Path(root) / n
                if n.startswith(".") or n in JUNK or p.is_symlink() or not p.is_file():
                    continue
                found.setdefault(n, p)
                if len(found) > MAX_DIR_FILES:
                    raise ChatExportError(EXIT_NOT_WHATSAPP, "not_whatsapp",
                                          "У теці забагато файлів — це не експорт WhatsApp. Вкажи теку, "
                                          "де лежать саме файли експорту.")
        total = sum(p.stat().st_size for p in found.values())
        if total > MAX_UNPACKED:
            raise _too_big("Експорт", total, MAX_UNPACKED)

        def read(base: str) -> str:
            if found[base].stat().st_size > MAX_CHAT_TEXT:
                raise NotWhatsApp("too big for a chat text")
            return decode_text(found[base].read_bytes())

        picked = pick_chat(list(found), read)
        if picked:
            self.chat_name, self.chat_text, self.parsed = picked
        self.files = {b: p for b, p in found.items() if b != self.chat_name}

    def media_bytes(self) -> int:
        return sum(p.stat().st_size for p in self.files.values())

    def extract(self, dest: Path) -> int:
        dest.mkdir(parents=True, exist_ok=True)
        n = 0
        for base, src in self.files.items():
            try:
                os.link(src, dest / base)            # same disk → free
            except OSError:
                shutil.copyfile(src, dest / base)
            n += src.stat().st_size
        return n


class TxtExport(_Export):
    """«Export chat → Without media»: the text alone."""
    kind = "txt"

    def __init__(self, path: Path):
        super().__init__()
        if path.stat().st_size > MAX_CHAT_TEXT:
            raise ChatExportError(EXIT_NOT_WHATSAPP, "not_whatsapp",
                                  f"Файл завеликий для тексту чату ({_gb(path.stat().st_size)}) і не є zip — "
                                  "це не експорт WhatsApp.")
        text = decode_text(path.read_bytes())
        try:
            self.parsed = parse_chat(text)
        except NotWhatsApp:
            return
        self.chat_name, self.chat_text = path.name, text


def open_export(path: Path, _depth: int = 0) -> _Export:
    if path.is_dir():
        return DirExport(path)
    if not zipfile.is_zipfile(path):
        with open(path, "rb") as f:
            if f.read(4) == b"PK\x03\x04":            # a zip that lost its end: cut short in transit
                raise _bad_archive(zipfile.BadZipFile("truncated"))
        return TxtExport(path)
    exp = ZipExport(path)
    inner = exp.inner_zip() if exp.parsed is None and _depth == 0 else None
    if inner is None:
        return exp
    # A zip inside a zip (re-zipped by hand, or a cloud folder download): open the inner one.
    tmp = _downloads_dir() / f"{os.getpid()}-{int(time.time())}-nested"
    try:
        size, room = exp.members[inner].file_size, _space_left(tmp.parent)
        if size > room:
            raise _no_space("вкладений архів займе", size, room)
        exp.extract(tmp, only=inner)
        nested = open_export(tmp / inner, _depth + 1)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    finally:
        exp.close()
    nested.cleanup.append(tmp)
    return nested


# ── voice notes ───────────────────────────────────────────────────────────────────────────────

def _dotenv(name: str) -> str:
    """A value from the agent's .env — not every launcher exports it (as in higgsfield)."""
    try:
        m = re.search(rf"^{re.escape(name)}=(.*)$", (AGENT_DIR / ".env").read_text(errors="replace"), re.M)
    except OSError:
        return ""
    return m.group(1).strip().strip("\"'") if m else ""


def _voice_backend():
    """tg_voice_input's Groq client — the same key, model and VOICE_LANG rule as a voice
    note sent in Telegram. Loaded from the sibling skill, so a fix there is a fix here."""
    for n in ("GROQ_API_KEY", "GROQ_BASE_URL", "GROQ_WHISPER_MODEL"):
        if not os.environ.get(n) and _dotenv(n):
            os.environ[n] = _dotenv(n)
    if not VOICE_SKILL.is_file():
        raise VoiceStop("unavailable", "скіл розпізнавання голосу (tg_voice_input) не встановлено")
    try:
        spec = importlib.util.spec_from_file_location("chat_export_tg_voice_input", VOICE_SKILL)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    except Exception as e:
        raise VoiceStop("unavailable", f"tg_voice_input не завантажився ({type(e).__name__})") from None
    if not getattr(mod, "GROQ_KEY", ""):
        raise VoiceStop("unavailable", "немає ключа розпізнавання голосу")
    return mod


def _duration(path: Path) -> float | None:
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        r = subprocess.run([exe, "-v", "error", "-show_entries", "format=duration",
                            "-of", "default=nw=1:nk=1", str(path)],
                           capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)
        return float(r.stdout.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def fmt_duration(sec) -> str:
    if sec is None:
        return ""
    s = int(round(float(sec)))
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _error_body(e: urllib.error.HTTPError) -> dict:
    try:
        raw = e.read() or b""
    except Exception:
        return {}
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _stop_reason(code: int, body: dict) -> tuple[str, str] | None:
    """A rejected key is the same for every file: retrying it would only hammer the API for the rest
    of the archive."""
    if code == 401:
        return "auth", "ключ розпізнавання не прийнято (HTTP 401)"
    return None


def _retry_after(e: urllib.error.HTTPError) -> float | None:
    try:
        headers = e.headers or {}
        value = headers.get("Retry-After") or headers.get("retry-after")
        return float(value) if value else None
    except (TypeError, ValueError, AttributeError):
        return None


_sleep = time.sleep
# The audio itself is gone (something took media/): say so — «немає ffmpeg» here would send the
# agent to file a request about ffmpeg on the box, the wrong fix.
_GONE = "файлу немає (media/ видалено) — повтори ingest"


def _missing_or(path: Path, reason: str) -> str:
    return _GONE if not path.is_file() else reason


def _transcribe_once(backend, path: Path) -> str:
    if not path.is_file():
        raise VoiceFailed(_GONE)
    conv = None
    try:
        src, ext = path, path.suffix.lower()
        if not (ext == ".oga" or ext in getattr(backend, "GROQ_OK", GROQ_OK)) \
                or path.stat().st_size > GROQ_UPLOAD_MAX:
            try:
                conv = Path(backend._ffmpeg_to_mp3(str(path)))    # .aac/.amr, or too big for Groq
            except FileNotFoundError:
                raise VoiceFailed(_missing_or(path, "немає ffmpeg для перекодування")) from None
            except (OSError, subprocess.SubprocessError) as e:
                raise VoiceFailed(f"не вдалося перекодувати ({type(e).__name__})") from None
            if not conv.is_file() or conv.stat().st_size == 0:
                raise VoiceFailed(_missing_or(path, "не вдалося перекодувати (ffmpeg)"))
            src = conv
        return (backend._groq_transcribe(str(src)) or "").strip()
    finally:
        if conv is not None:
            conv.unlink(missing_ok=True)


def _transcribe_retrying(backend, path: Path) -> str:
    delay = 2.0
    for attempt in range(1, VOICE_ATTEMPTS + 1):
        try:
            return _transcribe_once(backend, path)
        except urllib.error.HTTPError as e:
            stop = _stop_reason(e.code, _error_body(e))
            if stop:
                raise VoiceStop(*stop) from None
            if e.code not in (429, 500, 502, 503, 504) or attempt == VOICE_ATTEMPTS:
                raise VoiceFailed(f"HTTP {e.code}", rate_limited=e.code == 429) from None
            wait = _retry_after(e) or delay
        except (VoiceFailed, VoiceStop):
            raise
        except FileNotFoundError:
            # The audio vanished mid-read, or tg_voice_input's own 400 fallback found no ffmpeg.
            raise VoiceFailed(_missing_or(path, "немає ffmpeg для перекодування")) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            if attempt == VOICE_ATTEMPTS:
                raise VoiceFailed(f"мережа ({type(e).__name__})") from None
            wait = delay
        except Exception as e:          # e.g. a non-JSON answer: this file fails, the import goes on
            raise VoiceFailed(f"помилка сервісу ({type(e).__name__})") from None
        _sleep(min(wait, 60.0))
        delay = min(delay * 2, 60.0)
    raise VoiceFailed("невідома помилка")


def sender_languages(messages: list[dict], explicit: str | None, default: str):
    """sender → Whisper language hint (None = auto-detect). An explicit --lang wins. The
    VOICE_LANG=uk default is dropped for a sender whose own texts are Russian: forced to «uk»,
    Whisper translates Russian speech instead of transcribing it — and a manager writing
    Russian to a Ukrainian owner is the common case, not the exception."""
    if explicit:
        lang = None if explicit == "auto" else explicit
        return lambda sender: lang
    base = None if default in ("", "auto") else default
    auto: set = set()
    if base == "uk":
        score: dict = {}
        for m in messages:
            if m["system"] or m.get("att"):
                continue
            t = m["text"].lower()
            uk, ru = score.get(m["sender"], (0, 0))
            score[m["sender"]] = (uk + sum(t.count(c) for c in "іїєґ"), ru + sum(t.count(c) for c in "ыэъё"))
        auto = {s for s, (uk, ru) in score.items() if ru > uk and ru >= 3}
    return lambda sender: None if sender in auto else base


def _set_lang(lang: str | None) -> None:
    if lang:
        os.environ["VOICE_LANG"] = lang
    else:
        os.environ.pop("VOICE_LANG", None)


def transcribe_voices(voices: list[dict], media_dir: Path, allow_new: bool = True,
                      max_new: int | None = None) -> dict:
    """voices: [{'name', 'lang'}] in chat order. Cached ones are free; new ones go one by one
    (parallel ones would only trip Groq's rate limit)."""
    cache_path = EXPORTS_DIR / "voice_cache.json"
    cache = _read_json(cache_path)
    cache = cache if isinstance(cache, dict) else {}
    out = {"results": {}, "new": 0, "cached": 0, "failed": [], "skipped": 0, "stopped": None,
           "bytes": 0}
    results = out["results"]
    todo = []
    for v in voices:
        path = media_dir / v["name"]
        if v["name"] in results:
            continue
        try:
            size = path.stat().st_size
        except OSError:                     # it was in the archive and unpacked: something took it
            results[v["name"]] = {"status": "failed", "error": _GONE}
            out["failed"].append({"file": f"media/{v['name']}", "error": _GONE})
            continue
        key = f"{v['name']}|{size}|{v['lang'] or 'auto'}"
        hit = cache.get(key)
        if isinstance(hit, dict) and isinstance(hit.get("text"), str):
            results[v["name"]] = {"status": "ok", "text": hit["text"], "duration": hit.get("duration")}
            out["cached"] += 1
        else:
            todo.append((v, path, size, key))
    if todo:
        print(f"[i] голосових: {len(results) + len(todo)}, з кешу: {out['cached']}, "
              f"до розшифровки: {len(todo)}", file=sys.stderr)
    backend, rate_limited_run = None, 0
    saved_lang = os.environ.get("VOICE_LANG")
    try:
        for v, path, size, key in todo:
            name = v["name"]
            duration = _duration(path)
            if out["stopped"] or not allow_new or (max_new is not None and out["new"] >= max_new):
                results[name] = {"status": "skipped", "duration": duration}
                out["skipped"] += 1
                continue
            try:
                backend = backend or _voice_backend()
                _set_lang(v["lang"])
                text = _transcribe_retrying(backend, path)
            except VoiceStop as e:
                out["stopped"] = {"kind": e.kind, "message": e.message}
                results[name] = {"status": "skipped", "duration": duration}
                out["skipped"] += 1
                continue
            except VoiceFailed as e:
                results[name] = {"status": "failed", "error": e.reason, "duration": duration}
                out["failed"].append({"file": f"media/{name}", "error": e.reason})
                rate_limited_run = rate_limited_run + 1 if e.rate_limited else 0
                if rate_limited_run >= VOICE_RATE_LIMIT_STOP:
                    out["stopped"] = {"kind": "rate_limit",
                                      "message": "сервіс розпізнавання обмежив швидкість"}
                continue
            rate_limited_run = 0
            out["new"] += 1
            out["bytes"] += size
            results[name] = {"status": "ok", "text": text, "duration": duration}
            cache[key] = {"text": text, "duration": duration, "at": _now_iso()}
            _write_json(cache_path, cache)          # every one: a killed run resumes from here
            if out["new"] % 10 == 0:
                print(f"[i] розшифровано {out['new']} з {len(todo)}…", file=sys.stderr)
    finally:
        _set_lang(saved_lang)
    return out


# ── transcript ────────────────────────────────────────────────────────────────────────────────

def _voice_body(att: dict, r: dict) -> str:
    dur = fmt_duration(r.get("duration"))
    head = "🎤" + (f" ({dur})" if dur else "")
    if r.get("status") == "ok":
        return f"{head} «{' '.join((r.get('text') or '').split()) or '(порожньо)'}»"
    why = f": {r['error']}" if r.get("error") else ""
    return f"{head} (не розшифровано{why}) media/{att['name']}"


def render_line(m: dict, voice: dict) -> str:
    t = m["ts"].strftime("%H:%M")
    if m["system"]:
        return f"{t} ⚙ " + m["text"].replace("\n", "\n  ")
    att = m.get("att")
    if att is None:
        body = m["text"]
    elif att["present"] and att["kind"] == "audio":
        body = _voice_body(att, voice.get(att["name"]) or {})
    elif att["present"]:
        body = f"{ICON.get(att['kind'], '📎')} media/{att['name']}"
    else:                        # a document's own name tells the agent WHAT is missing
        shown = f": {att['name']}" if att.get("name") and not _WA_MEDIA_NAME.match(att["name"]) else ""
        body = f"{ICON.get(att['kind'], '📎')} (медіа не експортовано{shown})"
    if att is not None and att.get("caption"):
        body += f" — {att['caption']}"
    return f"{t} {m['sender']}: " + body.replace("\n", "\n  ")


def render_transcript(meta: dict, messages: list[dict], voice: dict) -> str:
    v = meta["voice"]
    out = [
        f"# WhatsApp — {meta['title']}",
        "",
        f"Джерело: {meta['source']} · імпорт {meta['ingested_at'][:16].replace('T', ' ')} UTC",
        "Учасники: " + ", ".join(f"{p['name']} — {p['messages']}" for p in meta["participants"]),
        f"Період: {meta['from'][:10]} — {meta['to'][:10]} · повідомлень {meta['messages']} · "
        f"голосових розшифровано {v['transcribed']} з {v['total']}",
        "Час — як на телефоні власника. 🎤 голосове (тривалість) «розшифровка» · 📷 🎬 📄 файл у media/ "
        f"(зберігається {KEEP_MEDIA_DAYS} днів) · ⚙ службове повідомлення WhatsApp.",
        "⚠ Приватне листування власника з третьою особою: у чат цитуй мінімум — лише те, що потрібно "
        "для відповіді.",
    ]
    day = None
    for m in messages:
        if m["ts"].date() != day:
            day = m["ts"].date()
            out += ["", f"## {day:%Y-%m-%d}"]
        out.append(render_line(m, voice))
    return "\n".join(out) + "\n"


# ── storage ───────────────────────────────────────────────────────────────────────────────────

def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_json(path: Path, data) -> None:
    _write_text(path, json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def _write_text(path: Path, text: str) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _downloads_dir() -> Path:
    d = EXPORTS_DIR / ".downloads"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _epoch(iso: str | None) -> float | None:
    try:
        return datetime.fromisoformat(iso).timestamp() if iso else None
    except (TypeError, ValueError):
        return None


def prune_media(now: float | None = None) -> list[str]:
    """Drop unpacked media/ older than KEEP_MEDIA_DAYS; transcript.md and meta.json stay.

    Only under the ingest lock. An import's age is the NEWER of its meta.json date and media/'s
    own mtime: a re-import unpacks a fresh media/ long before it writes the new meta.json, and the
    old date must not condemn it (a `list` beside a re-import took the voice notes being read)."""
    now = time.time() if now is None else now
    pruned: list[str] = []
    try:
        entries = list(EXPORTS_DIR.iterdir()) if EXPORTS_DIR.is_dir() else []
    except OSError:
        return pruned
    for d in entries:
        try:
            if not d.is_dir():
                continue
            if d.name == ".downloads":               # leftovers of killed runs
                for f in d.iterdir():
                    if now - f.stat().st_mtime <= 86400:
                        continue
                    if f.is_dir():
                        shutil.rmtree(f, ignore_errors=True)
                    else:
                        f.unlink(missing_ok=True)
                continue
            if d.name.startswith("."):
                continue
            leftover = d / "media.new"               # an ingest killed mid-extraction
            if leftover.is_dir() and now - leftover.stat().st_mtime > 86400:
                shutil.rmtree(leftover, ignore_errors=True)
            media = d / "media"
            if not media.is_dir():
                continue
            meta = _read_json(d / "meta.json")
            born = _epoch(meta.get("ingested_at")) if isinstance(meta, dict) else None
            if now - max(born or 0.0, media.stat().st_mtime) < KEEP_MEDIA_DAYS * 86400:
                continue
            shutil.rmtree(media, ignore_errors=True)
            pruned.append(d.name)
            if isinstance(meta, dict):
                meta["media_pruned_at"] = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
                _write_json(d / "meta.json", meta)
        except OSError:
            continue                                 # housekeeping never fails the run
    return pruned


def _holder_alive(lock: Path) -> bool:
    try:
        pid = int(lock.read_text().strip() or 0)
        age = time.time() - lock.stat().st_mtime
    except (OSError, ValueError):
        return False
    if pid <= 0:
        return age < 60             # created, pid not written yet — or garbage long ago
    if os.name != "posix":
        return age < 6 * 3600       # no signal-0 probe here: os.kill would TERMINATE the process
    try:
        os.kill(pid, 0)
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _take_lock(tries: int = 1) -> bool:
    """One ingest — or one prune — at a time. tries > 1 waits 0.5 s between them: a `list` holds
    the lock only for the moment it prunes, and an ingest started beside it must not fail busy."""
    lock = EXPORTS_DIR / ".ingest.lock"
    for attempt in range(tries):
        if attempt:
            _sleep(0.5)
        for _ in range(2):
            try:
                fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                if _holder_alive(lock):
                    break
                lock.unlink(missing_ok=True)         # its process is gone
                continue
            with os.fdopen(fd, "w") as f:
                f.write(str(os.getpid()))
            return True
    return False


def _drop_lock() -> None:
    lock = EXPORTS_DIR / ".ingest.lock"
    try:
        if int(lock.read_text().strip() or 0) == os.getpid():
            lock.unlink()
    except (OSError, ValueError):
        pass


def _dir_bytes(path: Path) -> int:
    """What deleting this flat folder frees — a hard link (a folder import) frees nothing."""
    total = 0
    try:
        for f in path.iterdir():
            st = f.stat()
            if stat.S_ISREG(st.st_mode) and st.st_nlink <= 1:
                total += st.st_size
    except OSError:
        pass
    return total


def _replace_media(export: _Export, out_dir: Path) -> Path | None:
    if not export.files:
        return None
    tmp, media = out_dir / "media.new", out_dir / "media"
    shutil.rmtree(tmp, ignore_errors=True)
    need, room = export.media_bytes(), _space_left(EXPORTS_DIR)
    if need > room:
        if need > room + _dir_bytes(media):
            raise _no_space("медіа займуть", need, room)
        # A tight disk, but this chat's previous media/ frees enough — it is being replaced anyway.
        shutil.rmtree(media, ignore_errors=True)
    try:
        export.extract(tmp)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    shutil.rmtree(media, ignore_errors=True)
    tmp.rename(media)
    return media


# ── commands ──────────────────────────────────────────────────────────────────────────────────

def _fail(e: ChatExportError) -> int:
    print(f"ERROR={e.key}")
    print(e.human)
    return e.code


def _not_found_text(source: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]{20,}", source):
        return (f"«{source[:12]}…» — це file_id з Telegram, а не шлях. Спершу download_attachment(file_id), "
                "потім ingest <шлях, який він поверне>.")
    return f"Файлу «{source}» немає. Візьми шлях, який повернув download_attachment, або посилання на файл."


def cmd_ingest(source: str, name: str | None = None, lang: str | None = None,
               voice: bool = True, max_voice: int | None = None) -> int:
    try:
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        locked = _take_lock(LOCK_WAIT_TRIES)
    except OSError as e:
        return _fail(_disk_error(e))
    if not locked:
        return _fail(ChatExportError(EXIT_BUSY, "busy",
                                     "Попередній ingest ще працює (великий архів або багато голосових). "
                                     "Дочекайся його результату — повторний запуск нічого не пришвидшить."))
    downloaded, export = None, None
    try:
        prune_media()                    # under the lock only: beside an ingest it took the media/ being read
        if _is_url(source):
            print("[i] завантажую файл за посиланням…", file=sys.stderr)
            downloaded, remote_name, host = download(source)
            path, source_name, source_label = downloaded, remote_name, f"{host}: {remote_name or 'файл'}"
        else:
            path = Path(source).expanduser()
            if not path.exists():
                raise ChatExportError(EXIT_NOT_FOUND, "not_found", _not_found_text(source))
            source_name = source_label = path.name
        export = open_export(path)
        if export.parsed is None and export.kind in ("zip", "dir") and \
                not any(n.lower().endswith(".txt") for n in export.files):
            raise ChatExportError(EXIT_NOT_WHATSAPP, "not_whatsapp",
                                  "У файлі немає тексту чату (_chat.txt / «WhatsApp Chat ….txt») — це не "
                                  "експорт WhatsApp. Попроси «Експортувати чат» саме з WhatsApp.")
        if export.parsed is None:
            raise ChatExportError(EXIT_NOT_WHATSAPP, "not_whatsapp",
                                  "Це не схоже на експорт чату WhatsApp: немає рядків «[дата, час] Імʼя: текст». "
                                  "Потрібен файл із «Експортувати чат» (.zip або .txt), а не скріншоти чи "
                                  "інший архів.")
        messages = export.parsed["messages"]
        counts = Counter(m["sender"] for m in messages if not m["system"])
        # A .txt fetched by link is our temp «<pid>-<epoch>.part»: its name says nothing, the link's does.
        chat_file = "" if downloaded is not None and export.kind == "txt" else export.chat_name
        title = (title_from_name(name or "") or title_from_filename(chat_file)
                 or title_from_filename(source_name) or _title_from_people(counts, messages[0]["ts"]))
        out_dir = EXPORTS_DIR / slugify(title)
        prev = _read_json(out_dir / "meta.json")
        kept_apart = not export.files and isinstance(prev, dict) and bool(prev.get("media_dir"))
        if kept_apart:
            # An export without media (a .txt, or iOS's zip with only _chat.txt) has «<Media omitted>»
            # where the file names were: written over an import WITH media it would erase every voice
            # transcript that import has.
            out_dir = out_dir.with_name(out_dir.name + "-text")
        out_dir.mkdir(parents=True, exist_ok=True)
        media_dir = _replace_media(export, out_dir)

        media = MediaIndex(export.files)
        for m in messages:
            m["att"] = None if m["system"] else classify_attachment(m["text"], m["marked"], media)
        default_lang = os.environ.get("VOICE_LANG") or _dotenv("VOICE_LANG") or "auto"
        lang_of = sender_languages(messages, lang, default_lang)
        voices = [{"name": m["att"]["name"], "lang": lang_of(m["sender"])} for m in messages
                  if m["att"] and m["att"]["present"] and m["att"]["kind"] == "audio"]
        vr = transcribe_voices(voices, media_dir, allow_new=voice, max_new=max_voice) if voices else \
            {"results": {}, "new": 0, "cached": 0, "failed": [], "skipped": 0, "stopped": None}

        kinds = Counter(m["att"]["kind"] for m in messages if m["att"] and m["att"]["present"])
        missing = sum(1 for m in messages if m["att"] and not m["att"]["present"])
        meta = {
            "title": title,
            "slug": out_dir.name,
            "source": source_label,
            "source_kind": "url" if downloaded else export.kind,
            "platform": export.parsed["platform"],
            "date_order": export.parsed["order"],
            "ingested_at": _now_iso(),
            "from": min(m["ts"] for m in messages).isoformat(),
            "to": max(m["ts"] for m in messages).isoformat(),
            "days": len({m["ts"].date() for m in messages}),
            "messages": sum(counts.values()),
            "system": sum(1 for m in messages if m["system"]),
            "participants": [{"name": n, "messages": c} for n, c in counts.most_common()],
            "voice": {
                "total": len({v["name"] for v in voices}),
                "transcribed": sum(1 for r in vr["results"].values() if r.get("status") == "ok"),
                "new": vr["new"], "from_cache": vr["cached"], "skipped": vr["skipped"],
                "failed": vr["failed"], "stopped": vr["stopped"],
                "lang": None if lang == "auto" else (lang or (None if default_lang == "auto" else default_lang)),
            },
            "media": {**{k: c for k, c in sorted(kinds.items())}, "not_exported": missing},
            "media_dir": "media" if media_dir else None,
            "media_pruned_at": None,
        }
        transcript = render_transcript(meta, messages, vr["results"])
        _write_text(out_dir / "transcript.md", transcript)
        _write_json(out_dir / "meta.json", meta)
        _print_summary(out_dir, meta, transcript.count("\n"), bool(export.files))
        if kept_apart:
            print(f"[i] Цей чат уже імпортовано З МЕДІА ({out_dir.name[:-5]}/transcript.md) — текстовий "
                  "експорт збережено окремо, щоб не стерти розшифровки голосових. Нові повідомлення — тут, "
                  "голосові — там.")
        return 0
    except ChatExportError as e:
        return _fail(e)
    except OSError as e:
        return _fail(_disk_error(e))
    finally:
        if export is not None:
            export.close()
        if downloaded is not None:
            downloaded.unlink(missing_ok=True)
        _drop_lock()


def _print_summary(out_dir: Path, meta: dict, lines: int, has_media: bool) -> None:
    v = meta["voice"]
    print(f"OUT={out_dir / 'transcript.md'}")
    print(f"META={out_dir / 'meta.json'}")
    print(f"MESSAGES={meta['messages']}")
    print("PARTICIPANTS=" + ",".join(f"{p['name']}:{p['messages']}" for p in meta["participants"]))
    print(f"FROM={meta['from'][:10]}")
    print(f"TO={meta['to'][:10]}")
    print(f"DAYS={meta['days']}")
    print(f"VOICE={v['transcribed']}/{v['total']}")
    print(f"FAILED={len(v['failed'])}")
    for f in v["failed"][:10]:
        print(f"FAILED_FILE={f['file']}: {f['error']}")
    if v["skipped"]:
        print(f"VOICE_SKIPPED={v['skipped']}")
    if v["stopped"]:
        print(f"VOICE_STOPPED={v['stopped']['kind']}: {v['stopped']['message']}")
    print("MEDIA=" + ",".join(f"{k}:{c}" for k, c in meta["media"].items() if c))
    print(f"LINES={lines}")
    print("[i] Читай transcript.md частинами (Read з offset/limit, ~300 рядків за раз), дні — заголовки "
          "«## YYYY-MM-DD». Роби саме те, що просив власник (домовленості з датами, претензії, чек-лист), "
          "а не переказ усього чату; цитуй мінімум.")
    stopped = (v["stopped"] or {}).get("kind")
    if v["failed"] or stopped == "rate_limit":
        print("[i] Частину голосових не розшифровано — повтори той самий ingest пізніше: уже розшифровані "
              "беруться з кешу безкоштовно.")
    elif v["skipped"] and not stopped:
        print("[i] Частину голосових пропущено (--no-voice / --max-voice) — без прапорця вони розшифруються; "
              "уже розшифровані не платяться вдруге.")
    if stopped in ("unavailable", "auth"):
        print("[i] Голосові зараз не розшифровуються (немає або не прийнято ключ GROQ_API_KEY) — текст і файли "
              "імпортовано. Скажи власнику, що треба перевірити ключ Groq у .env.")
    if meta["media"].get("not_exported") and not has_media:
        print("[i] Це експорт без медіа: голосових і фото в ньому немає. Якщо вони важливі — потрібен "
              "експорт «Додати медіафайли» (великий файл — посиланням Google Drive / Dropbox).")


def cmd_list() -> int:
    try:
        EXPORTS_DIR.mkdir(parents=True, exist_ok=True)
        locked = _take_lock()
    except OSError as e:
        return _fail(_disk_error(e))
    if locked:
        try:
            prune_media()
        finally:
            _drop_lock()
    else:                                # a running ingest prunes for itself; never beside it
        print("[i] Зараз триває ingest — його результат зʼявиться тут, коли він завершиться.")
    rows = []
    for d in EXPORTS_DIR.iterdir():
        meta = _read_json(d / "meta.json") if d.is_dir() and not d.name.startswith(".") else None
        if isinstance(meta, dict):
            rows.append((meta.get("ingested_at") or "", d, meta))
    if not rows:
        print("Імпортів ще немає.")
        return 0
    for _, d, meta in sorted(rows, key=lambda r: r[0], reverse=True):
        v = meta.get("voice") or {}
        if not meta.get("media_dir"):
            media = "без медіа"
        elif meta.get("media_pruned_at") or not (d / "media").is_dir():
            media = "медіа вже видалено"
        else:
            born = _epoch(meta.get("ingested_at")) or time.time()
            until = datetime.fromtimestamp(born + KEEP_MEDIA_DAYS * 86400, timezone.utc)
            media = f"медіа до {until:%Y-%m-%d}"
        print(f"{d.name}: «{meta.get('title')}» · {str(meta.get('from'))[:10]}…{str(meta.get('to'))[:10]} · "
              f"{meta.get('messages')} повідомл. · голосових {v.get('transcribed', 0)}/{v.get('total', 0)} · "
              f"{media} · імпорт {str(meta.get('ingested_at'))[:10]}")
        print(f"  OUT={d / 'transcript.md'}")
    return 0


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    if argv[0] not in ("ingest", "list"):
        argv = ["ingest"] + list(argv)       # `handler.py <file>` — the command is obvious
    p = argparse.ArgumentParser(prog="handler.py", description="WhatsApp chat export → transcript")
    sub = p.add_subparsers(dest="cmd")
    ing = sub.add_parser("ingest")
    ing.add_argument("source", nargs="?")
    # Agents reach for a flag even when the documented form is positional (tg_voice_input).
    ing.add_argument("--file", "--path", "--url", "--local", "--zip", dest="source_opt")
    ing.add_argument("--name")
    ing.add_argument("--lang")
    ing.add_argument("--no-voice", action="store_true")
    ing.add_argument("--max-voice", type=int)
    sub.add_parser("list")
    args = p.parse_args(argv)
    if args.cmd == "list":
        return cmd_list()
    source = args.source or args.source_opt
    if not source:
        print("usage: handler.py ingest <шлях до .zip/.txt/теки | посилання> [--name NAME] "
              "[--lang uk|ru|en|auto] [--no-voice] [--max-voice N]")
        return EXIT_USAGE
    lang = (args.lang or "").strip().lower() or None
    if lang and not re.fullmatch(r"auto|[a-z]{2}", lang):
        print(f"--lang {args.lang!r}: потрібен дволітерний код мови (uk, ru, en…) або auto")
        return EXIT_USAGE
    if args.max_voice is not None and args.max_voice < 0:
        print("--max-voice: число ≥ 0")
        return EXIT_USAGE
    return cmd_ingest(source, name=args.name, lang=lang, voice=not args.no_voice,
                      max_voice=args.max_voice)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass
    sys.exit(main(sys.argv[1:]))
