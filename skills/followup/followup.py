#!/usr/bin/env python3
"""Owner follow-up watcher — pure detection logic + agent-facing CLI.

WHY THIS EXISTS: the mirror image of every other watchdog. Everything else
watches the AGENT ("did it answer?"). This watches the OWNER: "someone asked
the owner something in a group, there was no reaction in 5 minutes — remind
them in DM". Typical case: a busy group chat, the owner is tagged, the message
sinks in the feed and everyone waits for everyone else.

Same split of labour as the proactive pulse: this module only produces
CANDIDATES from messages.db. It never writes message text, never touches
Telegram, never decides that something is worth a ping. The main session (the
persona, with memory and context) is the only brain — it sees the facts and
decides ping-or-silence.

OFF by default. Enable per agent with FOLLOWUP_WATCH=1 in .env.

CLI:
  followup.py log "ping|silent: причина"
  followup.py status
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
import chat_acl  # noqa: E402 — the plugin's gate() for what is read back

LOG_MAX_BYTES = 262_144  # ~256KB ring, same policy as vikunja-reminder.log

DEFAULT_MIN_MINUTES = 5
DEFAULT_MAX_HOURS = 12      # older than this is history, not a missed message
DEFAULT_QUIET = (23, 8)     # local [23:00, 08:00) — never nudge the owner at night
LOOKBACK_HOURS = 48         # rows scanned; a nudge older than MAX_HOURS is dropped anyway


# ─────────────────────────── pure logic (unit-tested) ───────────────────────────

def addresses_owner(text: str, owner_names: list[str]) -> bool:
    """True when the message is aimed at the owner by @handle or by name.

    Names are matched as PREFIXES so Ukrainian cases work off one stem
    ("анн" → Анна / Анно / Анні / Анну). Substring alone would be too
    loose, so the stem must start at a word boundary.
    """
    low = (text or "").lower()
    for name in owner_names:
        n = (name or "").strip().lower().lstrip("@")
        if not n:
            continue
        if re.search(r"(?<![\w@])@?" + re.escape(n), low):
            return True
    return False


def awaits_answer(text: str) -> bool:
    """Cheap 'this expects something back' test for the agent's own DM messages.

    Deliberately loose — a false candidate costs one silent tick of the agent's
    judgement, a missed one costs the feature.
    """
    t = (text or "").strip()
    return "?" in t


def find_candidates(
    rows: list[tuple],
    owner_id: str,
    owner_chat_id: str,
    owner_names: list[str],
    now_ms: int,
    min_minutes: int = DEFAULT_MIN_MINUTES,
    max_hours: int = DEFAULT_MAX_HOURS,
) -> list[dict]:
    """Messages still awaiting the owner's reaction, oldest-first, one per chat.

    `rows` — (chat_id, user_id, username, direction, text, ts) ordered by ts.

    A chat contributes at most one candidate: the OLDEST message after the
    owner's last utterance there that was aimed at them. One nudge names the
    thread; the agent reads the chat itself if it needs more.
    """
    by_chat: dict[str, list[tuple]] = {}
    for r in rows:
        by_chat.setdefault(str(r[0]), []).append(r)

    out: list[dict] = []
    for chat_id, msgs in by_chat.items():
        msgs.sort(key=lambda r: int(r[5]))
        last_owner_ts = max(
            (int(r[5]) for r in msgs if str(r[1] or "") == str(owner_id)),
            default=-1,
        )
        is_dm = str(chat_id) == str(owner_chat_id)
        for chat, user_id, username, direction, text, ts in msgs:
            ts = int(ts)
            if ts <= last_owner_ts:
                continue                     # the owner spoke after this — reacted
            age_min = (now_ms - ts) / 60000.0
            if age_min < min_minutes or age_min > max_hours * 60:
                continue
            if is_dm:
                # Owner's DM: only the agent's own open question can hang.
                if direction != "out" or not awaits_answer(text):
                    continue
            else:
                # Group: anyone (incl. the agent) addressing the owner by name/@handle.
                if str(user_id or "") == str(owner_id):
                    continue
                if not addresses_owner(text, owner_names):
                    continue
            out.append({
                "chat_id": str(chat),
                "from": username or "?",
                "ts": ts,
                "age_min": int(age_min),
                "is_dm": is_dm,
                "text": " ".join((text or "").split())[:160],
            })
            break                            # oldest hanging message per chat wins
    out.sort(key=lambda c: -c["age_min"])
    return out


def in_quiet_hours(local_hour: int, quiet: tuple[int, int] = DEFAULT_QUIET) -> bool:
    """True inside the do-not-disturb window (wraps midnight)."""
    start, end = quiet
    if start == end:
        return False
    if start < end:
        return start <= local_hour < end
    return local_hour >= start or local_hour < end


def fresh_candidates(candidates: list[dict], nudged: dict) -> list[dict]:
    """Drop candidates already nudged for (same chat, same-or-older trigger)."""
    out = []
    for c in candidates:
        seen = nudged.get(c["chat_id"])
        if seen is not None and int(seen) >= int(c["ts"]):
            continue
        out.append(c)
    return out


def build_prompt(candidates: list[dict], owner_chat_id: str) -> str:
    """ONE line (tmux send-keys constraint) of facts + the decision protocol."""
    facts = " | ".join(
        f"чат {c['chat_id']}{' (твій DM з власником)' if c['is_dm'] else ''}, "
        f"від {c['from']}, {c['age_min']} хв тому: «{c['text']}»"
        for c in candidates[:4]
    )
    return (
        "СИСТЕМА-ФОЛОУАП: власник не відреагував на повідомлення, які його "
        f"стосуються, ≥5 хв. ФАКТИ — {facts}. Твоє рішення за правилом з "
        "persona/RULES.md: якщо це справді потребує його реакції — напиши йому КОРОТКО "
        f"в DM (chat_id={owner_chat_id}): який чат, від кого, суть, що зробити. "
        "Якщо ні (флуд, риторичне, вже неактуальне, він щойно писав деінде) — "
        "МОВЧИ, тиша тут нормальний результат. Це системний тригер без channel-тегу "
        "— маршрутизацію зроби сам. НАПРИКІНЦІ ОБОВ'ЯЗКОВО: python3 "
        "skills/followup/followup.py log 'ping|silent: причина'."
    )


# ─────────────────────────── I/O helpers ───────────────────────────

def read_rows(db_path: str, now_ms: int, lookback_hours: int = LOOKBACK_HOURS) -> list[tuple]:
    """Recent rows of the chats the plugin's gate() delivers. messages.db is written before the gate,
    so a tag of the owner in a group strangers added the bot to would come back as a nudge with
    their text in it. No readable access.json → no rows."""
    since = now_ms - lookback_hours * 3600 * 1000
    acl = chat_acl.load(Path(db_path).parent)
    try:
        conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
        rows = conn.execute(
            "SELECT chat_id, user_id, username, direction, text, ts FROM messages "
            "WHERE ts >= ? ORDER BY ts",
            (since,),
        ).fetchall()
        conn.close()
        return [r for r in rows if chat_acl.row_ok(acl, r[0], r[1], r[3])]
    except Exception as e:
        print(f"[followup] db read failed: {e}", file=sys.stderr)
        return []


def _agent_dir() -> Path:
    return Path(os.environ.get("AGENT_DIR") or Path.cwd())


def state_path(agent_dir: Path) -> Path:
    return agent_dir / "proactive" / "followup_state.json"


def load_state(agent_dir: Path) -> dict:
    try:
        return json.loads(state_path(agent_dir).read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(agent_dir: Path, state: dict) -> None:
    p = state_path(agent_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def log_line(agent_dir: Path, msg: str) -> None:
    """Append one timestamped line to the agent-readable log (ring-trimmed).

    An external worker without an agent-readable log breeds fabricated
    explanations — same lesson as the pulse and reminder workers.
    """
    line = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ ") + msg
    print(line, file=sys.stderr)
    try:
        f = agent_dir / "logs" / "followup.log"
        f.parent.mkdir(parents=True, exist_ok=True)
        if f.exists() and f.stat().st_size > LOG_MAX_BYTES:
            tail = f.read_bytes()[-(LOG_MAX_BYTES // 2):]
            f.write_bytes(b"...[trimmed]\n" + tail)
        with f.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def main(argv: list[str] | None = None, agent_dir: Path | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    agent_dir = agent_dir or _agent_dir()
    if not argv:
        print("використання: followup.py log 'ping|silent: причина' | status")
        return 2
    cmd, args = argv[0], argv[1:]

    if cmd == "log":
        if not args:
            print("використання: followup.py log 'ping|silent: причина'")
            return 2
        log_line(agent_dir, f"decision: {args[0]}")
        print("ok")
        return 0

    if cmd == "status":
        st = load_state(agent_dir)
        nudged = st.get("nudged") or {}
        if not nudged:
            print("фолоуапів ще не було")
            return 0
        print(f"останній надж: {st.get('last_nudge_at', '?')}; чатів у памʼяті: {len(nudged)}")
        for chat, ts in sorted(nudged.items()):
            when = datetime.fromtimestamp(int(ts) / 1000, timezone.utc)
            print(f"  {chat} → тригер {when.strftime('%Y-%m-%d %H:%M')}Z")
        return 0

    print(f"невідома команда: {cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
