#!/usr/bin/env python3
"""Platform tag ledger — every tag, reply-to-bot and DM the agent got, open until answered.

Why this exists: an agent that keeps its list of "who tagged me and still waits" in its own
context loses tags on a context switch or a compaction. Now the
Telegram plugin records them IN CODE, before the agent even reads the message:

  * someone tags the bot, replies to it, or writes it a DM  ->  row in messages.db `mentions`, open
  * the agent answers into that chat/thread with the `reply` tool  ->  row closed automatically
    (reply_to a specific message closes exactly that one; otherwise the whole chat/topic)

This file only READS and CLOSES that ledger:

  mentions.py open [--all] [--limit N]         open tags, most important first
  mentions.py close CHAT_ID MESSAGE_ID [--note TEXT]
                                               handled without a reply (e.g. nothing to answer)
  mentions.py stats                            open/closed counts, median time to answer
  mentions.py ack                              receipt emoji: who gets which (👀 by default)
  mentions.py ack --all --emoji ❤              everybody: replaces the common 👀 (--none / --default too)
  mentions.py ack --user ID --emoji 🫡         this person's messages get 🫡 instead
  mentions.py ack --user ID --none | --default no receipt for him / back to the common one
  mentions.py ack --class work --emoji ❤       every chat of that class (mention_priority.json) gets ❤
  mentions.py ack --chat ID --emoji ❤          one chat; --none / --default work here too
                                               which wins: chat > class > person > the common one

Priority is decided by the platform, not by memory: persona/mention_priority.json maps chats and
DM senders to classes, and the queue is sorted by class, then oldest first. Default order:
client > work > mgmt_dm > manager_dm > other. Edit the JSON to reclassify a chat; no restart.
"""
import argparse
import json
import sqlite3
import sys
import time
from pathlib import Path

HOME = Path.home()
MESSAGES_DB = HOME / ".claude" / "channels" / "telegram" / "messages.db"
PRIORITY_FILE = HOME / "persona" / "mention_priority.json"
ACK_FILE = HOME / "persona" / "ack_reactions.json"      # read by the Telegram plugin on every message
ACCESS_FILE = HOME / ".claude" / "channels" / "telegram" / "access.json"   # only read here

# Bot API ReactionTypeEmoji: a bot may react with these and nothing else (Telegram rejects the rest
# silently — the receipt would just vanish). Stored without U+FE0F, as Telegram lists them.
BOT_REACTIONS = (
    "👍 👎 ❤ 🔥 🥰 👏 😁 🤔 🤯 😱 🤬 😢 🎉 🤩 🤮 💩 🙏 👌 🕊 🤡 🥱 🥴 😍 🐳 ❤\u200d🔥 🌚 🌭 💯 🤣 ⚡ 🍌 "
    "🏆 💔 🤨 😐 🍓 🍾 💋 🖕 😈 😴 😭 🤓 👻 👨\u200d💻 👀 🎃 🙈 😇 😨 🤝 ✍ 🤗 🫡 🎅 🎄 ☃ 💅 🤪 🗿 🆒 "
    "💘 🙉 🦄 😘 💊 🙊 😎 👾 🤷\u200d♂ 🤷 🤷\u200d♀ 😡").split()

DEFAULT_ORDER = ["client", "work", "mgmt_dm", "manager_dm", "other"]
DEFAULT_LABELS = {"client": "клієнт", "work": "робочий чат", "mgmt_dm": "DM керівництва",
                  "manager_dm": "DM менеджера", "other": "інше"}
FRESH_DAYS = 3          # the injected queue and the idle nudge ignore anything older


def load_priority(path=PRIORITY_FILE):
    """(order, labels, {chat_id: class}, {user_id: class}) — tolerant of a missing/broken file."""
    order, labels, chats, users = list(DEFAULT_ORDER), dict(DEFAULT_LABELS), {}, {}
    try:
        cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return order, labels, chats, users
    if isinstance(cfg.get("order"), list) and cfg["order"]:
        order = [str(c) for c in cfg["order"]]
        if "other" not in order:
            order.append("other")
    labels.update({str(k): str(v) for k, v in (cfg.get("labels") or {}).items()})
    for cls, spec in (cfg.get("classes") or {}).items():
        for c in (spec or {}).get("chats", []) or []:
            chats[str(c)] = cls
        for u in (spec or {}).get("users", []) or []:
            users[str(u)] = cls
    return order, labels, chats, users


