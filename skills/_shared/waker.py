#!/usr/bin/env python3
"""Shared tmux waker primitives — the readiness gate and the prompt inject.

WHY THIS MODULE EXISTS

Background workers wake the agent's MAIN tmux session by typing a prompt
into it. Each one used to carry its OWN copy of the same two functions:

    skills/proactive/pulse_worker.py    — proactive pulse
    skills/vikunja/reminder_worker.py   — task reminders
    skills/followup/worker.py           — owner follow-up

Copies drift: the gate string ("bypass permissions on" / "esc to interrupt"),
the 5s capture-pane timeout, and the send-keys → sleep → Enter sequence are all
tuned against real tmux/Claude behaviour, and every time one copy was corrected
the others kept the old behaviour. A waker that fails silently is expensive:
these workers carry proactive messages, reminders and follow-ups, and when one
stops firing nobody gets an error — the agent just goes quiet.

WHAT IS SHARED AND WHAT IS DELIBERATELY NOT

`session_ready` was identical in every worker, so it lives here.

WHAT "BUSY" MEANS

`turn_running` reads two markers: the footer's «esc to interrupt» and the spinner
row («✶ Perusing… (35s · ↓ 50 tokens)»). Claude Code drops the footer hint whenever
a statusLine is configured, so the footer alone reads a busy agent as idle in the
middle of a turn, and a Vikunja reminder would land inside a long turn.
The same function lives in scripts/mcp_watchdog.py. `python3 waker.py busy <session>`
exposes it to shell watchdogs.

`wake_session` has identical mechanics in every worker but a DIFFERENT failure log in
each (logs/followup.log, logs/proactive.log, logs/vikunja-reminder.log). Those logs are
the agent's only ground truth for "why didn't my reminder fire?", so they must not be
merged into one file. Hence `log` is a REQUIRED callable argument — each waker keeps
its own sink and prefix.

`log` has no default ON PURPOSE: a no-op default would silently eat "wake failed".

Deliberately NOT moved here: `load_env()`, the AGENT_DIR default, and the tmux
session-name resolution — they differ between workers.

IMPORT RECIPE (systemd runs these workers by absolute path, so the skills/
directory is never on sys.path — the insert is required):

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
    from waker import session_ready, wake_session as _wake_session

Keep that insert ABOVE any existing `sys.path.insert(0, ...parent)` so the
skill's own directory stays first and `_shared` can never shadow a sibling
module of the skill.
"""
from __future__ import annotations

import subprocess
import sys
import time
from typing import Callable

#: The frames Claude Code's spinner cycles through — the same in 2.1.207 and 2.1.287
#: (✳ on terminals that draw it, * on the rest).
SPINNER_GLYPHS = "·✢✳✶✻✽*"


def turn_running(pane: str) -> bool:
    """True while Claude Code works on a turn. Either marker is enough.

    «esc to interrupt» in the footer is the old one, but Claude Code leaves it out whenever a
    statusLine is configured (2.1.207 through 2.1.287 alike), and then a busy footer reads
    exactly like an idle one. The spinner row stays for the whole turn, tool runs included: a
    frame glyph in column 0, a verb, an ellipsis — «✶ Perusing… (35s · ↓ 50 tokens)». The row
    a finished turn leaves, «✻ Cooked for 1m 26s», has digits and no ellipsis, and the agent's
    own text is indented, so neither reads as a turn. Every copy of this function is held to
    the same panes by services/builder-worker/tests/test_claude_turn_detect.py.
    """
    if "esc to interrupt" in pane.lower():
        return True
    for line in pane.splitlines():
        if len(line) < 4 or line[0] not in SPINNER_GLYPHS or line[1] != " ":
            continue
        verb, ellipsis, _rest = line[2:].partition("…")
        if not ellipsis or not verb or verb[0].isspace() or len(verb) > 60:
            continue
        if any(ch.isdigit() or ch == "·" for ch in verb):
            continue
        return True
    return False


def _capture(session: str) -> str | None:
    try:
        return subprocess.run(
            ["tmux", "capture-pane", "-t", session, "-p"],
            capture_output=True, text=True, timeout=5,
        ).stdout or ""
    except Exception:
        return None


def session_ready(session: str) -> bool:
    """True only when Claude is idle at the prompt (not generating, not in bash crash)."""
    out = _capture(session)
    if out is None:
        return False
    # "bypass permissions on" is unique text visible when Claude waits at the prompt
    return ("bypass permissions on" in out) and not turn_running(out)


def session_busy(session: str) -> bool:
    """True while a turn runs in `session`. A pane that cannot be read proves nothing: False."""
    out = _capture(session)
    return bool(out) and turn_running(out)


def cli(argv: list[str]) -> int:
    """`python3 waker.py busy <session>` — prints «busy» and exits 0 while a turn runs,
    prints «idle» and exits 1 otherwise.

    For shell watchdogs that cannot import this module: a shell watchdog can gate
    its restart on it, so one detector serves the python wakers and the shell.
    Callers compare the printed word, not just the exit code: a waker.py from before this
    command exits 0 when run as a script, and "always busy" would switch the restart off.
    """
    if len(argv) == 2 and argv[0] == "busy":
        busy = session_busy(argv[1])
        print("busy" if busy else "idle")
        return 0 if busy else 1
    print("usage: waker.py busy <tmux-session>", file=sys.stderr)
    return 2


def wake_session(session: str, text: str, log: Callable[[str], None]) -> bool:
    """Inject text as a prompt into the running tmux session.

    `-l` sends the text literally (no key-name interpretation), then a short
    pause lets the TUI settle before Enter submits it — sending both in one
    burst loses the prompt. `log` is called with "wake failed: <err>" and is
    required: see the module docstring.
    """
    try:
        subprocess.run(
            ["tmux", "send-keys", "-t", session, "-l", text],
            check=True, capture_output=True, timeout=5,
        )
        time.sleep(0.3)
        subprocess.run(
            ["tmux", "send-keys", "-t", session, "Enter"],
            check=True, capture_output=True, timeout=5,
        )
        return True
    except Exception as e:
        log(f"wake failed: {e}")
        return False


if __name__ == "__main__":
    sys.exit(cli(sys.argv[1:]))
