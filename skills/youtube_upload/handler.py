#!/usr/bin/env python3
"""Upload a video to the owner's own YouTube channel (YouTube Data API v3, videos.insert).

The owner signs in once with their OWN Google OAuth client (YouTube Data API v3 enabled) and grants
`youtube.upload`. The token
lives in gog's keyring under a separate gog client named `youtube`, so this connection never
touches the owner's Gmail/Calendar token (the `default` bucket). gog itself has no upload, so the
upload is done here: refresh token → access token → resumable upload in chunks.

Usage:
  python3 skills/youtube_upload/handler.py video <video_id> --set-privacy private|unlisted|public
      Changes a video's visibility and prints what YouTube actually kept (an unaudited app may stay private).
  python3 skills/youtube_upload/handler.py status [--account EMAIL]
      Connected? Which channel? Prints {"ok": true, "channel": "...", "channel_id": "..."}.
  python3 skills/youtube_upload/handler.py connect --account EMAIL
      Step 1: prints {"auth_url": "..."} — send it to the owner as an inline button.
  python3 skills/youtube_upload/handler.py connect --account EMAIL --code "<code or full URL>"
      Step 2: exchanges what the owner copied (the full redirect URL from the browser address bar,
      or the bare code when YOUTUBE_REDIRECT_HOST is set), then checks the channel.
  python3 skills/youtube_upload/handler.py upload <file> --title "…" [--description "…" | --description-file F]
          [--tags "a,b"] [--privacy private|unlisted|public] [--category 22] [--made-for-kids] [--dry-run] [--force]
      Uploads the file and prints {"ok": true, "video_id": "...", "url": "...", "privacy": "private", ...}.
      --dry-run checks the file, the connection and the channel and uploads nothing.
      An interrupted upload of the same file resumes where it stopped; the same file + title that is
      already on the channel (last 7 days) is not uploaded twice — --force uploads anyway.
          [--playlist "Назва або ID" [--playlist-privacy private|unlisted|public]]
      --playlist puts the video into that playlist after the upload (created if there is none yet).
  python3 skills/youtube_upload/handler.py video <video_id>
      Processing state of an uploaded video: uploadStatus, privacy, processing progress.
  python3 skills/youtube_upload/handler.py playlists
      The channel's playlists: id, title, privacy, how many videos.
  python3 skills/youtube_upload/handler.py playlist-create --title "…" [--description "…"] [--privacy unlisted]
      Creates a playlist; one with the same title already there is returned instead (no duplicates).
  python3 skills/youtube_upload/handler.py playlist-add <video_id> --playlist "Назва або ID" [--create]
          [--privacy unlisted]
      Adds a video to a playlist; already there → nothing changes. --create makes a missing playlist.

Playlists need the `youtube` permission. A channel connected before it existed (upload only) gets exit 3
with "action": "connect" on them — connect once more, the upload keeps working meanwhile.

Exit: 0 ok · 2 bad arguments/config · 3 not connected or the permission is missing (run connect)
      · 4 file/playlist/video not found · 5 YouTube/Google error · 6 the account has no YouTube channel
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("HOME") or Path.home())
STATE_DIR = HOME / ".config" / "youtube_upload"
GOG_CLIENT = os.environ.get("YOUTUBE_GOG_CLIENT", "youtube")
# Optional: hostname of your own OAuth callback page (https://{host}/oauth2/callback). Empty → gog's
# default redirect; after consent the browser lands on an unreachable page — copy its full address
# bar URL and pass it as --code.
REDIRECT_HOST = os.environ.get("YOUTUBE_REDIRECT_HOST", "").strip()
SCOPE_UPLOAD = "https://www.googleapis.com/auth/youtube.upload"
SCOPE_READ = "https://www.googleapis.com/auth/youtube.readonly"
SCOPE_MANAGE = "https://www.googleapis.com/auth/youtube"            # playlists
MANAGE_SCOPES = {SCOPE_MANAGE, "https://www.googleapis.com/auth/youtube.force-ssl"}
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
API = "https://www.googleapis.com/youtube/v3"
UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"
CHUNK = 8 * 1024 * 1024  # must be a multiple of 256 KB
MAX_BYTES = 256 * 1024 ** 3
PRIVACY = ("private", "unlisted", "public")
TITLE_MAX = 100
DESC_MAX = 5000
TAGS_MAX = 500
DEDUP_S = 7 * 86400
RETRIES = 8
VIDEO_MIME = {".mp4": "video/mp4", ".m4v": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska",
              ".webm": "video/webm", ".avi": "video/x-msvideo", ".mpg": "video/mpeg", ".mpeg": "video/mpeg"}


class Fail(Exception):
    def __init__(self, code: int, error: str, **extra):
        super().__init__(error)
        self.code, self.error, self.extra = code, error, extra


# --- gog -----------------------------------------------------------------------------------------

def gog_bin() -> str:
    for cand in (shutil.which("gog"), str(HOME / ".local/bin/gog"), "/usr/local/bin/gog"):
        if cand and os.access(cand, os.X_OK):
            return cand
    raise Fail(2, "gog не знайдено на сервері")


def gog_env() -> dict:
    env = dict(os.environ)
    if not env.get("GOG_KEYRING_PASSWORD"):
        pw = HOME / ".config" / "agent-mvp" / "keyring-password"
        if pw.is_file():
            env["GOG_KEYRING_PASSWORD"] = pw.read_text().strip()
    return env


def gog(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run([gog_bin(), *args], capture_output=True, text=True, timeout=timeout,
                          env=gog_env(), stdin=subprocess.DEVNULL)


def gog_config_path() -> Path:
    root = os.environ.get("GOG_HOME")
    return (Path(root) if root else HOME / ".config" / "gogcli") / "config.json"


def gog_account_client(account: str) -> str | None:
    try:
        return (json.loads(gog_config_path().read_text()).get("account_clients") or {}).get(account)
    except (OSError, ValueError):
        return None


def restore_account_client(account: str, before: str | None) -> None:
    """`gog auth add --client youtube` also makes `youtube` the account's default client in gog's
    config.json. Then every plain gog call (Gmail, Calendar, Drive, Docs) takes the YouTube token and
    fails with insufficient permissions. Put the account's previous client back."""
    p = gog_config_path()
    try:
        cfg = json.loads(p.read_text())
    except (OSError, ValueError):
        return
    ac = cfg.get("account_clients") or {}
    if ac.get(account) == before:
        return
    if before is None:
        ac.pop(account, None)
    else:
        ac[account] = before
    if ac:
        cfg["account_clients"] = ac
    else:
        cfg.pop("account_clients", None)
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n")
    os.chmod(tmp, 0o600)
    tmp.replace(p)


