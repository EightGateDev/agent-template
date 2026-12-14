#!/usr/bin/env python3
"""Read or SEARCH the local SQLite Telegram message history.

Two modes:

  Recent (conversation-thread context, back-compat):
    handler.py <chat_id> [limit=40]
        Dump the last N messages of ONE chat.

  Attachments — use this whenever asked about a SCREENSHOT, photo, voice or file
  the person sent earlier ("звірся зі скрінами, які я кидала пару тижнів тому"):
    handler.py --media [--chat CHAT_ID] [--since YYYY-MM-DD] [--until YYYY-MM-DD]
        Every message that arrived WITH a file, and the local path of that file.
        The files do not expire — Read the path and you see the screenshot again.

  Search — use this whenever asked to CHECK / FIND / LOOK UP past messages
  ("did X write about Y", "when did we discuss Z", "find the message where ..."):
    handler.py --search "text" [--user NAME] [--chat CHAT_ID]
                               [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--limit 40]
        Substring search over the FULL history, across ALL chats by default
        (Unicode case-insensitive — works for Cyrillic). --chat narrows to one
        chat, --user filters by sender, --since/--until bound the date range
        (owner's local calendar days).

  Reactions — who put which reaction on which post (Telegram never lets a bot re-read them,
  so this history is the only place they exist after the moment they happened):
    handler.py --reactions --chat CHAT_ID [--thread ID|NAME] [--missing EMOJI]
                           [--since YYYY-MM-DD] [--until YYYY-MM-DD] [--limit 80]
        Posts of one chat with their CURRENT reactions. --thread narrows to a forum topic
        (numeric id or part of its name, e.g. "Оплати"); --missing 👍 keeps only the posts that
        do NOT carry that reaction — e.g. "which payment posts are still unconfirmed".
        Recent and --search output show reactions next to each post as well.

The "last 10 messages" window injected into your context is NOT the full history.
For any check/search request you MUST use --search — do not answer from that window.

🔴 The same applies to attachments, and it is easy to get wrong: a photo is visible to
you only in the turn it arrives. After a compact or a restart nothing in your context
remembers it existed, and "I do not see any screenshots" feels true. It is not — the file
is still on disk and is listed here. ASK THE DB, not your memory.
"""
import sys
import argparse
import sqlite3
from pathlib import Path
from datetime import datetime, timedelta

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
import chat_acl  # noqa: E402  (the plugin's gate() for what is read back)

MESSAGES_DB = Path.home() / ".claude" / "channels" / "telegram" / "messages.db"
INBOX_JSONL = MESSAGES_DB.parent / "inbox.jsonl"
_VS16 = "\ufe0f"

# messages.db is written BEFORE the plugin's gate: every group the bot is in lands here, allowed or not.
# Only what gate() delivers is read back (skills/_shared/chat_acl.py).
NO_ACCESS_FILE = ("Не можу прочитати access.json, тож історію не показую: без нього не видно, "
                  "які чати тобі дозволені.")
NOT_ALLOWED = ("Чату {chat} немає в доступах, тож його повідомлень не показую. Журнал записує все, що "
               "надходить боту, навіть із груп, куди його додали сторонні, а тобі видно лише дозволені чати. "
               "Щоб ти тут працював, власник додає цей чат у access.json.")


def _has_table(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (name,)).fetchone() is not None


def _norm_emoji(e):
    """❤ and ❤️ are the same reaction; Telegram sends it without the variation selector."""
    return (e or "").replace(_VS16, "").strip()


