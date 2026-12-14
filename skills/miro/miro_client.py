#!/usr/bin/env python3
"""
Miro client — boards in the client's own Miro team, through the official REST API v2.

Auth is a STATIC app token from the client's own Miro account (SETUP.md step 1): the
client creates an app in Miro settings with "Expire user authorization token" OFF,
installs it into their main team and sends the token. It keeps working until the app
is uninstalled — no refresh treadmill.

Why not Miro's hosted MCP server (mcp.miro.com): it is OAuth 2.1 only — the consent has
to finish in a browser that can reach the Claude Code process, which a headless agent on
a VPS does not have — and its tokens would live in .claude/.credentials.json, which our
fleet credential sync overwrites.

Run `status` FIRST on any Miro problem and branch on its STATE= line:
  ok · no_token · bad_token · no_scope · transient · error

Commands (every one takes --json for the raw API answer):
  status
  save-token                                    token on STDIN, never in argv
  boards [--query Q] [--limit N]
  create-board <name> [--description D]
  board <board>                                 name, link, item counts by type
  items <board> [--type T] [--limit N]
  frame <board> <title> [--x X --y Y --w W --h H --color HEX]
  sticky <board> <text> [--x --y --w --color NAME --frame ID --shape square|rectangle]
  shape <board> [text] [--shape NAME --x --y --w --h --color HEX --frame ID]
  text <board> <text> [--x --y --w --size N --frame ID]
  card <board> <title> [--description D --due YYYY-MM-DD --x --y --frame ID]
  connect <board> <from-id> <to-id> [--caption C --style straight|elbowed|curved]
  move <board> <item-id> --x X --y Y [--frame ID]
  delete <board> <item-id>
  share <board> --email E [--email E2 ...] [--role viewer|commenter|editor]
  layout <board> <spec>   ·   layout --new-board NAME <spec>   [--columns N]
      spec = path to a JSON file, "-" for stdin, or the JSON itself:
      {"columns": 3, "frames": [{"title": "Цілі", "color": "#fff9b1",
        "stickies": ["текст", {"text": "…", "color": "light_green"}]}]}

<board> = the board URL exactly as the client pastes it, or the bare board id.
Coordinates: the board centre is (0, 0), y grows DOWN, x/y point at the item's CENTRE.
Inside a frame (--frame ID) x/y count from the frame's TOP-LEFT corner; without x/y the
item goes to the middle of the frame.

Token: $MIRO_TOKEN, else ~/.config/miro/credentials.json {"token": "..."}.
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import html
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.miro.com"
CREDS_FILE = Path.home() / ".config" / "miro" / "credentials.json"
REQUIRED_SCOPES = ("boards:read", "boards:write")

STICKY_COLORS = ("gray", "light_yellow", "yellow", "orange", "light_green", "green", "dark_green",
                 "cyan", "light_pink", "pink", "violet", "red", "light_blue", "blue", "dark_blue",
                 "black")
STICKY_SHAPES = ("square", "rectangle")
CONNECTOR_STYLES = ("straight", "elbowed", "curved")
SHARE_ROLES = ("viewer", "commenter", "editor")

NAME_MAX = 60          # board name — Miro's own limit
DESCRIPTION_MAX = 300  # board description
CAPTION_MAX = 200      # connector caption
RETRY_AFTER_CAP = 10   # seconds; one retry on 429, never a long stall

# layout geometry, px
STICKY_W = 200         # layout stickies are 200 wide; a square one renders ~230 tall
STICKY_H = 260         # cell height — the slack keeps the bottom row inside its frame
STICKY_GAP = 40
STICKIES_PER_ROW = 4
FRAME_PAD = 60
FRAME_GAP = 200
MAX_FRAMES = 24
MAX_STICKIES_PER_FRAME = 40
MAX_STICKIES = 300
MAX_STICKY_TEXT = 1000

HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}([0-9a-fA-F]{2})?$")
BOARD_URL_RE = re.compile(r"/app/(?:board|live-embed)/([^/?#\s]+)")
ITEM_ID_RE = re.compile(r"^[0-9A-Za-z_=-]+$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TAG_RE = re.compile(r"<[^>]+>")


class MiroError(RuntimeError):
    """Carries the HTTP status so callers branch on it instead of on message text."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


class LayoutError(RuntimeError):
    """A layout stopped half-way: `partial` says exactly what already exists on the board."""

    def __init__(self, partial: dict, cause: MiroError):
        super().__init__(str(cause))
        self.partial = partial
        self.cause = cause


# --- token -------------------------------------------------------------------
def load_token() -> str:
    tok = os.environ.get("MIRO_TOKEN", "").strip()
    if tok:
        return tok
    try:
        return (json.loads(CREDS_FILE.read_text(encoding="utf-8-sig")).get("token") or "").strip()
    except Exception:
        return ""


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:12]


def write_token(token: str) -> Path:
    """Store the token: directory 0700, file 0600, never readable by anyone else for a moment."""
    path = CREDS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump({"token": token}, fh)
    os.chmod(tmp, 0o600)  # O_CREAT's mode is ignored when a stale tmp file already existed
    os.replace(tmp, path)
    return path