def client_json_source() -> Path:
    """The owner's own OAuth client JSON (Google Cloud → APIs & Services → Credentials, YouTube Data API v3 on)."""
    override = os.environ.get("YOUTUBE_OAUTH_CLIENT_JSON")
    for cand in ([Path(override)] if override else []) + [
            HOME / ".config/agent-mvp/google-client-youtube.json", HOME / ".config/agent-mvp/google-client.json"]:
        if cand.is_file():
            return cand
    raise Fail(2, "немає OAuth-клієнта (~/.config/agent-mvp/google-client.json або YOUTUBE_OAUTH_CLIENT_JSON) — створи його в Google Cloud Console")


def gog_client_path() -> Path | None:
    r = gog("auth", "credentials", "list", "--json")
    try:
        for c in json.loads(r.stdout).get("clients") or []:
            if c.get("client") == GOG_CLIENT and c.get("path"):
                return Path(c["path"])
    except (ValueError, AttributeError):
        pass
    p = HOME / ".config" / "gogcli" / f"credentials-{GOG_CLIENT}.json"
    return p if p.is_file() else None


def ensure_gog_client() -> Path:
    path = gog_client_path()
    if path and path.is_file():
        return path
    r = gog("auth", "credentials", "set", str(client_json_source()), "--client", GOG_CLIENT)
    path = gog_client_path()
    if r.returncode != 0 or not path:
        raise Fail(2, "не вдалося зареєструвати OAuth-клієнт у gog: " + (r.stderr or r.stdout).strip()[-300:])
    return path


def client_secret_pair() -> tuple[str, str]:
    path = gog_client_path()
    if not path:
        raise Fail(3, "YouTube не підключено", action="connect")
    d = json.loads(path.read_text())
    d = d.get("installed") or d.get("web") or d
    if not d.get("client_id") or not d.get("client_secret"):
        raise Fail(2, f"у {path} немає client_id/client_secret")
    return d["client_id"], d["client_secret"]


