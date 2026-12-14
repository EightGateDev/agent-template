#!/usr/bin/env python3
"""
Notion API client — read and write the client's own Notion workspace.

Auth is an **internal connection token**: static, does not expire, created by the
client in their own workspace (see SETUP.md). That is the whole reason we do not
use a Personal Access Token here — a PAT expires (7d…1y) and would hand us the
same monthly re-authorization treadmill WHOOP already costs us.

Commands (see `status` FIRST on any Notion problem — it prints STATE=):
  status                          → STATE= line + what the token can actually see
  search <query> [--type page|data_source] [--limit N]
  read <page-url-or-id>           → the page as markdown
  append <page-url-or-id> <text>  → add paragraphs to the end of a page
  create <parent-url-or-id> <title> [--text BODY]
  db <db-url-or-id>               → data sources + their properties (schema)
  rows <ds-id> [--limit N] [--json]
  add-row <ds-id> --props '<json>'
  comment <page-url-or-id> <text>

Token: $NOTION_TOKEN, else ~/.config/notion/credentials.json {"token": "ntn_..."}.
"""
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.notion.com/v1"
# Pinned deliberately. Notion versions its API by date and OLD versions keep working;
# an unpinned client silently changes shape under us on their release day.
NOTION_VERSION = os.environ.get("NOTION_VERSION", "2026-03-11")
CONF_DIR = Path.home() / ".config" / "notion"
CREDS_FILE = CONF_DIR / "credentials.json"

