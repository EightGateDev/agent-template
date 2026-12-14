#!/usr/bin/env python3
"""
Reel / short-video audio analysis.

Download the audio track from a PUBLIC short video (Instagram Reel, TikTok,
YouTube Short, Facebook, X/Twitter — anything yt-dlp supports) and transcribe
it to text via Groq Whisper. This bypasses the "Instagram shows reels only
after login" wall for public content — yt-dlp fetches the media directly, no
IG session or API key needed for the download.

Usage:
  python handler.py analyze "<URL>" [--lang xx] [--keep] [--out PATH]
      Download audio + transcribe. Prints JSON {audio_path, metadata, transcript}.
  python handler.py download "<URL>" [--out PATH]
      Only download the audio track. Prints JSON {audio_path, metadata}.
  python handler.py transcribe "<FILE>" [--lang xx]
      Transcribe a local audio file (.mp3/.m4a/.ogg/.opus/.wav/.webm). Prints text.

Env:  GROQ_API_KEY   (transcription — same key as tg_voice_input)
Deps: yt-dlp  (pip install yt-dlp) — required
      ffmpeg  (optional) — used to re-encode to mp3; if absent, the native
              audio (m4a/webm/opus) is downloaded and transcribed as-is.

Limits:
  - Public and "login-walled but accessible" reels download fine.
  - Private / subscriber-only content cannot be downloaded (yt-dlp errors out).
  - Groq Whisper accepts files up to 25 MB; reel audio is normally < 2 MB.
"""
import argparse
import glob
import json
import mimetypes
import os
import shutil
import subprocess
import sys
import urllib.request
import urllib.error

try:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "_shared"))
    from usage_logger import log_usage as _log_usage
except Exception:
    def _log_usage(*a, **kw):
        pass
try:
    from http_err import http_err_detail as _http_err
except Exception:
    def _http_err(e):
        return str(e)

GROQ_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_BASE_URL = os.environ.get("GROQ_BASE_URL", "https://api.groq.com").rstrip("/")
GROQ_MODEL = "whisper-large-v3-turbo"
AUDIO_EXTS = (".mp3", ".m4a", ".ogg", ".opus", ".wav", ".webm", ".aac", ".flac", ".mpga", ".mp4")


def _run(cmd, timeout=240):
    p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout)
    return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")


def _find_audio(base):
    for f in sorted(glob.glob(base + ".*")):
        if f.endswith(".info.json"):
            continue
        if os.path.splitext(f)[1].lower() in AUDIO_EXTS:
            return f
    return None


# Per-user default: on a shared host /tmp is sticky, and /tmp/reel.<ext> left by another user
# cannot be overwritten (PermissionError).
DEFAULT_BASE = f"/tmp/reel-{os.getuid()}"


def _normalize_base(out):
    """Accept either a base path (/tmp/reel) or a file path (/tmp/reel.mp3)."""
    low = out.lower()
    for ext in AUDIO_EXTS:
        if low.endswith(ext):
            return out[: -len(ext)]
    return out