# --- references and text -------------------------------------------------------
def board_id(ref: str) -> str:
    """A board URL as the client pastes it (…/app/board/uXjVK…=/?share_link_id=…) or a bare id.

    The client sends a link every single time; asking a human for a bare id is how this
    skill would end up unused.
    """
    ref = (ref or "").strip()
    if not ref:
        raise ValueError("empty board reference")
    m = BOARD_URL_RE.search(ref)
    if m:
        raw = m.group(1)
    elif "/" in ref:
        raise ValueError(f"no Miro board id found in: {ref}")
    else:
        raw = ref
    raw = urllib.parse.unquote(raw).strip()
    if not raw or any(ch.isspace() for ch in raw):
        raise ValueError(f"no Miro board id found in: {ref}")
    return raw


def item_id(ref) -> str:
    raw = str(ref or "").strip()
    if not ITEM_ID_RE.match(raw):
        raise ValueError(f"not a Miro item id: {ref!r}")
    return raw


def _q(value: str) -> str:
    return urllib.parse.quote(str(value), safe="")


def to_html(text: str) -> str:
    """Plain text → the HTML Miro keeps in `content`: escaped, line breaks as <br>."""
    return "<br>".join(html.escape(line, quote=False) for line in str(text).split("\n"))


def plain(content: str) -> str:
    """Miro `content` HTML → readable text (the reverse of to_html, for listings)."""
    text = re.sub(r"(?i)<br\s*/?>|</p>", "\n", content or "")
    return html.unescape(TAG_RE.sub("", text)).strip()


def _need(text, what: str) -> str:
    text = str(text or "").strip()
    if not text:
        raise ValueError(f"{what} is empty")
    return text


def _hex(color, where: str = "color") -> str:
    color = str(color or "").strip()
    if not HEX_RE.match(color):
        raise ValueError(f"{where}: {color!r} is not a hex colour like #fff9b1")
    return color


def _sticky_color(color, where: str = "sticky color") -> str:
    color = str(color or "").strip().lower()
    if color not in STICKY_COLORS:
        raise ValueError(f"{where}: {color!r} is not one of {', '.join(STICKY_COLORS)}")
    return color


def due_to_iso(due: str) -> str:
    """YYYY-MM-DD → midday UTC, so the date reads the same from UTC−11 to UTC+11 (a
    midnight-UTC due date shows as the PREVIOUS day in the Americas). A full ISO 8601
    timestamp with an offset is converted to UTC as given."""
    raw = str(due or "").strip()
    if DATE_RE.match(raw):
        try:
            day = datetime.date.fromisoformat(raw)
        except ValueError:
            raise ValueError(f"no such date: {raw}") from None
        return f"{day.isoformat()}T12:00:00Z"
    try:
        stamp = datetime.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"due date must be YYYY-MM-DD or ISO 8601: {raw!r}") from None
    if stamp.tzinfo is None:
        raise ValueError("a due timestamp needs its offset (Z or +03:00) — or give just YYYY-MM-DD")
    return stamp.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(int(value), high))


# --- HTTP ----------------------------------------------------------------------
def _retry_delay(headers) -> float:
    try:
        delay = float((headers.get("Retry-After") if headers is not None else None) or 2)
    except (TypeError, ValueError):
        delay = 2.0
    return max(1.0, min(delay, RETRY_AFTER_CAP))


def _request(method: str, path: str, token: str, payload=None, params: dict | None = None,
             timeout: int = 30, retry: bool = True) -> dict:
    url = f"{API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode("utf-8", "replace")
            try:
                return json.loads(body) if body.strip() else {}
            except ValueError:
                raise MiroError(getattr(r, "status", 0) or 0, "bad_json", body[:200]) from None
    except urllib.error.HTTPError as e:
        if e.code == 429 and retry:
            time.sleep(_retry_delay(e.headers))
            return _request(method, path, token, payload, params, timeout, retry=False)
        raw = e.read().decode("utf-8", "replace")
        code, message = "", raw[:400] or str(e.reason)
        try:
            err = json.loads(raw)
        except Exception:
            err = None
        if isinstance(err, dict):
            code = str(err.get("code") or err.get("type") or "")
            message = str(err.get("message") or message)
            if err.get("context"):
                message += " " + json.dumps(err["context"], ensure_ascii=False)[:400]
        if token:
            message = message.replace(token, "***")
        raise MiroError(e.code, code, message) from None
    except urllib.error.URLError as e:
        raise MiroError(0, "network", str(e.reason)) from None
    except (TimeoutError, ConnectionError) as e:
        raise MiroError(0, "network", str(e) or e.__class__.__name__) from None