def classify(row, chats, users):
    if row["is_dm"]:
        return users.get(str(row["user_id"]), "other")
    return chats.get(str(row["chat_id"]), "other")


def _connect(db):
    if not Path(db).exists():
        return None
    conn = sqlite3.connect(str(db), timeout=5)
    conn.row_factory = sqlite3.Row
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='mentions'").fetchone():
        conn.close()
        return None
    return conn


def open_mentions(db=MESSAGES_DB, prio=PRIORITY_FILE, fresh_days=FRESH_DAYS):
    """Open tags, sorted: priority class first, then oldest first. [] if there is no ledger."""
    conn = _connect(db)
    if conn is None:
        return []
    params = []
    sql = "SELECT * FROM mentions WHERE status='open'"
    if fresh_days:
        sql += " AND ts >= ?"
        params.append(int((time.time() - fresh_days * 86400) * 1000))
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    order, labels, chats, users = load_priority(prio)
    rank = {c: i for i, c in enumerate(order)}
    items = []
    for r in rows:
        cls = classify(r, chats, users)
        items.append({**dict(r), "class": cls, "label": labels.get(cls, cls)})
    items.sort(key=lambda d: (rank.get(d["class"], len(order)), d["ts"]))
    return items


def _age(ts_ms, now=None):
    mins = int(((now or time.time()) * 1000 - ts_ms) / 60000)
    if mins < 1:
        return "щойно"
    if mins < 60:
        return f"{mins} хв тому"
    if mins < 48 * 60:
        return f"{mins // 60} год {mins % 60} хв тому"
    return f"{mins // 1440} дн тому"


def _line(i, d, now=None):
    where = d.get("chat_title") or ("DM" if d["is_dm"] else d["chat_id"])
    topic = f", гілка {d['thread_id']}" if d.get("thread_id") else ""
    text = " ".join(str(d.get("text") or "").split())
    if len(text) > 90:
        text = text[:89] + "…"
    who = d.get("username") or d.get("user_id") or "?"
    return (f"{i}. [{d['label']}] {where}{topic} — {who}, {_age(d['ts'], now)}: «{text}» "
            f"(chat_id={d['chat_id']}, msg={d['message_id']})")


def open_block(limit=6, db=MESSAGES_DB, prio=PRIORITY_FILE, now=None):
    """The queue as injected into every turn. Empty string when nothing waits (or no ledger)."""
    try:
        items = open_mentions(db, prio)
    except Exception:
        return ""
    if not items:
        return ""
    order, labels, _, _ = load_priority(prio)
    ladder = " > ".join(labels.get(c, c) for c in order if c != "other")
    lines = [f"📌 ВІДКРИТІ ТЕГИ ({len(items)}) — реєстр платформи в коді, не твоя памʼять. "
             f"Черга вже відсортована: {ladder}, далі від найстаршого:"]
    lines += [_line(i + 1, d, now) for i, d in enumerate(items[:limit])]
    if len(items) > limit:
        lines.append(f"…ще {len(items) - limit}: python3 skills/mentions/mentions.py open")
    lines.append("Відповідай у порядку черги. Відповідь `reply` у той чат/гілку закриває тег сама "
                 "(з reply_to — рівно той, без — усі в чаті/гілці). Якщо відповідати не треба — "
                 "`python3 skills/mentions/mentions.py close <chat_id> <msg>`.")
    return "\n".join(lines)


