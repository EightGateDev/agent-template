#!/usr/bin/env python3
"""Make the pinned vikunja-mcp 0.1.0 `task_update` stop wiping a task's recurrence.

0.1.0 builds the update body from title/description/done/due_date/priority/percent_done only, and
Vikunja's `POST /tasks/{id}` REPLACES the task: everything missing from the body is zeroed. So any
`task_update` — even «поправ опис» — sets `repeat_after` to 0 and drops start/end date, colour and
reminders. Typical failure: the agent re-words the description of a daily task, the background
worker takes it for a one-off, closes it after the next run, and the daily job goes silent.

The patch copies `repeat_after`, `repeat_mode`, `start_date`, `end_date`, `hex_color` and
`reminders` from the task as it was before the edit. It does NOT do so when the call itself says
`done: true`: that is the agent closing the task, and `close_task.py` (rep:→ repeat_after=0 → done)
and the legacy «done обнуляє повтор» keep working as they did.

Run by start_mcp.sh before every MCP start. Idempotent (marker), touches
only 0.1.0 copies in the npx cache, writes only to stderr (stdout is the MCP pipe), never fails
the launch. Independent of patch_mcp_due_time.py: its own marker, its own all-or-nothing edit.

  python3 skills/vikunja/patch_mcp_keep_recurrence.py [--install] [--check]
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys

PKG = "@aimbitgmbh/vikunja-mcp"
VERSION = "0.1.0"
MARK = "/* agent-template:keep-recurrence */"

OLD = """        // Update task
        const taskAfter = await client.updateTask(params.id, updateData);"""

NEW = """        """ + MARK + """
        if (params.done !== true) {
            for (const k of ['repeat_after', 'repeat_mode', 'start_date', 'end_date', 'hex_color', 'reminders']) {
                if (taskBefore[k] !== undefined && taskBefore[k] !== null)
                    updateData[k] = taskBefore[k];
            }
        }
        // Update task
        const taskAfter = await client.updateTask(params.id, updateData);"""


def log(msg: str) -> None:
    print(f"[vikunja-keep-recurrence] {msg}", file=sys.stderr)


def package_dirs() -> list[str]:
    home = os.path.expanduser("~")
    out = []
    for pj in glob.glob(os.path.join(home, ".npm/_npx/*/node_modules", PKG, "package.json")):
        try:
            if json.load(open(pj, encoding="utf-8")).get("version") == VERSION:
                out.append(os.path.dirname(pj))
        except Exception:
            continue
    return out


def patch_dir(pkg_dir: str, check: bool = False) -> str:
    """'patched' | 'already' | 'would-patch' | 'mismatch: …'. All-or-nothing per package."""
    path = os.path.join(pkg_dir, "dist", "tools", "tasks.js")
    with open(path, encoding="utf-8") as f:
        src = f.read()
    if MARK in src:
        return "already"
    found = src.count(OLD)
    if found != 1:
        return f"mismatch: tasks.js has {found}× the task_update call, expected 1"
    if check:
        return "would-patch"
    tmp = path + ".eg-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(src.replace(OLD, NEW))
    os.replace(tmp, path)
    return "patched"


def install() -> None:
    """Fetch the pinned package into the npx cache so the very first start is patched too."""
    try:
        subprocess.run(["npm", "exec", "--yes", f"--package={PKG}@{VERSION}", "--", "true"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       timeout=120, check=False)
    except Exception as e:
        log(f"install skipped: {e}")


def main() -> int:
    check = "--check" in sys.argv
    dirs = package_dirs()
    if not dirs and "--install" in sys.argv and not check:
        install()
        dirs = package_dirs()
    if not dirs:
        log(f"no {PKG}@{VERSION} in the npx cache — nothing to patch")
        return 0
    for d in dirs:
        try:
            log(f"{patch_dir(d, check)}: {d}")
        except Exception as e:
            log(f"error: {d}: {e}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
