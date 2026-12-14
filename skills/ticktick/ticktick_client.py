#!/usr/bin/env python3
"""
TickTick Open API client — tasks read/write on the user's TickTick account.

Commands:
  projects                              → list projects (lists) with ids
  tasks <projectId>                     → list open tasks in a project
  create "<title>" [opts]               → create a task (Inbox if no --project)
  update <taskId> --project <id> [opts] → edit / reschedule a task
  complete <projectId> <taskId>         → mark done
  delete   <projectId> <taskId>         → delete

Options for create / update:
  --project <id>     target project (default: Inbox)
  --content "<txt>"  notes / "comment with deadline"
  --due "<ISO>"      e.g. 2026-06-20T18:00:00+0000  (or just 2026-06-20)
  --priority N       0 none · 1 low · 3 medium · 5 high
  --all-day          treat the due date as an all-day date
  --tz "<TZ>"        timeZone (default $AGENT_TIMEZONE or Asia/Dubai)

Auth: token from ticktick_auth.py (run `url` + `exchange <code>` once). See SETUP.md.
API: https://api.ticktick.com/open/v1   ·   docs: https://developer.ticktick.com
"""
import argparse
import json
import os
import sys
import urllib.request
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ticktick_auth import get_access_token  # noqa: E402

BASE_URL = "https://api.ticktick.com/open/v1"
PRIORITY = {0: "—", 1: "low", 3: "med", 5: "high"}


def api(method: str, path: str, token: str, body: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(BASE_URL + path, data=data, method=method.upper())
    req.add_header("Authorization", f"Bearer {token}")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
            return json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as e:
        print(f"ERROR {e.code}: {e.read().decode()[:300]}", file=sys.stderr)
        sys.exit(1)


def _due(args) -> dict:
    out: dict = {}
    if getattr(args, "due", None):
        v = args.due.strip()
        if len(v) == 10:  # YYYY-MM-DD → midnight
            v = v + "T00:00:00+0000"
        out["dueDate"] = v
        out["timeZone"] = args.tz or os.environ.get("AGENT_TIMEZONE", "Asia/Dubai")
        if getattr(args, "all_day", False):
            out["isAllDay"] = True
    return out


def cmd_projects(token):
    projs = api("GET", "/project", token)
    print("Projects (lists):")
    print(f"  {'(Inbox)':<26} default — create without --project")
    for p in projs if isinstance(projs, list) else []:
        print(f"  {p.get('id', ''):<26} {p.get('name', '—')}")


def cmd_tasks(token, project_id):
    data = api("GET", f"/project/{project_id}/data", token)
    tasks = data.get("tasks", []) if isinstance(data, dict) else []
    name = data.get("project", {}).get("name", project_id) if isinstance(data, dict) else project_id
    if not tasks:
        print(f"No open tasks in {name}.")
        return
    print(f"Tasks in {name} ({len(tasks)}):")
    for t in tasks:
        due = t.get("dueDate", "")[:16].replace("T", " ") if t.get("dueDate") else ""
        pr = PRIORITY.get(t.get("priority", 0), "")
        print(f"  {t.get('id', ''):<26} [{pr:>4}] {due:<16} {t.get('title', '—')}")


def cmd_create(token, args):
    body: dict = {"title": args.title}
    if args.project:
        body["projectId"] = args.project
    if args.content:
        body["content"] = args.content
    if args.priority is not None:
        body["priority"] = args.priority
    body.update(_due(args))
    res = api("POST", "/task", token, body)
    print(f"[+] Created: {res.get('id', '?')}  {res.get('title', args.title)}")


def cmd_update(token, args):
    body: dict = {"id": args.task_id, "projectId": args.project}
    if args.title:
        body["title"] = args.title
    if args.content:
        body["content"] = args.content
    if args.priority is not None:
        body["priority"] = args.priority
    body.update(_due(args))
    res = api("POST", f"/task/{args.task_id}", token, body)
    print(f"[+] Updated: {res.get('id', args.task_id)}  {res.get('title', '')}")


def cmd_complete(token, args):
    api("POST", f"/project/{args.project_id}/task/{args.task_id}/complete", token, {})
    print(f"[+] Completed: {args.task_id}")


def cmd_delete(token, args):
    api("DELETE", f"/project/{args.project_id}/task/{args.task_id}", token)
    print(f"[+] Deleted: {args.task_id}")


def _add_task_opts(sp, with_project_required=False):
    if with_project_required:
        sp.add_argument("--project", required=True, help="Project id the task belongs to")
    else:
        sp.add_argument("--project", help="Project id (default: Inbox)")
    sp.add_argument("--content", help="Notes / comment with deadline")
    sp.add_argument("--due", help="ISO due, e.g. 2026-06-20T18:00:00+0000 or 2026-06-20")
    sp.add_argument("--priority", type=int, choices=[0, 1, 3, 5])
    sp.add_argument("--all-day", action="store_true", dest="all_day")
    sp.add_argument("--tz", help="timeZone (default $AGENT_TIMEZONE or Asia/Dubai)")


def main():
    p = argparse.ArgumentParser(description="TickTick Open API client")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("projects", help="List projects (lists) with ids")

    pt = sub.add_parser("tasks", help="List open tasks in a project")
    pt.add_argument("project_id")

    pc = sub.add_parser("create", help="Create a task")
    pc.add_argument("title")
    _add_task_opts(pc)

    pu = sub.add_parser("update", help="Edit / reschedule a task (needs --project)")
    pu.add_argument("task_id")
    pu.add_argument("--title")
    _add_task_opts(pu, with_project_required=True)

    pco = sub.add_parser("complete", help="Mark a task done")
    pco.add_argument("project_id")
    pco.add_argument("task_id")

    pd = sub.add_parser("delete", help="Delete a task")
    pd.add_argument("project_id")
    pd.add_argument("task_id")

    args = p.parse_args()
    token = get_access_token()

    {
        "projects": lambda: cmd_projects(token),
        "tasks": lambda: cmd_tasks(token, args.project_id),
        "create": lambda: cmd_create(token, args),
        "update": lambda: cmd_update(token, args),
        "complete": lambda: cmd_complete(token, args),
        "delete": lambda: cmd_delete(token, args),
    }[args.cmd]()


if __name__ == "__main__":
    main()
