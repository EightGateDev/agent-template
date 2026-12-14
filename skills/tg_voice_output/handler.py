#!/usr/bin/env python3
"""Send a voice reply via ElevenLabs TTS + Telegram sendVoice.

Usage: python handler.py <chat_id> "text to speak" [--lang sk|de|en]
Env:   ELEVENLABS_API_KEY, ELEVENLABS_VOICE_ID (optional),
       ELEVENLABS_MODEL_ID (optional, default eleven_v4), TELEGRAM_BOT_TOKEN
       ELEVENLABS_REPLACEMENTS (optional) — JSON map of pronunciation fixes, e.g. {"Robi": "Ro-bi"}
       ELEVENLABS_VOICE_ID_<LANG> (optional) — a native voice for replies in that language,
         e.g. ELEVENLABS_VOICE_ID_DE=<voice_id>; the language is --lang or recognised from the text
       ELEVENLABS_VOICE_SETTINGS (optional) — e.g. stability:0.55,similarity_boost:0.8,style:0.35
"""
import sys
import os
import re
import json
import time
import tempfile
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

ELEVEN_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
ELEVEN_BASE_URL = os.environ.get("ELEVENLABS_BASE_URL", "https://api.elevenlabs.io").rstrip("/")
# Multilingual by default: a mono-language model reads foreign words with the wrong
# phonetics ("später" → "спетер"), which quietly breaks language-tutoring agents.
# NOTE the voice matters as much as the model — a voice locked to one language keeps
# its accent whatever the model. Default is ElevenLabs v4 (94 languages).
# ELEVENLABS_MODEL_ID in .env overrides it per agent, on the next message (see _model_id).
DEFAULT_MODEL_ID = "eleven_v4"
BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
DEFAULT_VOICE_ID = "21m00Tcm4TlvDq8ikWAM"  # Rachel


def _env_paths() -> list:
    paths = []
    for base in (os.environ.get("HOME", ""), os.getcwd(),
                 os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))):
        path = os.path.join(base or ".", ".env")
        if path not in paths:
            paths.append(path)
    return paths


def _env_file(key: str) -> str:
    """Read a var from the agent .env as well as the process env, so a pronunciation
    tweak takes effect on the NEXT voice message instead of waiting for a restart
    (same trick as skills/phone_call/handler.py)."""
    v = os.environ.get(key)
    if v not in (None, ""):
        return v
    for path in _env_paths():
        try:
            for line in open(path, encoding="utf-8", errors="ignore"):
                line = line.strip()
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        except Exception:
            pass
    return ""


def _env_keys() -> set:
    """Every variable name set in the process env or the agent .env files."""
    keys = set(os.environ)
    for path in _env_paths():
        try:
            for line in open(path, encoding="utf-8", errors="ignore"):
                name = line.split("=", 1)[0].strip()
                if name and not name.startswith("#"):
                    keys.add(name)
        except Exception:
            pass
    return keys


# An EMPTY `ELEVENLABS_VOICE_ID=` line in .env must not beat the default: the URL would become
# /v1/text-to-speech/ → 404 on every voice message. Empty = unset: an empty process value falls
# through to the .env file, so a voice set there works on the next message without a restart.
VOICE_ID = _env_file("ELEVENLABS_VOICE_ID") or DEFAULT_VOICE_ID


def _apply_pronunciation(text: str) -> str:
    """Rewrite words the voice mispronounces, for the SPOKEN text only.

    ElevenLabs reads some names by their English lookalike (e.g. "Robi" as "Robbie"). On the
    v3/v4 models the only available lever is an alias/respelling: phoneme rules exist but
    ElevenLabs supports them on Flash/Turbo v2 only, so there is no IPA route here.

    Config is ELEVENLABS_REPLACEMENTS, a JSON object {"written": "as it should sound"}.
    Never raises: a malformed value logs and leaves the text alone, because a voice
    message that ships with an odd vowel beats one that does not ship at all."""
    raw = _env_file("ELEVENLABS_REPLACEMENTS").strip()
    if not raw:
        return text
    try:
        pairs = json.loads(raw)
    except Exception as e:
        sys.stderr.write(f"voice:pronunciation: ignoring malformed ELEVENLABS_REPLACEMENTS: {e}\n")
        return text
    if not isinstance(pairs, dict):
        sys.stderr.write("voice:pronunciation: ELEVENLABS_REPLACEMENTS must be a JSON object\n")
        return text
    # Longest key first, so a short key cannot consume part of a longer one.
    for src in sorted((k for k in pairs if k), key=len, reverse=True):
        dst = pairs[src]
        if isinstance(dst, str):
            text = text.replace(src, dst)
    return text


