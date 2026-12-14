#!/usr/bin/env python3
"""
YouTube skill helper — wraps YouTube Data API v3 (search + metadata) and
Supadata.ai (transcripts).

Auth (in order): env var → ~/.config/... file
  YOUTUBE_API_KEY  → ~/.config/google-ai/youtube-api-key
  SUPADATA_API_KEY → ~/.config/supadata/api-key

Usage:
  python handler.py search "<query>" [--max N] [--lang xx] [--region XX] [--duration short|medium|long] [--days N]
  python handler.py metadata <id-or-url> [<id2> ...]
  python handler.py transcript <id-or-url> [--lang xx]
  python handler.py analyze <url-or-id> [--lang xx]
  python handler.py frames <url-or-id> [--out DIR]
"""
import argparse, json, os, re, sys, urllib.parse, urllib.request
from pathlib import Path

GOOGLE_API = "https://www.googleapis.com"

def _agent_env_value(name, env_file=None):
    """`name` from the agent's own .env (<agent>/skills/youtube/handler.py → <agent>/.env), as the
    other skills do: the skill works the same whether or not the caller exported .env first."""
    env_file = env_file or Path(__file__).resolve().parents[2] / ".env"
    try:
        for line in Path(env_file).read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("export "): line = line[7:].strip()
            if line.startswith(f"{name}="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""

def _env(name, default=""):
    return os.environ.get(name, "").strip() or _agent_env_value(name) or default

YT_API   = _env("YOUTUBE_BASE_URL", GOOGLE_API).rstrip("/") + "/youtube/v3"
SUPA_API = _env("SUPADATA_BASE_URL", "https://api.supadata.ai").rstrip("/") + "/v1"
# /live/ — запис ефіру: так YouTube ділиться стрімом і після його завершення.
VIDEO_ID_RE = re.compile(r"(?:v=|youtu\.be/|/shorts/|/embed/|/v/|/live/)([A-Za-z0-9_-]{11})")

def _read_key(env_var, file_path):
    val = _env(env_var)
    if val: return val
    p = Path(file_path).expanduser()
    return p.read_text().strip() if p.exists() else ""

def youtube_key():
    k = _read_key("YOUTUBE_API_KEY", "~/.config/google-ai/youtube-api-key")
    if not k: sys.stderr.write("missing YOUTUBE_API_KEY\n"); sys.exit(1)
    return k

def yt_get(path, params, what):
    code, data = _get(f"{YT_API}/{path}?{urllib.parse.urlencode({**params, 'key': youtube_key()})}")
    if code == 200: return data
    sys.stderr.write(f"{what} {code}: {json.dumps(data, ensure_ascii=False)[:300]}\n"); sys.exit(2)

def supadata_key():
    k = _read_key("SUPADATA_API_KEY", "~/.config/supadata/api-key")
    if not k: sys.stderr.write("missing SUPADATA_API_KEY\n"); sys.exit(1)
    return k

def _get(url, headers=None):
    h = {"User-Agent": "Mozilla/5.0 (compatible; claude-youtube-skill/1.0)"}
    if headers: h.update(headers)
    req = urllib.request.Request(url, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            body = r.read().decode("utf-8")
            return r.status, json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        try: return e.code, json.loads(body)
        except: return e.code, {"raw": body}

def extract_video_id(s):
    s = s.strip()
    if re.fullmatch(r"[A-Za-z0-9_-]{11}", s): return s
    m = VIDEO_ID_RE.search(s)
    if m: return m.group(1)
    sys.stderr.write(f"could not extract video_id from: {s!r}\n"); sys.exit(4)

def parse_duration(s):
    if not s: return 0
    m = re.match(r"PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", s)
    if not m: return 0
    h, mn, sec = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mn * 60 + sec

def yt_videos(ids):
    data = yt_get("videos", {'part':'snippet,statistics,contentDetails','id':','.join(ids[:50])}, "videos.list")
    out = []
    for item in data.get("items", []):
        sn, st, cd = item.get("snippet",{}), item.get("statistics",{}), item.get("contentDetails",{})
        out.append({"id": item.get("id"), "title": sn.get("title"), "channel": sn.get("channelTitle"),
            "description": sn.get("description","")[:2000], "tags": sn.get("tags",[]),
            "published_at": sn.get("publishedAt"), "duration_sec": parse_duration(cd.get("duration","")),
            "views": int(st["viewCount"]) if st.get("viewCount") else None,
            "likes": int(st["likeCount"]) if st.get("likeCount") else None,
            "comments": int(st["commentCount"]) if st.get("commentCount") else None,
            "url": f"https://www.youtube.com/watch?v={item.get('id')}",
            "thumbnail": (sn.get("thumbnails",{}).get("high") or {}).get("url")})
    return out

def yt_search(query, max_results=15, lang=None, region=None, duration=None, days=None):
    params = {"part":"snippet","q":query,"type":"video","maxResults":str(min(50,max_results)),"order":"relevance"}
    if lang: params["relevanceLanguage"] = lang
    if region: params["regionCode"] = region
    if duration: params["videoDuration"] = duration
    if days:
        from datetime import datetime, timedelta, timezone
        cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
        params["publishedAfter"] = cutoff.replace("+00:00", "Z")
    data = yt_get("search", params, "search.list")
    ids = [i["id"]["videoId"] for i in data.get("items",[]) if "videoId" in i.get("id",{})]
    return yt_videos(ids) if ids else []

def supadata_transcript(video, lang=None):
    params = {"url": f"https://www.youtube.com/watch?v={extract_video_id(video)}", "text": "true"}
    if lang: params["lang"] = lang
    code, data = _get(f"{SUPA_API}/youtube/transcript?{urllib.parse.urlencode(params)}", {"x-api-key": supadata_key()})
    if code == 206 or (isinstance(data, dict) and data.get("error") == "transcript-unavailable"):
        sys.stderr.write(f"no transcript for {video}\n"); sys.exit(3)
    if code != 200:
        sys.stderr.write(f"supadata {code}: {json.dumps(data, ensure_ascii=False)[:300]}\n")
        global LAST_TRANSCRIPT_ERROR
        LAST_TRANSCRIPT_ERROR = transcript_error_text(code, data)
        sys.stderr.write(LAST_TRANSCRIPT_ERROR + "\n"); sys.exit(2)
    return data

LAST_TRANSCRIPT_ERROR = None

def transcript_error_text(code, data):
    err = data.get("error") if isinstance(data, dict) else None
    msg = (data.get("message") or "") if isinstance(data, dict) else ""
    if code == 429:
        return (f"transcript service limit reached ({err or 'HTTP 429'}): use description + frames, "
                "tell the owner the video text is temporarily unavailable (check the Supadata plan/quota)")
    return f"transcript service error {code}: use description + frames. {msg[:200]}".strip()

# Кадри без субтитрів: на ролику без мови analyze віддавав би лише опис. Сам ролик з IP
# сервера не качається (yt-dlp/плеєр = «не бот»), а кадри, які YouTube сам нарізає з відео
# (обкладинка + ~25/50/75 % тривалості, до 1280×720), віддає i.ytimg.com без ключа і без квот.
# Чотири кадри — не все відео, але видно, що в ньому.
FRAME_SLOTS = [
    ("cover", ["maxresdefault", "sddefault", "hqdefault"]),
    ("~25%", ["maxres1", "sd1", "hq1", "1"]),
    ("~50%", ["maxres2", "sd2", "hq2", "2"]),
    ("~75%", ["maxres3", "sd3", "hq3", "3"]),
]

def video_frames(video, out_dir=None):
    vid = extract_video_id(video)
    # Per-user folder: /tmp is shared by every user on the host, and a folder made by one user
    # is read-only for the next (PermissionError).
    folder = Path(out_dir or f"/tmp/youtube_frames-{os.getuid()}/{vid}")
    folder.mkdir(parents=True, exist_ok=True)
    frames = []
    for label, names in FRAME_SLOTS:
        for name in names:
            req = urllib.request.Request(f"https://i.ytimg.com/vi/{vid}/{name}.jpg",
                                         headers={"User-Agent": "Mozilla/5.0"})
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    data = r.read()
            except Exception:
                continue
            if len(data) < 1500:  # сіра заглушка 120×90 замість кадру
                continue
            path = folder / f"{label.strip('~%')}_{name}.jpg"
            path.write_bytes(data)
            frames.append({"at": label, "path": str(path), "bytes": len(data)})
            break
    return frames

FRAMES_HINT = ("No transcript: Read every frame image (Read tool) and describe what you SEE; these are 4 stills "
               "(cover + ~25/50/75% of the video), not the whole video — say so, and ask the owner for a "
               "timestamp or a screenshot if they need a specific moment. Combine with title/description/tags.")

def main():
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search"); s.add_argument("query"); s.add_argument("--max", type=int, default=15)
    s.add_argument("--lang"); s.add_argument("--region"); s.add_argument("--duration", choices=["short","medium","long"]); s.add_argument("--days", type=int)

    s = sub.add_parser("metadata"); s.add_argument("targets", nargs="+")

    s = sub.add_parser("transcript"); s.add_argument("target"); s.add_argument("--lang")

    s = sub.add_parser("analyze"); s.add_argument("url"); s.add_argument("--lang")

    s = sub.add_parser("frames"); s.add_argument("target"); s.add_argument("--out")

    args = p.parse_args()
    if args.cmd == "search":
        print(json.dumps(yt_search(args.query, args.max, args.lang, args.region, args.duration, args.days), ensure_ascii=False, indent=2))
    elif args.cmd == "metadata":
        print(json.dumps(yt_videos([extract_video_id(x) for x in args.targets]), ensure_ascii=False, indent=2))
    elif args.cmd == "transcript":
        print(json.dumps(supadata_transcript(args.target, args.lang), ensure_ascii=False, indent=2))
    elif args.cmd == "analyze":
        vid = extract_video_id(args.url)
        meta = yt_videos([vid])
        if not meta: sys.stderr.write(f"not found: {vid}\n"); sys.exit(2)
        out = {"metadata": meta[0], "transcript": None, "transcript_error": None}
        try: out["transcript"] = supadata_transcript(vid, args.lang)
        except SystemExit as e:
            if e.code == 3: out["transcript_error"] = "no captions available"
            elif e.code == 2: out["transcript_error"] = LAST_TRANSCRIPT_ERROR or "transcript service error"
            else: raise
        if out["transcript"] is None:
            out["frames"] = video_frames(vid)
            out["frames_hint"] = FRAMES_HINT if out["frames"] else "No transcript and no frames available."
        print(json.dumps(out, ensure_ascii=False, indent=2))
    elif args.cmd == "frames":
        frames = video_frames(args.target, args.out)
        if not frames: sys.stderr.write("no frames available\n"); sys.exit(2)
        print(json.dumps({"frames": frames, "hint": FRAMES_HINT}, ensure_ascii=False, indent=2))

if __name__ == "__main__":
    main()
