#!/usr/bin/env python3
"""Download Instagram reels/posts (and other socials) via Cobalt community
instances — NO auth, NO cookies, NO IP blocks.

Why this exists: yt-dlp pulls the media from *your* server IP, so Instagram
rate-limits / login-walls it (the anonymous per-IP budget is tiny). Cobalt
relays the download through the **Cobalt instance's IP**, so Instagram never
sees the agent's server. The reel pipeline therefore stops hitting blocks.

Usage:
  python handler.py <instagram_url> [output_dir] [--frames=N]
    Downloads the video/photo, prints the local file path on stdout.
    A CAROUSEL post (several slides) → EVERY slide is saved, one path per line,
    in slide order (cobalt_<ts>_01.jpg, _02.jpg, …). The post caption is NOT
    returned: Cobalt has none, and Instagram shows it to anonymous servers only after login.
    --frames=N additionally extracts N evenly-spaced JPG frames (for the
    vision model) and prints each frame path on its own line. Needs ffmpeg.

Returns: local file path(s) on stdout (one per line).
Deps:    none for the download (urllib/json stdlib). ffmpeg+ffprobe ONLY for --frames.
"""
import sys
import os
import json
import urllib.request
import urllib.error
import tempfile
import time

# Community instances WITHOUT an auth/key requirement. Order matters: the FIRST
# one that resolves the URL wins, the rest are auto-fallback.
# IMPORTANT: not every instance supports every platform. For INSTAGRAM, most
# instances answer `error.api.fetch.empty` (no IG cookies) — only an IG-capable
# one works. api.cobalt.liubquanti.click resolves IG reels (verified 2026-06-08),
# so it's first; the kittycat trio handles YouTube/TikTok/etc. as fallback.
# MAINTENANCE: if IG downloads start failing on every instance, refresh this list
# from https://cobalt.directory/ — pick a "no key" instance and confirm it returns
# status:"redirect" for an instagram.com/reel/ URL, then put it first.
COBALT_INSTANCES = [
    "https://api.cobalt.liubquanti.click",   # works for Instagram reels (verified 2026-06-08)
    "https://dog.kittycat.boo",
    "https://cobaltapi.kittycat.boo",
    "https://fox.kittycat.boo",
    "https://cobaltapi.cjs.nz",
]

HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json",
    "User-Agent": "Mozilla/5.0",
}

# A real reel/photo is always bigger than this. Anything smaller is an empty or
# error response (e.g. a YouTube tunnel an instance can't actually serve) — we
# reject it and move to the next instance instead of saving a broken file.
MIN_BYTES = 2048


def cobalt_fetch(url: str, instance: str, timeout: int = 15) -> dict:
    payload = json.dumps({"url": url}).encode()
    req = urllib.request.Request(
        instance + "/",
        data=payload,
        headers=HEADERS,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read())


# api.cobalt.liubquanti.click (the only instance that serves YouTube) limits by IP:
# "5;w=180, 50;w=3600, 100;w=86400" (checked 2026-10-16) — 5 requests per 3 min, 100 a day
# for the WHOLE server (Instagram reels too). The lookup AND the tunnel
# download each count. A 429 is "wait", not "this instance refuses": never drop it.
RATE_WAIT_MAX = 40   # seconds we sleep inside one run for the limit to reset; longer → stop


def rate_limit_reset(err) -> int:
    """Seconds until the instance accepts us again, from a 429's headers (180 if unknown)."""
    headers = getattr(err, "headers", None)
    for key in ("RateLimit-Reset", "Retry-After"):
        try:
            return max(1, int(float(headers.get(key))))
        except (AttributeError, TypeError, ValueError):
            continue
    return 180


def _is_429(err) -> bool:
    return isinstance(err, urllib.error.HTTPError) and err.code == 429