# A voice per reply language (e.g. an owner who wants replies in Slovak, German and English). One
# voice reads every language through the multilingual model, but with its own accent: an English
# voice reads a German name with an English accent. A native voice per language is
# ELEVENLABS_VOICE_ID_<LANG> in .env — shell-safe, read on every message like the rest. List every
# language the agent speaks, its own voice's language too: that is what keeps a German surname inside
# an English reply from switching the reply to the German voice.
_LANG_VOICE_KEY = re.compile(r"^ELEVENLABS_VOICE_ID_([A-Z]{2})$")
# Letters only one of these languages writes. «ä» is both German and Slovak, so it counts for neither.
_MARKS = {"sk": set("áčďéíĺľňóôŕšťúýž"), "de": set("öüß")}
# Frequent short words that are not words in the other two («a», «to», «in» are, so they are left out).
_STOPWORDS = {
    "en": {"the", "and", "is", "are", "you", "your", "of", "it", "that", "for", "with", "this", "have",
           "be", "about", "at", "on", "don't", "i'm", "it's", "what", "will", "can"},
    "de": {"und", "ist", "nicht", "ich", "der", "die", "das", "mit", "für", "auf", "sie", "es", "ein",
           "eine", "zu", "den", "dem", "du", "wir", "sind", "heute", "gibt", "auch", "noch"},
    "sk": {"je", "sa", "na", "že", "som", "si", "nie", "ako", "aj", "pre", "ale", "máš", "sme", "ste",
           "dnes", "sú", "alebo", "ktorý", "ktorá", "už", "len"},
}
_DEFAULT_SETTINGS = {"stability": 0.5, "similarity_boost": 0.75}


def _detect_lang(text: str):
    """'sk' / 'de' / 'en' for a reply written in one of them, None for Cyrillic or anything unclear.
    None means the agent's own voice — the same as before any language voice existed."""
    letters = [c for c in text.lower() if c.isalpha()]
    cyrillic = sum(1 for c in letters if "Ѐ" <= c <= "ӿ")
    if not letters or cyrillic * 2 >= len(letters):
        return None
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)?", text.lower())
    score = {lang: sum(w in stop for w in words) for lang, stop in _STOPWORDS.items()}
    for lang, marks in _MARKS.items():
        score[lang] += 2 * sum(c in marks for c in letters)
    ranked = sorted(score.items(), key=lambda kv: kv[1], reverse=True)
    if ranked[0][1] == 0 or ranked[0][1] == ranked[1][1]:
        return None
    return ranked[0][0]


def _pick_voice(text: str, lang=None) -> tuple:
    """(voice_id, lang) for this reply; (VOICE_ID, None) when no voice is set for its language."""
    langs = {m.group(1).lower() for m in map(_LANG_VOICE_KEY.match, _env_keys()) if m}
    if not langs:
        return VOICE_ID, None
    lang = (lang or "").strip().lower() or _detect_lang(text)
    voice = _env_file(f"ELEVENLABS_VOICE_ID_{lang.upper()}") if lang in langs else ""
    return (voice, lang) if voice else (VOICE_ID, None)


def _voice_settings() -> dict:
    """ELEVENLABS_VOICE_SETTINGS=stability:0.55,similarity_boost:0.8,style:0.35,use_speaker_boost:true —
    the agent's own tuning of its voice; anything malformed keeps the defaults."""
    raw = _env_file("ELEVENLABS_VOICE_SETTINGS").strip()
    if not raw:
        return dict(_DEFAULT_SETTINGS)
    settings = {}
    for pair in raw.split(","):
        name, sep, value = pair.partition(":")
        name, value = name.strip(), value.strip().lower()
        if not sep or not name or not value:
            sys.stderr.write(f"voice:settings: ignoring malformed ELEVENLABS_VOICE_SETTINGS {raw!r}\n")
            return dict(_DEFAULT_SETTINGS)
        if value in ("true", "false"):
            settings[name] = value == "true"
        else:
            try:
                settings[name] = float(value)
            except ValueError:
                sys.stderr.write(f"voice:settings: ignoring malformed ELEVENLABS_VOICE_SETTINGS {raw!r}\n")
                return dict(_DEFAULT_SETTINGS)
    return {**_DEFAULT_SETTINGS, **settings}


def _tts_with_fallback(text: str, voice: str) -> tuple:
    """(audio, chars_used, voice_used). A library voice can disappear when its author withdraws it:
    the reply then goes out in the agent's own voice instead of not going out at all."""
    try:
        audio, chars = _elevenlabs_tts(text, voice)
        return audio, chars, voice
    except urllib.error.HTTPError as e:
        if voice == VOICE_ID:
            raise
        sys.stderr.write(f"voice:lang-voice {voice} failed ({e.code}), using the default voice\n")
    audio, chars = _elevenlabs_tts(text, VOICE_ID)
    return audio, chars, VOICE_ID


