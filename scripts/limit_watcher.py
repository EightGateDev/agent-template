#!/usr/bin/env python3
"""Limit-modal watcher — systemd timer, every ~30s.

When the agent hits the Claude usage limit it shows a blocking modal:

    What do you want to do?
    ❯ 1. Stop and wait for limit to reset
      2. Add funds to continue with usage credits
      3. Upgrade your plan
    Enter to confirm · Esc to cancel

Left alone the agent HANGS on it forever. This watcher auto-selects option 1
("Stop and wait for limit to reset") so Claude waits and AUTO-RESUMES when the quota
window resets — instead of needing a human. Owner-silent (tmux send-keys).

This watcher only RECOVERS (it reports nothing anywhere).
"""
from __future__ import annotations
import os
import subprocess
import sys
import time
from pathlib import Path

# scripts/limit_watcher.py → parents[1] = agent root
AGENT_DIR = Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[1])


def session_name() -> str:
    env = dict(os.environ)
    f = AGENT_DIR / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            s = line.strip()
            if "=" in s and not s.startswith("#"):
                k, v = s.split("=", 1)
                env.setdefault(k.strip(), v.strip().strip("\"'"))
    return env.get("TMUX_SESSION") or env.get("AGENT_NAME") or AGENT_DIR.name


def capture(session: str) -> str:
    try:
        return subprocess.run(
            ["tmux", "capture-pane", "-t", session, "-p"],
            capture_output=True, text=True, timeout=5,
        ).stdout or ""
    except Exception:
        return ""


def main() -> None:
    session = session_name()
    low = capture(session).lower()

    # Act ONLY while the usage-limit modal is actually displayed and awaiting a choice.
    # ("stop and wait for limit" is unique to this modal; the second marker confirms the
    #  interactive chooser is up, so we never type "1" into a normal chat input.)
    is_limit_modal = ("stop and wait for limit" in low) and (
        "what do you want to do" in low or "esc to cancel" in low
    )
    if not is_limit_modal:
        return

    # Option 1 (the default ❯) = "Stop and wait for limit to reset" → auto-resume on reset.
    try:
        subprocess.run(["tmux", "send-keys", "-t", session, "1"],
                       check=True, capture_output=True, timeout=5)
        time.sleep(0.3)
        subprocess.run(["tmux", "send-keys", "-t", session, "Enter"],
                       check=True, capture_output=True, timeout=5)
        print("[limit] usage-limit modal — selected 'Stop and wait for limit to reset'", flush=True)
    except Exception as e:
        print(f"[limit] send-keys failed: {e}", file=sys.stderr)


if __name__ == "__main__":
    main()
