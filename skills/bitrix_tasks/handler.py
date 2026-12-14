#!/usr/bin/env python3
"""Bitrix24 task management via REST API.

Usage: python handler.py <action> [args...]
Actions: list, create <title> <description>, complete <task_id>, get <task_id>
Env:   BITRIX_WEBHOOK_URL (e.g. https://mycompany.bitrix24.com/rest/1/abc123/)
"""
import sys
import os
import json
import urllib.request
import urllib.parse

WEBHOOK = os.environ.get("BITRIX_WEBHOOK_URL", "").rstrip("/")


def _call(method: str, params: dict = {}) -> dict:
    if not WEBHOOK:
        raise RuntimeError("BITRIX_WEBHOOK_URL not set. Add it to agent secrets.")
    url = f"{WEBHOOK}/{method}"
    payload = urllib.parse.urlencode({"params": json.dumps(params)} if params else {}).encode()
    req = urllib.request.Request(url, data=payload or None, method="POST" if payload else "GET")
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def list_tasks(responsible_id: int = 0) -> str:
    params = {"filter": {"RESPONSIBLE_ID": responsible_id}} if responsible_id else {}
    result = _call("tasks.task.list", params)
    tasks = result.get("result", {}).get("tasks", [])
    if not tasks:
        return "No tasks found."
    return "\n".join(f"- [{t['id']}] {t['title']} ({t['status']})" for t in tasks[:20])


def create_task(title: str, description: str = "", responsible_id: int = 0) -> str:
    fields = {"TITLE": title, "DESCRIPTION": description}
    if responsible_id:
        fields["RESPONSIBLE_ID"] = responsible_id
    result = _call("tasks.task.add", {"fields": fields})
    task_id = result.get("result", {}).get("task", {}).get("id")
    return f"Created task #{task_id}: {title}"


def complete_task(task_id: int) -> str:
    _call("tasks.task.complete", {"taskId": task_id})
    return f"Task #{task_id} completed."


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "list"
    try:
        if action == "list":
            print(list_tasks())
        elif action == "create" and len(sys.argv) >= 3:
            desc = " ".join(sys.argv[3:]) if len(sys.argv) > 3 else ""
            print(create_task(sys.argv[2], desc))
        elif action == "complete" and len(sys.argv) > 2:
            print(complete_task(int(sys.argv[2])))
        else:
            print("Actions: list | create <title> [description] | complete <task_id>")
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)
