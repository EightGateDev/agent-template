"""mcp_watchdog + overflow: a fresh session with a handoff only on the verdict «reset»."""
import json
import time

import pytest

import mcp_watchdog as mw
from test_context_overflow import T0, boundary, ok, ptl, user, write


@pytest.fixture
def box(tmp_path, monkeypatch):
    agent = tmp_path / "opt" / "agent"
    project = agent / ".claude" / "projects" / "-opt-agent"
    project.mkdir(parents=True)
    monkeypatch.setattr(mw, "AGENT_DIR", agent)
    monkeypatch.setattr(mw, "PROJECTS_DIR", agent / ".claude" / "projects")
    monkeypatch.setattr(mw, "STATE_PATH", agent / "logs" / "mcp_watchdog.state")
    monkeypatch.setattr(mw, "LOG_PATH", agent / "logs" / "mcp_watchdog.log")
    monkeypatch.setattr(mw, "OVERFLOW_MODE", "on")
    monkeypatch.setattr(mw, "claude_pid", lambda: 4242)
    monkeypatch.setattr(mw, "claude_is_busy", lambda: False)
    alive = {"pid": True}
    kills = []

    def fake_kill(pid, sig):
        kills.append(sig)
        if sig in (mw.signal.SIGTERM, mw._SIGKILL):
            alive["pid"] = False

    monkeypatch.setattr(mw.os, "kill", fake_kill)
    monkeypatch.setattr(mw, "_alive", lambda pid: alive["pid"])
    typed = []
    monkeypatch.setattr(mw, "_type_line", lambda text: typed.append(text) or True)
    return {"agent": agent, "project": project, "kills": kills, "typed": typed}


def wedge(project, now):
    first = now - 14 * 60
    entries = [user(first - 120), ok(first - 91, 988_579), boundary(first - 2, 2_415_005, 1_435_910)]
    entries += [ptl(first + m * 60) for m in range(14)]
    path = write(project / "73d21cb1.jsonl", entries)
    (project / "73d21cb1" / "subagents").mkdir(parents=True)
    return path


def log_text(box):
    return (box["agent"] / "logs" / "mcp_watchdog.log").read_text(encoding="utf-8")


def test_wedged_session_is_replaced_and_the_handoff_typed_when_ready(box, monkeypatch):
    now = time.time()
    wedge(box["project"], now)
    state = {"recovered_keys": {"old:1:1": now - 3600, "wedge:2:2": now - 60}}
    assert mw.handle_context_overflow(state) is True
    assert list(box["project"].glob("*.jsonl")) == []                     # nothing to --continue
    archives = list((box["agent"] / ".claude").glob("session-archive-*"))
    assert len(archives) == 1 and (archives[0] / "73d21cb1.jsonl").exists()
    assert (archives[0] / "73d21cb1" / "subagents").is_dir()
    assert box["kills"][:3] == [mw._SIGSTOP, mw.signal.SIGTERM, mw._SIGCONT]
    note = box["agent"] / state["overflow_handoff"]["note"]
    assert note.exists() and "overflowed" in note.read_text(encoding="utf-8")
    assert state["recovered_keys"] == {"old:1:1": pytest.approx(now - 3600)}   # wedge catch-ups run again
    assert "context overflow → fresh session" in log_text(box)

    monkeypatch.setattr(mw, "claude_session_ready", lambda: False)
    assert mw.handle_context_overflow(state) is True and box["typed"] == []    # still booting
    monkeypatch.setattr(mw, "claude_session_ready", lambda: True)
    note_rel = state["overflow_handoff"]["note"]
    assert mw.handle_context_overflow(state) is True
    assert len(box["typed"]) == 1 and note_rel in box["typed"][0]
    assert "overflow_handoff" not in json.loads(mw.STATE_PATH.read_text())


def test_alert_mode_only_logs(box, monkeypatch):
    monkeypatch.setattr(mw, "OVERFLOW_MODE", "alert")
    wedge(box["project"], time.time())
    assert mw.handle_context_overflow({}) is False
    assert list(box["project"].glob("*.jsonl")) and box["kills"] == []
    assert "NOT resetting (alert)" in log_text(box)


def test_second_overflow_within_six_hours_is_left_to_a_person(box):
    wedge(box["project"], time.time())
    assert mw.handle_context_overflow({"overflow_reset_at": time.time() - 3600}) is False
    assert box["kills"] == [] and "AGAIN within 6 h" in log_text(box)


def test_busy_turn_is_never_cut(box, monkeypatch):
    monkeypatch.setattr(mw, "claude_is_busy", lambda: True)
    wedge(box["project"], time.time())
    assert mw.handle_context_overflow({}) is False and box["kills"] == []


def test_healthy_transcript_costs_one_tail_read(box, monkeypatch):
    write(box["project"] / "s.jsonl", [ok(T0, 400_000)])
    monkeypatch.setattr(mw.context_overflow, "check", lambda *a: pytest.fail("full scan on a healthy tail"))
    assert mw.handle_context_overflow({}) is False


def test_oversized_input_into_normal_context_is_logged_not_wiped(box):
    now = time.time()
    entries = [ok(now - 40 * 60, 300_000), boundary(now - 39 * 60, 1_250_000, 950_000)]
    entries += [ptl(now - 38 * 60 + m * 60, tokens=1_200_000) for m in range(38)]
    write(box["project"] / "s.jsonl", entries)
    assert mw.handle_context_overflow({}) is False
    assert box["kills"] == [] and "not big before" in log_text(box)


def test_off_switch(box, monkeypatch):
    monkeypatch.setattr(mw, "OVERFLOW_MODE", "off")
    wedge(box["project"], time.time())
    assert mw.handle_context_overflow({}) is False and box["kills"] == []
