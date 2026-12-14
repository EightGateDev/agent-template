import urllib.parse
import requests
from utils.env import get, put, require
from utils.http import threads_post, threads_get, APIError

THREADS_AUTH_BASE = "https://threads.net"
GRAPH_THREADS_BASE = "https://graph.threads.net/v1.0"
GRAPH_THREADS_OAUTH = "https://graph.threads.net"


def get_auth_url() -> str:
    app_id = require("THREADS_APP_ID")
    redirect_uri = require("THREADS_REDIRECT_URI")
    params = {
        "client_id": app_id,
        "redirect_uri": redirect_uri,
        "scope": "threads_basic,threads_content_publish,threads_manage_replies",
        "response_type": "code",
        "state": ":agent",
    }
    return f"{THREADS_AUTH_BASE}/oauth/authorize?" + urllib.parse.urlencode(params)


def exchange_code(code: str) -> str:
    # redirect_uri must match get_auth_url().
    app_id = require("THREADS_APP_ID")
    app_secret = require("THREADS_APP_SECRET")
    redirect_uri = require("THREADS_REDIRECT_URI")

    r = requests.post(
        f"{GRAPH_THREADS_OAUTH}/oauth/access_token",
        data={
            "client_id": app_id,
            "client_secret": app_secret,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
            "code": code.strip(),
        },
    )
    data = r.json()
    if "error" in data:
        raise ValueError(data["error"].get("message", str(data)))
    short_token = data["access_token"]

    r2 = requests.get(
        f"{GRAPH_THREADS_OAUTH}/access_token",
        params={
            "grant_type": "th_exchange_token",
            "client_secret": app_secret,
            "access_token": short_token,
        },
    )
    long_token = r2.json().get("access_token", short_token)

    r3 = requests.get(
        f"{GRAPH_THREADS_BASE}/me",
        params={"fields": "id,username", "access_token": long_token},
    )
    profile = r3.json()
    user_id = profile.get("id", str(data.get("user_id", "")))
    username = profile.get("username", user_id)

    put("THREADS_ACCESS_TOKEN", long_token)
    put("THREADS_USER_ID", user_id)

    return f"Threads підключено! @{username} (ID: {user_id})"


def post(text: str, file_id: str | None = None) -> str:
    token = require("THREADS_ACCESS_TOKEN")
    user_id = require("THREADS_USER_ID")

    body: dict = {"media_type": "TEXT", "text": text}
    if file_id:
        from platforms.instagram import _get_telegram_file_url
        image_url = _get_telegram_file_url(file_id)
        body = {"media_type": "IMAGE", "image_url": image_url, "text": text}

    container = threads_post(f"/{user_id}/threads", token, body)
    result = threads_post(f"/{user_id}/threads_publish", token, {"creation_id": container["id"]})
    return f"Threads пост опубліковано! ID: {result['id']}"


def reply(post_id: str, text: str) -> str:
    token = require("THREADS_ACCESS_TOKEN")
    user_id = require("THREADS_USER_ID")

    container = threads_post(f"/{user_id}/threads", token, {
        "media_type": "TEXT",
        "text": text,
        "reply_to_id": post_id,
    })
    result = threads_post(f"/{user_id}/threads_publish", token, {"creation_id": container["id"]})
    return f"Відповідь опублікована! ID: {result['id']}"


def get_comments(post_id: str) -> str:
    token = require("THREADS_ACCESS_TOKEN")
    data = threads_get(f"/{post_id}/replies", token, {"fields": "id,text,username,timestamp"})
    comments = data.get("data", [])
    if not comments:
        return "Коментарів немає."
    lines = [f"[{c['id']}] @{c.get('username', '?')}: {c.get('text', '')}" for c in comments]
    return "\n".join(lines)


def reply_comment(comment_id: str, text: str) -> str:
    token = require("THREADS_ACCESS_TOKEN")
    user_id = require("THREADS_USER_ID")

    container = threads_post(f"/{user_id}/threads", token, {
        "media_type": "TEXT",
        "text": text,
        "reply_to_id": comment_id,
    })
    result = threads_post(f"/{user_id}/threads_publish", token, {"creation_id": container["id"]})
    return f"Відповідь на коментар опублікована! ID: {result['id']}"