# --- config / account ----------------------------------------------------------------------------

def load_cfg() -> dict:
    try:
        return json.loads((STATE_DIR / "config.json").read_text())
    except (OSError, ValueError):
        return {}


def save_cfg(cfg: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_DIR / "config.json.tmp"
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=1))
    tmp.replace(STATE_DIR / "config.json")


def resolve_account(arg: str | None) -> str:
    if arg:
        return arg.strip()
    acc = os.environ.get("YOUTUBE_ACCOUNT") or load_cfg().get("account")
    if not acc:
        f = HOME / ".config" / "agent-mvp" / "google-account.txt"
        acc = f.read_text().strip() if f.is_file() else ""
    if not acc:
        raise Fail(2, "не знаю, який Google-акаунт — передай --account EMAIL")
    return acc


# --- HTTP ----------------------------------------------------------------------------------------

def http(method: str, url: str, *, data: bytes | None = None, headers: dict | None = None,
         timeout: int = 60) -> tuple[int, dict, bytes]:
    req = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read() or b""


def api_error(body: bytes) -> str:
    try:
        d = json.loads(body)
    except ValueError:
        return body.decode("utf-8", "replace")[:300]
    err = d.get("error")
    if isinstance(err, dict):
        reasons = ",".join(x.get("reason", "") for x in err.get("errors") or [] if x.get("reason"))
        return f"{err.get('message', '')} [{reasons}]".strip()
    return f"{err}: {d.get('error_description', '')}".strip(": ")


def access_token(account: str) -> str:
    cid, secret = client_secret_pair()
    fd, tmp = tempfile.mkstemp(prefix="yt-tok-", dir=str(STATE_DIR) if STATE_DIR.is_dir() else None)
    os.close(fd)
    try:
        r = gog("auth", "tokens", "export", account, "--client", GOG_CLIENT, "--out", tmp, "--overwrite")
        refresh = ""
        if r.returncode == 0:
            try:
                refresh = json.loads(Path(tmp).read_text()).get("refresh_token") or ""
            except ValueError:
                pass
    finally:
        Path(tmp).unlink(missing_ok=True)
    if not refresh:
        raise Fail(3, f"YouTube не підключено для {account}", action="connect")
    body = urllib.parse.urlencode({"client_id": cid, "client_secret": secret, "refresh_token": refresh,
                                   "grant_type": "refresh_token"}).encode()
    code, _, out = http("POST", TOKEN_URL, data=body,
                        headers={"Content-Type": "application/x-www-form-urlencoded"})
    if code == 400 and b"invalid_grant" in out:
        raise Fail(3, "Google відкликав доступ (змінили пароль або прибрали доступ) — треба підключити знову",
                   action="connect")
    if code != 200:
        raise Fail(5, "Google не видав токен: " + api_error(out))
    return json.loads(out)["access_token"]


def granted_scopes(token: str) -> set[str]:
    code, _, out = http("GET", TOKENINFO_URL + "?" + urllib.parse.urlencode({"access_token": token}))
    if code != 200:
        return set()
    return set((json.loads(out).get("scope") or "").split())


def my_channel(token: str) -> dict:
    code, _, out = http("GET", f"{API}/channels?part=snippet&mine=true",
                        headers={"Authorization": f"Bearer {token}"})
    if code == 403 and b"insufficientPermissions" in out:
        return {}
    if code != 200:
        raise Fail(5, "YouTube: " + api_error(out))
    items = json.loads(out).get("items") or []
    if not items:
        raise Fail(6, "у цього Google-акаунта немає YouTube-каналу — власник має створити канал "
                      "(youtube.com → «Створити канал») або при вході вибрати акаунт каналу")
    it = items[0]
    return {"channel": it["snippet"].get("title", ""), "channel_id": it["id"],
            "channel_url": f"https://www.youtube.com/channel/{it['id']}"}


def check_ready(account: str) -> tuple[str, dict]:
    token = access_token(account)
    scopes = granted_scopes(token)
    if scopes and SCOPE_UPLOAD not in scopes and not scopes & MANAGE_SCOPES:
        raise Fail(3, "дозволу на завантаження відео немає — підключи YouTube знову і постав усі галочки",
                   action="connect")
    ch = my_channel(token)
    if not ch:
        ch = {"channel": None, "channel_id": None}
    # unknown scopes (tokeninfo did not answer) → let YouTube itself say no
    ch["playlists_allowed"] = bool(scopes & MANAGE_SCOPES) if scopes else None
    return token, ch