class MiroClient:
    def __init__(self, token: str | None = None):
        self.token = token or load_token()
        if not self.token:
            raise MiroError(0, "no_token", "No Miro token. See skills/miro/SETUP.md")

    def _call(self, method: str, path: str, payload=None, params: dict | None = None) -> dict:
        return _request(method, path, self.token, payload=payload, params=params)

    # --- token and boards -----------------------------------------------------
    def token_info(self) -> dict:
        return self._call("GET", "/v1/oauth-token")

    def boards(self, query: str = "", limit: int = 20) -> list:
        params = {"limit": str(_clamp(limit, 1, 50))}
        if query:
            params["query"] = query
        return self._call("GET", "/v2/boards", params=params).get("data") or []

    def create_board(self, name: str, description: str = "") -> dict:
        name = _need(name, "board name")
        if len(name) > NAME_MAX:
            raise ValueError(f"board name is {len(name)} characters; Miro allows {NAME_MAX}")
        payload = {"name": name}
        description = (description or "").strip()
        if description:
            if len(description) > DESCRIPTION_MAX:
                raise ValueError(f"board description is {len(description)} characters; "
                                 f"Miro allows {DESCRIPTION_MAX}")
            payload["description"] = description
        return self._call("POST", "/v2/boards", payload)

    def board(self, bid: str) -> dict:
        return self._call("GET", f"/v2/boards/{_q(bid)}")

    def items(self, bid: str, item_type: str | None = None, limit: int = 50,
              max_pages: int = 10) -> tuple[list, bool]:
        """Cursor-paginated items → (items, more). `more` = stopped before the end."""
        out: list = []
        cursor = None
        page_size = str(_clamp(limit, 10, 50))
        for _ in range(max_pages):
            params = {"limit": page_size}
            if item_type:
                params["type"] = item_type
            if cursor:
                params["cursor"] = cursor
            res = self._call("GET", f"/v2/boards/{_q(bid)}/items", params=params)
            out.extend(res.get("data") or [])
            cursor = res.get("cursor")
            if not cursor or len(out) >= limit:
                break
        return out[:limit], bool(cursor) or len(out) > limit

    def item(self, bid: str, iid: str) -> dict:
        return self._call("GET", f"/v2/boards/{_q(bid)}/items/{_q(item_id(iid))}")

    # --- items ----------------------------------------------------------------
    def _create(self, bid: str, kind: str, payload: dict) -> dict:
        return self._call("POST", f"/v2/boards/{_q(bid)}/{kind}", payload)

    def create_frame(self, bid: str, title: str, x: float = 0.0, y: float = 0.0,
                     w: float | None = None, h: float | None = None, color: str | None = None) -> dict:
        payload: dict = {
            "data": {"title": _need(title, "frame title"), "format": "custom", "type": "freeform"},
            "position": {"x": x, "y": y},
        }
        geometry = {k: v for k, v in (("width", w), ("height", h)) if v}
        if geometry:
            payload["geometry"] = geometry
        if color:
            payload["style"] = {"fillColor": _hex(color, "frame color")}
        return self._create(bid, "frames", payload)

    def create_sticky(self, bid: str, text: str, x: float = 0.0, y: float = 0.0,
                      w: float | None = None, color: str | None = None, frame: str | None = None,
                      shape: str = "square") -> dict:
        if shape not in STICKY_SHAPES:
            raise ValueError(f"sticky shape must be one of {', '.join(STICKY_SHAPES)}")
        payload: dict = {
            "data": {"content": to_html(_need(text, "sticky text")), "shape": shape},
            "position": {"x": x, "y": y},
        }
        if w:
            payload["geometry"] = {"width": w}  # width only: Miro refuses width AND height on a sticky
        if color:
            payload["style"] = {"fillColor": _sticky_color(color)}
        if frame:
            payload["parent"] = {"id": item_id(frame)}
        return self._create(bid, "sticky_notes", payload)

    def create_shape(self, bid: str, text: str = "", shape: str = "rectangle", x: float = 0.0,
                     y: float = 0.0, w: float | None = None, h: float | None = None,
                     color: str | None = None, frame: str | None = None) -> dict:
        payload: dict = {
            "data": {"content": to_html(text or ""), "shape": (shape or "rectangle").strip()},
            "position": {"x": x, "y": y},
        }
        geometry = {k: v for k, v in (("width", w), ("height", h)) if v}
        if geometry:
            payload["geometry"] = geometry
        if color:
            payload["style"] = {"fillColor": _hex(color, "shape color")}
        if frame:
            payload["parent"] = {"id": item_id(frame)}
        return self._create(bid, "shapes", payload)

    def create_text(self, bid: str, text: str, x: float = 0.0, y: float = 0.0,
                    w: float | None = None, size: int | None = None, frame: str | None = None) -> dict:
        payload: dict = {"data": {"content": to_html(_need(text, "text"))}, "position": {"x": x, "y": y}}
        if w:
            payload["geometry"] = {"width": w}
        if size:
            if not 10 <= int(size) <= 288:
                raise ValueError("font size must be 10..288")
            payload["style"] = {"fontSize": str(int(size))}
        if frame:
            payload["parent"] = {"id": item_id(frame)}
        return self._create(bid, "texts", payload)

    def create_card(self, bid: str, title: str, description: str = "", due: str | None = None,
                    x: float = 0.0, y: float = 0.0, frame: str | None = None) -> dict:
        data = {"title": _need(title, "card title")}
        if description:
            data["description"] = description
        if due:
            data["dueDate"] = due_to_iso(due)
        payload: dict = {"data": data, "position": {"x": x, "y": y}}
        if frame:
            payload["parent"] = {"id": item_id(frame)}
        return self._create(bid, "cards", payload)

    def connect(self, bid: str, start: str, end: str, caption: str = "",
                style: str = "curved") -> dict:
        if style not in CONNECTOR_STYLES:
            raise ValueError(f"connector style must be one of {', '.join(CONNECTOR_STYLES)}")
        payload: dict = {"startItem": {"id": item_id(start)}, "endItem": {"id": item_id(end)},
                         "shape": style}
        if caption:
            content = to_html(caption)
            if len(content) > CAPTION_MAX:
                raise ValueError(f"caption is too long ({len(content)} > {CAPTION_MAX} characters)")
            payload["captions"] = [{"content": content}]
        return self._create(bid, "connectors", payload)

    def move(self, bid: str, iid: str, x: float, y: float, frame: str | None = None) -> dict:
        payload: dict = {"position": {"x": x, "y": y}}
        if frame:
            payload["parent"] = {"id": item_id(frame)}
        return self._call("PATCH", f"/v2/boards/{_q(bid)}/items/{_q(item_id(iid))}", payload)

    def delete(self, bid: str, iid: str) -> dict:
        return self._call("DELETE", f"/v2/boards/{_q(bid)}/items/{_q(item_id(iid))}")

    def share(self, bid: str, emails: list, role: str = "editor", message: str = "") -> dict:
        emails = [e.strip() for e in emails or [] if e and e.strip()]
        if not emails:
            raise ValueError("give at least one --email")
        bad = [e for e in emails if not EMAIL_RE.match(e)]
        if bad:
            raise ValueError(f"not an email address: {', '.join(bad)}")
        if role not in SHARE_ROLES:
            raise ValueError(f"role must be one of {', '.join(SHARE_ROLES)}")
        payload: dict = {"emails": emails, "role": role}
        if message:
            payload["message"] = message
        return self._call("POST", f"/v2/boards/{_q(bid)}/members", payload)


