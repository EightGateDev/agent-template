#!/usr/bin/env python3
"""Memory guard — the agent's own runaway command, found while its cgroup is throttled.

The failure it handles: the agent's own script grows to hundreds of MB, the cgroup sits above
MemoryHigh but below MemoryMax, so there is no OOM, and the kernel throttles every process of the
agent (claude, the Telegram plugin, the hooks) for hours. The session looks alive while the bot
answers nothing. Killing just that script brings the agent back within a minute, with no restart.

    python3 mem_guard.py                   → the `memory` signal (read-only JSON, see assess())
    python3 mem_guard.py kill PID START    → kills that process and its children, prints JSON
    python3 mem_guard.py watch             → one tick of the guard (run by the mem-guard systemd
                                             timer every minute): decides WHEN to kill

`watch` keeps its clock in logs/mem_guard.state.json. The clock runs only while the cgroup reads
`over`. After MEM_GUARD_AFTER_S seconds (default 600) over the limit, with a killable process of at
least MEM_GUARD_MIN_MB (default 300) in the cgroup, MEM_GUARD decides:
    dry   (default) log what would be killed, kill nothing
    kill  kill it
    off   do nothing
Every decision is appended to logs/mem_guard.log and, when TELEGRAM_BOT_TOKEN and TELEGRAM_OWNER_ID
are set in the environment, sent to the owner as a short Telegram message.

assess()/kill() decide WHAT may die: only something the agent launched itself, through its Bash tool
or from its scratchpad, and never the session, the Telegram plugin, MCP servers, tmux, the launcher
or the hooks. Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path

AGENT_DIR = Path(os.environ.get("AGENT_DIR") or os.environ.get("HOME") or ".").resolve()
AGENT_HOME = Path(os.environ.get("AGENT_HOME") or AGENT_DIR).resolve()
CGROUP_ROOT = Path("/sys/fs/cgroup")

# Throttled, not merely full: page cache alone can sit at MemoryHigh without a stall. A throttled
# agent shows `full avg60` near 95 %; an idle agent near its limit shows ~0.
OVER_FRACTION = 0.97
STALL_PCT = 30.0
# What the agent launched itself: Claude Code's Bash tool runs every command from a shell snapshot,
# and background scripts live in the session scratchpad (an orphan with PPID 1 once its shell
# had exited).
LAUNCHED_BY_AGENT = ("shell-snapshots", "/scratchpad/")
# Claude Code's Grep/Glob tools exec their bundled search binary straight from the session, with no
# shell above it (a recursive `rg` over a multi-GB scratchpad can hold over a GB). Killing one only
# fails that tool call.
SEARCH_TOOLS = ("rg", "ugrep", "grep", "find")
# Never killed, whatever launched them.
PROTECTED = ("--dangerously-skip-permissions", "--channels", "--input-format", "server.ts", "vikunja",
             "tmux", "start.sh", "/hooks/", "mcp", "mempalace")
# A pid is only killed if it is still the process the watcher saw (same start, give or take ps rounding).
START_SLACK_S = 5


def _mb(value: int) -> int:
    return int(value / 1048576)


def _read(path: Path) -> str:
    try:
        return path.read_text().strip()
    except OSError:
        return ""


def processes() -> dict[int, dict]:
    """pid → {ppid, rss_mb, etimes, args, cwd} for every process of this user."""
    try:
        out = subprocess.run(["ps", "-u", str(os.getuid()), "-o", "pid=,ppid=,rss=,etimes=,args="],
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    table = {}
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5 or not parts[0].isdigit():
            continue
        pid = int(parts[0])
        try:
            cwd = os.readlink(f"/proc/{pid}/cwd")
        except OSError:
            cwd = ""
        table[pid] = {"ppid": int(parts[1]), "rss_mb": int(parts[2]) // 1024, "etimes": int(parts[3]),
                      "args": parts[4], "cwd": cwd}
    return table


def session_pid(procs: dict[int, dict]) -> int | None:
    """The agent's interactive claude, scoped by its directory (several agents may share one user)."""
    roots = (str(AGENT_DIR), str(AGENT_HOME))
    for pid, proc in procs.items():
        args = proc["args"]
        mine = any(proc["cwd"] == r or proc["cwd"].startswith(r + "/") for r in roots)
        if mine and re.search(r"(^|/)claude(\s|$)", args) and ("--channels" in args or "--continue" in args):
            return pid
    return None