def close(chat_id, message_id, note="manual", db=MESSAGES_DB):
    conn = _connect(db)
    if conn is None:
        return "Реєстру тегів ще немає (плагін без mentions-ledger)."
    cur = conn.execute("UPDATE mentions SET status='closed', closed_ts=?, closed_by=? "
                       "WHERE chat_id=? AND message_id=? AND status='open'",
                       (int(time.time() * 1000), f"manual: {note}"[:200], str(chat_id), int(message_id)))
    conn.commit()
    n = cur.rowcount
    conn.close()
    return "закрито" if n else "відкритого тегу з таким chat_id/msg немає"


def stats(db=MESSAGES_DB):
    conn = _connect(db)
    if conn is None:
        return "Реєстру тегів ще немає."
    o = conn.execute("SELECT COUNT(*) FROM mentions WHERE status='open'").fetchone()[0]
    c = conn.execute("SELECT COUNT(*) FROM mentions WHERE status='closed'").fetchone()[0]
    waits = sorted(r[0] for r in conn.execute(
        "SELECT closed_ts - ts FROM mentions WHERE status='closed' AND closed_ts IS NOT NULL "
        "AND closed_by LIKE 'reply%'"))
    conn.close()
    med = f"{waits[len(waits) // 2] // 60000} хв" if waits else "—"
    return f"відкрито: {o} · закрито: {c} · медіана до відповіді: {med}"


ACK_KINDS = ("users", "chats", "classes")


def _ack_load(path=ACK_FILE):
    try:
        cfg = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    if not isinstance(cfg, dict):
        cfg = {}
    for kind in ACK_KINDS:
        if not isinstance(cfg.get(kind), dict):
            cfg[kind] = {}
    return cfg


def ack_set(user=None, emoji=None, none=False, default=False, path=ACK_FILE, chat=None, cls=None,
            prio=PRIORITY_FILE):
    """Receipt emoji for one sender, one chat or a chat class. Returns a line for the agent;
    raises ValueError on a bad emoji / id / unknown class."""
    if cls is not None:
        kind, key = "classes", str(cls).strip()
        chats = [c for c, k in load_priority(prio)[2].items() if k == key]
        if not chats:
            raise ValueError(f"класу «{key}» без чатів немає в persona/mention_priority.json — "
                             f"спершу допиши туди чати, або задай --chat ID")
        who = f"чати класу «{key}» ({len(chats)})"
    elif chat is not None:
        kind, key = "chats", str(chat).strip()
        if not key.lstrip("-").isdigit():
            raise ValueError("--chat — числовий id чату (як у mentions/повідомленнях), не назва")
        who = f"чат {key}"
    else:
        kind, key = "users", str(user).strip()
        if not key.lstrip("-").isdigit():
            raise ValueError("--user — числовий Telegram id людини (як у mentions/повідомленнях), не @нік")
        who = key
    cfg = _ack_load(path)
    if default:
        cfg[kind].pop(key, None)
        what = "загальна квитанція" if kind == "users" else "як для людини / загальна"
    elif none:
        cfg[kind][key] = ""
        what = "без квитанції"
    else:
        e = str(emoji or "").replace("\ufe0f", "").strip()
        if e not in BOT_REACTIONS:
            raise ValueError(f"Telegram не дає боту реакцію «{emoji}». Можна: {' '.join(BOT_REACTIONS)}")
        cfg[kind][key] = e
        what = e
    for k in ACK_KINDS:
        if not cfg[k]:
            cfg.pop(k)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return f"{who}: {what}. Діє з наступного повідомлення, рестарт не потрібен."


def ack_show(path=ACK_FILE, access=ACCESS_FILE):
    try:
        common = json.loads(Path(access).read_text(encoding="utf-8")).get("ackReaction") or "немає"
    except (OSError, ValueError):
        common = "?"
    common = _ack_common(path, common)
    lines = [f"Загальна квитанція (тег, реплай мені, DM): {common}"]
    cfg = _ack_load(path)
    for kind, title in (("chats", "чат"), ("classes", "клас чатів"), ("users", "людина")):
        lines += [f"  {title} {k}: {e or 'без квитанції'}" for k, e in sorted(cfg[kind].items())]
    if len(lines) == 1:
        lines.append("  окремих немає")
    lines.append("Порядок: чат > клас чатів > людина > загальна.")
    return "\n".join(lines)