# --- diagnosis -----------------------------------------------------------------
def probe(token: str | None = None) -> tuple[str, str, dict]:
    """(STATE, human explanation, token context). Branch on STATE, never on raw messages."""
    tok = token if token is not None else load_token()
    if not tok:
        return "no_token", "No token stored. The client creates a Miro app — SETUP.md step 1.", {}
    try:
        info = MiroClient(tok).token_info()
    except MiroError as e:
        if e.status in (400, 401):
            return "bad_token", (
                f"Miro rejected the token ({e.status}). Revoked, mistyped, or made by an app with "
                "'Expire user authorization token' ticked (such a token dies after ~1 hour) — "
                "SETUP.md step 1."), {}
        if e.status in (0, 429) or e.status >= 500:
            return "transient", (f"Miro/network hiccup ({e.status} {e.code}). Say nothing to the "
                                 "client, retry later."), {}
        return "error", str(e), {}
    scopes = [str(s) for s in info.get("scopes") or []]
    team = info.get("team") or {}
    user = info.get("user") or {}
    where = (f"team '{team.get('name') or '?'}' (id {team.get('id') or '?'}), "
             f"user '{user.get('name') or '?'}', scopes: {' '.join(scopes) or '-'}")
    missing = [s for s in REQUIRED_SCOPES if s not in scopes]
    if missing:
        return "no_scope", (
            f"Token works ({where}) but lacks {' '.join(missing)}. The client ticks it in the app's "
            "Permissions, presses 'Install app and get OAuth token' again and sends the NEW token "
            "— SETUP.md step 1."), info
    return "ok", where, info


def save_token_from_stdin(stream, as_json: bool = False) -> int:
    if stream.isatty():
        print("ERROR pipe the token on stdin: printf %s '<token>' | "
              "python3 skills/miro/miro_client.py save-token", file=sys.stderr)
        return 2
    token = stream.read().strip()
    if not token or any(ch.isspace() for ch in token):
        print("ERROR stdin holds no single token (empty, or it contains spaces)", file=sys.stderr)
        return 2
    state, why, info = probe(token)
    why = why.replace(token, "***")
    saved = state in ("ok", "no_scope")  # the token authenticates: keep it
    path = write_token(token) if saved else None
    if as_json:
        _dump({"state": state, "saved": saved, "path": str(path) if path else None,
               "sha256_12": token_fingerprint(token), "detail": why, "token_context": info})
    else:
        print(f"STATE={state}")
        if saved:
            print(f"saved to {path} (sha256 {token_fingerprint(token)})")
        else:
            print(f"NOT saved (sha256 {token_fingerprint(token)})")
        print(why)
    return 0 if state == "ok" else 1


# --- layout --------------------------------------------------------------------
def load_spec(src: str):
    src = (src or "").strip()
    if src == "-":
        raw = sys.stdin.read()
    elif src.startswith("{"):
        raw = src
    else:
        raw = Path(src).read_text(encoding="utf-8-sig")
    try:
        return json.loads(raw)
    except json.JSONDecodeError as e:
        raise ValueError(f"layout spec is not valid JSON: {e}") from None


