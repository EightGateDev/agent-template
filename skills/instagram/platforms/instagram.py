import time
import urllib.parse
import requests
from pathlib import Path
from utils.env import get, put, require, get_telegram
from utils.http import APIError, meta_get, meta_post_form, meta_delete
from utils.media import to_public_url
from utils import handover
from utils import outbound_gate

TELEGRAM_CDN = "https://api.telegram.org"
INSTAGRAM_OAUTH = "https://api.instagram.com"
GRAPH_INSTAGRAM = "https://graph.instagram.com"
GRAPH_INSTAGRAM_V = "https://graph.instagram.com/v21.0"
GRAPH_INSTAGRAM_INSIGHTS_V = "https://graph.instagram.com/v26.0"
SCOPES = ["instagram_business_basic", "instagram_business_content_publish",
          "instagram_business_manage_messages", "instagram_business_manage_comments"]
# Statistics for platforms/insights.py. Kept apart so the agent
# can still connect posting and Direct with insights=False if Meta's page ever rejects this scope.
INSIGHTS_SCOPE = "instagram_business_manage_insights"


def _graph(token: str, path: str, method: str = "GET",
           data: dict | None = None, base: str = "v21") -> dict:
    """One call to the Instagram Graph API, straight from this box.

    Non-JSON never becomes a parse error here — it comes back saying what the status was.
    """
    # Insights ask for an explicit newer version: `views` replaced impressions/plays from v22.
    root = {"v21": GRAPH_INSTAGRAM_V, "v26": GRAPH_INSTAGRAM_INSIGHTS_V}.get(base, GRAPH_INSTAGRAM)
    payload = dict(data or {})
    try:
        if method == "GET":
            r = requests.get(f"{root}{path}",
                             params={"access_token": token, **payload}, timeout=60)
        elif method == "DELETE":
            r = requests.delete(f"{root}{path}",
                                params={"access_token": token, **payload}, timeout=60)
        elif any(isinstance(v, (dict, list)) for v in payload.values()):
            # /messages wants nested objects (recipient, message) — form-encoding
            # flattens them into a string Graph ignores.
            r = requests.post(f"{root}{path}", params={"access_token": token},
                              json=payload, timeout=60)
        else:
            r = requests.post(f"{root}{path}",
                              data={"access_token": token, **payload}, timeout=60)
    except requests.RequestException as e:
        raise APIError(f"Instagram Graph недоступний ({type(e).__name__}): {e}")
    return _as_json(r, "Instagram Graph")


def _as_json(r: "requests.Response", who: str) -> dict:
    try:
        return r.json()
    except ValueError:
        body = " ".join((r.text or "").split())[:200] or "<порожнє тіло>"
        raise APIError(f"{who} віддав не JSON (HTTP {r.status_code}): {body}")


def _read_error(err: dict) -> str:
    """Graph error → text the agent can act on.

    Code 100 «Unsupported request - method type: get» on EVERY read, `/me` included, with a live
    token (not 190): Meta issued the token but does not open the account to the app. Seen raw, it
    reads as a breakage in the skill; the fix is on Meta's side — the account must be professional
    (business/creator), and while the Meta app is in development mode (no App Review) the account
    must be a tester of it.
    """
    msg = err.get("message", str(err))
    if err.get("code") == 100 and "Unsupported request" in msg:
        return ("Instagram не відкриває дані акаунта (токен живий, але Meta відмовляє в будь-якому "
                "читанні). Найчастіше: акаунт не є тестувальником застосунку (поки застосунок без "
                "App Review) або акаунт не професійний. Повтор не допоможе. Перевір, що акаунт "
                "бізнес/автор, і що в застосунку Meta (App roles → Roles → Instagram Testers) додано "
                "цей акаунт, а запрошення прийнято на "
                "https://www.instagram.com/accounts/manage_access/. Потім нове підключення "
                f"(instagram_get_auth_url → instagram_exchange_code). Meta: 100: {msg}")
    return msg


def get_auth_url(insights: bool = True) -> str:
    app_id = require("META_APP_ID")
    redirect_uri = require("META_REDIRECT_URI")
    params = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "scope": ",".join(SCOPES + ([INSIGHTS_SCOPE] if insights else [])),
        "response_type": "code",
        "state": ":agent",
    }
    return "https://www.instagram.com/oauth/authorize?" + urllib.parse.urlencode(params)


