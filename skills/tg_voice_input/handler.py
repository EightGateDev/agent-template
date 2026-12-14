#!/usr/bin/env python3
"""Transcribe audio/video via Groq Whisper.

Accepts EITHER a local file path (e.g. a reel .mp4 from cobalt_dl) OR a
Telegram file_id. The local-path branch is what the reel pipeline uses:
  cobalt_dl  →  local .mp4  →  tg_voice_input  →  transcript

Usage: python handler.py <file_id | local_audio_path>
       (also accepts --local <path> / --file-id <id>, which agents keep reaching for)
Env:   GROQ_API_KEY   (required)
       TELEGRAM_BOT_TOKEN   (only for the file_id branch)
       GROQ_WHISPER_MODEL   (optional override; default whisper-large-v3-turbo)
       GROQ_WHISPER_FALLBACK_MODEL  (tried once when Groq rate-limits the first model)
       GROQ_BASE_URL        (optional override of https://api.groq.com)
       VOICE_LANG           (optional language hint, e.g. uk / en)
       Unset ones are read from the agent's .env — no `. ./.env` needed before the call.
"""
import sys
import os
import io
import json
import tempfile
import mimetypes
import urllib.request
import urllib.parse
import urllib.error

try:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "_shared"))
    from usage_logger import log_usage as _log_usage
except Exception:
    def _log_usage(*a, **kw): pass
try:
    from http_err import http_err_detail as _http_err
except Exception:
    def _http_err(e): return str(e)

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _env(name: str, default: str = "") -> str:
    """Exported env first, then the agent's .env. The session shell does not export it, so
    agents kept prefixing every call with `set -a; . ./.env` — and a call without it came back
    "GROQ_API_KEY not set", which reads like a broken key. chat_export reads .env the same way."""
    v = os.environ.get(name)
    if v:
        return v
    try:
        with open(os.path.join(AGENT_DIR, ".env"), errors="replace") as f:
            for line in f:
                k, sep, val = line.strip().partition("=")
                if sep and k.strip() == name:
                    return val.strip().strip("\"'")
    except OSError:
        pass
    return default


GROQ_KEY = _env("GROQ_API_KEY")
GROQ_BASE_URL = _env("GROQ_BASE_URL", "https://api.groq.com").rstrip("/")
BOT_TOKEN = _env("TELEGRAM_BOT_TOKEN")
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
MODEL = _env("GROQ_WHISPER_MODEL", "whisper-large-v3-turbo")
# Groq counts its rate limits PER MODEL: when whisper-large-v3-turbo hits its daily limit the
# other Whisper model still has its own counter, so a model rate limit is retried once on it.
FALLBACK_MODEL = _env("GROQ_WHISPER_FALLBACK_MODEL",
                      "whisper-large-v3" if MODEL != "whisper-large-v3" else "whisper-large-v3-turbo")
LAST_MODEL = MODEL  # the model that actually answered
# Groq validates audio by file EXTENSION. Telegram voice notes arrive as ".oga"
# (Ogg/Opus) which Groq REJECTS with HTTP 400 — must be sent as .ogg/.opus/.mp3.
GROQ_OK = {".flac", ".mp3", ".mp4", ".mpeg", ".mpga", ".m4a", ".ogg", ".opus", ".wav", ".webm"}


def _tg_get_file_path(file_id: str) -> str:
    url = f"{TG_API}/getFile?file_id={urllib.parse.quote(file_id)}"
    with urllib.request.urlopen(url, timeout=10) as r:
        data = json.loads(r.read())
    if not data.get("ok"):
        raise RuntimeError(f"getFile failed: {data}")
    return data["result"]["file_path"]


def _tg_download(file_path: str, dest: str) -> None:
    url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}"
    urllib.request.urlretrieve(url, dest)