def download_file(cdn_url: str, dest: str, timeout: int = 90) -> str:
    req = urllib.request.Request(cdn_url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        with open(dest, "wb") as f:
            while chunk := resp.read(65536):
                f.write(chunk)
    return dest


def _pick_url(result: dict):
    """Map a Cobalt JSON response to (cdn_url, media_type) or (None, reason)."""
    status = result.get("status")
    if status in ("redirect", "tunnel") or (status is None and result.get("url")):
        return result["url"], "video"
    if status == "picker":
        items = result.get("picker", [])
        for item in items:                       # prefer a video from a carousel
            if item.get("type") == "video":
                return item["url"], "video"
        if items:
            return items[0]["url"], "photo"
        return None, "empty picker"
    if status == "error":
        return None, f"error {result.get('error', result)}"
    return None, f"unexpected status {status}"


def _download_picker(items: list, output_dir: str) -> list[tuple[str, str]]:
    """Every slide of a carousel, in order. Picker urls are direct CDN links (one Cobalt
    lookup for the whole post, the downloads don't touch the instance's rate limit).
    A slide that fails or comes back empty is skipped with a note, the rest are kept."""
    stamp = int(time.time())
    saved = []
    for n, item in enumerate(items, 1):
        cdn_url = item.get("url")
        kind = "video" if item.get("type") == "video" else "photo"
        if not cdn_url:
            continue
        dest = os.path.join(output_dir, f"cobalt_{stamp}_{n:02d}{'.mp4' if kind == 'video' else '.jpg'}")
        try:
            download_file(cdn_url, dest)
        except Exception as e:
            print(f"[cobalt_dl] slide {n}/{len(items)} failed: {e}", file=sys.stderr)
            _safe_unlink(dest)
            continue
        if os.path.getsize(dest) < MIN_BYTES:
            print(f"[cobalt_dl] slide {n}/{len(items)} empty, skipped", file=sys.stderr)
            _safe_unlink(dest)
            continue
        saved.append((dest, kind))
    if saved:
        print(f"[cobalt_dl] carousel: saved {len(saved)} of {len(items)} slides. "
              f"Caption is not available here — read the slides (vision); see the skill notes.",
              file=sys.stderr)
    return saved


def is_youtube(url: str) -> bool:
    return any(h in (url or "").lower() for h in ("youtube.com/", "youtu.be/", "youtube-nocookie.com/"))


# YouTube blocks datacenter IPs ("Sign in to confirm you're not a bot") — typical VPS
# addresses AND every public Cobalt/Invidious/Piped relay we tried (checked 2026-10-16: tunnel
# returns 0 bytes, others answer jwt.missing / youtube.login). Refreshing the
# instance list or installing yt-dlp does NOT fix it, so say so plainly.
YOUTUBE_BLOCKED_HINT = (
    "YouTube does not give video files to this server right now (IP block, not a bug in this skill). "
    "Do NOT install yt-dlp or edit COBALT_INSTANCES. Tell the owner honestly and offer the workaround: "
    "they download the video themselves and send it as a file, "
    "then you cut/process it locally with ffmpeg. Transcript/metadata: skills/youtube."
)


def _rate_limited_msg(url: str, wait: int) -> str:
    mins = max(1, (wait + 59) // 60)
    what = "YouTube" if is_youtube(url) else "this link"
    return (f"Cobalt relay rate limit for this server (HTTP 429): the instance that serves {what} allows "
            f"only 5 requests per 3 min and 100 per day for the whole server. "
            f"It resets in ~{mins} min. Do NOT loop retries — each try burns the shared limit. "
            + (f"Wait ~{mins} min and run ONCE more, or offer the workaround now: "
               if mins <= 15 else "Offer the workaround now: ")
            + "the owner downloads the video and sends it as a file, "
              "you cut/process it locally with ffmpeg.")


def _all_failed_msg(url: str, last_err: str) -> str:
    if is_youtube(url):
        return f"All Cobalt instances failed for YouTube. Last: {last_err}. {YOUTUBE_BLOCKED_HINT}"
    return (f"All Cobalt instances failed. Last: {last_err}. "
            f"Refresh COBALT_INSTANCES from https://cobalt.directory/")


def get_media_url(instagram_url: str) -> tuple[str, str]:
    """Back-compat: return (cdn_url, media_type) from the FIRST usable instance.
    Does NOT verify the download is non-empty — prefer download_media() for that."""
    last_err = ""
    for instance in COBALT_INSTANCES:
        try:
            cdn_url, kind = _pick_url(cobalt_fetch(instagram_url, instance))
            if cdn_url:
                return cdn_url, kind
            last_err = f"{instance}: {kind}"
        except Exception as e:
            last_err = f"{instance}: {e}"
            print(f"[cobalt_dl] {instance} failed: {e}", file=sys.stderr)
            time.sleep(1)
    raise RuntimeError(_all_failed_msg(instagram_url, last_err))


def _download_pass(instagram_url: str, output_dir: str, instances=None, refused=None,
                   limited=None, all_items=False):
    """One pass of download_media(): loop instances, resolve + download + VERIFY non-empty. An
    instance that returns an empty/broken tunnel is skipped for the next one.
    `refused` collects instances that answered the lookup with an HTTP error (not 429);
    `limited` maps rate-limited (429) instances → seconds until reset.
    Returns (local_path, media_type); with all_items=True a LIST of them (every carousel slide).
    Raises RuntimeError if every instance fails."""
    last_err = ""
    for instance in (instances or COBALT_INSTANCES):
        try:
            result = cobalt_fetch(instagram_url, instance)
            cdn_url, kind = _pick_url(result)
        except Exception as e:
            last_err = f"{instance}: {e}"
            if _is_429(e):
                if limited is not None:
                    limited[instance] = rate_limit_reset(e)
            elif refused is not None and isinstance(e, urllib.error.HTTPError):
                refused.add(instance)
            print(f"[cobalt_dl] {instance} lookup failed: {e}", file=sys.stderr)
            time.sleep(1)
            continue
        if not cdn_url:
            last_err = f"{instance}: {kind}"
            continue
        if all_items and result.get("status") == "picker":
            saved = _download_picker(result.get("picker") or [], output_dir)
            if saved:
                return saved
            last_err = f"{instance}: every carousel slide failed to download"
            continue
        ext = ".mp4" if kind == "video" else ".jpg"
        dest = os.path.join(output_dir, f"cobalt_{int(time.time())}{ext}")
        # An empty tunnel is retried on the SAME url once: 1 request instead of lookup+tunnel (2).
        for take in (1, 2):
            try:
                download_file(cdn_url, dest)
            except Exception as e:
                last_err = f"{instance} download: {e}"
                _safe_unlink(dest)
                if _is_429(e) and limited is not None:
                    limited[instance] = rate_limit_reset(e)
                break
            size = os.path.getsize(dest) if os.path.exists(dest) else 0
            if size >= MIN_BYTES:
                return [(dest, kind)] if all_items else (dest, kind)
            last_err = f"{instance}: empty/broken download ({size} bytes)"
            print(f"[cobalt_dl] {last_err} (take {take})", file=sys.stderr)
            _safe_unlink(dest)
            time.sleep(2)
    if limited:
        raise RuntimeError(_rate_limited_msg(instagram_url, min(limited.values())))
    raise RuntimeError(_all_failed_msg(instagram_url, last_err))


def _safe_unlink(path: str):
    try:
        if path and os.path.exists(path):
            os.unlink(path)
    except OSError:
        pass


# YouTube on the one instance that serves it is flaky (2026-10-16: some tunnels
# come back 0 bytes) → a few passes before giving up. Instances that refuse outright (HTTP error
# on lookup: jwt.missing, youtube.login) are dropped after their first refusal. A 429 is NOT a
# refusal: sleep for the reset if it is short, otherwise stop at once — every extra request burns
# the server-wide limit (see RATE_WAIT_MAX). 4 passes × 2 requests > the 5-per-3-min budget, so
# blind retries run into 429 by themselves. 2 passes × (lookup +
# up to 2 tunnel takes) = 6 requests worst case: one over the budget, and that one stops the run.
YOUTUBE_PASSES = 2


def download_media(instagram_url: str, output_dir: str, all_items=False):
    """Robust path: _download_pass() loops instances, resolves + downloads + VERIFIES
    non-empty; for YouTube the pass is repeated up to YOUTUBE_PASSES times.
    Returns (local_path, media_type) — for a carousel that is ONE item (a video if any;
    the reel pipeline relies on it). all_items=True → list of (path, type), every slide.
    Raises RuntimeError if every attempt fails."""
    if not is_youtube(instagram_url):
        return _download_pass(instagram_url, output_dir, limited={}, all_items=all_items)
    instances = list(COBALT_INSTANCES)
    for attempt in range(1, YOUTUBE_PASSES + 1):
        refused, limited = set(), {}
        try:
            return _download_pass(instagram_url, output_dir, instances, refused, limited, all_items)
        except RuntimeError as e:
            instances = [i for i in instances if i not in refused]
            if limited:
                wait = min(limited.values())
                if wait > RATE_WAIT_MAX or attempt == YOUTUBE_PASSES:
                    raise
                print(f"[cobalt_dl] rate limit, waiting {wait}s for reset", file=sys.stderr)
                time.sleep(wait + 1)
                continue
            if attempt == YOUTUBE_PASSES or not instances:
                raise RuntimeError(f"{e} (tried {attempt} passes; ONE more run in ~5 min "
                                   f"may still work before you offer the workaround)") from None
            print(f"[cobalt_dl] YouTube pass {attempt}/{YOUTUBE_PASSES} failed — retrying", file=sys.stderr)
            time.sleep(4)


def extract_frames(video_path: str, count: int = 3) -> list[str]:
    """Extract `count` evenly-spaced frames from a video. Returns list of jpg paths.
    Needs ffmpeg+ffprobe; returns [] if unavailable or duration unknown."""
    import subprocess
    try:
        result = subprocess.run(
            ["ffprobe", "-v", "quiet", "-show_entries", "format=duration",
             "-of", "csv=p=0", video_path],
            capture_output=True, text=True
        )
    except FileNotFoundError:
        print("[cobalt_dl] ffprobe not found — install ffmpeg for --frames", file=sys.stderr)
        return []
    try:
        duration = float(result.stdout.strip() or "0")
    except ValueError:
        return []
    if duration <= 0:
        return []
    frames = []
    for i in range(count):
        pct = (i + 0.5) / count
        t = duration * pct
        out = video_path.replace(".mp4", f"_frame{i+1}.jpg")
        subprocess.run(
            ["ffmpeg", "-nostdin", "-ss", str(t), "-i", video_path,
             "-frames:v", "1", "-q:v", "2", out, "-y", "-loglevel", "quiet"],
            check=False, stdin=subprocess.DEVNULL
        )
        if os.path.exists(out):
            frames.append(out)
    return frames


def main():
    if len(sys.argv) < 2:
        print("Usage: handler.py <instagram_url> [output_dir] [--frames=N]", file=sys.stderr)
        sys.exit(1)

    instagram_url = sys.argv[1]
    output_dir = tempfile.gettempdir()
    frame_count = 0

    for arg in sys.argv[2:]:
        if arg.startswith("--frames="):
            frame_count = int(arg.split("=")[1])
        elif not arg.startswith("--"):
            output_dir = arg

    for dest, media_type in download_media(instagram_url, output_dir, all_items=True):
        print(dest)
        if frame_count > 0 and media_type == "video":
            for f in extract_frames(dest, frame_count):
                print(f)


if __name__ == "__main__":
    main()