def _parse_args(argv: list) -> tuple:
    """<chat_id> <text...> [--lang xx] → (chat_id, text, lang); the flag is never spoken."""
    chat_id, rest, lang = argv[0], list(argv[1:]), None
    if "--lang" in rest:
        i = rest.index("--lang")
        if i + 1 < len(rest):
            lang = rest[i + 1]
            del rest[i:i + 2]
    return chat_id, " ".join(rest), lang


def _model_id() -> str:
    return _env_file("ELEVENLABS_MODEL_ID").strip() or DEFAULT_MODEL_ID


def _elevenlabs_tts(text: str, voice: str = "") -> tuple[bytes, int]:
    """Returns (audio_bytes, chars_used). chars_used from character-cost response header."""
    url = f"{ELEVEN_BASE_URL}/v1/text-to-speech/{voice or VOICE_ID}"
    payload = json.dumps({
        "text": text,
        "model_id": _model_id(),
        "voice_settings": _voice_settings(),
    }).encode()
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "xi-api-key": ELEVEN_KEY,
            "Content-Type": "application/json",
            "Accept": "audio/mpeg",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        audio = r.read()
        chars_used = int(r.headers.get("character-cost", len(text)))
    return audio, chars_used


def _tg_send_voice(chat_id: str, audio_path: str) -> dict:
    boundary = "----FormBoundary9XMkTrZu0gW"
    with open(audio_path, "rb") as f:
        audio_bytes = f.read()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="chat_id"\r\n\r\n'
        f"{chat_id}\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="voice"; filename="voice.mp3"\r\n'
        f"Content-Type: audio/mpeg\r\n\r\n"
    ).encode() + audio_bytes + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{TG_API}/sendVoice",
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read())


def _bot_username() -> str:
    try:
        with urllib.request.urlopen(f"{TG_API}/getMe", timeout=10) as r:
            return json.loads(r.read()).get("result", {}).get("username") or "bot"
    except Exception:
        return "bot"


def _log_outbound(chat_id: str, text: str, message_id) -> None:
    """Mirror the telegram plugin's outbound logging into the local messages.db.
    A voice reply goes out via sendVoice, bypassing the plugin's `reply` path — so
    without this it would be invisible in read_messages. Best-effort; never breaks the send."""
    username = _bot_username()
    ts_ms = int(time.time() * 1000)
    # local messages.db (same schema the plugin creates)
    try:
        import sqlite3
        db = os.path.expanduser("~/.claude/channels/telegram/messages.db")
        con = sqlite3.connect(db, timeout=5)
        con.execute(
            "INSERT INTO messages (chat_id,user_id,username,direction,text,ts,message_id) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(chat_id), "", username, "out", text, ts_ms, message_id))
        con.commit()
        # A voice answer is an answer: close this chat's open tags like the `reply` tool does.
        try:
            con.execute("UPDATE mentions SET status='closed', closed_ts=?, closed_by='voice' "
                        "WHERE chat_id=? AND status='open' AND ts<=?", (ts_ms, str(chat_id), ts_ms))
            con.commit()
        except sqlite3.OperationalError:
            pass  # no tag ledger on this agent
        con.close()
    except Exception as e:
        sys.stderr.write(f"voice:log:sqlite: {e}\n")


def speak(chat_id: str, text: str, lang=None) -> str:
    if not ELEVEN_KEY:
        return "ELEVENLABS_API_KEY not set. Add it to agent secrets."
    if not BOT_TOKEN:
        return "TELEGRAM_BOT_TOKEN not set."
    try:
        # Speak the corrected text; `text` stays original so the dashboard log reads normally.
        voice, lang = _pick_voice(text, lang)
        audio, chars_used, voice = _tts_with_fallback(_apply_pronunciation(text), voice)
        _log_usage("elevenlabs", chars_used, "chars", {"voice_id": voice, **({"lang": lang} if lang else {})})
        with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tmp:
            tmp.write(audio)
            tmp_path = tmp.name
        result = _tg_send_voice(chat_id, tmp_path)
        os.unlink(tmp_path)
        if result.get("ok"):
            msg_id = (result.get("result") or {}).get("message_id")
            _log_outbound(chat_id, f"🎤 {text}", msg_id)
            return "Voice message sent."
        return f"Telegram error: {result}"
    except urllib.error.HTTPError as e:
        return f"Voice output error: {_http_err(e)}"
    except Exception as e:
        return f"Voice output error: {e}"


if __name__ == "__main__":
    chat_id, text, lang = _parse_args(sys.argv[1:]) if len(sys.argv) > 1 else ("", "", None)
    if not chat_id or not text.strip():
        print('Usage: handler.py <chat_id> "<text>" [--lang sk|de|en]', file=sys.stderr)
        sys.exit(1)
    print(speak(chat_id, text, lang))