def _cobalt_module():
    """Load the sibling cobalt_dl skill as a module (single source of truth for
    the instance list). Returns None if that skill isn't installed."""
    import importlib.util
    p = os.path.join(os.path.dirname(__file__), "..", "cobalt_dl", "handler.py")
    if not os.path.exists(p):
        return None
    spec = importlib.util.spec_from_file_location("cobalt_dl_handler", p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _extract_audio_mp3(video_path):
    """If ffmpeg is present, strip the full video down to a small mp3 (keeps the
    upload under Groq Whisper's ~25 MB cap). Returns the mp3 path, or the
    original video path unchanged if ffmpeg is unavailable (Groq accepts .mp4)."""
    if not shutil.which("ffmpeg"):
        return video_path
    mp3 = os.path.splitext(video_path)[0] + ".mp3"
    try:
        subprocess.run(["ffmpeg", "-nostdin", "-i", video_path, "-vn", "-ar", "16000", "-ac", "1",
                        "-f", "mp3", mp3, "-y", "-loglevel", "quiet"],
                       check=False, timeout=180, stdin=subprocess.DEVNULL)
    except Exception:
        return video_path
    if os.path.exists(mp3) and os.path.getsize(mp3) > 0:
        try:
            os.unlink(video_path)
        except OSError:
            pass
        return mp3
    return video_path


def _download_via_cobalt(url, base):
    """PRIMARY downloader: relay the fetch through a Cobalt community instance so
    it comes from THEIR IP, not the agent's — Instagram never rate-limits / login-walls
    the agent's server. download_media() loops instances and verifies the file is
    non-empty, so a broken instance auto-falls-through. Returns (audio_path, meta)
    or None to fall back to yt-dlp."""
    mod = _cobalt_module()
    if mod is None:
        return None
    out_dir = os.path.dirname(base) or "."
    try:
        path, media_type = mod.download_media(url, out_dir)
    except Exception as e:
        sys.stderr.write(f"[reel] cobalt failed, falling back to yt-dlp: {e}\n")
        return None
    if media_type != "video":
        try:
            os.unlink(path)
        except OSError:
            pass
        return None  # photo-only post — nothing to transcribe; let yt-dlp try
    audio = _extract_audio_mp3(path)
    return audio, {"webpage_url": url, "source": "cobalt", "extractor": "cobalt"}


def download_audio(url, base=DEFAULT_BASE):
    """Download a short video's audio. PRIMARY = Cobalt (no IP block); FALLBACK =
    yt-dlp (this server's IP → Instagram may rate-limit / login-wall it). Returns
    (audio_path, metadata)."""
    via = _download_via_cobalt(url, base)
    if via is not None:
        return via
    return _download_audio_ytdlp(url, base)


def _ytdlp_python():
    """Interpreter that can `import yt_dlp`. Agents call this handler with system
    python3, while yt-dlp lives in the agent's .venv (<agent>/.venv) — without this
    the fallback reported "not installed" and agents tried pip on their own."""
    try:
        import importlib.util
        if importlib.util.find_spec("yt_dlp"):
            return sys.executable
    except Exception:
        pass
    venv_py = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                           ".venv", "bin", "python3")
    return venv_py if os.path.exists(venv_py) else sys.executable


def _download_audio_ytdlp(url, base=DEFAULT_BASE):
    """FALLBACK downloader. Pulls the audio track to <base>.<ext> via yt-dlp.

    IPv4-first: Instagram rate-limits a VPS's IPv6 far harder (whole /64 blocks)
    than its IPv4. The anonymous per-IP budget is tiny (~1-2 fetches per window),
    so we make as FEW requests as possible — one attempt, low internal retries,
    and we do NOT re-hammer on a rate-limit (that only burns the budget faster).
    """
    have_ffmpeg = bool(shutil.which("ffmpeg"))
    base_args = [
        "--no-playlist", "--write-info-json",
        "--retries", "2", "--extractor-retries", "2",
        "--socket-timeout", "30", "--sleep-requests", "1",
        "-o", base + ".%(ext)s", url,
    ]

    def run_once(net, native):
        for f in glob.glob(base + ".*"):
            try:
                os.unlink(f)
            except OSError:
                pass
        fmt = (["-f", "bestaudio/best"] if (native or not have_ffmpeg)
               else ["-x", "--audio-format", "mp3"])
        cmd = [_ytdlp_python(), "-m", "yt_dlp"] + net + fmt + base_args
        try:
            return _run(cmd)
        except subprocess.TimeoutExpired:
            return 1, "", "yt-dlp timed out (download took too long)"

    rc, out, err = run_once(["-4"], native=False)   # IPv4 first
    el = err.lower()
    if not _find_audio(base):
        if "No module named" in err and "yt_dlp" in err:
            raise RuntimeError("yt-dlp not installed. Run: pip install yt-dlp")
        if have_ffmpeg and ("ffmpeg" in el or "ffprobe" in el):
            # mp3 re-encode needs ffmpeg → take the native track instead (still IPv4)
            rc, out, err = run_once(["-4"], native=True)
        elif any(s in el for s in ("network is unreachable", "cannot assign",
                                    "name or service not known", "no route to host",
                                    "temporary failure in name resolution")):
            # this host has no usable IPv4 → fall back to the default network
            rc, out, err = run_once([], native=False)
        # NOTE: on a rate-limit / login-required error we deliberately do NOT retry.

    audio = _find_audio(base)
    if not audio and "not a bot" in (err or out).lower():
        mod = _cobalt_module()
        hint = getattr(mod, "YOUTUBE_BLOCKED_HINT", "") if mod else ""
        raise RuntimeError(f"yt-dlp: the site asks to confirm 'not a bot' — this server's IP is blocked. {hint}".strip())
    if not audio:
        tail = (err or out).strip()[-600:]
        raise RuntimeError(f"yt-dlp could not download (private/removed or rate-limited?): {tail}")

    meta = {}
    info = base + ".info.json"
    if os.path.exists(info):
        try:
            with open(info, encoding="utf-8") as fh:
                d = json.load(fh)
            meta = {
                "title": d.get("title"),
                "uploader": d.get("uploader") or d.get("channel") or d.get("uploader_id"),
                "duration_sec": d.get("duration"),
                "description": (d.get("description") or "")[:2000],
                "webpage_url": d.get("webpage_url") or url,
                "extractor": d.get("extractor_key") or d.get("extractor"),
                "like_count": d.get("like_count"),
                "view_count": d.get("view_count"),
                "upload_date": d.get("upload_date"),
            }
        except Exception:
            pass
        try:
            os.unlink(info)
        except OSError:
            pass
    return audio, meta