def _rx_map(conn, rows):
    """{(chat_id, message_id): (summary, {emoji, ...})} for the posts in `rows`.

    The Bot API has no "who reacted to this post" call — a bot only sees a reaction at the moment
    it happens. The Telegram plugin writes every change into messages.db (`reactions`: who/what,
    `reaction_counts`: anonymous totals), and this is where it is read back. A DB older than that
    patch has neither table and simply shows no reactions.
    """
    have_rx, have_cnt = _has_table(conn, "reactions"), _has_table(conn, "reaction_counts")
    if not (have_rx or have_cnt):
        return {}
    by_chat = {}
    for r in rows:
        try:
            mid = r["message_id"]
        except (IndexError, KeyError):
            continue
        if mid is not None:
            by_chat.setdefault(str(r["chat_id"]), set()).add(int(mid))
    out = {}
    for chat, ids in by_chat.items():
        ids = sorted(ids)
        for i in range(0, len(ids), 500):          # stay under SQLite's variable limit
            part = ids[i:i + 500]
            marks = ",".join("?" * len(part))
            named, anon = {}, {}
            if have_rx:
                for mid, emoji, user in conn.execute(
                        f"SELECT message_id, emoji, username FROM reactions "
                        f"WHERE chat_id=? AND message_id IN ({marks}) ORDER BY ts", [chat] + part):
                    named.setdefault(mid, {}).setdefault(emoji, []).append(user or "?")
            if have_cnt:
                for mid, emoji, cnt in conn.execute(
                        f"SELECT message_id, emoji, count FROM reaction_counts "
                        f"WHERE chat_id=? AND message_id IN ({marks}) AND count > 0", [chat] + part):
                    anon.setdefault(mid, {})[emoji] = cnt
            for mid in set(named) | set(anon):
                bits = [f"{e} {', '.join(u)}" for e, u in named.get(mid, {}).items()]
                bits += [f"{e}×{c}" for e, c in anon.get(mid, {}).items()]
                emojis = ({_norm_emoji(e) for e in named.get(mid, {})}
                          | {_norm_emoji(e) for e in anon.get(mid, {})})
                out[(chat, mid)] = (" · ".join(bits), emojis)
    return out


def _topic_messages(chat, thread, inbox=None):
    """Forum topic (id or name) -> (topic_id, topic_name, {message_ids}).

    messages.db keeps no thread id, but the passive listener's inbox.jsonl does, for every message
    it has seen. A name matches case-insensitively as a substring ("оплат" finds "Оплати").
    """
    import json as _json
    path = Path(inbox) if inbox else INBOX_JSONL
    names, members = {}, {}
    if not path.exists():
        return None, None, set()
    chat = str(chat)
    with open(path, encoding="utf-8", errors="ignore") as f:
        for line in f:
            if chat not in line:
                continue
            try:
                d = _json.loads(line)
            except ValueError:
                continue
            if str(d.get("chat_id")) != chat or d.get("message_thread_id") is None:
                continue
            tid = int(d["message_thread_id"])
            members.setdefault(tid, set()).add(d.get("message_id"))
            if d.get("topic_name"):
                names[tid] = d["topic_name"]
    want = str(thread).strip()
    if want.lstrip("-").isdigit():
        tid = int(want)
    else:
        hits = [t for t, n in names.items() if want.casefold() in n.casefold()]
        if not hits:
            return None, None, set()
        tid = hits[0]
    ids = {m for m in members.get(tid, set()) if m is not None}
    # A topic's first post IS the topic: Telegram files it under message_thread_id == its own id.
    ids.add(tid)
    return tid, names.get(tid), ids


def _acl(db):
    """What gate() lets through, from the access.json next to this messages.db (None: nothing)."""
    return chat_acl.load(Path(db).parent)


def _refused(acl, chat=None):
    """Why nothing is shown, or None when it may be."""
    if acl is None:
        return NO_ACCESS_FILE
    if chat and not chat_acl.chat_ok(acl, chat):
        return NOT_ALLOWED.format(chat=chat)
    return None


def _kept(cursor, acl, limit=None):
    """Rows gate() would have delivered, in cursor order, up to `limit` — filtered before the limit,
    so a busy chat nobody allowed cannot crowd the allowed ones out of the window."""
    out = []
    for r in cursor:
        if chat_acl.row_ok(acl, r["chat_id"], r["user_id"], r["direction"]):
            out.append(r)
            if limit is not None and len(out) >= int(limit):
                break
    return out


