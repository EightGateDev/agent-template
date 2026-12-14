"""Facebook Page publishing, comments and Messenger via Facebook Login.

Why this exists alongside platforms/instagram.py
------------------------------------------------
instagram.py authenticates with *Instagram API with Instagram Login*
(api.instagram.com -> graph.instagram.com). That product deliberately knows
nothing about Facebook Pages, and — the part that actually forced this module —
Meta does not expose DELETE on a media object there: deleting an IG post is
documented as "Instagram API with Facebook login only".

So this module runs the other flow: Facebook Login against graph.facebook.com.
One OAuth pass yields everything downstream needs:

    user code -> short user token -> long-lived user token (~60d)
              -> GET /me/accounts          -> Page + Page token
              -> GET /{page}?fields=instagram_business_account
                                           -> the linked IG Business account id

The Page token derived from a long-lived user token does not expire on its own,
which is why it is the one written to .env and used for every later call.

Env written by exchange_code(): FACEBOOK_USER_TOKEN, FACEBOOK_PAGE_ID,
FACEBOOK_PAGE_NAME, FACEBOOK_PAGE_TOKEN, FACEBOOK_IG_USER_ID.
The IG id is what lets instagram.py switch itself into Facebook-Login mode and
gain delete_media() — see _ig_ctx() there.
"""
from __future__ import annotations

import json
import urllib.parse

import requests

from utils.env import get, put, require
from utils.http import META_BASE, meta_get, meta_post, meta_post_form, meta_delete

OAUTH_DIALOG = "https://www.facebook.com/v21.0/dialog/oauth"

# Everything the dealership scope needs, in one consent screen. The pages_*
# scopes cover publishing/editing/deleting posts, reading and answering
# comments, and Messenger; the instagram_* ones are the Facebook-Login
# equivalents of what instagram.py already had, plus instagram_manage_contents,
# which is the only permission that unlocks deleting an Instagram post.
SCOPES = [
    "pages_show_list",
    "pages_read_engagement",
    "pages_manage_posts",
    "pages_manage_engagement",
    "pages_messaging",
    "instagram_basic",
    "instagram_content_publish",
    "instagram_manage_comments",
    "instagram_manage_messages",
    "instagram_manage_contents",
]

# Page-level webhook fields. feed carries both posts and the comments on them;
# messages/messaging_postbacks carry Messenger.
PAGE_WEBHOOK_FIELDS = "feed,messages,messaging_postbacks"


# --------------------------------------------------------------------------
# Auth
# --------------------------------------------------------------------------

def get_auth_url() -> str:
    """OAuth URL the owner opens to grant Page + Instagram access."""
    params = {
        "client_id": require("META_APP_ID"),
        "redirect_uri": require("META_REDIRECT_URI"),
        "scope": ",".join(SCOPES),
        "response_type": "code",
        "state": "facebook:agent",
    }
    return f"{OAUTH_DIALOG}?" + urllib.parse.urlencode(params)


def _exchange_for_long_user_token(code: str) -> str:
    app_id = require("META_APP_ID")
    app_secret = require("META_APP_SECRET")
    redirect_uri = require("META_REDIRECT_URI")

    short = requests.get(f"{META_BASE}/oauth/access_token", params={
        "client_id": app_id,
        "client_secret": app_secret,
        "redirect_uri": redirect_uri,
        "code": code.strip(),
    }, timeout=30).json()
    if "error" in short:
        raise ValueError(f"OAuth error: {short['error'].get('message', short['error'])}")

    longlived = requests.get(f"{META_BASE}/oauth/access_token", params={
        "grant_type": "fb_exchange_token",
        "client_id": app_id,
        "client_secret": app_secret,
        "fb_exchange_token": short["access_token"],
    }, timeout=30).json()
    if "error" in longlived:
        raise ValueError(f"Token exchange failed: {longlived['error'].get('message')}")
    return longlived["access_token"]


def list_pages(user_token: str = "") -> list[dict]:
    token = user_token or require("FACEBOOK_USER_TOKEN")
    data = meta_get("/me/accounts", token,
                    {"fields": "id,name,access_token,instagram_business_account"})
    return data.get("data", [])