def _code_from(text: str) -> str:
    """The OAuth code out of whatever the owner pasted.

    The landing page shows the bare code, but owners also paste the whole address bar
    (`…/callback?code=AQ…#_`). Instagram appends `#_` to the redirect and it is not part of
    the code — passed through as is, the exchange fails as an invalid code.
    """
    s = (text or "").strip()
    if "code=" in s:
        query = urllib.parse.urlsplit(s).query or s.split("?", 1)[-1]
        s = urllib.parse.parse_qs(query).get("code", [s])[0]
    return s.split("#", 1)[0].strip()


def exchange_code(code: str) -> str:
    code = _code_from(code)
    app_id = require("META_APP_ID")
    app_secret = require("META_APP_SECRET")
    redirect_uri = require("META_REDIRECT_URI")

    # Step 1: short-lived token (POST)
    r = requests.post(
        f"{INSTAGRAM_OAUTH}/oauth/access_token",
        data={
            "client_id": app_id,
            "client_secret": app_secret,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code": code,
        },
    )
    data = r.json()
    if "error_type" in data or "error" in data:
        msg = data.get("error_message") or data.get("error", {}).get("message", "Auth failed")
        raise ValueError(f"OAuth error: {msg}")
    short_token = data["access_token"]
    ig_user_id = str(data.get("user_id", ""))
    expires_in = data.get("expires_in", 0)

    # Step 2: long-lived token (60 days)
    r2_data = _graph(short_token, "/access_token", "GET",
                     {"grant_type": "ig_exchange_token", "client_secret": app_secret},
                     base="root")
    long_token = r2_data.get("access_token", short_token)
    expires_in = r2_data.get("expires_in", expires_in)

    # Step 3: get username
    profile = _graph(long_token, "/me", "GET", {"fields": "user_id,username"})
    if "error" in profile:
        put("INSTAGRAM_ACCESS_TOKEN", long_token)
        put("INSTAGRAM_USER_ID", ig_user_id)
        return "⚠️ Код прийнято, але підключення не робоче. " + _read_error(profile["error"])
    username = profile.get("username", ig_user_id)
    if profile.get("user_id"):
        ig_user_id = str(profile["user_id"])

    put("INSTAGRAM_ACCESS_TOKEN", long_token)
    put("INSTAGRAM_USER_ID", ig_user_id)

    # Step 4: subscribe app to webhook events for this IG account.
    # БЕЗ цього кроку Meta блокує POST /{id}/messages з помилкою
    # "outside of allowed window" (2534022) незалежно від window status.
    # Має робитись після КОЖНОГО OAuth нового user'а. Коментарі теж: питання під
    # постом — це лід, а з одним `messages` коментарі не приходять. Якщо Meta
    # відмовить у парі — лишаємо хоча б messages, Direct головний.
    for fields in ("messages,comments", "messages"):
        try:
            sub_data = requests.post(
                f"{GRAPH_INSTAGRAM_V}/{ig_user_id}/subscribed_apps",
                params={"subscribed_fields": fields, "access_token": long_token},
                timeout=15,
            ).json()
            if sub_data.get("success"):
                break
            print(f"[instagram] subscribe warning ({fields}): {sub_data}")
        except Exception as e:
            print(f"[instagram] subscribe failed ({fields}): {e}")

    days = round(expires_in / 86400) if expires_in else "?"
    return f"Instagram підключено! @{username} (ID: {ig_user_id}). Токен дійсний ~{days} днів. App subscribed to messaging."


# Both helpers moved to utils/media.py once Facebook Page posting and carousels
# needed the same public URLs. Kept under their old private names because
# platforms/threads.py imports _get_telegram_file_url from here.
def _upload_to_cdn(local_path: str) -> str:
    """Upload local image file to catbox.moe CDN, return public URL."""
    return to_public_url(image_path=local_path)


def _get_telegram_file_url(file_id: str) -> str:
    return to_public_url(file_id=file_id)


def _ig_post(path: str, token: str, data: dict) -> dict:
    resp = _graph(token, path, "POST", data)
    if "error" in resp:
        raise APIError(_read_error(resp["error"]))
    return resp