NEED_MANAGE = ("для списків відтворення YouTube потрібен ще один дозвіл — підключи YouTube ще раз (connect) "
               "і постав усі галочки; завантаження відео працює й без цього")


def yt_api(token: str, method: str, path: str, query: dict, body: dict | None = None) -> dict:
    url = f"{API}/{path}?" + urllib.parse.urlencode(query)
    hdr = {"Authorization": f"Bearer {token}"}
    data = None
    if body is not None:
        data, hdr["Content-Type"] = json.dumps(body).encode(), "application/json; charset=UTF-8"
    code, _, out = http(method, url, data=data, headers=hdr)
    if code in (401, 403) and (b"insufficientPermissions" in out or b"ACCESS_TOKEN_SCOPE_INSUFFICIENT" in out):
        raise Fail(3, NEED_MANAGE, action="connect")
    if code == 403 and b"quotaExceeded" in out:
        raise Fail(5, "добова квота YouTube API вичерпана — спробуй завтра")
    if code == 404:
        raise Fail(4, "YouTube: не знайдено — " + api_error(out))
    if code not in (200, 201):
        raise Fail(5, "YouTube: " + api_error(out))
    return json.loads(out or b"{}")


def _playlist_row(it: dict) -> dict:
    return {"playlist_id": it["id"], "title": (it.get("snippet") or {}).get("title", ""),
            "privacy": (it.get("status") or {}).get("privacyStatus"),
            "videos": (it.get("contentDetails") or {}).get("itemCount"),
            "url": f"https://www.youtube.com/playlist?list={it['id']}"}


def list_playlists(token: str) -> list[dict]:
    rows, page = [], None
    for _ in range(20):
        q = {"part": "snippet,status,contentDetails", "mine": "true", "maxResults": 50}
        if page:
            q["pageToken"] = page
        d = yt_api(token, "GET", "playlists", q)
        rows += [_playlist_row(it) for it in d.get("items") or []]
        page = d.get("nextPageToken")
        if not page:
            break
    return rows


def find_playlist(token: str, name: str) -> dict | None:
    key = " ".join(name.split()).casefold()
    for row in list_playlists(token):
        if row["playlist_id"] == name.strip() or " ".join(row["title"].split()).casefold() == key:
            return row
    return None


def _playlist_title(title: str) -> str:
    title = " ".join((title or "").split())
    if not title or len(title) > 150 or "<" in title or ">" in title:
        raise Fail(2, "назва списку — від 1 до 150 знаків і без < >")
    return title


def ensure_playlist(token: str, title: str, *, privacy: str = "private", description: str = "",
                    create: bool = True) -> dict:
    if privacy not in PRIVACY:
        raise Fail(2, "видимість списку: private | unlisted | public")
    row = find_playlist(token, title)
    if row:
        return {**row, "created": False}
    if not create:
        raise Fail(4, f"списку «{title}» на каналі немає (--create — створити)",
                   playlists=[r["title"] for r in list_playlists(token)])
    it = yt_api(token, "POST", "playlists", {"part": "snippet,status"}, {
        "snippet": {"title": _playlist_title(title), "description": description},
        "status": {"privacyStatus": privacy}})
    row = {**_playlist_row(it), "created": True}
    if row["privacy"] and row["privacy"] != privacy:
        row["note"] = f"просив {privacy}, YouTube поставив {row['privacy']}"
    return row


def add_to_playlist(token: str, playlist_id: str, video_id: str) -> bool:
    """True when added now, False when the video was already there."""
    have = yt_api(token, "GET", "playlistItems", {"part": "id", "playlistId": playlist_id,
                                                   "videoId": video_id, "maxResults": 1})
    if have.get("items"):
        return False
    yt_api(token, "POST", "playlistItems", {"part": "snippet"}, {"snippet": {
        "playlistId": playlist_id, "resourceId": {"kind": "youtube#video", "videoId": video_id}}})
    return True