def cgroup_dir(pid: int) -> Path | None:
    for line in _read(Path(f"/proc/{pid}/cgroup")).splitlines():
        if line.startswith("0::"):
            return CGROUP_ROOT / line[3:].lstrip("/")
    return None


def stall_pct(pressure: str) -> float:
    """`full avg60` of memory.pressure: the share of the last minute every process of the cgroup stalled."""
    for line in pressure.splitlines():
        if line.startswith("full"):
            match = re.search(r"avg60=([\d.]+)", line)
            return float(match.group(1)) if match else 0.0
    return 0.0


def _lineage(procs: dict[int, dict], pid: int) -> list[dict]:
    chain, seen = [], set()
    while pid in procs and pid not in seen:
        seen.add(pid)
        chain.append(procs[pid])
        pid = procs[pid]["ppid"]
    return chain


def _launched_by_agent(proc: dict) -> bool:
    """A shell snapshot or a scratchpad path in its argv. A relative path counts as what it resolves to
    from the process's own cwd: a detached `python3 -I scratchpad/x.py` started from its own directory
    has PPID 1 and no snapshot above it, yet it is still the agent's own command."""
    args, cwd = proc["args"], (proc.get("cwd") or "").rstrip("/")
    if any(mark in args for mark in LAUNCHED_BY_AGENT):
        return True
    return bool(cwd) and any("/scratchpad/" in f"{cwd}/{token}" for token in args.split()
                             if not token.startswith("/"))


def _search_tool_of_session(chain: list[dict]) -> bool:
    """A search binary whose parent is the agent's interactive claude: its Grep or Glob tool."""
    words = chain[0]["args"].split()
    if len(chain) < 2 or not words or words[0].rsplit("/", 1)[-1] not in SEARCH_TOOLS:
        return False
    parent = chain[1]["args"]
    return bool(re.search(r"(^|/)claude(\s|$)", parent)) and ("--channels" in parent or "--continue" in parent)


def killable(procs: dict[int, dict], pid: int) -> bool:
    chain = _lineage(procs, pid)
    if not chain or any(mark in chain[0]["args"] for mark in PROTECTED):
        return False
    return _search_tool_of_session(chain) or any(_launched_by_agent(proc) for proc in chain)


def pick(procs: dict[int, dict], members: set[int]) -> tuple[dict | None, dict | None]:
    """(largest killable process, largest process overall) among the cgroup's members."""
    def view(pid):
        proc = procs[pid]
        return {"pid": pid, "rss_mb": proc["rss_mb"], "etimes": proc["etimes"],
                "start": int(time.time()) - proc["etimes"], "args": proc["args"][:300]}

    inside = sorted((p for p in members if p in procs), key=lambda p: procs[p]["rss_mb"], reverse=True)
    hog = next((view(p) for p in inside if killable(procs, p)), None)
    return hog, (view(inside[0]) if inside else None)


def assess() -> dict:
    """The `memory` signal. Always `ok`: it feeds the guard, it is not a verdict."""
    procs = processes()
    pid = session_pid(procs)
    group = cgroup_dir(pid) if pid else None
    if group is None:
        return {"state": "ok", "over": False, "why": "no session cgroup"}
    high = _read(group / "memory.high")
    current = _read(group / "memory.current")
    if not high.isdigit() or not current.isdigit():
        return {"state": "ok", "over": False, "limited": False, "cgroup": group.name}
    stalled = stall_pct(_read(group / "memory.pressure"))
    over = int(current) >= OVER_FRACTION * int(high) and stalled >= STALL_PCT
    out = {"state": "ok", "limited": True, "cgroup": group.name, "current_mb": _mb(int(current)),
           "high_mb": _mb(int(high)), "stall_pct": stalled, "over": over}
    if over:
        members = {int(p) for p in _read(group / "cgroup.procs").split() if p.isdigit()}
        out["hog"], out["top"] = pick(procs, members)
    return out


def _descendants(procs: dict[int, dict], root: int) -> list[int]:
    found, frontier = [], [root]
    while frontier:
        parent = frontier.pop()
        children = [p for p, proc in procs.items() if proc["ppid"] == parent and p not in found]
        found += children
        frontier += children
    return found


