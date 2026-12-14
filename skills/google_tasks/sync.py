#!/usr/bin/env python3
"""Mirror the agent's task list into each owner's own Google Tasks.

Owners often want their to-dos in Google Tasks. The agent's working tracker is Vikunja and has
to stay that way — the reminder worker, the dashboards and the per-owner labels
all read it — so this is a mirror rather than a move: the owner sees and edits
their tasks in the Google app they already have open, and whatever they do there
comes back.

Two owners, two mirrors. A task labelled `for:alice` belongs in Alice's Google
account, `for:bob` in Bob's, and neither ever sees the other's list. The
label is the routing; a task with no `for:` label is the agent's own bookkeeping
and is not mirrored at all.

Matching is by an explicit marker, not by title. Titles get edited on both sides —
somebody fixes a typo in the Google app and a title-matched sync would treat it
as a brand new task and duplicate it, forever. So every mirrored task carries
`[vk:<id>]` in its notes, and that id is what the two sides agree on.

Conflicts resolve toward "done": if either side has closed a task, it is closed.
Reopening is a human act and a sync that reopened tasks on its own would be
arguing with the person it works for.

    python sync.py --owner alice            # dry run: what it would do
    python sync.py --owner alice --apply
    python sync.py --all --apply
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

AGENT_DIR = Path(os.environ.get("AGENT_DIR", str(Path.home())))
OWNERS_FILE = AGENT_DIR / "data" / "owners.json"
LIST_TITLE = os.environ.get("GOOGLE_TASKS_LIST", "Agent tasks")

MARKER = re.compile(r"\[vk:(\d+)\]")


# --------------------------------------------------------------------------
# Pure logic — the part worth testing without a network
# --------------------------------------------------------------------------

def marker_of(note: str) -> str:
    """The Vikunja id a Google task is mirroring, or '' if it is not a mirror."""
    m = MARKER.search(note or "")
    return m.group(1) if m else ""


def with_marker(description: str, vikunja_id) -> str:
    """Notes for the Google side: the agent's text plus the id the sync joins on."""
    body = strip_html(description or "").strip()
    tag = f"[vk:{vikunja_id}]"
    return f"{body}\n\n{tag}".strip() if body else tag


_TAG = re.compile(r"<[^>]+>")


def strip_html(text: str) -> str:
    """Vikunja descriptions are HTML; Google Tasks notes are plain text."""
    return _TAG.sub("", text or "").replace("&nbsp;", " ").strip()


def owner_of(task: dict) -> str:
    """Which owner a Vikunja task is for, from its `for:<key>` label."""
    for label in task.get("labels") or []:
        title = (label.get("title") or "").strip().lower()
        if title.startswith("for:"):
            return title[4:]
    return ""


def plan(vikunja: list[dict], google: list[dict], owner: str) -> dict:
    """What to change on each side. Nothing is executed here.

    Returns {"to_google": [...], "close_in_google": [...],
             "to_vikunja": [...], "close_in_vikunja": [...]}
    """
    mine = [t for t in vikunja if owner_of(t) == owner]
    mirrored = {marker_of(g.get("notes", "")): g for g in google if marker_of(g.get("notes", ""))}

    to_google, close_in_google = [], []
    for t in mine:
        gid = str(t.get("id"))
        g = mirrored.get(gid)
        if g is None:
            if not t.get("done"):          # do not mirror history, only live work
                to_google.append(t)
            continue
        if t.get("done") and g.get("status") != "completed":
            close_in_google.append(g)

    close_in_vikunja = []
    for gid, g in mirrored.items():
        if g.get("status") == "completed":
            src = next((t for t in mine if str(t.get("id")) == gid), None)
            if src is not None and not src.get("done"):
                close_in_vikunja.append(src)

    # A task the owner typed straight into Google, with no marker of ours.
    to_vikunja = [g for g in google
                  if not marker_of(g.get("notes", ""))
                  and (g.get("title") or "").strip()
                  and g.get("status") != "completed"]

    return {"to_google": to_google, "close_in_google": close_in_google,
            "to_vikunja": to_vikunja, "close_in_vikunja": close_in_vikunja}


def summarise(actions: dict, owner: str) -> str:
    n = {k: len(v) for k, v in actions.items()}
    if not any(n.values()):
        return f"{owner}: синхронізовано, змін немає"
    return (f"{owner}: → Google {n['to_google']} нових, {n['close_in_google']} закрити; "
            f"→ трекер {n['to_vikunja']} нових, {n['close_in_vikunja']} закрити")


# --------------------------------------------------------------------------
# The two sides
# --------------------------------------------------------------------------

def owners() -> list[dict]:
    """Owners with a Google account named. Anyone without one is skipped, loudly."""
    if not OWNERS_FILE.exists():
        raise SystemExit(f"Немає {OWNERS_FILE} — реєстр власників не заведений.")
    return json.loads(OWNERS_FILE.read_text(encoding="utf-8"))


