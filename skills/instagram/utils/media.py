"""Public-URL helpers shared by every Meta platform in this skill.

Meta's publishing endpoints never accept raw bytes for photos: Instagram's
Content Publishing API takes only `image_url`, and Facebook's `/photos` edge
takes `url`. So a local file (or a Telegram attachment) has to be reachable at
a public HTTPS address before it can be posted anywhere.

Carousel posting, Facebook Page posting and Threads all need the same thing,
so the helpers live here. platforms/instagram.py keeps thin private aliases.
"""
import time
from pathlib import Path

import requests

from utils.env import get_telegram

TELEGRAM_CDN = "https://api.telegram.org"
CATBOX_API = "https://catbox.moe/user/api.php"

# Seconds to wait before trying the upload again (see upload_to_cdn): catbox.moe has short outages.
HOSTING_RETRY_PAUSES = (5, 15, 40)


def upload_to_cdn(local_path: str) -> str:
    """Make a local image reachable at a public HTTPS address (catbox.moe, anonymous upload).

    Tried again after each of HOSTING_RETRY_PAUSES. catbox.moe sits behind Cloudflare and may refuse
    datacenter IPs (`Invalid uploader`, HTTP 412): then the upload fails here, and the way out is
    to host the picture yourself and pass its public HTTPS address as `image_url` instead of
    `image_path`.
    """
    img_bytes = Path(local_path).read_bytes()
    last = ""
    for pause in (0, *HOSTING_RETRY_PAUSES):
        if pause:
            time.sleep(pause)
        try:
            r = requests.post(
                CATBOX_API,
                data={"reqtype": "fileupload"},
                files={"fileToUpload": ("photo.jpg", img_bytes, "image/jpeg")},
                timeout=30,
            )
        except requests.RequestException as e:
            last = str(e)[:100]
            continue
        url = r.text.strip()
        if url.startswith("https://"):
            return url
        last = r.text[:100]
    raise ValueError(
        f"CDN upload failed: {last} — the image host did not take the file for "
        f"~{sum(HOSTING_RETRY_PAUSES)} s. This is an image-hosting problem, NOT a Meta permission "
        f"problem: host the picture yourself and pass its public HTTPS address as image_url."
    )


def telegram_file_url(file_id: str) -> str:
    """Resolve a Telegram attachment file_id to its public download URL."""
    token = get_telegram("TELEGRAM_BOT_TOKEN")
    if not token:
        raise ValueError("TELEGRAM_BOT_TOKEN not set — cannot resolve file_id")
    r = requests.get(f"{TELEGRAM_CDN}/bot{token}/getFile", params={"file_id": file_id}, timeout=15)
    data = r.json()
    if not data.get("ok"):
        raise ValueError(f"Telegram getFile failed: {data.get('description', data)}")
    return f"{TELEGRAM_CDN}/file/bot{token}/{data['result']['file_path']}"


def to_public_url(image_path: str = "", file_id: str = "") -> str:
    """Whichever of the two inputs is set, hand back a public HTTPS image URL."""
    if image_path:
        return upload_to_cdn(image_path)
    if file_id:
        return telegram_file_url(file_id)
    raise ValueError("Provide either image_path or file_id")
