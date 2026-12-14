#!/usr/bin/env python3
"""Agent-facing pulse CLI + shared state/log helpers (worker imports these).

  pulse.py next "<+30m|+18h|+2d | YYYY-MM-DDTHH:MM | tomorrow HH:MM>" [--note "чому"]
  pulse.py log  "wrote: причина" | "silent: причина"
  pulse.py status

The NEXT time is the agent's own decision — that is the whole point (no
hardcoded cadence anywhere). Times without a zone are the OWNER's local time
(AGENT_TIMEZONE). State lives in $AGENT_DIR/proactive/pulse_state.json.
"""
from __future__ import annotations
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

LOG_MAX_BYTES = 262_144  # ~256KB ring, same policy as vikunja-reminder.log

_REL_RE = re.compile(r"^\+(\d+)([mhd])$")
_TOMORROW_RE = re.compile(r"^tomorrow\s+(\d{1,2}):(\d{2})$", re.IGNORECASE)


def _tz():
    name = os.environ.get("AGENT_TIMEZONE") or os.environ.get("TZ") or ""
    if name:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo


def _agent_dir() -> Path:
    return Path(os.environ.get("AGENT_DIR") or Path.cwd())


def parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s.replace("Z", "+00:00"))


def parse_when(s: str, tz, now_utc: datetime) -> datetime:
    """'+30m/+18h/+2d' | 'YYYY-MM-DDTHH:MM' (owner-local) | 'tomorrow HH:MM' → aware UTC."""
    s = (s or "").strip()
    m = _REL_RE.match(s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        delta = {"m": timedelta(minutes=n), "h": timedelta(hours=n), "d": timedelta(days=n)}[unit]
        return now_utc + delta
    m = _TOMORROW_RE.match(s)
    if m:
        hh, mm = int(m.group(1)), int(m.group(2))
        if hh > 23 or mm > 59:
            raise ValueError(f"не розпізнав час: {s!r} (години 0-23, хвилини 0-59)")
        local = now_utc.astimezone(tz) + timedelta(days=1)
        local = local.replace(hour=hh, minute=mm, second=0, microsecond=0)
        return local.astimezone(timezone.utc)
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        raise ValueError(f"не розпізнав час: {s!r} (формати: +30m/+18h/+2d, YYYY-MM-DDTHH:MM, tomorrow HH:MM)")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    dt = dt.astimezone(timezone.utc)
    if dt <= now_utc:
        raise ValueError(f"час у минулому: {s!r}")
    return dt


def load_state(agent_dir: Path) -> dict:
    try:
        return json.loads((agent_dir / "proactive" / "pulse_state.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(agent_dir: Path, state: dict) -> None:
    p = agent_dir / "proactive" / "pulse_state.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")


def log_line(agent_dir: Path, msg: str) -> None:
    """Append one timestamped line to the agent-readable pulse log (ring-trimmed)."""
    line = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ ") + msg
    print(line, file=sys.stderr)
    try:
        f = agent_dir / "logs" / "proactive.log"
        f.parent.mkdir(parents=True, exist_ok=True)
        if f.exists() and f.stat().st_size > LOG_MAX_BYTES:
            tail = f.read_bytes()[-(LOG_MAX_BYTES // 2):]
            f.write_bytes(b"...[trimmed]\n" + tail)
        with f.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def wrote_local_dates(agent_dir: Path, tz, days: int = 3) -> set:
    """Owner-local dates on which the agent logged `decision: wrote`.

    The log stamps UTC, so the date is the CONVERTED one — comparing the raw string would
    close the day hours early or late on every box that is not on UTC. Only the tail is read: the ring log is 256KB and the answer only ever
    concerns the last couple of days.
    """
    out: set = set()
    f = agent_dir / "logs" / "proactive.log"
    try:
        raw = f.read_bytes()[-65536:].decode("utf-8", errors="replace")
    except Exception:
        return out
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    for line in raw.splitlines():
        if "decision: wrote" not in line:
            continue
        try:
            ts = datetime.strptime(line[:20], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        except Exception:
            continue
        if ts >= cutoff:
            out.add(ts.astimezone(tz).date())
    return out


def main(argv: list[str] | None = None, agent_dir: Path | None = None,
         tz=None, now_utc: datetime | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    agent_dir = agent_dir or _agent_dir()
    tz = tz or _tz()
    now_utc = now_utc or datetime.now(timezone.utc)
    if not argv:
        print("використання: pulse.py next '<+30m|+18h|+2d | YYYY-MM-DDTHH:MM | tomorrow HH:MM>' [--note 'чому'] | log 'wrote|silent: причина' | status")
        return 2
    cmd, args = argv[0], argv[1:]

    if cmd == "next":
        note = ""
        if "--note" in args:
            i = args.index("--note")
            note = args[i + 1] if i + 1 < len(args) else ""
            args = args[:i]
        if not args:
            print("використання: pulse.py next '<+18h|ISO|tomorrow HH:MM>' [--note 'чому']")
            return 2
        try:
            when = parse_when(args[0], tz, now_utc)
        except ValueError as e:
            print(f"ПОМИЛКА: {e}")
            return 1
        state = load_state(agent_dir)
        state.update({
            "next_pulse_at": when.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "set_at": now_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "set_by": "agent", "note": note,
        })
        save_state(agent_dir, state)
        local = when.astimezone(tz)
        log_line(agent_dir, f"next set by agent → {local.strftime('%Y-%m-%d %H:%M %Z')}"
                            + (f" ({note})" if note else ""))
        print(f"наступний пульс: {local.strftime('%Y-%m-%d %H:%M %Z')}")
        return 0

    if cmd == "log":
        if not args:
            print("використання: pulse.py log 'wrote|silent: причина'")
            return 2
        log_line(agent_dir, f"decision: {args[0]}")
        print("ok")
        return 0

    if cmd == "status":
        state = load_state(agent_dir)
        if not state.get("next_pulse_at"):
            print("стан порожній — наступний пульс призначить воркер (fallback ~24h)")
            return 0
        local = parse_iso(state["next_pulse_at"]).astimezone(tz)
        print(f"наступний пульс: {local.strftime('%Y-%m-%d %H:%M %Z')} "
              f"(set_by={state.get('set_by')}, note={state.get('note', '')!r})")
        return 0

    print(f"невідома команда: {cmd}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
