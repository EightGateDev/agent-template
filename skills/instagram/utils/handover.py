"""Python side of the Instagram Direct handover — channel/handover.ts holds the full story.

A manager answering a customer from the account itself pauses the agent in that dialog. Both
sides share two files under ~/.claude/channels/instagram-dm/ with the same keys:

  sent.jsonl  — what the agent sent ({"mid", "to", "text", "ts"}), so its echo is not taken for a
                person; send_dm writes it before the send and again with Meta's mid after
  paused.json — {chat_id: {"since", "until" (ISO or null), "by", "last_human", "context": [...]}}
"""
import json
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _dir() -> Path:
    return Path(os.environ.get("HOME") or Path.home()) / ".claude" / "channels" / "instagram-dm"


def sent_path() -> Path:
    return _dir() / "sent.jsonl"


def paused_path() -> Path:
    return _dir() / "paused.json"


def iso(dt: datetime) -> str:
    """The same shape as JavaScript's toISOString(): 2026-10-08T12:00:00.000Z."""
    dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def record_sent(mid: str, to: str, text: str, now_ms: int | None = None) -> None:
    path = sent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {"mid": mid, "to": to, "text": text, "ts": now_ms if now_ms is not None else int(time.time() * 1000)}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def load_paused() -> dict:
    path = paused_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_paused(paused: dict) -> None:
    path = paused_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(paused, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def active_pause(paused: dict, chat_id: str, now: datetime | None = None) -> dict | None:
    entry = paused.get(chat_id)
    if not entry:
        return None
    until = entry.get("until")
    if until and parse(until) <= (now or datetime.now(timezone.utc)):
        return None
    return entry


def pause(chat_id: str, hours: float | None, now: datetime | None = None) -> dict:
    """The owner's pause: for `hours`, or until someone resumes it (None)."""
    now = now or datetime.now(timezone.utc)
    paused = load_paused()
    prev = paused.get(chat_id) or {}
    live = active_pause(paused, chat_id, now)
    entry = {
        "since": live["since"] if live else iso(now),
        "until": iso(now + timedelta(hours=hours)) if hours else None,
        "by": "owner",
        "context": prev.get("context", []),
    }
    if prev.get("last_human"):
        entry["last_human"] = prev["last_human"]
    paused[chat_id] = entry
    save_paused(paused)
    return entry


def resume(chat_id: str) -> dict | None:
    """Hand the dialog back. Returns the entry it removed (its context is what was said meanwhile)."""
    paused = load_paused()
    entry = paused.pop(chat_id, None)
    if entry is not None:
        save_paused(paused)
    return entry


def format_context(lines: list[dict]) -> str:
    rows = []
    for line in lines[-30:]:
        who = "менеджер" if line.get("who") == "manager" else "клієнт"
        rows.append(f"{str(line.get('ts', ''))[11:16]} {who}: {line.get('text', '')}")
    return "\n".join(rows)


def refusal(chat_id: str, entry: dict) -> str:
    """Word for word what the channel's `reply` says (handover.ts refusal)."""
    who = "Власник поставив цей діалог на паузу" if entry.get("by") == "owner" else "Менеджер сам веде цей діалог"
    until = entry.get("until")
    till = f"до {until[:16].replace('T', ' ')} UTC" if until else "доки власник не поверне його"
    return (f"{who} ({chat_id}) — не пиши туди {till}. Повідомлення клієнта тим часом не приходять тобі; "
            f"після паузи перше з них принесе human_context. Повернути раніше — лише за словом власника: "
            f"python skills/instagram/dm_pause.py resume {chat_id}")
