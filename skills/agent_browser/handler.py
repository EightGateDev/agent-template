#!/usr/bin/env python3
"""Real headless Chrome for pages that static fetch cannot read.

WHY A WRAPPER AROUND A CLI

`agent-browser` (npm package, vercel-labs) is a global binary, so this skill does not re-implement
it. It adds `read` — open, let the page render, take the text, close. That is what almost every
real request needs (a schedule on a booking SPA, a gallery that ships as an empty shell), and doing
it by hand leaks a Chrome session every time the middle step fails. Chrome is 150-300MB, so a
leaked session is somebody else's OOM.

Everything else is passed straight through: `handler.py open|snapshot|click|type|
screenshot|eval|close …` behaves exactly like the CLI. `--guide` prints the built-in,
version-matched usage guide — read that rather than guessing flags.

WHAT IT CANNOT DO

A browser changes the client, not the address. Sites that block a server by IP (some marketplaces
answer a datacenter IP with 403 for curl, urllib AND real headless Chrome alike) answer a browser
exactly the way they answer curl. A rendering problem is fixable here; an IP block is not.

Install once: `npm install -g agent-browser`, then `HOME=<agent dir> agent-browser install`
(Chrome goes to <agent dir>/.agent-browser; add `--with-deps` as root for system libraries).
On Ubuntu 24.04 Chrome's sandbox may need `sudo sysctl -w kernel.apparmor_restrict_unprivileged_userns=0`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

BIN_CANDIDATES = (
    shutil.which("agent-browser") or "/usr/bin/agent-browser",
    "/usr/bin/agent-browser",
    "/usr/local/bin/agent-browser",
    "/usr/lib/node_modules/agent-browser/bin/agent-browser-linux-x64",
    "/usr/local/lib/node_modules/agent-browser/bin/agent-browser-linux-x64",
)
BIN = next((b for b in BIN_CANDIDATES if os.access(b, os.X_OK)), BIN_CANDIDATES[0])
# The agent's own directory: HOME is pinned to it so Chrome (installed in $HOME/.agent-browser) is found.
AGENT_DIR = Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[2])
RENDER_WAIT_SEC = 4
DEFAULT_TIMEOUT = 180
# Headless Chrome announces itself as «HeadlessChrome/…», and some shops' nginx refuses exactly that
# (403 for HeadlessChrome, 200 for the same request with a normal Chrome UA). A normal desktop UA
# unless the caller sets AGENT_BROWSER_USER_AGENT itself.
BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/156.0.0.0 Safari/537.36")
BLOCK_TITLE = re.compile(r"^\s*(?:40[13]\b|429\b|Forbidden|Access denied|Attention Required|Just a moment)", re.I)

USAGE = """usage:
  handler.py read <url> [--wait SEC] [--chars N]   open → render → text → close (one shot)
  handler.py <any agent-browser command> …         open/snapshot/click/type/eval/screenshot/close
  handler.py --guide                               full built-in command guide

examples:
  python skills/agent_browser/handler.py read https://example.com/booking
  python skills/agent_browser/handler.py open https://example.com --json
  python skills/agent_browser/handler.py eval 'document.title' --json
  python skills/agent_browser/handler.py close
"""


def run(args: list[str], timeout: int = DEFAULT_TIMEOUT) -> tuple[int, str]:
    """Invoke the CLI with HOME pinned to the agent's own Chrome profile."""
    try:
        p = subprocess.run(
            [BIN, *args], capture_output=True, text=True, timeout=timeout,
            stdin=subprocess.DEVNULL,
            env={"AGENT_BROWSER_USER_AGENT": BROWSER_UA, **os.environ, "HOME": str(AGENT_DIR)},
        )
    except FileNotFoundError:
        return 127, f"{BIN} is not installed (npm install -g agent-browser)"
    except subprocess.TimeoutExpired:
        return 124, f"timed out after {timeout}s"
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def read_page(url: str, wait: int, chars: int) -> int:
    """open → settle → innerText → close. Closes even when the middle step fails."""
    rc, out = run(["open", url, "--json"])
    if rc != 0:
        print(out.strip() or f"open failed (rc={rc})", file=sys.stderr)
        run(["close"], timeout=60)
        return 1
    try:
        import time

        time.sleep(wait)
        expr = (
            "(() => { const t = document.body ? document.body.innerText : '';"
            f" return JSON.stringify({{title: document.title, len: t.length,"
            f" text: t.replace(/\\n{{3,}}/g, '\\n\\n').slice(0, {chars})}}); }})()"
        )
        rc, out = run(["eval", expr, "--json"])
        if rc != 0:
            print(out.strip() or f"eval failed (rc={rc})", file=sys.stderr)
            return 1
        # agent-browser JSON-encodes the eval return, so the payload is a string
        # holding JSON. Two loads, never unicode_escape — that mojibakes Cyrillic.
        try:
            payload = json.loads(json.loads(out).get("data", {}).get("result", "{}"))
        except Exception:
            print(out.strip())
            return 0
        print(f"# {payload.get('title', '')}\n# {url}  ({payload.get('len', 0)} chars rendered)\n")
        print(payload.get("text", ""))
        if BLOCK_TITLE.match(payload.get("title", "")):
            print("\n(the site sent a block page, not its content — try WebFetch or another route)",
                  file=sys.stderr)
            return 1
        return 0
    finally:
        run(["close"], timeout=60)


def main() -> int:
    argv = sys.argv[1:]
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE)
        return 0
    if argv[0] == "--guide":
        rc, out = run(["skills", "get", "core", "--full"])
        print(out)
        return rc
    if argv[0] == "read":
        if len(argv) < 2:
            print(USAGE, file=sys.stderr)
            return 2
        wait, chars = RENDER_WAIT_SEC, 8000
        rest = argv[2:]
        for flag, cast in (("--wait", int), ("--chars", int)):
            if flag in rest:
                i = rest.index(flag)
                try:
                    value = cast(rest[i + 1])
                except (IndexError, ValueError):
                    print(f"{flag} needs a number", file=sys.stderr)
                    return 2
                if flag == "--wait":
                    wait = value
                else:
                    chars = value
        return read_page(argv[1], wait, chars)
    rc, out = run(argv)
    print(out, end="")
    return rc


if __name__ == "__main__":
    sys.exit(main())
