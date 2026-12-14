#!/usr/bin/env python3
"""Image generation — Google Nano Banana (Gemini) or OpenAI GPT Image, switchable.

Usage: python handler.py <prompt> [chat_id] [--ref FILE ...] [--size WxH] [--quality Q]
                         [--provider gemini|openai]
       With chat_id: generates the image and sends it to that Telegram chat
       Without: saves under /tmp and prints the path
       --ref: reference image(s) the model must actually LOOK at — the user's photo goes
              INTO the request as pixels, not as a description of it. Repeatable, and a
              comma-separated list works too. Max 16 (OpenAI's cap).
       --size: exact pixels, e.g. 900x1195. The API only accepts multiples of 16, so this
              snaps to the nearest legal size and resizes the result down to what you asked
              for.
Env:   IMAGE_PROVIDER   gemini (default) | openai — which vendor draws
       GEMINI_API_KEY, GEMINI_BASE_URL, NANOBANANA_MODEL
       OPENAI_API_KEY,  OPENAI_BASE_URL,  OPENAI_IMAGE_MODEL, OPENAI_IMAGE_SIZE,
                        OPENAI_IMAGE_QUALITY
       TELEGRAM_BOT_TOKEN (needed if chat_id is given)

Provider note: the switch is a HARD switch — there is deliberately no cross-provider
fallback. An agent set to openai that quietly answered from Gemini would make the handler
say one thing while the traffic shows another model.

Model note (2026-09-01):
  * Gemini — the Imagen family is retired (`imagen-3.0` since 2025-11-10, every
    `imagen-4.0` on 2026-08-17). Google's replacement is `gemini-3.1-flash-image`
    (Nano Banana 2), on `:generateContent`, NOT Imagen's `:predict`.
  * OpenAI — `gpt-image-2` (snapshot gpt-image-2-2026-04-21, shipped 2026-04-21) is the
    current state of the art: generations on /v1/images/generations, reference-driven work
    on /v1/images/edits. It processes input images at high fidelity on its own, so
    `input_fidelity` must NOT be sent — the request fails if it is.

Auth note: the Gemini key goes in the `?key=` query parameter. OpenAI uses the usual
`Authorization: Bearer`.
"""
import sys
import os
import re
import json
import time
import base64
import sqlite3
import argparse
import urllib.request
import urllib.error
from pathlib import Path

try:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "_shared"))
    from usage_logger import log_usage as _log_usage
except Exception:
    def _log_usage(*a, **kw): pass
try:
    from http_err import http_err_detail as _http_err
except Exception:
    def _http_err(e):
        """Stand-in for skills/_shared/http_err.py when that file is not on the box.

        It still reads the body. The bare ``str(e)`` renders as
        "HTTP Error 400: Bad Request" — that hides an OpenAI message which named the
        exact wrong field ("use the array syntax instead e.g. 'image[]='"), and turned a
        one-line fix into an investigation. A fallback that discards the diagnosis is
        worse than no fallback.
        """
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            body = ""
        try:
            err = json.loads(body).get("error") or json.loads(body).get("message") or ""
            body = (err.get("message") if isinstance(err, dict) else err) or body
        except Exception:
            pass
        return f"HTTP {getattr(e, 'code', '?')}: {body[:300] or getattr(e, 'reason', '')}"

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"

GEMINI_KEY = os.environ.get("GEMINI_API_KEY", "")
GEMINI_BASE_URL = os.environ.get("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com").rstrip("/")
OPENAI_KEY = os.environ.get("OPENAI_API_KEY", "")
OPENAI_BASE_URL = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com").rstrip("/")

# Newest first. Each is tried in turn; a transient failure falls through to the next.
#   gemini-3.1-flash-image — Nano Banana 2, the generalist; Google's own Imagen replacement
#   gemini-3-pro-image     — Nano Banana Pro, strongest on complex scenes and text-in-image
#   gemini-2.5-flash-image — original Nano Banana, last-resort fallback
GEMINI_MODELS = ["gemini-3.1-flash-image", "gemini-3-pro-image", "gemini-2.5-flash-image"]
# gpt-image-2 is the only current OpenAI image model; gpt-image-1 stays as a fallback for
# the case where a snapshot is temporarily unavailable.
OPENAI_MODELS = ["gpt-image-2", "gpt-image-1"]

PROVIDER = (os.environ.get("IMAGE_PROVIDER") or "gemini").strip().lower()

REQUEST_TIMEOUT = 180  # image generation routinely takes 20-60s; 60 was too tight
RETRY_STATUS = {429, 500, 502, 503, 504}
EXT_BY_MIME = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
MAX_REFS = 16  # OpenAI's /v1/images/edits limit; Gemini is looser but this keeps parity


