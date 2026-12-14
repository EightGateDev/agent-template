#!/usr/bin/env python3
"""run_limited — run a heavy one-off command with its own memory and time ceiling.

Why: an image render started from the agent's Bash tool can grow past 1 GB, push the agent's cgroup
over MemoryHigh and make the kernel throttle the whole session (claude, the Telegram plugin) for
many minutes, until scripts/mem_guard.py kills it. Under a ceiling the same command just fails fast
with MemoryError and the session never notices.

    python3 scripts/run_limited.py [--mem 700] [--timeout 600] -- python3 my_render.py a.svg
    python3 scripts/run_limited.py -- .venv/bin/python - <<'EOF'   (stdin passes through)

--mem caps the address space (RLIMIT_AS, MB) of the command and its children; --timeout kills the
whole process group. Exit code is the command's own; 124 on timeout, and a one-line hint on stderr
when it died of memory. For Python, image tools, ffmpeg. NOT for node/bun: they reserve gigabytes of
virtual memory up front and won't start under RLIMIT_AS. Stdlib only.
"""
from __future__ import annotations

import argparse
import os
import resource
import signal
import subprocess
import sys
import threading

MEMORY_MARKERS = ("MemoryError", "Cannot allocate memory", "std::bad_alloc", "out of memory")


def limits(mem_mb: int):
    def apply():
        os.setpgrp()
        cap = mem_mb * 1048576
        resource.setrlimit(resource.RLIMIT_AS, (cap, cap))
        os.nice(10)
    return apply


def run(cmd: list[str], mem_mb: int, timeout: float, err=sys.stderr) -> int:
    proc = subprocess.Popen(cmd, preexec_fn=limits(mem_mb), stderr=subprocess.PIPE)
    timed_out = threading.Event()

    def kill():
        timed_out.set()
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    timer = threading.Timer(timeout, kill)
    timer.start()
    tail = b""
    try:
        for chunk in iter(lambda: proc.stderr.read1(65536), b""):
            sys.stderr.buffer.write(chunk)
            sys.stderr.buffer.flush()
            tail = (tail + chunk)[-8192:]
        rc = proc.wait()
    finally:
        timer.cancel()
    if timed_out.is_set():
        print(f"run_limited: killed after {timeout:.0f}s (--timeout)", file=err)
        return 124
    text = tail.decode("utf-8", "ignore")
    if rc != 0 and (rc == -signal.SIGSEGV or any(m in text for m in MEMORY_MARKERS)):
        print(f"run_limited: hit the {mem_mb} MB ceiling — make the job smaller (render at ≤1000 px, "
              f"one file at a time), don't raise --mem past 900", file=err)
    return rc if rc >= 0 else 128 - rc


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--mem", type=int, default=700, help="address-space ceiling, MB (default 700)")
    ap.add_argument("--timeout", type=float, default=600, help="seconds before the job is killed (default 600)")
    ap.add_argument("cmd", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    cmd = args.cmd[1:] if args.cmd[:1] == ["--"] else args.cmd
    if not cmd:
        ap.error("no command after --")
    return run(cmd, args.mem, args.timeout)


if __name__ == "__main__":
    sys.exit(main())