def _connect(db):
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    # Unicode-aware case-folding. SQLite's built-in LOWER()/COLLATE NOCASE only fold
    # ASCII, so a Cyrillic (or any non-ASCII) search would be case-SENSITIVE without
    # this — "квартиру" would miss "КВАРТИРУ". str.casefold covers full Unicode.
    conn.create_function("pylower", 1, lambda s: s.casefold() if isinstance(s, str) else s)
    return conn


MEDIA_COLS = ("media_kind", "media_path", "media_name")

_KIND_UA = {"photo": "фото", "voice": "голосове", "document": "файл",
            "video": "відео", "audio": "аудіо", "video_note": "кружок"}


def _media_cols(conn):
    """Які з media-колонок реально є в цій БД.

    Історія старша за патч живе в тій самій таблиці без цих колонок, і запит із
    ними впав би замість того, щоб показати текст. Тому — питаємо схему.
    """
    have = {r[1] for r in conn.execute("PRAGMA table_info(messages)")}
    return [c for c in MEDIA_COLS if c in have]


def _media_note(row):
    """`📎 фото → /шлях` — або порожньо, якщо вкладення не було."""
    try:
        kind, path = row["media_kind"], row["media_path"]
    except (IndexError, KeyError):
        return ""
    if not kind and not path:
        return ""
    name = ""
    try:
        name = row["media_name"] or ""
    except (IndexError, KeyError):
        pass
    label = _KIND_UA.get(kind or "", kind or "вкладення")
    tail = f" ({name})" if name else ""
    note = f"  📎 {label}{tail} → {path or 'файл не збережено локально'}"
    # An old inbox file can be pruned from disk, so the path from this list can be dead.
    if not path or not Path(path).exists():
        note += " (локальної копії нема)"
    return note


def _fmt(rows, show_chat, rx=None, show_id=False):
    lines = []
    for r in rows:
        ts = datetime.fromtimestamp(r["ts"] / 1000).strftime("%Y-%m-%d %H:%M")
        who = "you" if r["direction"] == "out" else (r["username"] or "?")
        chat = f" chat={r['chat_id']}" if show_chat else ""
        try:
            mid = r["message_id"]
        except (IndexError, KeyError):
            mid = None
        ident = f" #{mid}" if show_id and mid is not None else ""
        note = ""
        if rx and mid is not None:
            hit = rx.get((str(r["chat_id"]), mid))
            if hit and hit[0]:
                note = f"  ⟨реакції: {hit[0]}⟩"
        lines.append(f"[{ts}]{chat}{ident} {who}: {r['text']}{_media_note(r)}{note}")
    return "\n".join(lines)


def _day_ms(s, end=False):
    """Owner's local calendar day -> epoch ms. The agent process runs with
    TZ=$AGENT_TIMEZONE, so a naive strptime + .timestamp() resolves in the
    owner's zone. `end=True` returns next-midnight for an exclusive upper bound."""
    d = datetime.strptime(s, "%Y-%m-%d")
    if end:
        d = d + timedelta(days=1)
    return int(d.timestamp() * 1000)


def read_messages(chat_id, limit=40, db=MESSAGES_DB):
    """Recent thread dump for one chat (oldest-first)."""
    if not Path(db).exists():
        return "No message history yet."
    acl = _acl(db)
    no = _refused(acl, str(chat_id))
    if no:
        return no
    conn = _connect(db)
    cols = ", ".join(["chat_id", "user_id", "direction", "username", "text", "ts", "message_id"] + _media_cols(conn))
    rows = _kept(conn.execute(f"SELECT {cols} FROM messages WHERE chat_id = ? ORDER BY ts DESC",
                              (str(chat_id),)), acl, limit)
    rx = _rx_map(conn, rows)
    conn.close()
    if not rows:
        return f"No messages found for chat {chat_id}."
    return _fmt(list(reversed(rows)), show_chat=False, rx=rx)