def _models_for(provider: str) -> list:
    """Model chain for a provider — env pin first, then the built-in default chain."""
    pin = os.environ.get("NANOBANANA_MODEL" if provider == "gemini" else "OPENAI_IMAGE_MODEL", "")
    pinned = [m.strip() for m in pin.split(",") if m.strip()]
    return pinned or (GEMINI_MODELS if provider == "gemini" else OPENAI_MODELS)


def _sniff_mime(data: bytes) -> str:
    """Identify the bytes we got back. OpenAI doesn't echo the format, and Gemini's
    mimeType is sometimes JPEG even when nothing asked for it — so never assume PNG."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:2] == b"\xff\xd8":
        return "image/jpeg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return "image/png"


def _read_ref(path: str):
    """Load one reference image → (bytes, mime, filename)."""
    p = Path(path).expanduser()
    if not p.is_file():
        raise RuntimeError(f"reference image not found: {path}")
    data = p.read_bytes()
    if not data:
        raise RuntimeError(f"reference image is empty: {path}")
    return data, _sniff_mime(data), p.name


# ── Gemini (Nano Banana) ─────────────────────────────────────────────────────────────

def _extract_image(payload: dict):
    """Pull the first inline image out of a generateContent response."""
    for cand in payload.get("candidates", []):
        for part in cand.get("content", {}).get("parts", []):
            inline = part.get("inlineData") or part.get("inline_data")
            if inline and inline.get("data"):
                mime = inline.get("mimeType") or inline.get("mime_type") or "image/png"
                return base64.b64decode(inline["data"]), mime
    return None, None


def _call_gemini(model: str, prompt: str, refs: list, size: str = "", quality: str = ""):
    # Reference images go BEFORE the instruction — that is the shape Google documents for
    # editing, and it is what makes this an image-to-image call rather than a fresh render
    # that merely read a description.
    parts = []
    for ref in refs:
        data, mime, _ = _read_ref(ref)
        parts.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(data).decode()}})
    parts.append({"text": prompt})

    url = f"{GEMINI_BASE_URL}/v1beta/models/{model}:generateContent?key={GEMINI_KEY}"
    body = json.dumps({"contents": [{"parts": parts}]}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
        payload = json.loads(r.read())
    if "error" in payload:
        raise RuntimeError(payload["error"].get("message", "unknown API error"))
    data, mime = _extract_image(payload)
    if not data:
        raise RuntimeError("no image in response")
    # Gemini image models take no pixel-size parameter (only an aspect hint in the prompt),
    # so an exact --size is honoured by resizing after the fact. Same contract for the
    # caller whichever provider is set.
    m = re.match(r"^\s*(\d+)\s*[xX×]\s*(\d+)\s*$", (size or "").strip())
    if m:
        data, ok = _resize_exact(data, (int(m.group(1)), int(m.group(2))))
        if ok:
            mime = "image/png"
    return data, mime


# ── OpenAI (GPT Image) ───────────────────────────────────────────────────────────────

def _multipart(fields: list, files: list) -> tuple:
    """Build a multipart/form-data body. files = [(field, filename, mime, bytes), ...].

    A field name may repeat, but see _call_openai: OpenAI wants `image[]` for a repeated
    image field and rejects a repeated plain `image`."""
    boundary = "----FormBoundaryOAI" + str(int(time.time() * 1000))
    out = b""
    for name, value in fields:
        out += (f"--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"{name}\"\r\n\r\n{value}\r\n").encode()
    for name, filename, mime, data in files:
        out += (f"--{boundary}\r\n"
                f"Content-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
                f"Content-Type: {mime}\r\n\r\n").encode() + data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return out, f"multipart/form-data; boundary={boundary}"


def snap_size(size: str) -> tuple:
    """→ (size_to_ask_the_API_for, exact_size_the_caller_wanted or None).

    gpt-image-2 rejects anything whose width or height is not divisible by 16:
      400 — "Invalid size '900x1195'. Width and height must both be divisible by 16."
    Callers ask for real-world formats (a 900x1195 product banner, say), so snap to the
    nearest legal size and remember the exact one to resize down to afterwards.
    """
    m = re.match(r"^\s*(\d+)\s*[xX×]\s*(\d+)\s*$", size or "")
    if not m:
        return (size or "").strip(), None
    w, h = int(m.group(1)), int(m.group(2))
    sw, sh = max(16, round(w / 16) * 16), max(16, round(h / 16) * 16)
    return f"{sw}x{sh}", (None if (sw, sh) == (w, h) else (w, h))


def _import_pil():
    """Import PIL, reaching into the agent's venv if the running interpreter lacks it.

    Skills are invoked as `python3 skills/...`, which on an agent box is /usr/bin/python3 —
    and Pillow is installed in $HOME/.venv, not system-wide. Without this the exact-size
    resize silently degraded to the API-snapped size (900x1195 requested, 896x1200 delivered). Only added when the venv's Python is the same minor version, since PIL
    ships compiled extensions.
    """
    try:
        from PIL import Image
        return Image
    except ImportError:
        pass
    tag = f"python{sys.version_info.major}.{sys.version_info.minor}"
    # The agent dir derived from this file (skills/nanobanana/handler.py -> ../..) comes
    # first: it is right whatever HOME happens to be, and HOME is not always the install
    # dir when the skill is run outside the agent's own session.
    roots = [os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")),
             os.environ.get("HOME") or os.path.expanduser("~")]
    for root in roots:
        vp = os.path.join(root, ".venv", "lib", tag, "site-packages")
        if not os.path.isdir(vp):
            continue
        if vp not in sys.path:
            sys.path.append(vp)
        try:
            from PIL import Image
            return Image
        except ImportError:
            continue
    return None


def _resize_exact(data: bytes, wh: tuple):
    """Best-effort resize to the caller's exact pixels. Returns the original on any failure —
    a slightly-off image beats no image, and the caller is told which it got."""
    try:
        Image = _import_pil()
        if Image is None:
            raise RuntimeError("Pillow not available (tried the interpreter and $HOME/.venv)")
        import io as _io
        img = Image.open(_io.BytesIO(data))
        img = img.convert("RGB") if img.mode not in ("RGB", "RGBA") else img
        out = _io.BytesIO()
        img.resize(wh, Image.LANCZOS).save(out, format="PNG")
        return out.getvalue(), True
    except Exception as e:
        sys.stderr.write(f"nanobanana:resize: {e}\n")
        return data, False


def _call_openai(model: str, prompt: str, refs: list, size: str = "", quality: str = ""):
    size = (size or os.environ.get("OPENAI_IMAGE_SIZE", "")).strip()
    quality = (quality or os.environ.get("OPENAI_IMAGE_QUALITY", "")).strip()
    size, exact = snap_size(size)
    headers = {"Authorization": f"Bearer {OPENAI_KEY}"}

    if refs:
        # Reference-driven work goes to /v1/images/edits, where each `image` field carries
        # the actual file. Upload order is what the prompt can refer to as image 1, 2, …
        # Do NOT send input_fidelity: gpt-image-2 always reads inputs at high fidelity and
        # rejects the parameter outright.
        fields = [("model", model), ("prompt", prompt)]
        if size:
            fields.append(("size", size))
        if quality:
            fields.append(("quality", quality))
        # ONE reference goes in `image`; TWO OR MORE must use the array form `image[]`.
        # Repeating a plain `image` field is rejected outright:
        #   400 duplicate_parameter — "You provided multiple values for this parameter,
        #   whereas only one is allowed … use the array syntax instead e.g. 'image[]='"
        # Verified against the live API both ways: 1×image 200, 2×image 400, 2×image[] 200.
        field = "image[]" if len(refs) > 1 else "image"
        files = []
        for ref in refs:
            data, mime, name = _read_ref(ref)
            files.append((field, name, mime, data))
        body, content_type = _multipart(fields, files)
        headers["Content-Type"] = content_type
        url = f"{OPENAI_BASE_URL}/v1/images/edits"
    else:
        payload = {"model": model, "prompt": prompt}
        if size:
            payload["size"] = size
        if quality:
            payload["quality"] = quality
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
        url = f"{OPENAI_BASE_URL}/v1/images/generations"

    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT) as r:
        payload = json.loads(r.read())
    if "error" in payload:
        raise RuntimeError((payload["error"] or {}).get("message", "unknown API error"))
    items = payload.get("data") or []
    b64 = items[0].get("b64_json") if items else None
    if not b64:
        raise RuntimeError("no image in response")
    data = base64.b64decode(b64)
    mime = _sniff_mime(data)
    if exact:
        data, ok = _resize_exact(data, exact)
        if ok:
            mime = "image/png"
    return data, mime


# ── dispatch ─────────────────────────────────────────────────────────────────────────

def generate_image(prompt: str, refs=None, provider: str = "", size: str = "", quality: str = ""):
    """Return (image_bytes, mime, model, provider). Walks the chosen provider's model
    chain, retrying transient errors. No cross-provider fallback — see the module docstring."""
    refs = list(refs or [])
    provider = (provider or PROVIDER).strip().lower()
    if provider not in ("gemini", "openai"):
        raise RuntimeError(f"unknown IMAGE_PROVIDER '{provider}' (expected gemini or openai)")
    if provider == "gemini" and not GEMINI_KEY:
        raise RuntimeError("GEMINI_API_KEY not set. Add it to agent secrets.")
    if provider == "openai" and not OPENAI_KEY:
        raise RuntimeError("OPENAI_API_KEY not set. Add it to agent secrets.")
    if len(refs) > MAX_REFS:
        raise RuntimeError(f"too many reference images ({len(refs)}); the limit is {MAX_REFS}")

    call = _call_gemini if provider == "gemini" else _call_openai
    models = _models_for(provider)
    last = None
    for model in models:
        for attempt in range(3):
            try:
                data, mime = call(model, prompt, refs, size, quality)
                return data, mime, model, provider
            except urllib.error.HTTPError as e:
                last = f"{model}: {_http_err(e)}"  # _http_err already prefixes the code
                if e.code in RETRY_STATUS and attempt < 2:
                    time.sleep(2 * (attempt + 1))
                    continue
                break
            except Exception as e:
                last = f"{model}: {e}"
                break
    raise RuntimeError(f"all {provider} models failed ({', '.join(models)}). Last error — {last}")


def _log_outbound(chat_id: str, text: str, message_id) -> None:
    """Mirror the plugin's outbound logging into the local messages.db.

    A generated image goes out via sendPhoto, bypassing the plugin's `reply` path — so
    without this the picture is invisible in read_messages, and the chat's last row stays
    whatever came in before it. Best-effort by design: a logging failure must never
    swallow a delivered image.
    """
    username = "bot"
    try:
        with urllib.request.urlopen(f"{TG_API}/getMe", timeout=5) as r:
            username = json.loads(r.read()).get("result", {}).get("username") or "bot"
    except Exception:
        pass
    try:
        home = os.environ.get("HOME") or os.path.expanduser("~")
        db = Path(home) / ".claude" / "channels" / "telegram" / "messages.db"
        con = sqlite3.connect(str(db), timeout=5)
        con.execute(
            "INSERT INTO messages (chat_id,user_id,username,direction,text,ts,message_id) "
            "VALUES (?,?,?,?,?,?,?)",
            (str(chat_id), "", username, "out", text, int(time.time() * 1000), message_id))
        con.commit()
        con.close()
    except Exception as e:
        sys.stderr.write(f"nanobanana:log:sqlite: {e}\n")


def _tg_send_photo(chat_id: str, image_bytes: bytes, caption: str, mime: str = "image/png") -> str:
    ext = EXT_BY_MIME.get(mime, "png")
    boundary = "----FormBoundaryImg123"
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"chat_id\"\r\n\r\n{chat_id}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"caption\"\r\n\r\n{caption}\r\n"
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"image.{ext}\"\r\nContent-Type: {mime}\r\n\r\n"
    ).encode() + image_bytes + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(
        f"{TG_API}/sendPhoto", data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        result = json.loads(r.read())
    if not result.get("ok"):
        return f"Error: {result}"
    _log_outbound(chat_id, f"🖼 {caption}".strip(),
                  (result.get("result") or {}).get("message_id"))
    return "Photo sent."


def make_image(prompt: str, chat_id: str = "", refs=None, provider: str = "",
               size: str = "", quality: str = "") -> str:
    refs = list(refs or [])
    try:
        image_bytes, mime, model, used_provider = generate_image(
            prompt, refs, provider, size, quality)
        _log_usage("gemini", 1, "images",
                   {"model": model, "provider": used_provider, "refs": len(refs)})
        if chat_id and BOT_TOKEN:
            return _tg_send_photo(chat_id, image_bytes, prompt[:200], mime)
        # Unique filename — a fixed path made every image in a batch overwrite the last one.
        path = f"/tmp/generated-{int(time.time() * 1000)}.{EXT_BY_MIME.get(mime, 'png')}"
        with open(path, "wb") as f:
            f.write(image_bytes)
        return f"Image saved: {path} ({used_provider}/{model})"
    except urllib.error.HTTPError as e:
        return f"Image generation error: {_http_err(e)}"
    except Exception as e:
        return f"Image generation error: {e}"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(add_help=True, description="Generate an image (Gemini or OpenAI).")
    ap.add_argument("prompt")
    ap.add_argument("chat_id", nargs="?", default="")
    ap.add_argument("--ref", action="append", default=[],
                    help="reference image path; repeatable, or comma-separated")
    ap.add_argument("--provider", default="", choices=["", "gemini", "openai"],
                    help="override IMAGE_PROVIDER for this call")
    ap.add_argument("--size", default="",
                    help="WxH, e.g. 900x1195. Snapped to the nearest multiple of 16 for the "
                         "API (it rejects anything else), then resized to your exact pixels.")
    ap.add_argument("--quality", default="",
                    help="low|medium|high (OpenAI). Omit for the API default — note that "
                         "'high' with no --size took 97s in testing vs 10s with one.")
    args = ap.parse_args()
    refs = [r.strip() for item in args.ref for r in item.split(",") if r.strip()]
    print(make_image(args.prompt, args.chat_id, refs, args.provider, args.size, args.quality))