def _playlist_step(token: str, a, video_id: str) -> dict:
    """The upload's --playlist: never loses the upload itself — a failure is reported next to it."""
    try:
        pl = ensure_playlist(token, a.playlist, privacy=a.playlist_privacy)
        added = add_to_playlist(token, pl["playlist_id"], video_id)
        return {"ok": True, **pl, "added": added}
    except Fail as e:
        return {"ok": False, "error": e.error, **e.extra}


# --- commands ------------------------------------------------------------------------------------

def cmd_status(a) -> dict:
    account = resolve_account(a.account)
    _, ch = check_ready(account)
    return {"ok": True, "account": account, **ch}


def _auth_flags(account: str) -> list[str]:
    flags = ["auth", "add", account, "--client", GOG_CLIENT, "--services", "people",
             "--extra-scopes", f"{SCOPE_UPLOAD},{SCOPE_READ},{SCOPE_MANAGE}", "--remote"]
    if REDIRECT_HOST:
        flags += ["--redirect-host", REDIRECT_HOST]
    return flags + ["--force-consent"]


def cmd_connect(a) -> dict:
    if not a.account:
        raise Fail(2, "connect потребує --account EMAIL (Gmail, на якому канал)")
    account = a.account.strip()
    ensure_gog_client()
    before = gog_account_client(account)
    if not a.code:
        r = gog(*_auth_flags(account), "--step", "1")
        restore_account_client(account, before)
        url = ""
        for line in (r.stdout or "").splitlines():
            parts = line.strip().split(None, 1)
            if len(parts) == 2 and parts[0] in ("auth_url", "url") and parts[1].startswith("https://"):
                url = parts[1].strip()
            elif line.strip().startswith("https://accounts.google.com/"):
                url = line.strip()
        if r.returncode != 0 or not url:
            raise Fail(5, "не вдалося отримати посилання: " + (r.stderr or r.stdout).strip()[-300:])
        return {"ok": True, "account": account, "auth_url": url,
                "next": "надішли auth_url власнику; він пришле код (або повну адресу з рядка браузера після входу) → "
                        f"connect --account {account} --code \"<код>\" (посилання живе ~5 хв, step 1 повторно не запускай)"}
    code = a.code.strip()
    if code.startswith("http"):
        auth_url = code
    elif REDIRECT_HOST:
        auth_url = f"https://{REDIRECT_HOST}/oauth2/callback?" + urllib.parse.urlencode({"code": code})
    else:
        raise Fail(2, "YOUTUBE_REDIRECT_HOST не задано — передай у --code повну адресу, "
                      "на яку перекинуло браузер після входу")
    r = gog(*_auth_flags(account), "--step", "2", "--auth-url", auth_url)
    restore_account_client(account, before)
    if r.returncode != 0:
        raise Fail(5, "Google не прийняв код: " + (r.stderr or r.stdout).strip()[-300:] +
                   " — почни з connect без --code і надішли НОВЕ посилання")
    cfg = load_cfg()
    cfg.update({"account": account, "client": GOG_CLIENT, "connected_at": int(time.time())})
    save_cfg(cfg)
    _, ch = check_ready(account)
    return {"ok": True, "account": account, "connected": True, **ch}


READONLY_STATUS = ("uploadStatus", "failureReason", "rejectionReason", "madeForKids")


def cmd_set_privacy(a) -> dict:
    if a.set_privacy not in PRIVACY:
        raise Fail(2, "--set-privacy: private | unlisted | public")
    token = access_token(resolve_account(a.account))
    items = yt_api(token, "GET", "videos", {"part": "status", "id": a.video_id}).get("items") or []
    if not items:
        raise Fail(4, "відео не знайдено на цьому каналі")
    # videos.update resets every status field it is not given — send the whole status back
    st = {k: v for k, v in (items[0].get("status") or {}).items() if k not in READONLY_STATUS}
    before, st["privacyStatus"] = st.get("privacyStatus"), a.set_privacy
    if a.set_privacy != "private":
        st.pop("publishAt", None)
    out = yt_api(token, "PUT", "videos", {"part": "status"}, {"id": a.video_id, "status": st})
    after = (out.get("status") or {}).get("privacyStatus")
    res = {"ok": after == a.set_privacy, "video_id": a.video_id, "before": before, "privacy": after,
           "studio_url": f"https://studio.youtube.com/video/{a.video_id}/edit"}
    if after != a.set_privacy:
        res["note"] = (f"просив {a.set_privacy}, YouTube лишив {after}: цьому застосунку це поки не дозволено (потрібен аудит OAuth-клієнта) — "
                       "видимість змінює власник у YouTube Studio")
    return res


