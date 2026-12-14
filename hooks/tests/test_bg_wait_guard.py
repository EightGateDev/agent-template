#!/usr/bin/env python3
"""Tests for bg_wait_guard — `pgrep -f`/`pkill -f` that would match its own shell must be denied.

Self-contained: `python test_bg_wait_guard.py`; also pytest-collectable.
"""
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bg_wait_guard as g  # noqa: E402

# Typical waiters that hang a turn (pgrep matches the command line of the waiter itself).
WAITER_LOOP = ('while pgrep -f "refill_job.py --from 2026-01-01 --to 2026-01-11 --user alice"; '
             'do sleep 10; done; echo done')
WAITER_SCRATCH = ('while pgrep -f "scratchpad/send_job.py" >/dev/null; do sleep 10; done; '
             'S=/tmp/x/scratchpad; grep -v \'^OK\' $S/send_job.log')

DENY = [
    WAITER_LOOP,
    WAITER_SCRATCH,
    "until ! pgrep -f send_job.py; do sleep 5; done",
    "if pgrep -fa uvicorn >/dev/null; then echo up; fi",
    "pkill -f 'python3 skills/lp_crm/recount_month.py'",
    "/usr/bin/pgrep --full worker_loop.py",
    "sleep 1 && pgrep -u agent -f send_job.py",
    # brackets, but the plain text stands elsewhere in the same command — still matches itself
    "for p in $(pgrep -f '[_]tmp_announce_job'); do kill $p; done; rm -f _tmp_announce_job.py",
]
ALLOW = [
    'while pgrep -f "[s]end57.py" >/dev/null; do sleep 10; done',
    "python3 send_job.py & PID=$!; wait $PID",
    "while kill -0 $PID 2>/dev/null; do sleep 5; done",
    "pgrep -x claude",
    "pgrep -fx 'bun server.ts'",
    'pgrep -f "$PATTERN"',
    "pgrep bun",
    "ps -eo pid,args | grep send_job",
    "cat skills/send_pgrep_notes.md",
    'while pgrep -f send_job.py; do sleep 5; done  # ap:pgrep-self-ok',
    "",
]


def run(command):
    buf = io.StringIO()
    old_in, old_out = sys.stdin, sys.stdout
    sys.stdin = io.StringIO(json.dumps({"tool_name": "Bash", "tool_input": {"command": command}}))
    sys.stdout = buf
    try:
        g.main()
    finally:
        sys.stdin, sys.stdout = old_in, old_out
    return json.loads(buf.getvalue() or "{}")


def denied(out):
    return (out.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"


def test_real_waiters_and_self_matches_are_denied():
    for cmd in DENY:
        assert denied(run(cmd)), cmd


def test_safe_forms_pass():
    for cmd in ALLOW:
        assert not denied(run(cmd)), cmd


def test_reason_names_the_pattern_and_the_bracket_fix():
    reason = run(WAITER_SCRATCH)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "scratchpad/send_job.py" in reason and "[s]cratchpad/send_job.py" in reason and "kill -0" in reason


def test_other_tools_untouched():
    buf = io.StringIO()
    old_in, old_out = sys.stdin, sys.stdout
    sys.stdin = io.StringIO(json.dumps({"tool_name": "Write", "tool_input": {"content": WAITER_LOOP}}))
    sys.stdout = buf
    try:
        g.main()
    finally:
        sys.stdin, sys.stdout = old_in, old_out
    assert json.loads(buf.getvalue()) == {}


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            try:
                fn()
                print("ok  ", name)
            except AssertionError as e:
                fails += 1
                print("FAIL", name, e)
    sys.exit(1 if fails else 0)