def kill(pid: int, start: int) -> dict:
    """Kill `pid` and its children, but only if it is still the killable process the watcher saw."""
    procs = processes()
    proc = procs.get(pid)
    if proc is None:
        return {"killed": [], "why": "already gone"}
    if abs((int(time.time()) - proc["etimes"]) - start) > START_SLACK_S:
        return {"killed": [], "why": "pid now belongs to another process"}
    if not killable(procs, pid):
        return {"killed": [], "why": "not a command the agent launched itself"}
    session = session_pid(procs)
    group = cgroup_dir(session) if session else None
    members = {int(p) for p in _read(group / "cgroup.procs").split() if p.isdigit()} if group else set()
    if pid not in members:
        return {"killed": [], "why": "not in the agent's cgroup"}
    killed = []
    for target in _descendants(procs, pid)[::-1] + [pid]:
        try:
            os.kill(target, signal.SIGKILL)
            killed.append(target)
        except OSError:
            pass
    time.sleep(10)
    current = _read(group / "memory.current")
    return {"killed": killed, "rss_mb": proc["rss_mb"], "args": proc["args"][:300],
            "after_mb": _mb(int(current)) if current.isdigit() else None}


# ── watch: the decision of WHEN to kill ──────────────────────────────────────────────────────────
STATE_FILE = AGENT_DIR / "logs" / "mem_guard.state.json"
LOG_FILE = AGENT_DIR / "logs" / "mem_guard.log"


def _env_num(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name) or default)
    except ValueError:
        return default


def _log(line: str) -> None:
    stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a") as fh:
            fh.write(f"{stamp} {line}\n")
    except OSError:
        pass
    print(line)


def _tell_owner(text: str) -> None:
    """Short Telegram message to the owner, if the bot token and owner id are configured. Best effort."""
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_OWNER_ID", "")
    if not token or not chat:
        return
    import urllib.parse
    import urllib.request
    try:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text[:1000]}).encode()
        urllib.request.urlopen(urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage", data=data), timeout=15).read()
    except Exception:
        pass


def _load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        if state:
            STATE_FILE.write_text(json.dumps(state))
        else:
            STATE_FILE.unlink(missing_ok=True)
    except OSError:
        pass


def watch(now: float | None = None, memory: dict | None = None) -> str:
    """One tick. Returns what happened (for tests and the log)."""
    mode = (os.environ.get("MEM_GUARD") or "dry").strip().lower()
    if mode == "off":
        return "off"
    now = time.time() if now is None else now
    memory = assess() if memory is None else memory
    if not memory.get("over"):
        _save_state({})
        return "ok"
    state = _load_state()
    if "since" not in state:
        _save_state({"since": now, "told": False})
        _log(f"over its limit ({memory.get('current_mb')}/{memory.get('high_mb')} MB, "
             f"stall {memory.get('stall_pct')}%) — clock started")
        return "clock started"
    if now - state["since"] < _env_num("MEM_GUARD_AFTER_S", 600):
        return "waiting"
    why = (f"memory over the limit for {int((now - state['since']) // 60)} min: "
           f"{memory.get('current_mb')}/{memory.get('high_mb')} MB, processes stalled "
           f"{memory.get('stall_pct')}% of the time")
    hog = memory.get("hog")
    if hog and hog.get("rss_mb", 0) >= _env_num("MEM_GUARD_MIN_MB", 300):
        what = f"`{hog['args'][:140]}` ({hog['rss_mb']} MB, running {hog.get('etimes', 0) // 60} min)"
        if mode != "kill":
            msg = f"{why}. Would kill {what} (MEM_GUARD={mode}: nothing killed)"
        else:
            outcome = kill(hog["pid"], hog["start"])
            if outcome.get("killed"):
                msg = (f"{why}. Killed {what}; memory after: {outcome.get('after_mb')} MB. "
                       f"The session is alive, no restart needed.")
            else:
                msg = f"{why}. Did not kill {what}: {outcome.get('why')}"
        _log(msg)
        _tell_owner(f"[mem_guard] {msg}")
        _save_state({"since": now, "told": True})
        return msg
    if not state.get("told"):
        top = memory.get("top") or {}
        biggest = f"`{str(top.get('args', '?'))[:140]}` ({top.get('rss_mb')} MB)" if top else "unknown"
        msg = f"{why}. Nothing safe to kill; the biggest process is {biggest}"
        _log(msg)
        _tell_owner(f"[mem_guard] {msg}")
        _save_state({"since": state["since"], "told": True})
        return msg
    return "nothing safe to kill"


def main() -> None:
    if len(sys.argv) == 4 and sys.argv[1] == "kill":
        print(json.dumps(kill(int(sys.argv[2]), int(sys.argv[3])), ensure_ascii=False))
    elif len(sys.argv) == 2 and sys.argv[1] == "watch":
        watch()
    else:
        print(json.dumps(assess(), ensure_ascii=False))


if __name__ == "__main__":
    main()