def _fingerprint(path: Path, title: str) -> str:
    st = path.stat()
    return hashlib.sha256(f"{path.resolve()}|{st.st_size}|{int(st.st_mtime)}|{title}".encode()).hexdigest()[:20]


def _load_job(fp: str) -> dict:
    try:
        return json.loads((STATE_DIR / f"job-{fp}.json").read_text())
    except (OSError, ValueError):
        return {}


def _save_job(fp: str, job: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    (STATE_DIR / f"job-{fp}.json").write_text(json.dumps(job, ensure_ascii=False))


def _metadata(a) -> dict:
    title = (a.title or "").strip()
    if not title:
        raise Fail(2, "потрібна --title")
    if len(title) > TITLE_MAX or "<" in title or ">" in title:
        raise Fail(2, f"назва — до {TITLE_MAX} знаків і без < >")
    desc = a.description or ""
    if a.description_file:
        desc = Path(a.description_file).read_text(encoding="utf-8")
    if len(desc.encode("utf-8")) > DESC_MAX or "<" in desc or ">" in desc:
        raise Fail(2, f"опис — до {DESC_MAX} байт і без < >")
    tags = [t.strip() for t in (a.tags or "").split(",") if t.strip()]
    if sum(len(t) + (2 if " " in t else 0) for t in tags) + max(len(tags) - 1, 0) > TAGS_MAX:
        raise Fail(2, f"теги разом — до {TAGS_MAX} знаків")
    snippet = {"title": title, "description": desc, "categoryId": str(a.category)}
    if tags:
        snippet["tags"] = tags
    return {"snippet": snippet,
            "status": {"privacyStatus": a.privacy, "selfDeclaredMadeForKids": bool(a.made_for_kids)}}


def _start_session(token: str, meta: dict, size: int, mime: str) -> str:
    q = urllib.parse.urlencode({"uploadType": "resumable", "part": "snippet,status"})
    code, hdr, out = http("POST", f"{UPLOAD_URL}?{q}", data=json.dumps(meta).encode(), headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8",
        "X-Upload-Content-Length": str(size), "X-Upload-Content-Type": mime})
    if code == 403 and b"quotaExceeded" in out:
        raise Fail(5, "добова квота YouTube API вичерпана — спробуй завтра")
    if code == 400 and b"uploadLimitExceeded" in out:
        raise Fail(5, "YouTube: ліміт завантажень на канал на сьогодні вичерпано")
    if code in (401, 403):
        raise Fail(3, "YouTube не дав завантажити: " + api_error(out), action="connect")
    loc = {k.lower(): v for k, v in hdr.items()}.get("location")
    if code != 200 or not loc:
        raise Fail(5, "YouTube не відкрив завантаження: " + api_error(out))
    return loc


def _uploaded_so_far(session: str, size: int) -> tuple[int, dict | None]:
    """Ask the session how much it has. Returns (offset, finished_video_or_None)."""
    code, hdr, out = http("PUT", session, data=b"", headers={"Content-Range": f"bytes */{size}"})
    if code in (200, 201):
        return size, json.loads(out)
    if code == 308:
        rng = {k.lower(): v for k, v in hdr.items()}.get("range", "")
        return (int(rng.rsplit("-", 1)[1]) + 1 if rng else 0), None
    if code == 404 or code == 410:
        return -1, None  # session expired
    raise Fail(5, f"YouTube: стан завантаження {code}: " + api_error(out))