def exchange_code(code: str, page_id: str = "") -> str:
    """Finish OAuth: store the user token, then bind one Page.

    With exactly one Page on the account it binds automatically. With several it
    stores the user token, lists them and stops — the caller re-runs
    select_page(page_id) once the owner says which one is the dealership.
    """
    user_token = _exchange_for_long_user_token(code)
    put("FACEBOOK_USER_TOKEN", user_token)

    pages = list_pages(user_token)
    if not pages:
        raise ValueError(
            "Авторизація пройшла, але жодної Facebook-сторінки не видно. "
            "Власник має бути адміністратором сторінки і вибрати її на екрані згоди."
        )
    if page_id:
        chosen = next((p for p in pages if str(p["id"]) == str(page_id)), None)
        if not chosen:
            raise ValueError(f"Сторінку {page_id} не знайдено серед доступних")
    elif len(pages) == 1:
        chosen = pages[0]
    else:
        listing = "\n".join(f"  - {p['name']} — {p['id']}" for p in pages)
        return ("Авторизація пройшла. Доступно кілька сторінок — виклич "
                f"facebook_select_page з потрібним ID:\n{listing}")

    return _bind_page(chosen)


def select_page(page_id: str) -> str:
    pages = list_pages()
    chosen = next((p for p in pages if str(p["id"]) == str(page_id)), None)
    if not chosen:
        raise ValueError(f"Сторінку {page_id} не знайдено серед доступних")
    return _bind_page(chosen)


def _bind_page(page: dict) -> str:
    page_id = str(page["id"])
    page_token = page["access_token"]
    put("FACEBOOK_PAGE_ID", page_id)
    put("FACEBOOK_PAGE_NAME", page.get("name", ""))
    put("FACEBOOK_PAGE_TOKEN", page_token)

    # The IG account can be missing from the inline field on /me/accounts, so ask
    # the Page directly. This is also the check that tells the owner whether the
    # Instagram<->Page link — the one prerequisite we cannot do for them — is done.
    ig_id = ""
    try:
        detail = meta_get(f"/{page_id}", page_token, {"fields": "instagram_business_account"})
        ig_id = str(detail.get("instagram_business_account", {}).get("id", ""))
    except Exception:
        ig_id = str(page.get("instagram_business_account", {}).get("id", ""))
    if ig_id:
        put("FACEBOOK_IG_USER_ID", ig_id)

    subscribed = _subscribe_page(page_id, page_token)

    lines = [f"✅ Facebook-сторінку підключено: {page.get('name', page_id)} (ID {page_id})",
             f"   Вебхуки: {subscribed}"]
    if ig_id:
        lines.append(f"   Instagram Business прив'язаний: {ig_id} — видалення постів доступне")
    else:
        lines.append("   ⚠️ Instagram до цієї сторінки НЕ прив'язаний. Поки не прив'яжуть "
                     "(Instagram -> Settings -> Accounts Center -> Linked accounts), "
                     "не працюватимуть ні видалення постів, ні вхідні IG-повідомлення.")
    return "\n".join(lines)


def _subscribe_page(page_id: str, page_token: str) -> str:
    try:
        resp = meta_post_form(f"/{page_id}/subscribed_apps", page_token,
                              {"subscribed_fields": PAGE_WEBHOOK_FIELDS})
        return "увімкнено" if resp.get("success") else f"невизначено ({resp})"
    except Exception as e:  # never block the connect flow on webhook wiring
        return f"не вдалось ({e})"


def status() -> str:
    page_id = get("FACEBOOK_PAGE_ID")
    if not page_id:
        return "Facebook не підключено. Почни з facebook_get_auth_url."
    lines = [f"Сторінка: {get('FACEBOOK_PAGE_NAME') or '?'} (ID {page_id})"]
    ig_id = get("FACEBOOK_IG_USER_ID")
    lines.append(f"Instagram Business: {ig_id}" if ig_id else "Instagram Business: НЕ прив'язаний")
    try:
        me = meta_get(f"/{page_id}", require("FACEBOOK_PAGE_TOKEN"), {"fields": "name,fan_count"})
        lines.append(f"Токен живий — {me.get('name')}, підписників {me.get('fan_count', '?')}")
    except Exception as e:
        lines.append(f"⚠️ Токен не відповідає: {e}")
    return "\n".join(lines)


def _page() -> tuple[str, str]:
    return require("FACEBOOK_PAGE_ID"), require("FACEBOOK_PAGE_TOKEN")


# --------------------------------------------------------------------------
# Publishing
# --------------------------------------------------------------------------

def post_photos(message: str, image_urls: list[str]) -> str:
    """Publish a Page post carrying one or more photos.

    One photo goes straight to /photos. Several are uploaded unpublished first,
    then attached to a single /feed post — that is the only way Graph produces
    one post with several images instead of several separate posts.
    """
    if not image_urls:
        raise ValueError("Потрібне хоча б одне фото")
    page_id, token = _page()

    if len(image_urls) == 1:
        res = meta_post_form(f"/{page_id}/photos", token,
                             {"url": image_urls[0], "caption": message})
        post_id = res.get("post_id") or res.get("id")
        return f"Опубліковано на Facebook. Post ID: {post_id}"

    media_ids = []
    for url in image_urls:
        res = meta_post_form(f"/{page_id}/photos", token,
                             {"url": url, "published": "false"})
        media_ids.append(res["id"])

    fields = {"message": message}
    for i, mid in enumerate(media_ids):
        fields[f"attached_media[{i}]"] = json.dumps({"media_fbid": mid})
    res = meta_post_form(f"/{page_id}/feed", token, fields)
    return f"Опубліковано на Facebook ({len(media_ids)} фото). Post ID: {res['id']}"