def post_photo(caption: str, file_id: str = "", image_path: str = "") -> str:
    """Post photo to Instagram. Provide either file_id (Telegram) or image_path (local file)."""
    token = require("INSTAGRAM_ACCESS_TOKEN")
    user_id = require("INSTAGRAM_USER_ID")

    if image_path:
        image_url = _upload_to_cdn(image_path)
    elif file_id:
        image_url = _get_telegram_file_url(file_id)
    else:
        raise ValueError("Provide either file_id or image_path")

    container = _ig_post(f"/{user_id}/media", token, {
        "image_url": image_url,
        "caption": caption,
    })
    result = _ig_post(f"/{user_id}/media_publish", token, {
        "creation_id": container["id"],
    })
    return f"Фото опубліковано! Post ID: {result['id']}"


def post_reel(video_path: str, caption: str) -> str:
    token = require("INSTAGRAM_ACCESS_TOKEN")
    user_id = require("INSTAGRAM_USER_ID")
    video_file = Path(video_path)

    if not video_file.exists():
        raise FileNotFoundError(f"Video not found: {video_path}")

    r = requests.post(
        f"{GRAPH_INSTAGRAM_V}/{user_id}/media",
        params={"access_token": token},
        json={"media_type": "REELS", "upload_type": "resumable", "caption": caption},
    )
    init_data = r.json()
    if "error" in init_data:
        raise APIError(init_data["error"]["message"])
    upload_uri = init_data["uri"]

    video_bytes = video_file.read_bytes()
    put_r = requests.put(
        upload_uri,
        headers={
            "Authorization": f"OAuth {token}",
            "offset": "0",
            "file_size": str(len(video_bytes)),
        },
        data=video_bytes,
    )
    if put_r.status_code not in (200, 201):
        raise APIError(f"Video upload failed: {put_r.status_code}")

    container = _ig_post(f"/{user_id}/media", token, {
        "media_type": "REELS", "upload_type": "resumable",
        "caption": caption, "video_url": upload_uri,
    })
    result = _ig_post(f"/{user_id}/media_publish", token, {
        "creation_id": container["id"],
    })
    return f"Reel опубліковано! Post ID: {result['id']}"


def get_conversations() -> str:
    token = require("INSTAGRAM_ACCESS_TOKEN")
    user_id = require("INSTAGRAM_USER_ID")
    data = _graph(token, f"/{user_id}/conversations", "GET",
                  {"platform": "instagram", "fields": "id,participants,updated_time"})
    if "error" in data:
        raise APIError(_read_error(data["error"]))
    convos = data.get("data", [])
    if not convos:
        return "Немає активних розмов."
    lines = []
    for c in convos:
        parts = [p.get("username", p.get("id", "?")) for p in c.get("participants", {}).get("data", [])]
        lines.append(f"[{c['id']}] {', '.join(parts)} — {c.get('updated_time','')}")
    return "\n".join(lines)


# History of a Direct dialog. Asking only for `id,message,from,created_time` makes a photo, a mockup
# or a price picture come back as `[time] user: ` — empty (the agent studying old dialogs would see
# only text). New DMs are fine: the channel downloads their media.
# Meta's nested field names differ between products and a field it does not know fails the
# WHOLE call, so we step down to plainer selections — the last one is the old, text-only one.
MSG_FIELDS = (
    "id,message,from,created_time,"
    "attachments{image_data,video_data,audio_data,file_url,mime_type,name},"
    "shares{link,name},story,is_unsupported",
    "id,message,from,created_time,"
    "attachments{image_data,video_data,file_url,mime_type,name},shares,story",
    "id,message,from,created_time,attachments,shares,story",
    "id,message,from,created_time",
)
HISTORY_MAX_BYTES = 25 * 1024 * 1024   # same cap as the channel's inbox
HISTORY_TIMEOUT_S = 30
_EXT_BY_MIME = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif",
                "video/mp4": "mp4", "video/quicktime": "mov", "audio/mpeg": "mp3", "audio/mp4": "m4a",
                "audio/aac": "aac", "audio/ogg": "ogg", "application/pdf": "pdf"}
