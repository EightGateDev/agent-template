"""Which chats an agent may read back from messages.db: the ones the Telegram plugin's gate() delivers.

messages.db takes every inbound line BEFORE the gate, on purpose: the log has to show that someone
knocked. So any group the bot is in lands there in full, allowed or not, and a row proves only that
Telegram delivered it. If the owner asks «do you see the message in that group?», an agent that opens
read_messages on a group nobody allowed would read it out. In a group a stranger added the bot to, that
would be the stranger's text.

Same rule as gate(): a DM chat carries the sender's own id, which must be in allowFrom; a group must be a
key in `groups`, and that group's own allowFrom narrows whose lines count. The owner's TG Business chats
are readable too: the plugin logs them only for a connection access.json trusts. `requireMention` is about
waking the agent, not about who may be heard, so it is not applied. No readable access.json → nothing.
"""
from __future__ import annotations

import json
from pathlib import Path


def _read(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def load(state_dir) -> dict | None:
    """access.json (+ business_chats.json) from the plugin's state dir; None means read nothing."""
    state = Path(state_dir)
    acl = _read(state / "access.json")
    if not isinstance(acl, dict) or acl.get("dmPolicy") == "disabled":
        return None
    groups = acl.get("groups") if isinstance(acl.get("groups"), dict) else {}
    biz = _read(state / "business_chats.json")
    return {
        "dm": {str(x) for x in acl.get("allowFrom") or []} | ({str(k) for k in biz} if isinstance(biz, dict) else set()),
        # gate() takes any truthy policy, and in JS an empty {} is truthy.
        "groups": {str(k): [str(x) for x in (v.get("allowFrom") or [])] if isinstance(v, dict) else []
                   for k, v in groups.items() if v or isinstance(v, (dict, list))},
    }


def _group(acl: dict, chat_id: str):
    # Some plugin variants log a forum row as "<group_id>:<thread_id>"; the policy is on the group.
    g = acl["groups"]
    return g.get(chat_id, g.get(chat_id.split(":", 1)[0]))


def chat_ok(acl: dict | None, chat_id) -> bool:
    """May this chat be read back at all?"""
    if not acl:
        return False
    cid = str(chat_id)
    return cid in acl["dm"] or _group(acl, cid) is not None


def row_ok(acl: dict | None, chat_id, user_id, direction) -> bool:
    """May this one line be read back? In a group with its own allowFrom, gate() drops everyone else."""
    if not chat_ok(acl, chat_id):
        return False
    narrow = _group(acl, str(chat_id))
    return not narrow or direction == "out" or str(user_id or "") in narrow
