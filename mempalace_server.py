#!/usr/bin/env python3
"""
Local MemPalace HTTP server — provides /ingest and /query endpoints
backed by the agent's existing SQLite messages database.

No external dependencies — stdlib only (http.server + sqlite3).

/ingest  POST  {"chat_id","user_id","username","direction","text","ts",...}
         → stores message (deduplicates by chat_id+ts+text)
         → returns {"ok": true}

/query   POST  {"chat_id": "...", "query": "search terms"}
         → full-text search over all messages for this chat
         → returns {"context": "formatted relevant messages"}

Run: python3 mempalace_server.py
Env: MEMPALACE_PORT (default 7766), MEMPALACE_DB (default ~/.claude/channels/telegram/messages.db)
"""

import json
import logging
import os
import re
import sqlite3
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PORT = int(os.environ.get("MEMPALACE_PORT", 7766))
DB_PATH = Path(
    os.environ.get(
        "MEMPALACE_DB",
        Path.home() / ".claude" / "channels" / "telegram" / "messages.db"
    )
)
MAX_RESULTS = 20  # max messages returned per query

# ── Full-text index ───────────────────────────────────────────────────────────
# Search runs on FTS5, not `LIKE '%word%'`: LIKE scans the whole table on every
# query and cannot rank, so the 20 rows it returned were the 20 most RECENT
# matches, not the most relevant ones.
#
# The index lives in its OWN file. DB_PATH defaults to the Telegram plugin's
# messages.db — the bun poller writes to it continuously, and adding virtual
# tables or triggers there would put us in the middle of somebody else's
# transactions. Here messages.db is opened read-only and the index is a derived
# artifact: delete the file and it rebuilds on the next query.
INDEX_PATH = Path(
    os.environ.get("MEMPALACE_INDEX", str(DB_PATH.parent / "mempalace-index.sqlite3"))
)
SYNC_BATCH = 5000  # rows pulled into the index per query — bounds a cold start
MAX_TERMS = 10     # query words used; more than this is noise, not precision

logging.basicConfig(level=logging.WARNING, format="[mempalace] %(message)s")
log = logging.getLogger("mempalace")


def build_match(query_text: str) -> str:
    """Turn free text into an FTS5 MATCH expression, prefix-matching long words.

    Ukrainian inflects heavily: a search for "квартира" must still find "квартирі".
    FTS5 has no stemmer, and a prefix term built from the WHOLE word does not help —
    "квартира"* never matches "квартирі", because they only share "квартир". So the
    ending is trimmed before the star: 1 character off a 4-6 letter word, 2 off
    anything longer. That is a crude stand-in for morphology; it widens recall
    ("оплат*" also catches "оплачено") and cannot cross a consonant mutation
    ("книга" → "книзі"). Words of 3 characters or fewer stay exact — a 2-letter
    prefix matches most of the chat.

    Every term is quoted: a bare OR / AND / NOT / NEAR is FTS5 syntax, not a word.
    """
    words = [w for w in re.findall(r"\w+", query_text, re.UNICODE) if len(w) > 2]
    if not words:
        return ""
    terms = []
    for word in words[:MAX_TERMS]:
        if len(word) <= 3:
            terms.append(f'"{word}"')
        else:
            stem = word[: -2] if len(word) > 6 else word[: -1]
            terms.append(f'"{stem}"*')
    return " OR ".join(terms)


_INDEX_CACHE: dict = {}  # path -> live connection