def post_text(message: str) -> str:
    page_id, token = _page()
    res = meta_post_form(f"/{page_id}/feed", token, {"message": message})
    return f"Опубліковано на Facebook. Post ID: {res['id']}"


def edit_post(post_id: str, message: str) -> str:
    """Rewrite an existing Page post's text.

    Facebook allows this; Instagram does not allow it at all, which is why a car
    marked sold gets its Facebook caption edited but only a comment on Instagram.
    """
    _, token = _page()
    meta_post(f"/{post_id}", token, {"message": message})
    return f"Пост {post_id} відредаговано"


def delete_post(post_id: str) -> str:
    _, token = _page()
    meta_delete(f"/{post_id}", token)
    return f"Пост {post_id} видалено"


def get_posts(limit: int = 25) -> str:
    page_id, token = _page()
    data = meta_get(f"/{page_id}/posts", token,
                    {"fields": "id,message,created_time,permalink_url", "limit": limit})
    posts = data.get("data", [])
    if not posts:
        return "Постів немає"
    return "\n".join(
        f"{p['id']} · {p.get('created_time', '')[:10]} · {(p.get('message') or '')[:70]}"
        for p in posts
    )


# --------------------------------------------------------------------------
# Comments
# --------------------------------------------------------------------------

def get_comments(post_id: str) -> str:
    _, token = _page()
    data = meta_get(f"/{post_id}/comments", token,
                    {"fields": "id,from,message,created_time", "order": "reverse_chronological"})
    comments = data.get("data", [])
    if not comments:
        return "Коментарів немає"
    return "\n".join(
        f"{c['id']} · {c.get('from', {}).get('name', '?')}: {c.get('message', '')}"
        for c in comments
    )


def reply_comment(comment_id: str, text: str) -> str:
    _, token = _page()
    res = meta_post_form(f"/{comment_id}/comments", token, {"message": text})
    return f"Відповідь на коментар надіслано ({res.get('id')})"


def comment_on_post(post_id: str, text: str) -> str:
    """Add a top-level comment — how a sold car gets marked on Instagram too."""
    _, token = _page()
    res = meta_post_form(f"/{post_id}/comments", token, {"message": text})
    return f"Коментар додано ({res.get('id')})"


def hide_comment(comment_id: str, hidden: bool = True) -> str:
    _, token = _page()
    meta_post_form(f"/{comment_id}", token, {"is_hidden": "true" if hidden else "false"})
    return f"Коментар {comment_id} {'приховано' if hidden else 'показано'}"


# --------------------------------------------------------------------------
# Messenger
# --------------------------------------------------------------------------

def send_dm(recipient_id: str, text: str) -> str:
    """Answer a Messenger thread.

    messaging_type=RESPONSE is the only type valid without a message tag, and it
    is delivered only inside Meta's 24-hour window since the person last wrote.
    Outside that window Meta rejects the send — there is no client-side
    workaround, so escalate to the owner instead of retrying.
    """
    page_id, token = _page()
    res = meta_post(f"/{page_id}/messages", token, {
        "recipient": {"id": recipient_id},
        "message": {"text": text},
        "messaging_type": "RESPONSE",
    })
    return f"Повідомлення надіслано ({res.get('message_id', 'ok')})"


def get_conversations(limit: int = 20) -> str:
    page_id, token = _page()
    data = meta_get(f"/{page_id}/conversations", token,
                    {"fields": "id,participants,updated_time,snippet", "limit": limit})
    convos = data.get("data", [])
    if not convos:
        return "Розмов немає"
    out = []
    for c in convos:
        who = ", ".join(p.get("name", p.get("id", "?"))
                        for p in c.get("participants", {}).get("data", []))
        out.append(f"{c['id']} · {who} · {c.get('updated_time', '')[:16]} · {c.get('snippet', '')[:60]}")
    return "\n".join(out)


def get_messages(conversation_id: str, limit: int = 25) -> str:
    _, token = _page()
    data = meta_get(f"/{conversation_id}/messages", token,
                    {"fields": "id,from,message,created_time", "limit": limit})
    msgs = data.get("data", [])
    if not msgs:
        return "Повідомлень немає"
    return "\n".join(
        f"{m.get('created_time', '')[:16]} · {m.get('from', {}).get('name', '?')}: {m.get('message', '')}"
        for m in msgs
    )