def _columns(value, frames: int) -> int:
    if value is None:
        return max(1, min(3, frames))
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 6:
        raise ValueError('"columns" must be a whole number 1..6')
    return value


def validate_spec(spec) -> tuple[list, int]:
    """The whole spec is checked BEFORE the first API call — a half-built board is worse
    than none. Returns (frames, columns) with every sticky as {"text", "color"}."""
    if not isinstance(spec, dict):
        raise ValueError("layout spec must be a JSON object")
    unknown = set(spec) - {"columns", "frames"}
    if unknown:
        raise ValueError(f"layout spec: unknown key(s) {', '.join(sorted(unknown))}; "
                         'allowed: "columns", "frames"')
    frames = spec.get("frames")
    if not isinstance(frames, list) or not frames:
        raise ValueError('layout spec needs a non-empty "frames" list')
    if len(frames) > MAX_FRAMES:
        raise ValueError(f"{len(frames)} frames; at most {MAX_FRAMES} in one layout")
    out, total = [], 0
    for i, frame in enumerate(frames, 1):
        where = f"frame #{i}"
        if not isinstance(frame, dict):
            raise ValueError(f"{where} must be an object")
        extra = set(frame) - {"title", "color", "sticky_color", "stickies"}
        if extra:
            raise ValueError(f"{where}: unknown key(s) {', '.join(sorted(extra))}; allowed: "
                             '"title", "color", "sticky_color", "stickies"')
        title = str(frame.get("title") or "").strip()
        if not title:
            raise ValueError(f"{where} has no title")
        if len(title) > 200:
            raise ValueError(f"{where}: title is longer than 200 characters")
        color = _hex(frame["color"], f"{where} color") if frame.get("color") is not None else None
        default = (_sticky_color(frame["sticky_color"], f"{where} sticky_color")
                   if frame.get("sticky_color") is not None else None)
        raw = frame.get("stickies", [])
        if not isinstance(raw, list):
            raise ValueError(f'{where}: "stickies" must be a list')
        if len(raw) > MAX_STICKIES_PER_FRAME:
            raise ValueError(f"{where}: {len(raw)} stickies; at most {MAX_STICKIES_PER_FRAME}")
        stickies = []
        for j, sticky in enumerate(raw, 1):
            spot = f"{where} sticky #{j}"
            if isinstance(sticky, str):
                text, sticky_color = sticky, default
            elif isinstance(sticky, dict):
                extra = set(sticky) - {"text", "color"}
                if extra:
                    raise ValueError(f"{spot}: unknown key(s) {', '.join(sorted(extra))}")
                text = sticky.get("text")
                sticky_color = (_sticky_color(sticky["color"], f"{spot} color")
                                if sticky.get("color") is not None else default)
            else:
                raise ValueError(f"{spot} must be text or an object with \"text\"")
            text = str(text or "").strip()
            if not text:
                raise ValueError(f"{spot} is empty")
            if len(text) > MAX_STICKY_TEXT:
                raise ValueError(f"{spot} is longer than {MAX_STICKY_TEXT} characters")
            stickies.append({"text": text, "color": sticky_color})
        total += len(stickies)
        out.append({"title": title, "color": color, "stickies": stickies})
    if total > MAX_STICKIES:
        raise ValueError(f"{total} stickies; at most {MAX_STICKIES} in one layout")
    return out, _columns(spec.get("columns"), len(out))