def index_db() -> sqlite3.Connection:
    """The index connection, opened once per process.

    This is a long-lived server, and reopening per query is not free: measured on a
    14k-row database, `CREATE VIRTUAL TABLE IF NOT EXISTS` plus two connection opens
    cost ~20 ms against a ~6 ms search, and the gap widened to ~150 ms at 100k rows —
    the wrapper was slower than the LIKE scan it replaced while the query itself was
    13x faster. Keyed by path so tests can point INDEX_PATH somewhere else.
    """
    cached = _INDEX_CACHE.get(str(INDEX_PATH))
    if cached is not None:
        return cached

    conn = sqlite3.connect(str(INDEX_PATH), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        CREATE VIRTUAL TABLE IF NOT EXISTS msg_fts USING fts5(
            chat_id UNINDEXED,
            direction UNINDEXED,
            username UNINDEXED,
            ts UNINDEXED,
            text,
            tokenize='unicode61 remove_diacritics 2'
        );
        CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
        """
    )
    conn.commit()
    _INDEX_CACHE[str(INDEX_PATH)] = conn
    return conn


def sync_index(conn: sqlite3.Connection) -> None:
    """Pull rows added to messages.db since the last sync into the index.

    Keyed on rowid, not ts: two messages can share a millisecond, and a ts cursor
    would silently skip the second one.

    A recreated messages.db has to be detected, or the index keeps serving rows that
    no longer exist. max(rowid) alone does not detect it — a fresh database with as
    many rows as before looks like no change at all. The signature is the oldest
    surviving row (its rowid and ts); when that changes, the history was replaced and
    the index is rebuilt from scratch.
    """
    try:
        src = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True, timeout=2.0)
        src.row_factory = sqlite3.Row
    except sqlite3.Error:
        return
    try:
        row = conn.execute("SELECT value FROM meta WHERE key='last_rowid'").fetchone()
        last_rowid = int(row["value"]) if row else 0

        oldest = src.execute(
            "SELECT rowid AS row_id, ts FROM messages ORDER BY rowid LIMIT 1"
        ).fetchone()
        signature = f"{oldest['row_id']}:{oldest['ts']}" if oldest else "empty"
        known = conn.execute("SELECT value FROM meta WHERE key='source'").fetchone()
        if known is None or known["value"] != signature:
            conn.execute("DELETE FROM msg_fts")
            conn.execute(
                "INSERT INTO meta (key, value) VALUES ('source', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (signature,),
            )
            last_rowid = 0

        top = src.execute("SELECT COALESCE(MAX(rowid), 0) AS m FROM messages").fetchone()
        if top["m"] < last_rowid:
            conn.execute("DELETE FROM msg_fts")
            last_rowid = 0

        # `AS row_id` is load-bearing: when the table declares `id INTEGER PRIMARY KEY`,
        # rowid is an alias for it and sqlite3.Row names the column `id`, so `r["rowid"]`
        # raises IndexError. The alias makes the name independent of the source schema.
        rows = src.execute(
            "SELECT rowid AS row_id, chat_id, direction, username, text, ts FROM messages "
            "WHERE rowid > ? ORDER BY rowid LIMIT ?",
            (last_rowid, SYNC_BATCH),
        ).fetchall()
        if not rows:
            conn.commit()  # a rebuild may have run above — don't roll it back
            return

        conn.executemany(
            "INSERT INTO msg_fts (chat_id, direction, username, ts, text) "
            "VALUES (?,?,?,?,?)",
            [
                (str(r["chat_id"]), r["direction"], r["username"], r["ts"], r["text"])
                for r in rows
                if r["text"]
            ],
        )
        conn.execute(
            "INSERT INTO meta (key, value) VALUES ('last_rowid', ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (str(rows[-1]["row_id"]),),
        )
        conn.commit()
    except sqlite3.Error as error:
        log.warning("index sync failed: %s", error)
    finally:
        src.close()


def fts_search(chat_id: str, query_text: str) -> list:
    """Ranked matches for this chat, or [] if FTS is unusable — caller falls back."""
    match = build_match(query_text)
    if not match:
        return []
    try:
        conn = index_db()
    except sqlite3.Error as error:
        log.warning("index unavailable: %s", error)
        return []
    try:
        sync_index(conn)
        return conn.execute(
            "SELECT direction, username, text, ts FROM msg_fts "
            "WHERE msg_fts MATCH ? AND chat_id = ? ORDER BY rank LIMIT ?",
            (match, chat_id, MAX_RESULTS),
        ).fetchall()
    except sqlite3.Error as error:
        # Drop the cached connection: a failure here can mean the index file was
        # replaced or corrupted underneath us, and reusing that handle would keep
        # failing forever. The next call reopens and, if needed, rebuilds.
        log.warning("fts query failed: %s", error)
        _INDEX_CACHE.pop(str(INDEX_PATH), None)
        try:
            conn.close()
        except sqlite3.Error:
            pass
        return []


def get_db() -> sqlite3.Connection:
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            chat_id    TEXT    NOT NULL,
            user_id    TEXT,
            username   TEXT,
            direction  TEXT    DEFAULT 'in',
            text       TEXT,
            ts         INTEGER NOT NULL,
            message_id INTEGER
        )
    """)
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_mp_chat_ts ON messages(chat_id, ts DESC)"
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_mp_text ON messages(text)"
    )
    conn.commit()
    return conn


