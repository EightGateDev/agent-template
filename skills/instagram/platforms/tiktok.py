import urllib.parse
import hashlib
import base64
import secrets
import time
import requests
from pathlib import Path
from utils.env import get, put, require

TIKTOK_AUTH_BASE = "https://www.tiktok.com"
TIKTOK_API_BASE = "https://open.tiktokapis.com"

# TikTok access tokens live only ~24h. We store the refresh_token at connect time
# and silently refresh before posting, so a connected account survives long-term.


def _make_code_verifier() -> str:
    return secrets.token_urlsafe(64)


def _make_code_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _store_tokens(payload: dict) -> None:
    """Persist access/refresh tokens + computed expiry from an OAuth response."""
    put("TIKTOK_ACCESS_TOKEN", payload["access_token"])
    if payload.get("refresh_token"):
        put("TIKTOK_REFRESH_TOKEN", payload["refresh_token"])
    if payload.get("open_id"):
        put("TIKTOK_OPEN_ID", payload["open_id"])
    expires_in = int(payload.get("expires_in", 86400))
    put("TIKTOK_TOKEN_EXPIRES_AT", str(int(time.time()) + expires_in))


def _refresh_access_token() -> str:
    client_key = require("TIKTOK_CLIENT_KEY")
    client_secret = require("TIKTOK_CLIENT_SECRET")
    refresh_token = get("TIKTOK_REFRESH_TOKEN")
    if not refresh_token:
        raise ValueError(
            "TikTok токен протермінувався і немає refresh_token — "
            "підключи акаунт заново через tiktok_get_auth_url."
        )

    r = requests.post(
        f"{TIKTOK_API_BASE}/v2/oauth/token/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": client_key,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
        },
    )
    data = r.json()
    payload = data.get("data", data)
    if "access_token" not in payload:
        raise ValueError(f"TikTok refresh error: {data}")

    _store_tokens(payload)
    return payload["access_token"]


def _valid_token() -> str:
    """Return a non-expired access token, refreshing it if needed."""
    token = get("TIKTOK_ACCESS_TOKEN")
    if not token:
        raise ValueError("TikTok не підключено. Запусти tiktok_get_auth_url і підключи акаунт.")

    exp_raw = get("TIKTOK_TOKEN_EXPIRES_AT")
    try:
        exp = int(exp_raw) if exp_raw else 0
    except ValueError:
        exp = 0

    # Refresh 60s before expiry. exp==0 means we don't know — try the token as-is.
    if exp and time.time() >= exp - 60:
        return _refresh_access_token()
    return token