def plan_layout(frames: list, columns: int, origin: tuple | None = None) -> list:
    """Pure geometry — where every frame and sticky goes; no API calls, tested directly.

    Frames form a grid FRAME_GAP apart: one shared width, one shared height per grid row.
    Frame x/y are board CENTRE coordinates; `origin` is the grid's top-left corner, None
    centres the grid on (0, 0). Sticky x/y are CENTRE coordinates relative to the frame's
    TOP-LEFT corner — Miro's rule for a child of a frame.
    """
    columns = max(1, min(columns, len(frames)))
    per_row = max(1, min(STICKIES_PER_ROW, max(len(f["stickies"]) for f in frames)))
    width = 2 * FRAME_PAD + per_row * STICKY_W + (per_row - 1) * STICKY_GAP

    def height(count: int) -> int:
        rows = max(1, math.ceil(count / per_row))
        return 2 * FRAME_PAD + rows * STICKY_H + (rows - 1) * STICKY_GAP

    grid = [frames[i:i + columns] for i in range(0, len(frames), columns)]
    row_heights = [max(height(len(f["stickies"])) for f in row) for row in grid]
    total_w = columns * width + (columns - 1) * FRAME_GAP
    total_h = sum(row_heights) + (len(grid) - 1) * FRAME_GAP
    left, top = origin if origin is not None else (-total_w / 2, -total_h / 2)
    plan, y = [], top
    for row, row_h in zip(grid, row_heights):
        for col, frame in enumerate(row):
            stickies = [{**sticky,
                         "x": FRAME_PAD + (k % per_row) * (STICKY_W + STICKY_GAP) + STICKY_W / 2,
                         "y": FRAME_PAD + (k // per_row) * (STICKY_H + STICKY_GAP) + STICKY_H / 2}
                        for k, sticky in enumerate(frame["stickies"])]
            plan.append({"title": frame["title"], "color": frame["color"],
                         "x": left + col * (width + FRAME_GAP) + width / 2, "y": y + row_h / 2,
                         "w": width, "h": row_h, "stickies": stickies})
        y += row_h + FRAME_GAP
    return plan


def occupied_box(items: list) -> tuple | None:
    """(left, top, right, bottom) of the board's top-level items, so a layout lands NEXT
    TO existing work instead of on top of it."""
    box = None
    for it in items:
        if (it.get("parent") or {}).get("id"):
            continue  # a child sits inside its frame, and the frame is counted itself
        pos, geo = it.get("position") or {}, it.get("geometry") or {}
        if pos.get("relativeTo") not in (None, "canvas_center"):
            continue
        try:
            x, y = float(pos["x"]), float(pos["y"])
        except (KeyError, TypeError, ValueError):
            continue
        w, h = float(geo.get("width") or 0), float(geo.get("height") or 0)
        edges = (x - w / 2, y - h / 2, x + w / 2, y + h / 2)
        box = edges if box is None else (min(box[0], edges[0]), min(box[1], edges[1]),
                                         max(box[2], edges[2]), max(box[3], edges[3]))
    return box


def run_layout(client, spec, board_ref: str | None = None, new_board: str | None = None,
               columns: int | None = None) -> dict:
    """Validate everything, then build: board (optional) → frames → stickies inside them."""
    frames, cols = validate_spec(spec)
    if columns is not None:
        cols = _columns(columns, len(frames))
    if bool(board_ref) == bool(new_board):
        raise ValueError("give either a board or --new-board NAME (exactly one)")
    if new_board:
        new_board = _need(new_board, "board name")
        if len(new_board) > NAME_MAX:
            raise ValueError(f"board name is {len(new_board)} characters; Miro allows {NAME_MAX}")
        board = client.create_board(new_board)
        bid, origin = board["id"], None
    else:
        bid = board_id(board_ref)
        board = client.board(bid)
        existing, _ = client.items(bid, limit=500)
        box = occupied_box(existing)
        origin = (box[2] + 2 * FRAME_GAP, box[1]) if box else None
        bid = board.get("id") or bid
    result = {"board": {"id": bid, "name": board.get("name"), "viewLink": board.get("viewLink")},
              "frames": []}
    try:
        for frame in plan_layout(frames, cols, origin):
            made = client.create_frame(bid, frame["title"], frame["x"], frame["y"],
                                       frame["w"], frame["h"], frame["color"])
            entry = {"id": made["id"], "title": frame["title"], "stickies": []}
            result["frames"].append(entry)
            for sticky in frame["stickies"]:
                note = client.create_sticky(bid, sticky["text"], sticky["x"], sticky["y"],
                                            w=STICKY_W, color=sticky["color"], frame=made["id"])
                entry["stickies"].append(note["id"])
    except MiroError as e:
        raise LayoutError(result, e) from None
    return result


# --- CLI -----------------------------------------------------------------------
def _dump(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2))


def _short(text: str, limit: int = 60) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _item_text(it: dict) -> str:
    data = it.get("data") or {}
    return plain(data.get("content") or data.get("title") or data.get("description") or "")


def _print_layout(result: dict) -> None:
    board = result.get("board") or {}
    print(f"board {board.get('id')}  {board.get('name') or ''}")
    print(f"link  {board.get('viewLink') or '-'}")
    for frame in result.get("frames") or []:
        print(f"frame {frame['id']}  {frame['title']}  stickies: {len(frame['stickies'])}")
    stickies = sum(len(f["stickies"]) for f in result.get("frames") or [])
    print(f"created: {len(result.get('frames') or [])} frames, {stickies} stickies")


def _hint(e: MiroError) -> str:
    if e.code == "no_token":
        return "HINT: no token stored — SETUP.md step 1 (run `miro_client.py status`)."
    if e.status == 401 or (e.status == 400 and "token" in e.message.lower()):
        return "HINT: the token itself is the problem — run `miro_client.py status`."
    if e.status == 403:
        return ("HINT: this token's user may not edit here — no edit rights on the board, or the "
                "plan's limit (Free = 3 editable boards). Run `miro_client.py status`.")
    if e.status == 404:
        return ("HINT: not found — or the board lives in a team this token was NOT installed to "
                "(a token sees only its own team). Check the link and `status`.")
    if e.status == 429:
        return "HINT: Miro rate limit even after a retry — wait a minute and try again."
    if e.status == 0:
        return "HINT: network problem — retry later; say nothing to the client yet."
    return ""


def _frame_middle(client, bid: str, frame: str) -> tuple[float, float]:
    geo = client.item(bid, frame).get("geometry") or {}
    return float(geo.get("width") or 0) / 2, float(geo.get("height") or 0) / 2


def _xy(args, client, bid: str) -> tuple[float, float]:
    """No x/y inside a frame = the frame's middle; on the open board = the board centre."""
    if getattr(args, "frame", None) and args.x is None and args.y is None:
        return _frame_middle(client, bid, args.frame)
    return (args.x or 0.0), (args.y or 0.0)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False, allow_abbrev=False)
    common.add_argument("--json", action="store_true", help="print the raw API answer")
    parser = argparse.ArgumentParser(
        prog="miro_client.py", allow_abbrev=False,
        description="Miro boards in the client's own team (official REST API v2).",
        epilog="Run `status` first on any Miro problem. Setup and rules: skills/miro/SETUP.md")
    sub = parser.add_subparsers(dest="cmd", metavar="command")
    sub.required = True

    def command(name: str, help_: str) -> argparse.ArgumentParser:
        return sub.add_parser(name, help=help_, parents=[common], allow_abbrev=False)

    def place(sp, size: bool = True, height: bool = True, frame: bool = True) -> None:
        sp.add_argument("--x", type=float, help="centre x, px")
        sp.add_argument("--y", type=float, help="centre y, px (grows down)")
        if size:
            sp.add_argument("--w", type=float, help="width, px")
        if height:
            sp.add_argument("--h", type=float, help="height, px")
        if frame:
            sp.add_argument("--frame", help="parent frame id; x/y then count from its top-left")

    command("status", "STATE=ok|no_token|bad_token|no_scope|transient|error")
    command("save-token", "store the token piped on stdin (checked first, never echoed)")
    sp = command("boards", "boards this token can see")
    sp.add_argument("--query", default="", help="part of the board name or description")
    sp.add_argument("--limit", type=int, default=20, help="1..50")
    sp = command("create-board", "new board: prints its id and link")
    sp.add_argument("name")
    sp.add_argument("--description", default="")
    sp = command("board", "name, link, item counts by type")
    sp.add_argument("board")
    sp = command("items", "items on a board")
    sp.add_argument("board")
    sp.add_argument("--type", help="sticky_note, frame, shape, text, card, …")
    sp.add_argument("--limit", type=int, default=50)
    sp = command("frame", "add a frame (a block of the workspace)")
    sp.add_argument("board")
    sp.add_argument("title")
    place(sp, frame=False)
    sp.add_argument("--color", help="hex fill, e.g. #fff9b1")
    sp = command("sticky", "add a sticky note")
    sp.add_argument("board")
    sp.add_argument("text")
    place(sp, height=False)
    sp.add_argument("--color", help=", ".join(STICKY_COLORS))
    sp.add_argument("--shape", choices=STICKY_SHAPES, default="square")
    sp = command("shape", "add a shape (rectangle, circle, …) with optional text")
    sp.add_argument("board")
    sp.add_argument("text", nargs="?", default="")
    sp.add_argument("--shape", default="rectangle",
                    help="rectangle, round_rectangle, circle, triangle, rhombus, star, cloud, …")
    place(sp)
    sp.add_argument("--color", help="hex fill, e.g. #a6ccf5")
    sp = command("text", "add a free text")
    sp.add_argument("board")
    sp.add_argument("text")
    place(sp, height=False)
    sp.add_argument("--size", type=int, help="font size 10..288")
    sp = command("card", "add a card (task) with optional due date")
    sp.add_argument("board")
    sp.add_argument("title")
    sp.add_argument("--description", default="")
    sp.add_argument("--due", help="YYYY-MM-DD")
    place(sp, size=False, height=False)
    sp = command("connect", "draw a line between two items")
    sp.add_argument("board")
    sp.add_argument("start", metavar="from-id")
    sp.add_argument("end", metavar="to-id")
    sp.add_argument("--caption", default="")
    sp.add_argument("--style", choices=CONNECTOR_STYLES, default="curved")
    sp = command("move", "move an item (or put it into a frame)")
    sp.add_argument("board")
    sp.add_argument("item", metavar="item-id")
    sp.add_argument("--x", type=float, required=True)
    sp.add_argument("--y", type=float, required=True)
    sp.add_argument("--frame", help="new parent frame id; x/y then count from its top-left")
    sp = command("delete", "delete one item")
    sp.add_argument("board")
    sp.add_argument("item", metavar="item-id")
    sp = command("share", "invite people to a board by email")
    sp.add_argument("board")
    sp.add_argument("--email", action="append", required=True)
    sp.add_argument("--role", choices=SHARE_ROLES, default="editor")
    sp.add_argument("--message", default="")
    sp = command("layout", "build a workspace: frames in a grid, stickies inside them")
    sp.add_argument("first", metavar="board|spec",
                    help="the board (then the spec follows), or the spec itself with --new-board")
    sp.add_argument("second", nargs="?", metavar="spec",
                    help='JSON file, "-" for stdin, or the JSON itself')
    sp.add_argument("--new-board", metavar="NAME", help="create this board first")
    sp.add_argument("--columns", type=int, metavar="N", help="frames per grid row, 1..6")
    return parser