def _gog(account: str, *args: str) -> str:
    proc = subprocess.run(["gog", "--account", account, *args],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()
        low = err.lower()
        # The real message is "403 insufficientPermissions: Request had insufficient
        # authentication scopes" — it never contains the word "tasks", so matching on
        # that missed the one error this skill exists to explain.
        if "insufficient" in low or ("403" in low and "scope" in low):
            raise SystemExit(
                f"Акаунт {account} авторизований БЕЗ доступу до Google Tasks. "
                f"Переавторизувати з `--services gmail,calendar,docs,sheets,drive,tasks` "
                f"(протокол — skills/google_calendar/SETUP.md).")
        if "no tokens" in err.lower() or "auth" in err.lower():
            raise SystemExit(f"Google не підключений для {account}. Пройди авторизацію.")
        raise SystemExit(f"gog --account {account} {' '.join(args)} -> {err}")
    return proc.stdout


def google_list_id(account: str) -> str:
    """The id of our list in this account, created on first use."""
    raw = _gog(account, "-j", "tasks", "lists", "list").strip()
    data = json.loads(raw) if raw else []
    items = data.get("items", data) if isinstance(data, dict) else data
    for item in items or []:
        if (item.get("title") or "").strip() == LIST_TITLE:
            return item.get("id", "")
    created = json.loads(_gog(account, "-j", "tasks", "lists", "add", LIST_TITLE) or "{}")
    return created.get("id", "")


def google_tasks(account: str, list_id: str) -> list[dict]:
    raw = _gog(account, "-j", "tasks", "list", "--list", list_id,
               "--show-completed").strip()
    data = json.loads(raw) if raw else []
    return (data.get("items", data) if isinstance(data, dict) else data) or []


def vikunja_tasks() -> list[dict]:
    import urllib.request

    env = {}
    path = AGENT_DIR / ".env"
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip()
    url = env.get("VIKUNJA_URL", "").rstrip("/")
    token = env.get("VIKUNJA_API_TOKEN") or env.get("VIKUNJA_TOKEN") or ""
    if not url or not token:
        raise SystemExit("Немає VIKUNJA_URL/VIKUNJA_API_TOKEN у .env")
    out = []
    for project in json.load(_open(f"{url}/api/v1/projects", token)):
        if project.get("id", 0) <= 0:
            continue
        out += json.load(_open(
            f"{url}/api/v1/projects/{project['id']}/tasks?per_page=200", token))
    return out


def _open(url: str, token: str):
    import urllib.request
    req = urllib.request.Request(url, headers={"Authorization": "Bearer " + token})
    return urllib.request.urlopen(req, timeout=30)


def vikunja_close(task_id, token: str, url: str) -> None:
    import urllib.request
    req = urllib.request.Request(
        f"{url.rstrip('/')}/api/v1/tasks/{task_id}",
        data=json.dumps({"done": True}).encode(), method="POST",
        headers={"Authorization": "Bearer " + token,
                 "Content-Type": "application/json"})
    urllib.request.urlopen(req, timeout=30)


# --------------------------------------------------------------------------

def sync_owner(owner: dict, apply: bool) -> str:
    key = owner.get("key", "")
    account = owner.get("google_account", "")
    if not account:
        return (f"{key}: Google-акаунт не вказаний у owners.json — пропускаю. "
                f"Попроси власника підключити свій Google.")
    list_id = google_list_id(account)
    if not list_id:
        return f"{key}: не вдалось знайти чи створити список «{LIST_TITLE}»"

    vk = vikunja_tasks()
    gt = google_tasks(account, list_id)
    actions = plan(vk, gt, key)
    line = summarise(actions, key)
    if not apply:
        return line + "  (dry run)"

    for t in actions["to_google"]:
        args = [account, "tasks", "add", "--list", list_id, t.get("title", ""),
                "--notes", with_marker(t.get("description", ""), t.get("id"))]
        if t.get("due_date") and not str(t["due_date"]).startswith("0001"):
            args += ["--due", str(t["due_date"])[:10]]
        _gog(*args)
    for g in actions["close_in_google"]:
        _gog(account, "tasks", "update", "--list", list_id, g["id"], "--completed")

    if actions["to_vikunja"] or actions["close_in_vikunja"]:
        env = {}
        for ln in (AGENT_DIR / ".env").read_text(encoding="utf-8", errors="replace").splitlines():
            if "=" in ln and not ln.lstrip().startswith("#"):
                k, v = ln.split("=", 1)
                env[k.strip()] = v.strip()
        url = env.get("VIKUNJA_URL", "")
        token = env.get("VIKUNJA_API_TOKEN") or env.get("VIKUNJA_TOKEN") or ""
        for t in actions["close_in_vikunja"]:
            vikunja_close(t["id"], token, url)
        # Tasks the owner typed into Google are reported, not silently created:
        # the agent decides which project and which labels they belong to, and
        # guessing that here would put somebody's task where nobody looks.
    return line


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="google_tasks_sync", description=__doc__)
    p.add_argument("--owner", default="")
    p.add_argument("--all", action="store_true")
    p.add_argument("--apply", action="store_true")
    a = p.parse_args(argv)

    people = owners()
    if a.owner:
        people = [o for o in people if o.get("key") == a.owner]
        if not people:
            raise SystemExit(f"Власника «{a.owner}» немає в owners.json")
    elif not a.all:
        raise SystemExit("Вкажи --owner <key> або --all")

    for o in people:
        try:
            print(sync_owner(o, a.apply))
        except SystemExit as e:
            print(f"{o.get('key')}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