_EXT_BY_KIND = {"image": "jpg", "video": "mp4", "audio": "m4a", "file": "bin"}
_LABEL = {"image": "📷 фото", "video": "🎬 відео", "audio": "🎤 голосове", "file": "📎 файл"}


def _history_dir() -> Path:
    # Outside ~/.claude on purpose: a Read under .claude/ makes Claude Code re-attach .claude/CLAUDE.md
    # with every @-import as nested memory (hundreds of K tokens) — the same move as the channel
    # inbox (0d71be1d, 13.10). The agent opens these photos with Read.
    return Path.home() / "inbox" / "instagram-dm" / "history"


def _attachment_url(a: dict) -> tuple[str, str]:
    """(kind, url) of one attachment as Graph returns it in a dialog's history."""
    mime = str(a.get("mime_type") or "").lower()
    for key, kind in (("image_data", "image"), ("video_data", "video"), ("audio_data", "audio")):
        d = a.get(key)
        if isinstance(d, dict) and (d.get("url") or d.get("preview_url")):
            return kind, d.get("url") or d.get("preview_url")
    url = a.get("file_url") or (a.get("payload") or {}).get("url") or a.get("url") or ""
    t = str(a.get("type") or "").lower()
    if mime.startswith("image/") or t in ("image", "animated_image"):
        return "image", url
    if mime.startswith("video/") or t == "video":
        return "video", url
    if mime.startswith("audio/") or t == "audio":
        return "audio", url
    return "file", url


def _download_history(url: str, mid: str, i: int, kind: str) -> str:
    """Save one attachment under history/, return its path or "" — never raises.

    Meta's CDN links are signed and expire, so a bare URL in the transcript is worth little
    tomorrow; the file is. Already saved = not fetched again.
    """
    import hashlib
    base = hashlib.sha1(mid.encode()).hexdigest()[:12]
    folder = _history_dir()
    for old in folder.glob(f"{base}-{i}.*") if folder.exists() else []:
        if old.stat().st_size > 0:
            return str(old)
    try:
        with requests.get(url, stream=True, timeout=HISTORY_TIMEOUT_S, allow_redirects=True) as r:
            if r.status_code != 200:
                return ""
            if int(r.headers.get("content-length") or 0) > HISTORY_MAX_BYTES:
                return ""
            chunks, total = [], 0
            for chunk in r.iter_content(64 * 1024):
                total += len(chunk)
                if total > HISTORY_MAX_BYTES:
                    return ""
                chunks.append(chunk)
            mime = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    except Exception:
        return ""
    if not total:
        return ""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{base}-{i}.{_EXT_BY_MIME.get(mime) or _EXT_BY_KIND[kind]}"
    path.write_bytes(b"".join(chunks))
    return str(path)


def _render_extras(m: dict) -> list[str]:
    """Attachments, shared posts and story replies of one message, one line each."""
    out = []
    atts = (m.get("attachments") or {}).get("data") or []
    for i, a in enumerate(atts):
        kind, url = _attachment_url(a)
        label = _LABEL[kind]
        if not url:
            out.append(f"    {label}: Meta не віддала посилання (вкладення застаріле або недоступне)")
            continue
        path = _download_history(url, str(m.get("id") or url), i, kind)
        out.append(f"    {label}: {path}" if path else f"    {label} (не завантажилось): {url}")
    for sh in (m.get("shares") or {}).get("data") or []:
        link = sh.get("link") or sh.get("name") or "?"
        out.append(f"    🔗 поширений допис: {link}")
    story = m.get("story") or {}
    for key, what in (("mention", "згадка в сторі"), ("reply_to", "відповідь на сторі")):
        st = story.get(key)
        if isinstance(st, dict):
            out.append(f"    📖 {what}: {st.get('link') or st.get('id') or '?'}")
    if m.get("is_unsupported"):
        out.append("    (вкладення такого типу Meta через API не віддає)")
    return out