def _send(session: str, path: Path, size: int, mime: str, offset: int) -> dict:
    tries = 0
    with path.open("rb") as f:
        while True:
            f.seek(offset)
            chunk = f.read(CHUNK)
            end = offset + len(chunk) - 1
            try:
                code, hdr, out = http("PUT", session, data=chunk, timeout=600, headers={
                    "Content-Type": mime, "Content-Length": str(len(chunk)),
                    "Content-Range": f"bytes {offset}-{end}/{size}"})
            except (urllib.error.URLError, TimeoutError, ConnectionError, OSError):
                code, hdr, out = 0, {}, b""
            if code in (200, 201):
                return json.loads(out)
            if code == 308:
                rng = {k.lower(): v for k, v in hdr.items()}.get("range", "")
                offset = int(rng.rsplit("-", 1)[1]) + 1 if rng else 0
                tries = 0
                continue
            if code in (0, 500, 502, 503, 504) and tries < RETRIES:
                tries += 1
                time.sleep(min(2 ** tries, 60))
                offset, done = _uploaded_so_far(session, size)
                if done:
                    return done
                if offset < 0:
                    raise Fail(5, "сесія завантаження протухла — запусти ту саму команду ще раз")
                continue
            raise Fail(5, f"YouTube обірвав завантаження ({code}): " + api_error(out))


def cmd_upload(a) -> dict:
    if a.privacy not in PRIVACY:
        raise Fail(2, "--privacy: private | unlisted | public")
    path = Path(a.file).expanduser()
    if not path.is_file():
        raise Fail(4, f"файлу немає: {path}")
    size = path.stat().st_size
    if size == 0 or size > MAX_BYTES:
        raise Fail(2, f"розмір файлу {size} байт — YouTube приймає від 1 байта до 256 ГБ")
    mime = VIDEO_MIME.get(path.suffix.lower(), "video/*")
    meta = _metadata(a)
    account = resolve_account(a.account)
    fp = _fingerprint(path, meta["snippet"]["title"])
    job = _load_job(fp)
    if a.playlist:
        _playlist_title(a.playlist)
        if a.playlist_privacy not in PRIVACY:
            raise Fail(2, "--playlist-privacy: private | unlisted | public")
    if job.get("video_id") and not a.force and time.time() - job.get("done_at", 0) < DEDUP_S:
        res = {"ok": True, "already_uploaded": True, **{k: job[k] for k in (
            "video_id", "url", "privacy", "channel") if k in job},
            "note": "цей файл з цією назвою вже завантажено — повтор не роблю (--force — дубль)"}
        if a.playlist:
            res["playlist"] = _playlist_step(access_token(account), a, job["video_id"])
        return res
    token, ch = check_ready(account)
    if a.dry_run:
        res = {"ok": True, "dry_run": True, "account": account, **ch, "file": str(path), "size": size,
               "mime": mime, "privacy": a.privacy, "title": meta["snippet"]["title"],
               "note": "нічого не завантажено"}
        if a.playlist:
            if ch.get("playlists_allowed") is False:
                res["playlist"] = {"ok": False, "error": NEED_MANAGE, "action": "connect"}
            else:
                try:
                    row = find_playlist(token, a.playlist)
                    res["playlist"] = {"ok": True, **row} if row else {
                        "ok": True, "title": a.playlist, "will_create": True, "privacy": a.playlist_privacy}
                except Fail as e:
                    res["playlist"] = {"ok": False, "error": e.error, **e.extra}
        return res
    t0 = time.time()
    session, offset, done = job.get("session"), 0, None
    if session and not a.force:
        offset, done = _uploaded_so_far(session, size)
        if offset < 0:
            session = None
    if not session or a.force:
        session, offset, done = _start_session(token, meta, size, mime), 0, None
        _save_job(fp, {"session": session, "started_at": int(t0), "file": str(path)})
    video = done or _send(session, path, size, mime, offset)
    vid = video.get("id")
    if not vid:
        raise Fail(5, "YouTube не повернув id відео")
    privacy = (video.get("status") or {}).get("privacyStatus", "")
    res = {"ok": True, "video_id": vid, "url": f"https://youtu.be/{vid}",
           "studio_url": f"https://studio.youtube.com/video/{vid}/edit", "privacy": privacy,
           "upload_status": (video.get("status") or {}).get("uploadStatus", ""),
           "channel": ch.get("channel"), "size": size, "elapsed_s": round(time.time() - t0, 1)}
    if privacy and privacy != a.privacy:
        res["note"] = (f"просив {a.privacy}, YouTube поставив {privacy}: доступ змінює власник у YouTube Studio "
                       "(«Видимість»)")
    _save_job(fp, {**res, "done_at": int(time.time())})
    if a.playlist:
        res["playlist"] = _playlist_step(token, a, vid)
    return res