def search_messages(term, db=MESSAGES_DB, user=None, chat=None,
                    since=None, until=None, limit=40):
    """Substring search over the FULL history (all chats unless --chat), oldest-first."""
    if not Path(db).exists():
        return "No message history yet."
    acl = _acl(db)
    no = _refused(acl, chat)
    if no:
        return no
    where = ["pylower(text) LIKE pylower(?)"]
    params = [f"%{term}%"]
    if chat:
        where.append("chat_id = ?")
        params.append(str(chat))
    if user:
        where.append("pylower(username) LIKE pylower(?)")
        params.append(f"%{user}%")
    if since:
        where.append("ts >= ?")
        params.append(_day_ms(since))
    if until:
        where.append("ts < ?")
        params.append(_day_ms(until, end=True))
    conn = _connect(db)
    cols = ", ".join(["chat_id", "user_id", "direction", "username", "text", "ts", "message_id"] + _media_cols(conn))
    sql = (f"SELECT {cols} FROM messages WHERE "
           + " AND ".join(where) + " ORDER BY ts DESC")
    rows = _kept(conn.execute(sql, params), acl, limit)
    rx = _rx_map(conn, rows)
    conn.close()
    if not rows:
        extra = f" (user~{user})" if user else ""
        return f"No messages match '{term}'{extra}."
    head = f"{len(rows)} match(es) for '{term}'"
    if len(rows) == int(limit):
        head += f" (showing newest {limit}; narrow with --since/--user/--chat for more)"
    return head + ":\n" + _fmt(list(reversed(rows)), show_chat=True, rx=rx)


def media_messages(db=MESSAGES_DB, chat=None, user=None, since=None, until=None,
                   kind=None, limit=60):
    """Повідомлення, що прийшли З ФАЙЛОМ, і локальний шлях до кожного.

    🔴 Навіщо окрема команда. Скрін видно лише в тому ході, у якому він прийшов:
    у контексті лишається текст, а картинка — ні. Після компакту чи рестарту
    «я не бачу жодних скрінів» звучить як правда і є неправдою — файл лежить на
    диску, просто ніхто про нього не памʼятає. Ця команда і є памʼять.
    """
    if not Path(db).exists():
        return "No message history yet."
    acl = _acl(db)
    no = _refused(acl, chat)
    if no:
        return no
    conn = _connect(db)
    have = _media_cols(conn)
    if "media_path" not in have and "media_kind" not in have:
        conn.close()
        return ("Ця історія ще без індексу вкладень (стара схема messages.db). "
                "Файли лежать у ~/inbox/telegram/ (або в ~/.claude/channels/telegram/inbox/) "
                "— подивись їх напряму.")
    where = ["(media_kind IS NOT NULL OR media_path IS NOT NULL)"]
    params = []
    if chat:
        where.append("chat_id = ?")
        params.append(str(chat))
    if user:
        where.append("pylower(username) LIKE pylower(?)")
        params.append(f"%{user}%")
    if kind:
        where.append("media_kind = ?")
        params.append(kind)
    if since:
        where.append("ts >= ?")
        params.append(_day_ms(since))
    if until:
        where.append("ts < ?")
        params.append(_day_ms(until, end=True))
    cols = ", ".join(["chat_id", "user_id", "direction", "username", "text", "ts", "message_id"] + have)
    rows = _kept(conn.execute(f"SELECT {cols} FROM messages WHERE " + " AND ".join(where)
                              + " ORDER BY ts DESC", params), acl, limit)
    rx = _rx_map(conn, rows)
    conn.close()
    if not rows:
        return "Вкладень у цьому вікні немає."
    head = f"{len(rows)} вкладен(ь) — Read шлях, щоб побачити файл"
    if len(rows) == int(limit):
        head += f" (показано найновіші {limit}; звузь --since/--chat)"
    return head + ":\n" + _fmt(list(reversed(rows)), show_chat=not chat, rx=rx)