def get_messages(conversation_id: str, limit: int = 25, after: str = "") -> str:
    """One page of a Direct dialog, oldest first, with photos/files saved as local files.

    Photos land in ~/inbox/instagram-dm/history/ and the line shows the path — open
    it with Read. `after` = the cursor printed at the bottom, for the older page.
    """
    token = require("INSTAGRAM_ACCESS_TOKEN")
    params = {"limit": max(1, min(int(limit or 25), 100))}
    if after:
        params["after"] = after
    data, first_error = {}, None
    for fields in MSG_FIELDS:
        data = _graph(token, f"/{conversation_id}/messages", "GET", {**params, "fields": fields})
        if "error" not in data:
            break
        first_error = first_error or data["error"]
    else:
        raise APIError(_read_error(first_error))
    msgs = data.get("data", [])
    if not msgs:
        return "Повідомлень немає."
    lines = []
    for m in reversed(msgs):
        sender = m.get("from", {}).get("username", m.get("from", {}).get("id", "?"))
        extras = _render_extras(m)
        text = m.get("message", "")
        if not text and not extras:
            text = "(порожньо — Meta не віддала вміст)"
        lines.append(f"[{m.get('created_time','')}] {sender}: {text}")
        lines.extend(extras)
    cursor = (data.get("paging") or {}).get("cursors", {}).get("after")
    if cursor and (data.get("paging") or {}).get("next"):
        lines.append(f"… є старіші повідомлення: after={cursor}")
    return "\n".join(lines)


def dm_error(err: dict) -> str:
    """Meta's refusal of a Direct send, said so the agent knows whether retrying can ever help.

    Typical case: every send comes back `100 / 2534037 "not the thread owner"` — another app
    connected to the account (Conversation Routing) holds the dialog. Shown raw, it reads as a
    bug in the skill, while the only fix is a setting in the owner's Meta account.
    """
    msg = err.get("message", str(err))
    code, sub = err.get("code"), err.get("error_subcode")
    if sub == 2534037 or "thread owner" in msg:
        return ("Instagram не дає писати в цей діалог: ним керує інший застосунок, підключений до "
                "акаунта (Conversation Routing). Повтор не допоможе. Власнику: Meta Business Suite → "
                "Налаштування → Розширені налаштування повідомлень (Advanced messaging / Conversation "
                "routing) → застосунком за замовчуванням для Instagram поставити свій застосунок (або "
                f"вимкнути інший застосунок для Direct). Meta: {code}/{sub}: {msg}")
    if code == 10 or sub == 2534022:
        return f"Поза 24-годинним вікном: співрозмовник писав понад добу тому. Не повторюй. Meta: {code}/{sub}: {msg}"
    if code == 190:
        return (f"Токен Instagram недійсний (190): {msg}. Перепідключення: instagram_get_auth_url → "
                "instagram_exchange_code.")
    return f"Instagram API error {code}/{sub}: {msg}"


def send_dm(recipient_id: str, text: str = "", image_path: str = "", image_url: str = "",
            ignore_pause: bool = False) -> str:
    """recipient_id = sender's Instagram IGSID from the webhook notification.

    Text, a picture (local file or public https url), or both: text goes first, the picture as a
    separate message — Direct has no caption. A dialog a manager took over (or the owner paused)
    is refused — utils/handover.py. What goes out is noted before and after the send, so Meta's
    echo of it is not taken for a manager. A picture's echo has no text, so it is matched by mid.

    `ignore_pause` is for an agent's own scripts the owner approved to write past a manager's pause
    (for example a greeting or a cold push, see persona/RULES.md). The MCP tool never passes it.
    """
    if not (text or image_path or image_url):
        raise ValueError("Потрібен text, image_path або image_url")
    paused = None if ignore_pause else handover.active_pause(handover.load_paused(), recipient_id)
    if paused:
        raise APIError(handover.refusal(recipient_id, paused))
    # Правило агента про те, що не можна слати клієнту (skills/custom/outbound_gate.py, якщо є) —
    # для кожного тексту, і з ignore_pause теж: службовий рядок не стає дозволеним через паузу.
    refused = outbound_gate.refusal(recipient_id, text) if text else None
    if refused:
        raise APIError(refused)
    token = require("INSTAGRAM_ACCESS_TOKEN")
    user_id = require("INSTAGRAM_USER_ID")

    def post(message: dict, note: str) -> str:
        if note:
            handover.record_sent("", recipient_id, note)
        data = _graph(token, f"/{user_id}/messages", "POST", {
            "recipient": {"id": recipient_id},
            "message": message,
        })
        if "error" in data:
            raise APIError(dm_error(data["error"]))
        mid = str(data.get("message_id") or data.get("id") or "")
        if mid:
            handover.record_sent(mid, recipient_id, note)
        return mid or "?"

    sent = []
    if text:
        sent.append(f"текст {post({'text': text}, text)}")
    if image_path or image_url:
        url = image_url or to_public_url(image_path=image_path)
        sent.append(f"картинка {post({'attachment': {'type': 'image', 'payload': {'url': url}}}, '')}")
    return "DM надіслано! Message ID: " + ", ".join(sent)


