#!/usr/bin/env python3
"""Make the pinned vikunja-mcp 0.1.0 show a task's due TIME, not only its date.

0.1.0 prints every due date as `YYYY-MM-DD` (`toISOString().split('T')[0]`) — in task_get,
task_list, task_create and task_update alike. The stored due_date keeps the time and the
reminder fires on it, but the agent cannot see it: it sets a reminder for 19:00, sees only
`2026-11-25` and cannot confirm the hour to the owner.

The patch adds `formatDueDate()` to dist/tools/helpers.js and routes the four due-date spots to
it: `2026-11-25 20:00 Europe/Kyiv (2026-11-25T18:00:00Z)` — local time in AGENT_TIMEZONE (else
TZ, else UTC) plus the raw UTC value. Vikunja's "no due date" (`0001-01-01…`) prints as None.

Run by start_mcp.sh before every MCP start. Idempotent (marker), touches only 0.1.0 copies in the
npx cache, writes only to stderr (stdout of start_mcp.sh is the MCP pipe), never fails the launch.

  python3 skills/vikunja/patch_mcp_due_time.py [--install] [--check]
"""
from __future__ import annotations

import glob
import json
import os
import subprocess
import sys

PKG = "@aimbitgmbh/vikunja-mcp"
VERSION = "0.1.0"
MARK = "/* agent-template:due-time */"

HELPER_FN = MARK + r"""
function formatDueDate(dateStr) {
    if (!dateStr || String(dateStr).startsWith('0001-'))
        return 'None';
    const date = new Date(dateStr);
    if (isNaN(date.getTime()))
        return String(dateStr);
    const utc = date.toISOString().replace('.000Z', 'Z');
    const tz = process.env.AGENT_TIMEZONE || process.env.TZ || 'UTC';
    try {
        const p = {};
        for (const x of new Intl.DateTimeFormat('en-CA', { timeZone: tz, year: 'numeric', month: '2-digit',
            day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' }).formatToParts(date))
            p[x.type] = x.value;
        return `${p.year}-${p.month}-${p.day} ${p.hour}:${p.minute} ${tz} (${utc})`;
    }
    catch {
        return utc;
    }
}
"""

# (file, old, new, expected count)
EDITS = [
    ("helpers.js", "exports.formatDate = formatDate;",
     "exports.formatDate = formatDate;\nexports.formatDueDate = formatDueDate;", 1),
    ("helpers.js", "Due: ${formatDate(task.due_date)}", "Due: ${formatDueDate(task.due_date)}", 2),
    ("tasks.js", "Due Date: ${task.due_date.split('T')[0]}",
     "Due Date: ${(0, helpers_js_1.formatDueDate)(task.due_date)}", 1),
    ("tasks.js", "taskBefore.due_date?.split('T')[0], taskAfter.due_date?.split('T')[0]",
     "(0, helpers_js_1.formatDueDate)(taskBefore.due_date), (0, helpers_js_1.formatDueDate)(taskAfter.due_date)", 1),
]


def log(msg: str) -> None:
    print(f"[vikunja-due-time] {msg}", file=sys.stderr)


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
    tools = os.path.join(pkg_dir, "dist", "tools")
    src = {}
    for name in ("helpers.js", "tasks.js"):
        with open(os.path.join(tools, name), encoding="utf-8") as f:
            src[name] = f.read()
    if MARK in src["helpers.js"]:
        return "already"
    new = dict(src)
    for name, old, rep, n in EDITS:
        found = new[name].count(old)
        if found != n:
            return f"mismatch: {name} has {found}× {old[:40]!r}, expected {n}"
        new[name] = new[name].replace(old, rep)
    anchor = "function formatDate(dateStr) {"
    if new["helpers.js"].count(anchor) != 1:
        return "mismatch: helpers.js formatDate anchor"
    new["helpers.js"] = new["helpers.js"].replace(anchor, HELPER_FN + anchor)
    if check:
        return "would-patch"
    for name in ("tasks.js", "helpers.js"):  # helpers last: its MARK means "done"
        path = os.path.join(tools, name)
        tmp = path + ".eg-tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(new[name])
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