def reactions_report(chat, db=MESSAGES_DB, thread=None, missing=None,
                     since=None, until=None, limit=80, inbox=None):
    """Posts of one chat with who-reacted-what — the audit view (e.g. unpaid = no 👍)."""
    if not Path(db).exists():
        return "No message history yet."
    acl = _acl(db)
    no = _refused(acl, str(chat))
    if no:
        return no
    where, params = ["chat_id = ?", "message_id IS NOT NULL"], [str(chat)]
    if not since:
        since = (datetime.now() - timedelta(days=14)).strftime("%Y-%m-%d")
    where.append("ts >= ?")
    params.append(_day_ms(since))
    if until:
        where.append("ts < ?")
        params.append(_day_ms(until, end=True))
    scope = f"чат {chat}"
    ids = None
    if thread:
        tid, tname, ids = _topic_messages(chat, thread, inbox)
        if tid is None:
            return (f"Гілку «{thread}» у чаті {chat} не знайдено (шукаю по inbox.jsonl — назва "
                    "або числовий id гілки).")
        scope = f"гілка «{tname or tid}» (thread {tid}) у чаті {chat}"
    conn = _connect(db)
    cols = ", ".join(["chat_id", "user_id", "direction", "username", "text", "ts", "message_id"] + _media_cols(conn))
    rows = _kept(conn.execute(f"SELECT {cols} FROM messages WHERE " + " AND ".join(where)
                              + " ORDER BY ts", params), acl)
    if ids is not None:
        rows = [r for r in rows if r["message_id"] in ids]
    rx = _rx_map(conn, rows)
    conn.close()
    total = len(rows)
    if missing:
        want = _norm_emoji(missing)
        rows = [r for r in rows
                if want not in rx.get((str(r["chat_id"]), r["message_id"]), ("", set()))[1]]
    head = f"{scope}, з {since}: постів {total}"
    if missing:
        head += f", без {missing}: {len(rows)}"
    if not rows:
        return head + "."
    shown = rows[-int(limit):]
    if len(shown) < len(rows):
        head += f" (показано найновіші {len(shown)}; звузь --since)"
    return head + ":\n" + _fmt(shown, show_chat=False, rx=rx, show_id=True)


def _build_parser():
    p = argparse.ArgumentParser(
        description="Read or search the local Telegram message history.",
    )
    p.add_argument("chat_id", nargs="?", help="recent mode: chat_id to dump")
    p.add_argument("limit_pos", nargs="?", type=int, help="recent mode: limit (default 40)")
    p.add_argument("--search", metavar="TEXT", help="search message text across the full history")
    p.add_argument("--user", help="filter by sender username (substring)")
    p.add_argument("--chat", help="restrict search to one chat_id")
    p.add_argument("--since", help="only messages on/after this date (YYYY-MM-DD)")
    p.add_argument("--until", help="only messages on/before this date (YYYY-MM-DD)")
    p.add_argument("--limit", type=int, help="max rows (default 40)")
    p.add_argument("--media", action="store_true",
                   help="messages that came WITH a file (screenshots, voices, documents) "
                        "+ the local path of each")
    p.add_argument("--kind", help="with --media: photo | voice | document | video | audio")
    p.add_argument("--reactions", action="store_true",
                   help="posts of one chat WITH their current reactions (who reacted what) — "
                        "the only way to check reactions after the fact")
    p.add_argument("--thread", help="with --reactions: forum topic id or name, e.g. 'Оплати'")
    p.add_argument("--missing", metavar="EMOJI",
                   help="with --reactions: only posts WITHOUT this reaction (e.g. 👍)")
    return p


def main(argv=None):
    args = _build_parser().parse_args(argv)
    if args.reactions:
        chat = args.chat or args.chat_id
        if not chat:
            print("--reactions needs --chat CHAT_ID", file=sys.stderr)
            sys.exit(1)
        print(reactions_report(chat, thread=args.thread, missing=args.missing,
                               since=args.since, until=args.until, limit=args.limit or 80))
        return
    if args.media:
        print(media_messages(chat=args.chat or args.chat_id, user=args.user,
                             since=args.since, until=args.until, kind=args.kind,
                             limit=args.limit or 60))
        return
    if args.search is not None:
        print(search_messages(
            args.search, user=args.user, chat=args.chat,
            since=args.since, until=args.until, limit=args.limit or 40,
        ))
        return
    if not args.chat_id:
        _build_parser().print_help(sys.stderr)
        sys.exit(1)
    limit = args.limit or args.limit_pos or 40
    print(read_messages(args.chat_id, limit))


if __name__ == "__main__":
    main()