def get_my_media(limit: int = 25) -> str:
    """Return list of last N media posts (id, caption snippet, permalink, timestamp)."""
    token = require("INSTAGRAM_ACCESS_TOKEN")
    user_id = require("INSTAGRAM_USER_ID")
    data = _graph(token, f"/{user_id}/media", "GET",
                  {"fields": "id,caption,permalink,timestamp,media_type", "limit": limit})
    if "error" in data:
        raise APIError(_read_error(data["error"]))
    items = data.get("data", [])
    if not items:
        return "Немає постів."
    lines = []
    for m in items:
        cap = (m.get("caption") or "")[:60].replace("\n", " ")
        lines.append(f"[{m['id']}] {m.get('media_type','?')} {m.get('timestamp','')} — {cap}")
    return "\n".join(lines)


def get_comments(media_id: str) -> str:
    """Get top-level comments on a media post."""
    token = require("INSTAGRAM_ACCESS_TOKEN")
    data = _graph(token, f"/{media_id}/comments", "GET",
                  {"fields": "id,text,username,timestamp,from"})
    if "error" in data:
        raise APIError(_read_error(data["error"]))
    comments = data.get("data", [])
    if not comments:
        return "Коментарів немає."
    lines = []
    for c in comments:
        author = c.get("username") or c.get("from", {}).get("username", "?")
        lines.append(f"[{c['id']}] @{author} ({c.get('timestamp','')}): {c.get('text','')}")
    return "\n".join(lines)


def reply_comment(comment_id: str, text: str) -> str:
    """Reply to a specific Instagram comment."""
    token = require("INSTAGRAM_ACCESS_TOKEN")
    data = _graph(token, f"/{comment_id}/replies", "POST", {"message": text})
    if "error" in data:
        raise APIError(_read_error(data["error"]))
    return f"Відповідь на коментар опублікована! ID: {data.get('id','?')}"


# --------------------------------------------------------------------------
# Facebook-Login mode — carousels, deletion, marking a post
# --------------------------------------------------------------------------

def _ig_ctx() -> tuple[str, str, str]:
    """Decide which Meta product this call goes through.

    Two products drive the same Instagram account and they are not
    interchangeable. Instagram Login (everything above) publishes, reads DMs and
    comments — but Meta exposes no DELETE on a media object there. Facebook
    Login, wired up by platforms/facebook.py, does, via instagram_manage_contents.

    Prefer the Page token whenever facebook.py has stored one; fall back to the
    Instagram-Login token otherwise. Returns (token, ig_user_id, mode).
    """
    fb_token = get("FACEBOOK_PAGE_TOKEN")
    fb_ig_id = get("FACEBOOK_IG_USER_ID")
    if fb_token and fb_ig_id:
        return fb_token, fb_ig_id, "fb"
    return require("INSTAGRAM_ACCESS_TOKEN"), require("INSTAGRAM_USER_ID"), "ig"


def _ig_call(path: str, method: str, data: dict | None = None) -> dict:
    """One request, routed to whichever product _ig_ctx() picked."""
    token, _, mode = _ig_ctx()
    if mode == "fb":
        if method == "POST":
            return meta_post_form(path, token, data or {})
        if method == "DELETE":
            return meta_delete(path, token)
        return meta_get(path, token, data or {})
    resp = _graph(token, path, method, data)
    if "error" in resp:
        raise APIError(_read_error(resp["error"]))
    return resp


CONTAINER_POLL_S = 3
CONTAINER_TIMEOUT_S = 120