def ingest(record: dict) -> dict:
    """Store a message. Skip if already stored (dedup by chat+ts+text)."""
    chat_id   = str(record.get("chat_id", ""))
    user_id   = str(record.get("user_id", ""))
    username  = str(record.get("username", ""))
    direction = str(record.get("direction", "in"))
    text      = str(record.get("text", ""))[:4000]
    ts        = int(record.get("ts", 0))
    msg_id    = record.get("message_id")

    if not chat_id or not text or text == "[non-text]":
        return {"ok": True, "skipped": True}

    conn = get_db()
    try:
        # Dedup: same chat + ts + text already present → skip
        existing = conn.execute(
            "SELECT id FROM messages WHERE chat_id=? AND ts=? AND text=? LIMIT 1",
            (chat_id, ts, text)
        ).fetchone()
        if not existing:
            conn.execute(
                "INSERT INTO messages (chat_id,user_id,username,direction,text,ts,message_id)"
                " VALUES (?,?,?,?,?,?,?)",
                (chat_id, user_id, username, direction, text, ts, msg_id)
            )
            conn.commit()
        return {"ok": True}
    finally:
        conn.close()


def query(chat_id: str, query_text: str) -> dict:
    """
    Search messages for this chat matching the query.
    Uses SQLite LIKE for keyword matching across all history.
    Returns a formatted context string.
    """
    if not chat_id:
        return {"context": ""}

    # Ranked full-text search first. LIKE stays as the fallback for the case where
    # the index cannot be built (read-only home, corrupt file, ancient schema) —
    # degraded search beats no search.
    rows = fts_search(chat_id, query_text) if query_text.strip() else []
    matched = bool(rows)

    conn = get_db()
    try:
        if not rows and query_text.strip():
            words = [w.strip() for w in query_text.split() if len(w.strip()) > 2]
            if words:
                like_clauses = " OR ".join("text LIKE ?" for _ in words)
                params = [f"%{w}%" for w in words] + [chat_id, MAX_RESULTS]
                rows = conn.execute(
                    f"SELECT direction, username, text, ts FROM messages"
                    f" WHERE ({like_clauses}) AND chat_id=?"
                    f" ORDER BY ts DESC LIMIT ?",
                    params
                ).fetchall()
                matched = bool(rows)

        # Nothing matched — hand back the recent thread instead, but SAY SO. Labelling
        # this as "Relevant history" (as it used to) tells the agent its search
        # succeeded when it found nothing, which is how a stale fact gets quoted back
        # to the owner as if it were the answer.
        if not rows:
            rows = conn.execute(
                "SELECT direction, username, text, ts FROM messages"
                " WHERE chat_id=? ORDER BY ts DESC LIMIT ?",
                (chat_id, MAX_RESULTS)
            ).fetchall()

        if not rows:
            return {"context": ""}

        from datetime import datetime
        lines = []
        for r in reversed(rows):
            ts_str = datetime.fromtimestamp(r["ts"] / 1000).strftime("%m-%d %H:%M") \
                if r["ts"] > 1_000_000_000_000 \
                else datetime.fromtimestamp(r["ts"]).strftime("%m-%d %H:%M")
            who = "you" if r["direction"] == "out" else (r["username"] or "user")
            lines.append(f"[{ts_str}] {who}: {r['text'][:300]}")

        header = (
            f"Relevant history ({len(lines)} messages):"
            if matched
            else f"NO MATCH for this query — showing the {len(lines)} most recent "
                 "messages in this chat instead. Do NOT treat these as search results."
        )
        return {"context": header + "\n" + "\n".join(lines)}
    finally:
        conn.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # silence access logs

    def _read_json(self):
        length = int(self.headers.get("Content-Length", 0))
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length))

    def _respond(self, data: dict, status: int = 200):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            body = self._read_json()
            if self.path == "/ingest":
                self._respond(ingest(body))
            elif self.path == "/query":
                self._respond(query(
                    str(body.get("chat_id", "")),
                    str(body.get("query", ""))
                ))
            else:
                self._respond({"error": "not found"}, 404)
        except Exception as e:
            log.exception("handler error")
            self._respond({"error": str(e)}, 500)

    def do_GET(self):
        if self.path == "/health":
            self._respond({"ok": True, "db": str(DB_PATH)})
        else:
            self._respond({"error": "not found"}, 404)


def main():
    # Ensure DB directory exists
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    # Pre-create tables
    get_db().close()

    server = HTTPServer(("127.0.0.1", PORT), Handler)
    print(f"[mempalace] listening on http://127.0.0.1:{PORT}  db={DB_PATH}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