def get_auth_url() -> str:
    client_key = require("TIKTOK_CLIENT_KEY")
    redirect_uri = require("TIKTOK_REDIRECT_URI")
    verifier = _make_code_verifier()
    put("TIKTOK_CODE_VERIFIER", verifier)
    challenge = _make_code_challenge(verifier)
    params = {
        "client_key": client_key,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "user.info.basic,video.publish",
        "state": ":agent",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    return f"{TIKTOK_AUTH_BASE}/v2/auth/authorize/?" + urllib.parse.urlencode(params)


def _code_from(text: str) -> str:
    """The OAuth code out of whatever the owner pasted: the bare code or the whole address bar
    (`<redirect>?code=...&state=...`)."""
    s = (text or "").strip()
    if "code=" in s:
        query = urllib.parse.urlsplit(s).query or s.split("?", 1)[-1]
        s = urllib.parse.parse_qs(query).get("code", [s])[0]
    return s.strip()


def exchange_code(code: str) -> str:
    client_key = require("TIKTOK_CLIENT_KEY")
    client_secret = require("TIKTOK_CLIENT_SECRET")
    redirect_uri = require("TIKTOK_REDIRECT_URI")
    verifier = require("TIKTOK_CODE_VERIFIER")

    r = requests.post(
        f"{TIKTOK_API_BASE}/v2/oauth/token/",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        data={
            "client_key": client_key,
            "client_secret": client_secret,
            "grant_type": "authorization_code",
            "code": _code_from(code),
            "redirect_uri": redirect_uri,
            "code_verifier": verifier,
        },
    )
    data = r.json()
    # Handle both nested {"data": {...}} and flat response formats
    payload = data.get("data", data)
    if "access_token" not in payload:
        raise ValueError(f"TikTok auth error: {data}")

    _store_tokens(payload)
    return f"TikTok підключено! Open ID: {payload.get('open_id', '')}"


def _privacy_level() -> str:
    """SELF_ONLY in sandbox / unaudited app (TikTok forces private), PUBLIC once audited.
    Override with TIKTOK_PRIVACY_LEVEL if needed."""
    override = get("TIKTOK_PRIVACY_LEVEL")
    if override:
        return override
    sandbox = (get("TIKTOK_SANDBOX") or "").strip().lower() in ("1", "true", "yes")
    return "SELF_ONLY" if sandbox else "PUBLIC_TO_EVERYONE"


def post_video(file_path: str, title: str) -> str:
    token = _valid_token()
    video_file = Path(file_path)

    if not video_file.exists():
        raise FileNotFoundError(f"Video not found: {file_path}")

    video_bytes = video_file.read_bytes()
    file_size = len(video_bytes)

    r_init = requests.post(
        f"{TIKTOK_API_BASE}/v2/post/publish/video/init/",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"},
        json={
            "post_info": {
                "title": title,
                "privacy_level": _privacy_level(),
                "disable_duet": False,
                "disable_comment": False,
                "disable_stitch": False,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": file_size,
                "chunk_size": file_size,
                "total_chunk_count": 1,
            },
        },
    )
    init_data = r_init.json()
    err = init_data.get("error", {}) or {}
    if err.get("code") not in (None, "ok", ""):
        raise ValueError(f"TikTok init error: {err.get('message') or err}")
    data = init_data.get("data") or {}
    publish_id = data.get("publish_id")
    upload_url = data.get("upload_url")
    if not publish_id or not upload_url:
        raise ValueError(f"TikTok init error: {init_data}")

    put_r = requests.put(
        upload_url,
        headers={
            "Content-Length": str(file_size),
            "Content-Type": "video/mp4",
            "Content-Range": f"bytes 0-{file_size - 1}/{file_size}",
        },
        data=video_bytes,
    )
    if put_r.status_code not in (200, 201):
        raise ValueError(f"TikTok upload failed: {put_r.status_code} {put_r.text[:200]}")

    # Poll briefly for completion. An audited app posting PUBLIC completes here.
    # A sandbox / unaudited app routes the video to the user's TikTok inbox and
    # REQUIRES them to confirm the post in the app — that never reaches
    # PUBLISH_COMPLETE here, so we return success + an instruction instead of hanging.
    for _ in range(6):
        time.sleep(5)
        r_status = requests.post(
            f"{TIKTOK_API_BASE}/v2/post/publish/status/fetch/",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"publish_id": publish_id},
        )
        status_data = r_status.json().get("data", {}) or {}
        status = status_data.get("status", "")
        if status == "PUBLISH_COMPLETE":
            post_ids = status_data.get("publicaly_available_post_id") or []
            share = status_data.get("share_url") or (
                f"https://www.tiktok.com/@me/video/{post_ids[0]}" if post_ids else ""
            )
            return f"TikTok відео опубліковано! {share}".strip()
        if status in ("FAILED", "CANCELLED"):
            raise ValueError(f"TikTok publish failed: {status_data.get('fail_reason') or status_data}")

    return (
        f"TikTok: відео завантажено (publish_id={publish_id}). "
        "Відкрий додаток TikTok → Inbox/Сповіщення і ПІДТВЕРДИ публікацію — "
        "для sandbox/неаудитованого app це обовʼязковий крок. "
        "Коли app пройде аудит у TikTok, пости йтимуть одразу публічно без підтвердження."
    )