def _await_container(container_id: str) -> None:
    """Block until Meta has finished ingesting a media container.

    `status_code` walks IN_PROGRESS -> FINISHED (or ERROR / EXPIRED). Publishing or
    referencing a container before FINISHED fails with a message that sounds like the
    photo is wrong, which is how a carousel bug gets reported as "Meta rejects our images".
    """
    deadline = time.time() + CONTAINER_TIMEOUT_S
    last = ""
    while time.time() < deadline:
        info = _ig_call(f"/{container_id}", "GET", {"fields": "status_code,status"})
        last = str(info.get("status_code") or "")
        if last == "FINISHED":
            return
        if last in ("ERROR", "EXPIRED"):
            raise APIError(
                f"Instagram не змогла обробити фото (контейнер {container_id}: {last}"
                f"{' — ' + str(info.get('status')) if info.get('status') else ''})"
            )
        time.sleep(CONTAINER_POLL_S)
    raise APIError(
        f"Instagram не завершила обробку фото за {CONTAINER_TIMEOUT_S} с "
        f"(контейнер {container_id}, останній стан {last or 'невідомий'})"
    )


def post_carousel(caption: str, image_paths: list[str] | None = None,
                  file_ids: list[str] | None = None) -> str:
    """Publish 2-10 photos as a single swipeable post.

    A car listing is never one photo, and post_photo() can only do one. Meta
    builds a carousel in three passes: an unpublished container per image, one
    parent container listing their ids, then a publish call on the parent.
    """
    urls = [to_public_url(image_path=p) for p in (image_paths or [])]
    urls += [to_public_url(file_id=f) for f in (file_ids or [])]
    if len(urls) < 2:
        raise ValueError("Каруселі потрібно щонайменше 2 фото — для одного бери instagram_post_photo")
    if len(urls) > 10:
        raise ValueError(f"Instagram пускає максимум 10 фото в карусель, надано {len(urls)}")

    _, user_id, _ = _ig_ctx()
    children = []
    for url in urls:
        item = _ig_call(f"/{user_id}/media", "POST",
                        {"image_url": url, "media_type": "IMAGE", "is_carousel_item": "true"})
        children.append(str(item["id"]))

    # Meta hands back a container id immediately and fetches the image afterwards. Referencing
    # a child that is still IN_PROGRESS is what produced two errors —
    # "Only photo or video can be accepted as media type" and "Media ID is not available":
    # both are the PARENT call complaining about a child that is not ready, not about the photo.
    # Reproduced on a live account: one of two children was still IN_PROGRESS, and the parent
    # succeeded as soon as both reported FINISHED.
    for cid in children:
        _await_container(cid)

    parent = _ig_call(f"/{user_id}/media", "POST", {
        "media_type": "CAROUSEL",
        "children": ",".join(children),
        "caption": caption,
    })
    _await_container(str(parent["id"]))
    result = _ig_call(f"/{user_id}/media_publish", "POST", {"creation_id": parent["id"]})
    return f"Карусель опубліковано ({len(urls)} фото)! Post ID: {result['id']}"


def delete_media(media_id: str) -> str:
    """Delete a published Instagram post.

    Facebook-Login only — Meta documents this endpoint as unsupported for
    Instagram Login, so in that mode we say what is missing rather than fail
    with an opaque Graph error. Deleting a carousel means passing the parent
    container id; individual images inside one cannot be removed.
    """
    token, _, mode = _ig_ctx()
    if mode != "fb":
        raise ValueError(
            "Видалення поста в Instagram працює лише через Facebook Login. "
            "Підключи сторінку (facebook_get_auth_url) і переконайся, що Instagram "
            "прив'язаний до неї — тоді зʼявиться FACEBOOK_IG_USER_ID і видалення запрацює."
        )
    meta_delete(f"/{media_id}", token)
    return f"Пост {media_id} видалено з Instagram"


def comment_on_media(media_id: str, text: str) -> str:
    """Leave a comment on our own post.

    Instagram has no API for editing a published caption — none of the login
    flows expose it. So a car that sold gets a comment here, while the same car's
    Facebook post gets its text edited outright.
    """
    res = _ig_call(f"/{media_id}/comments", "POST", {"message": text})
    return f"Коментар додано ({res.get('id', '?')})"