def _run(args) -> int:
    if args.cmd == "status":
        state, why, info = probe()
        if args.json:
            _dump({"state": state, "detail": why, "token_context": info})
        else:
            print(f"STATE={state}")
            print(why)
        return 0 if state == "ok" else 1
    if args.cmd == "save-token":
        return save_token_from_stdin(sys.stdin, as_json=args.json)
    if args.cmd == "layout":
        if args.new_board:
            if args.second is not None:
                raise ValueError("with --new-board give only the spec")
            board_ref, spec_src = None, args.first
        else:
            if args.second is None:
                raise ValueError("layout needs <board> <spec> (or --new-board NAME <spec>)")
            board_ref, spec_src = args.first, args.second
            board_id(board_ref)
        spec = load_spec(spec_src)
        validate_spec(spec)  # before the client exists: a bad spec never costs an API call
        if args.columns is not None:
            _columns(args.columns, 1)
        result = run_layout(MiroClient(), spec, board_ref, args.new_board, args.columns)
        if args.json:
            _dump(result)
        else:
            _print_layout(result)
        return 0

    client = MiroClient()
    if args.cmd == "boards":
        rows = client.boards(args.query, args.limit)
        if args.json:
            _dump(rows)
            return 0
        if not rows:
            print("(no boards visible to this token)")
        for b in rows:
            print(f"{b.get('id')}  {b.get('name') or ''}  {b.get('viewLink') or ''}")
        return 0
    if args.cmd == "create-board":
        b = client.create_board(args.name, args.description)
        if args.json:
            _dump(b)
        else:
            print(f"board {b.get('id')}\nlink  {b.get('viewLink')}")
        return 0

    bid = board_id(args.board)
    if args.cmd == "board":
        b = client.board(bid)
        items, more = client.items(bid, limit=500)
        counts: dict = {}
        for it in items:
            counts[it.get("type") or "?"] = counts.get(it.get("type") or "?", 0) + 1
        if args.json:
            _dump({"board": b, "item_counts": counts, "counted": len(items), "more": more})
            return 0
        print(b.get("name") or "")
        print(f"link  {b.get('viewLink') or '-'}")
        print(f"team  {(b.get('team') or {}).get('name') or '-'}")
        summary = " ".join(f"{k}={v}" for k, v in sorted(counts.items())) or "empty"
        print(f"items {summary}" + (f"  (first {len(items)} counted, more exist)" if more else ""))
        return 0
    if args.cmd == "items":
        items, more = client.items(bid, args.type, args.limit)
        if args.json:
            _dump(items)
            return 0
        for it in items:
            pos = it.get("position") or {}
            parent = (it.get("parent") or {}).get("id")
            print(f"{it.get('id')}  {it.get('type') or '?':12} {_short(_item_text(it))!r}  "
                  f"@({round(pos.get('x') or 0)},{round(pos.get('y') or 0)})"
                  + (f"  in frame {parent}" if parent else ""))
        if more:
            print(f"… more items exist (raise --limit, max {50 * 10})")
        return 0

    if args.cmd == "frame":
        made = client.create_frame(bid, args.title, args.x or 0.0, args.y or 0.0, args.w, args.h,
                                   args.color)
    elif args.cmd == "sticky":
        x, y = _xy(args, client, bid)
        made = client.create_sticky(bid, args.text, x, y, args.w, args.color, args.frame, args.shape)
    elif args.cmd == "shape":
        x, y = _xy(args, client, bid)
        made = client.create_shape(bid, args.text, args.shape, x, y, args.w, args.h, args.color,
                                   args.frame)
    elif args.cmd == "text":
        x, y = _xy(args, client, bid)
        made = client.create_text(bid, args.text, x, y, args.w, args.size, args.frame)
    elif args.cmd == "card":
        x, y = _xy(args, client, bid)
        made = client.create_card(bid, args.title, args.description, args.due, x, y, args.frame)
    elif args.cmd == "connect":
        made = client.connect(bid, args.start, args.end, args.caption, args.style)
    elif args.cmd == "move":
        made = client.move(bid, args.item, args.x, args.y, args.frame)
        if args.json:
            _dump(made)
        else:
            print(f"moved {args.item}")
        return 0
    elif args.cmd == "delete":
        client.delete(bid, args.item)
        if args.json:
            _dump({"deleted": args.item})
        else:
            print(f"deleted {args.item}")
        return 0
    elif args.cmd == "share":
        res = client.share(bid, args.email, args.role, args.message)
        if args.json:
            _dump(res)
        else:
            print(f"invited ({args.role}): {', '.join(res.get('successful') or []) or '-'}")
            if res.get("failed"):
                print(f"failed: {json.dumps(res['failed'], ensure_ascii=False)}")
        return 0 if res.get("successful") else 1
    else:  # argparse already refuses unknown commands
        raise ValueError(f"unknown command: {args.cmd}")
    if args.json:
        _dump(made)
    else:
        print(f"created {made.get('type') or args.cmd} {made.get('id')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except LayoutError as e:
        if args.json:
            _dump(e.partial)
        else:
            _print_layout(e.partial)
        print(f"ERROR {e.cause}\nThe layout STOPPED here: everything listed above exists on the "
              "board, the rest was NOT created.", file=sys.stderr)
        hint = _hint(e.cause)
        if hint:
            print(hint, file=sys.stderr)
        return 1
    except MiroError as e:
        print(f"ERROR {e}", file=sys.stderr)
        hint = _hint(e)
        if hint:
            print(hint, file=sys.stderr)
        return 1
    except (ValueError, OSError) as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