def ack_set_all(emoji=None, none=False, default=False, path=ACK_FILE):
    """Receipt for everybody without a chat / class / person entry — "default" in the file, which the
    Telegram plugin (ack-default) puts over the channel's common ackReaction."""
    cfg = _ack_load(path)
    if default:
        cfg.pop("default", None)
        what = "загальна квитанція з налаштувань каналу"
    elif none:
        cfg["default"] = ""
        what = "без квитанції"
    else:
        e = str(emoji or "").replace("\ufe0f", "").strip()
        if e not in BOT_REACTIONS:
            raise ValueError(f"Telegram не дає боту реакцію «{emoji}». Можна: {' '.join(BOT_REACTIONS)}")
        cfg["default"] = e
        what = e
    for k in ACK_KINDS:
        if not cfg[k]:
            cfg.pop(k)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return (f"усі: {what}. Окремі смайли для чатів, класів і людей лишаються над ним. "
            f"Діє з наступного повідомлення, рестарт не потрібен.")


def _ack_common(path, common):
    """The common receipt as the plugin applies it: "default" in the file wins over the channel's."""
    try:
        d = json.loads(Path(path).read_text(encoding="utf-8")).get("default")
    except (OSError, ValueError, AttributeError):
        return common
    if not isinstance(d, str):
        return common
    return f"{d or 'без квитанції'} (замість {common} з налаштувань каналу; ack --all --default — повернути)"


def main(argv=None):
    p = argparse.ArgumentParser(description="Platform tag ledger (who tagged you and still waits).")
    sub = p.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("open", help="open tags, most important first")
    o.add_argument("--all", action="store_true", help=f"include tags older than {FRESH_DAYS} days")
    o.add_argument("--limit", type=int, default=50)
    c = sub.add_parser("close", help="mark a tag handled without replying")
    c.add_argument("chat_id")
    c.add_argument("message_id", type=int)
    c.add_argument("--note", default="no reply needed")
    sub.add_parser("stats")
    k = sub.add_parser("ack", help="receipt emoji per person / chat / chat class (no args: show)")
    t = k.add_mutually_exclusive_group()
    t.add_argument("--user", help="Telegram user id")
    t.add_argument("--chat", help="chat id")
    t.add_argument("--class", dest="cls", help="chat class from persona/mention_priority.json, e.g. work")
    g = k.add_mutually_exclusive_group()
    g.add_argument("--emoji")
    g.add_argument("--none", action="store_true", help="no receipt on his messages")
    g.add_argument("--default", action="store_true", help="back to the common receipt")
    k.add_argument("--all", dest="everyone", action="store_true",
                   help="everybody without their own entry (replaces the common receipt)")
    a = p.parse_args(argv)
    if a.cmd == "ack" and a.everyone:
        if a.user or a.chat or a.cls:
            p.error("ack --all — для всіх; --user/--chat/--class задаються окремою командою")
        if not (a.emoji or a.none or a.default):
            p.error("ack --all: потрібно --emoji, --none або --default")
        try:
            print(ack_set_all(a.emoji, a.none, a.default))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
        return
    if a.cmd == "open":
        items = open_mentions(fresh_days=None if a.all else FRESH_DAYS)
        if not items:
            print("Відкритих тегів немає.")
            return
        now = time.time()
        print("\n".join(_line(i + 1, d, now) for i, d in enumerate(items[:a.limit])))
    elif a.cmd == "close":
        print(close(a.chat_id, a.message_id, a.note))
    elif a.cmd == "ack":
        if not (a.user or a.chat or a.cls):
            print(ack_show())
            return
        if not (a.emoji or a.none or a.default):
            p.error("ack --user/--chat/--class: потрібно --emoji, --none або --default")
        try:
            print(ack_set(a.user, a.emoji, a.none, a.default, chat=a.chat, cls=a.cls))
        except ValueError as e:
            print(e, file=sys.stderr)
            return 2
    else:
        print(stats())


if __name__ == "__main__":
    sys.exit(main())