def groq_transcribe(audio_path, lang=None):
    if not GROQ_KEY:
        raise RuntimeError("GROQ_API_KEY not set. Add it to agent secrets (same key as tg_voice_input).")
    if not os.path.exists(audio_path):
        raise RuntimeError(f"audio file not found: {audio_path}")

    mime = mimetypes.guess_type(audio_path)[0] or "audio/mpeg"
    filename = os.path.basename(audio_path)
    boundary = "----FormBoundary7MA4YWxkTrZu0gW"
    with open(audio_path, "rb") as f:
        audio_bytes = f.read()

    head = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'
        f"Content-Type: {mime}\r\n\r\n"
    ).encode()
    tail = (
        f"\r\n--{boundary}\r\n"
        f'Content-Disposition: form-data; name="model"\r\n\r\n'
        f"{GROQ_MODEL}\r\n"
    )
    if lang:
        tail += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="language"\r\n\r\n'
            f"{lang}\r\n"
        )
    tail += f"--{boundary}--\r\n"
    body = head + audio_bytes + tail.encode()

    req = urllib.request.Request(
        f"{GROQ_BASE_URL}/openai/v1/audio/transcriptions",
        data=body,
        headers={
            "Authorization": f"Bearer {GROQ_KEY}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
            "User-Agent": "groq-python/0.9.0",  # default urllib UA is blocked by Cloudflare
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=120) as r:
        result = json.loads(r.read())
    _log_usage("groq", len(audio_bytes), "audio_bytes", {"model": GROQ_MODEL, "skill": "reel"})
    return result.get("text", "")


def main():
    p = argparse.ArgumentParser(description="Reel audio download + transcription (yt-dlp + Groq Whisper)")
    sub = p.add_subparsers(dest="cmd", required=True)

    a = sub.add_parser("analyze", help="download audio + transcribe -> JSON")
    a.add_argument("url")
    a.add_argument("--lang", help="ISO code hint, e.g. uk/en/ru (optional; auto-detect if omitted)")
    a.add_argument("--out", default=DEFAULT_BASE)
    a.add_argument("--keep", action="store_true", help="keep the audio file after transcription")

    d = sub.add_parser("download", help="download audio only -> JSON")
    d.add_argument("url")
    d.add_argument("--out", default=DEFAULT_BASE)

    t = sub.add_parser("transcribe", help="transcribe a local audio file -> text")
    t.add_argument("file")
    t.add_argument("--lang")

    args = p.parse_args()
    try:
        if args.cmd == "download":
            audio, meta = download_audio(args.url, _normalize_base(args.out))
            print(json.dumps({"audio_path": audio, "metadata": meta}, ensure_ascii=False, indent=2))
        elif args.cmd == "transcribe":
            print(groq_transcribe(args.file, args.lang))
        elif args.cmd == "analyze":
            audio, meta = download_audio(args.url, _normalize_base(args.out))
            text = groq_transcribe(audio, args.lang)
            if not args.keep:
                try:
                    os.unlink(audio)
                except OSError:
                    pass
                audio = None
            print(json.dumps(
                {"audio_path": audio, "metadata": meta, "transcript": text},
                ensure_ascii=False, indent=2,
            ))
    except urllib.error.HTTPError as e:
        sys.stderr.write(f"reel skill error: {_http_err(e)}\n")
        sys.exit(1)
    except Exception as e:
        sys.stderr.write(f"reel skill error: {e}\n")
        sys.exit(1)


if __name__ == "__main__":
    main()