def _groq_post(filename: str, mime: str, audio_bytes: bytes, model: str = "", key: str = "") -> str:
    boundary = "----FormBoundary7MA4YWxkTrZu0gW"
    # Language hint. Without it Whisper guesses from the audio, and on a SHORT clip it guesses
    # badly: a two-second Ukrainian "Привіт, я Справа" came back as Russian "Привет, я справа"
    # — close enough to look like a real answer, wrong enough that the agent misread the intent.
    # Unset = keep the old auto-detect behaviour, so existing agents are untouched; VOICE_LANG=uk
    # is set for agents whose client base is Ukrainian.
    lang = (os.environ.get("VOICE_LANG") or "").strip()
    lang_part = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="language"\r\n\r\n'
        f"{lang}\r\n"
    ) if lang else ""
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: {mime}\r\n\r\n"
    ).encode() + audio_bytes + (
        f"\r\n--{boundary}\r\n"
        f'Content-Disposition: form-data; name="model"\r\n\r\n'
        f"{model or MODEL}\r\n"
        f"{lang_part}"
        f"--{boundary}--\r\n"
    ).encode()
    req = urllib.request.Request(
        f"{GROQ_BASE_URL}/openai/v1/audio/transcriptions",
        data=body,
        headers={
            "Authorization": f"Bearer {key or GROQ_KEY}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "groq-python/0.9.0",  # Cloudflare blocks urllib's default UA
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.loads(r.read()).get("text", "")


def _ffmpeg_to_mp3(src: str) -> str:
    import subprocess
    dst = src + ".conv.mp3"
    subprocess.run(["ffmpeg", "-nostdin", "-i", src, "-vn", "-ar", "16000", "-ac", "1", "-f", "mp3", dst, "-y"],
                   capture_output=True, timeout=120, stdin=subprocess.DEVNULL)
    return dst


def _model_rate_limited(e: urllib.error.HTTPError) -> tuple[bool, bytes]:
    """(is it Groq's own per-model rate limit, the body). Any other 429 is not retried."""
    try:
        body = e.read()
    except Exception:
        body = b""
    if e.code != 429:
        return False, body
    return "Rate limit reached for model" in body.decode("utf-8", errors="replace"), body


def _groq_post_models(filename: str, mime: str, audio_bytes: bytes, key: str = "") -> str:
    global LAST_MODEL
    try:
        LAST_MODEL = MODEL
        return _groq_post(filename, mime, audio_bytes, MODEL, key=key)
    except urllib.error.HTTPError as e:
        limited, body = _model_rate_limited(e)
        if not limited or not FALLBACK_MODEL or FALLBACK_MODEL == MODEL:
            # body was read above — hand the caller an error it can still read
            raise urllib.error.HTTPError(e.url, e.code, e.msg, e.hdrs, io.BytesIO(body)) from None
    LAST_MODEL = FALLBACK_MODEL
    return _groq_post(filename, mime, audio_bytes, FALLBACK_MODEL, key=key)


def _groq_post_any_model(filename: str, mime: str, audio_bytes: bytes) -> str:
    """Primary model, then the fallback model on Groq's per-model rate limit."""
    return _groq_post_models(filename, mime, audio_bytes, GROQ_KEY)


def _groq_transcribe(audio_path: str) -> str:
    base, ext = os.path.splitext(os.path.basename(audio_path))
    ext = ext.lower()
    safe_ext = ".ogg" if ext == ".oga" else ext     # Telegram .oga -> Groq-accepted .ogg
    if safe_ext not in GROQ_OK:
        safe_ext = ".ogg"                            # TG voice is ogg/opus
    mime = "audio/ogg" if safe_ext in (".ogg", ".opus") else (
        mimetypes.guess_type("x" + safe_ext)[0] or "application/octet-stream")
    audio_bytes = open(audio_path, "rb").read()
    try:
        return _groq_post_any_model(base + safe_ext, mime, audio_bytes)
    except urllib.error.HTTPError as e:
        if e.code != 400:
            raise
        # Last-resort: re-encode to mp3 and retry (handles odd/corrupt containers
        # and over-cap videos — strips the video track, shrinks the upload).
        mp3 = None
        try:
            mp3 = _ffmpeg_to_mp3(audio_path)
            return _groq_post_any_model("audio.mp3", "audio/mpeg", open(mp3, "rb").read())
        finally:
            if mp3 and os.path.exists(mp3):
                try:
                    os.unlink(mp3)
                except Exception:
                    pass


_LOCAL_FLAGS = {"--local", "--path", "--file", "--audio"}
_FILE_ID_FLAGS = {"--file-id", "--file_id", "--fileid", "--id"}
# A Telegram file_id is an opaque base64-ish blob — no slashes, no extension. Anything with a
# path separator or a media extension is a PATH, and if it is missing that is a broken path,
# not something to hand to getFile.
_MEDIA_EXT = {".oga", ".ogg", ".opus", ".mp3", ".mp4", ".m4a", ".wav", ".webm", ".flac", ".mpeg", ".mpga"}


def _parse_arg(argv: list[str]) -> str:
    """The documented call is positional, but agents write `--local <path>` anyway.

    Accept both. Silently treating `--local` as a file_id would send the path to Telegram
    getFile, where it comes back as a bare HTTP 400.
    """
    if not argv:
        return ""
    head = argv[0]
    if not head.startswith("-"):
        return head
    flag, _, inline = head.partition("=")
    if flag not in _LOCAL_FLAGS | _FILE_ID_FLAGS:
        raise ValueError(
            f"unknown option {flag!r}. Usage: handler.py <file_id | local_path> "
            f"(or --local <path> / --file-id <id>)")
    return inline or (argv[1] if len(argv) > 1 else "")


def _looks_like_path(arg: str) -> bool:
    return "/" in arg or "\\" in arg or os.path.splitext(arg)[1].lower() in _MEDIA_EXT


def transcribe_voice(arg: str) -> str:
    if not GROQ_KEY:
        return "GROQ_API_KEY not set. Add it to agent secrets."
    if arg.startswith("-"):
        return (f"{arg} is an option, not a file. Usage: handler.py <file_id | local_path> "
                f"(or --local <path> / --file-id <id>).")
    if not os.path.exists(arg) and _looks_like_path(arg):
        # Path-shaped but absent: say so. The old code fell through to the Telegram branch
        # and reported Telegram's 400, which reads like the transcription service is down.
        return f"File not found: {arg}"
    # A local path (reel .mp4 from cobalt_dl, debug, retries) takes precedence
    # over the Telegram file_id branch.
    if os.path.exists(arg):
        try:
            text = _groq_transcribe(arg)
            _log_usage("groq", os.path.getsize(arg), "audio_bytes", {"model": LAST_MODEL})
            return text or "(empty transcription)"
        except urllib.error.HTTPError as e:
            return f"Transcription error: {_http_err(e)}"
        except Exception as e:
            return f"Transcription error: {e}"
    if not BOT_TOKEN:
        return "TELEGRAM_BOT_TOKEN not set (needed only for the file_id branch)."
    tmp_path = None
    try:
        file_path = _tg_get_file_path(arg)
        ext = os.path.splitext(file_path)[1] or ".ogg"
        with tempfile.NamedTemporaryFile(suffix=ext, delete=False) as tmp:
            tmp_path = tmp.name
        _tg_download(file_path, tmp_path)
        size = os.path.getsize(tmp_path)
        text = _groq_transcribe(tmp_path)
        _log_usage("groq", size, "audio_bytes", {"model": LAST_MODEL})
        return text or "(empty transcription)"
    except urllib.error.HTTPError as e:
        return f"Transcription error: {_http_err(e)}"
    except Exception as e:
        return f"Transcription error: {e}"
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except Exception:
                pass


if __name__ == "__main__":
    try:
        target = _parse_arg(sys.argv[1:])
    except ValueError as e:
        print(f"Transcription error: {e}", file=sys.stderr)
        sys.exit(2)
    if not target:
        print("Usage: handler.py <file_id | local_audio_path>", file=sys.stderr)
        sys.exit(1)
    print(transcribe_voice(target))