UUID_RE = re.compile(r"([0-9a-f]{32}|[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)


class NotionError(RuntimeError):
    """Carries the HTTP status so callers can branch on it instead of on message text."""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.message = message


def load_token() -> str:
    tok = os.environ.get("NOTION_TOKEN", "").strip()
    if tok:
        return tok
    if CREDS_FILE.exists():
        try:
            return (json.loads(CREDS_FILE.read_text()).get("token") or "").strip()
        except Exception:
            return ""
    return ""


def extract_id(ref: str) -> str:
    """Accept a Notion URL, a bare UUID, or a dashed UUID — return the dashed UUID.

    The client will paste a URL every single time; asking a human for a bare UUID is
    how this skill would end up unused.
    """
    ref = (ref or "").strip()
    if not ref:
        raise ValueError("empty page/database reference")
    # A URL may carry two ids: ?v=<view> after the page id. Take the LAST id in the
    # path, before the query string — that is the page/database itself.
    path = ref.split("?", 1)[0]
    found = UUID_RE.findall(path)
    if not found:
        raise ValueError(f"no Notion id found in: {ref}")
    raw = found[-1].replace("-", "").lower()
    return f"{raw[0:8]}-{raw[8:12]}-{raw[12:16]}-{raw[16:20]}-{raw[20:32]}"


def _request(method: str, path: str, token: str, payload: dict | None = None,
             params: dict | None = None, timeout: int = 30) -> dict:
    url = f"{API}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode()
            return json.loads(body) if body else {}
    except urllib.error.HTTPError as e:
        raw = e.read().decode(errors="replace")
        try:
            err = json.loads(raw)
            code = err.get("code", "")
            message = err.get("message", raw)
        except Exception:
            code, message = "", raw[:400]
        raise NotionError(e.code, code, message) from None
    except urllib.error.URLError as e:
        raise NotionError(0, "network", str(e.reason)) from None


class NotionClient:
    def __init__(self, token: str | None = None):
        self.token = token or load_token()
        if not self.token:
            raise NotionError(0, "no_token",
                              "No Notion token. See skills/notion/SETUP.md")

    def _get(self, path, params=None):
        return _request("GET", path, self.token, params=params)

    def _post(self, path, payload):
        return _request("POST", path, self.token, payload=payload)

    def _patch(self, path, payload):
        return _request("PATCH", path, self.token, payload=payload)

    # --- diagnosis -------------------------------------------------------
    def me(self) -> dict:
        return self._get("/users/me")

    def search(self, query: str = "", obj_type: str | None = None, limit: int = 20) -> list:
        payload: dict = {"page_size": min(limit, 100)}
        if query:
            payload["query"] = query
        if obj_type:
            # 2026-03-11 search returns pages and data_sources; databases are NOT
            # returned directly — a database is reached through its data source.
            payload["filter"] = {"property": "object", "value": obj_type}
        return self._post("/search", payload).get("results", [])

    # --- pages -----------------------------------------------------------
    def page_markdown(self, page_id: str) -> dict:
        return self._get(f"/pages/{page_id}/markdown")

    def create_page(self, parent_id: str, title: str, text: str = "") -> dict:
        payload: dict = {
            "parent": {"page_id": parent_id},
            "properties": {"title": [{"text": {"content": title}}]},
        }
        if text:
            payload["children"] = _paragraphs(text)
        return self._post("/pages", payload)

    def append(self, block_id: str, text: str) -> dict:
        return self._patch(f"/blocks/{block_id}/children", {"children": _paragraphs(text)})

    def comment(self, page_id: str, text: str) -> dict:
        return self._post("/comments", {
            "parent": {"page_id": page_id},
            "rich_text": [{"text": {"content": text[:2000]}}],
        })

    # --- databases -------------------------------------------------------
    def database(self, database_id: str) -> dict:
        """Database object — carries the data_sources[] we need for querying."""
        return self._get(f"/databases/{database_id}")

    def data_source(self, data_source_id: str) -> dict:
        return self._get(f"/data_sources/{data_source_id}")

    def query(self, data_source_id: str, filter_: dict | None = None,
              sorts: list | None = None, limit: int = 25) -> list:
        payload: dict = {"page_size": min(limit, 100)}
        if filter_:
            payload["filter"] = filter_
        if sorts:
            payload["sorts"] = sorts
        return self._post(f"/data_sources/{data_source_id}/query", payload).get("results", [])

    def add_row(self, data_source_id: str, properties: dict) -> dict:
        return self._post("/pages", {
            "parent": {"data_source_id": data_source_id},
            "properties": properties,
        })


def _paragraphs(text: str) -> list:
    """Split text into paragraph blocks, respecting Notion's 2000-char rich-text cap."""
    blocks = []
    for chunk in (text or "").split("\n"):
        for i in range(0, max(len(chunk), 1), 2000):
            blocks.append({
                "object": "block", "type": "paragraph",
                "paragraph": {"rich_text": [{"text": {"content": chunk[i:i + 2000]}}]},
            })
    return blocks[:100]  # API caps a block array at 100 elements per request


def probe() -> tuple[str, str]:
    """Return (STATE, human explanation).

    Branch on the STATE, never on the raw API message — Notion answers "page not
    shared with this connection" with the same 404 `object_not_found` it uses for
    a genuinely missing page, and that ambiguity is the #1 way this skill looks
    broken when it is merely unshared.
    """
    if not load_token():
        return "no_token", "No token stored. Client must create an internal connection — SETUP.md step 1."
    try:
        c = NotionClient()
        me = c.me()
    except NotionError as e:
        if e.status == 401:
            return "bad_token", "Notion rejected the token (401). It was revoked or mistyped — SETUP.md step 1."
        if e.status in (0, 429, 500, 502, 503, 529):
            return "transient", f"Notion/network hiccup ({e.code}). Say nothing to the client, retry later."
        return "error", str(e)
    name = me.get("name") or me.get("bot", {}).get("owner", {}).get("type", "bot")
    try:
        shared = c.search(limit=5)
    except NotionError as e:
        return "error", f"token ok as '{name}' but search failed: {e}"
    if not shared:
        return "no_access", (
            f"Token valid (connection '{name}') but it can see NOTHING. The client created the "
            "connection and stopped there — they still have to share pages with it: "
            "page ••• → Connections → add it. SETUP.md step 2.")
    return "ok", f"connection '{name}', {len(shared)}+ shared item(s) visible"


# --- CLI -----------------------------------------------------------------
def _title_of(obj: dict) -> str:
    props = obj.get("properties") or {}
    for v in props.values():
        if v.get("type") == "title":
            return "".join(t.get("plain_text", "") for t in v.get("title", [])) or "(untitled)"
    t = obj.get("title") or []
    if isinstance(t, list):
        return "".join(x.get("plain_text", "") for x in t) or "(untitled)"
    return "(untitled)"


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, args = argv[0], argv[1:]

    def opt(name, default=None):
        return args[args.index(name) + 1] if name in args else default

    if cmd == "status":
        state, why = probe()
        print(f"STATE={state}")
        print(why)
        return 0 if state == "ok" else 1

    try:
        c = NotionClient()
        if cmd == "search":
            q = args[0] if args and not args[0].startswith("--") else ""
            for r in c.search(q, opt("--type"), int(opt("--limit", 20))):
                print(f"{r.get('object'):12} {r.get('id')}  {_title_of(r)}")
        elif cmd == "read":
            res = c.page_markdown(extract_id(args[0]))
            print(res.get("markdown", ""))
            if res.get("truncated"):
                print("\n[truncated — page exceeds ~20000 blocks]", file=sys.stderr)
        elif cmd == "append":
            c.append(extract_id(args[0]), " ".join(args[1:]))
            print("appended")
        elif cmd == "create":
            p = c.create_page(extract_id(args[0]), args[1], opt("--text", ""))
            print(p.get("url") or p.get("id"))
        elif cmd == "db":
            db = c.database(extract_id(args[0]))
            print(f"database: {_title_of(db)}")
            for ds in db.get("data_sources", []):
                print(f"  data_source {ds['id']}  {ds.get('name', '')}")
                schema = c.data_source(ds["id"]).get("properties", {})
                for pname, pdef in schema.items():
                    print(f"    - {pname} ({pdef.get('type')})")
        elif cmd == "rows":
            rows = c.query(extract_id(args[0]), limit=int(opt("--limit", 25)))
            if "--json" in args:
                print(json.dumps(rows, ensure_ascii=False, indent=2))
            else:
                for r in rows:
                    print(f"{r.get('id')}  {_title_of(r)}")
        elif cmd == "add-row":
            page = c.add_row(extract_id(args[0]), json.loads(opt("--props", "{}")))
            print(page.get("url") or page.get("id"))
        elif cmd == "comment":
            c.comment(extract_id(args[0]), " ".join(args[1:]))
            print("commented")
        else:
            print(f"unknown command: {cmd}\n{__doc__}", file=sys.stderr)
            return 2
    except NotionError as e:
        # A 404 here is far more often "not shared" than "does not exist".
        if e.status == 404:
            print(f"ERROR {e}\nHINT: the connection probably has no access to this page — "
                  f"page ••• → Connections → add it. Run `notion_client.py status` first.",
                  file=sys.stderr)
        else:
            print(f"ERROR {e}", file=sys.stderr)
        return 1
    except (ValueError, IndexError) as e:
        print(f"ERROR {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