def cmd_video(a) -> dict:
    if a.set_privacy:
        return cmd_set_privacy(a)
    account = resolve_account(a.account)
    token = access_token(account)
    q = urllib.parse.urlencode({"part": "snippet,status,processingDetails", "id": a.video_id})
    code, _, out = http("GET", f"{API}/videos?{q}", headers={"Authorization": f"Bearer {token}"})
    if code != 200:
        raise Fail(5, "YouTube: " + api_error(out))
    items = json.loads(out).get("items") or []
    if not items:
        raise Fail(4, "відео не знайдено на цьому каналі (або ще не створене)")
    v = items[0]
    st, pd = v.get("status") or {}, v.get("processingDetails") or {}
    prog = pd.get("processingProgress") or {}
    return {"ok": True, "video_id": v["id"], "title": (v.get("snippet") or {}).get("title"),
            "privacy": st.get("privacyStatus"), "upload_status": st.get("uploadStatus"),
            "rejection": st.get("rejectionReason") or st.get("failureReason"),
            "processing": pd.get("processingStatus"),
            "parts": f"{prog.get('partsProcessed')}/{prog.get('partsTotal')}" if prog else None,
            "url": f"https://youtu.be/{v['id']}"}


def cmd_playlists(a) -> dict:
    token = access_token(resolve_account(a.account))
    rows = list_playlists(token)
    return {"ok": True, "count": len(rows), "playlists": rows}


def cmd_playlist_create(a) -> dict:
    token = access_token(resolve_account(a.account))
    return {"ok": True, **ensure_playlist(token, _playlist_title(a.title), privacy=a.privacy,
                                          description=a.description or "")}


def cmd_playlist_add(a) -> dict:
    token = access_token(resolve_account(a.account))
    pl = ensure_playlist(token, _playlist_title(a.playlist), privacy=a.privacy, create=a.create)
    added = add_to_playlist(token, pl["playlist_id"], a.video_id)
    return {"ok": True, **pl, "video_id": a.video_id, "added": added,
            **({} if added else {"note": "це відео вже є в цьому списку"})}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Upload videos to the owner's YouTube channel")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status")
    s.add_argument("--account")
    c = sub.add_parser("connect")
    c.add_argument("--account")
    c.add_argument("--code")
    u = sub.add_parser("upload")
    u.add_argument("file")
    u.add_argument("--title", required=True)
    u.add_argument("--description", default="")
    u.add_argument("--description-file")
    u.add_argument("--tags", default="")
    u.add_argument("--privacy", default="private")
    u.add_argument("--category", default="22")
    u.add_argument("--made-for-kids", action="store_true")
    u.add_argument("--account")
    u.add_argument("--dry-run", action="store_true")
    u.add_argument("--force", action="store_true")
    u.add_argument("--playlist")
    u.add_argument("--playlist-privacy", default="private")
    v = sub.add_parser("video")
    v.add_argument("video_id")
    v.add_argument("--set-privacy")
    v.add_argument("--account")
    pl = sub.add_parser("playlists")
    pl.add_argument("--account")
    pc = sub.add_parser("playlist-create")
    pc.add_argument("--title", required=True)
    pc.add_argument("--description", default="")
    pc.add_argument("--privacy", default="private")
    pc.add_argument("--account")
    pa = sub.add_parser("playlist-add")
    pa.add_argument("video_id")
    pa.add_argument("--playlist", required=True)
    pa.add_argument("--create", action="store_true")
    pa.add_argument("--privacy", default="private")
    pa.add_argument("--account")
    return p


def main(argv: list[str] | None = None) -> int:
    a = build_parser().parse_args(argv)
    try:
        out = {"status": cmd_status, "connect": cmd_connect, "upload": cmd_upload, "video": cmd_video,
               "playlists": cmd_playlists, "playlist-create": cmd_playlist_create,
               "playlist-add": cmd_playlist_add}[a.cmd](a)
        code = 0
    except Fail as e:
        out, code = {"ok": False, "error": e.error, **e.extra}, e.code
    except subprocess.TimeoutExpired:
        out, code = {"ok": False, "error": "gog не відповів вчасно"}, 5
    except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
        out, code = {"ok": False, "error": f"мережа: {e}"}, 5
    print(json.dumps(out, ensure_ascii=False))
    return code


if __name__ == "__main__":
    sys.exit(main())
