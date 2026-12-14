"""mcp_watchdog: a fresh session after hours of silence, when the prompt cache is already cold."""
import json
import os

import pytest

import mcp_watchdog as mw
from test_context_overflow import ok, user, write

NOW = 1_791_700_000.0
H = 3600


def channel(t, chat="123", event=""):
    extra = f' event="{event}"' if event else ""
    return user(t, f'<channel source="telegram" chat_id="{chat}" user="x"{extra}>hello</channel>')


@pytest.fixture
def box(tmp_path, monkeypatch):
    agent = tmp_path / "opt" / "agent"
    project = agent / ".claude" / "projects" / "-opt-agent"
    project.mkdir(parents=True)
    monkeypatch.setattr(mw, "AGENT_DIR", agent)
    monkeypatch.setattr(mw, "PROJECTS_DIR", agent / ".claude" / "projects")
    monkeypatch.setattr(mw, "STATE_PATH", agent / "logs" / "mcp_watchdog.state")
    monkeypatch.setattr(mw, "LOG_PATH", agent / "logs" / "mcp_watchdog.log")
    monkeypatch.setattr(mw, "IDLE_PENDING", agent / "data" / "session-handoff-pending.json")
    monkeypatch.setattr(mw, "IDLE_MODE", "on")
    monkeypatch.setattr(mw, "claude_pid", lambda: 4242)
    monkeypatch.setattr(mw, "claude_is_busy", lambda: False)
    monkeypatch.setattr(mw, "claude_session_ready", lambda: True)
    monkeypatch.setattr(mw, "find_stuck_inbound", lambda skip=(): None)
    monkeypatch.setattr(mw.time, "time", lambda: NOW)
    alive = {"pid": True}

    def fake_kill(pid, sig):
        if sig in (mw.signal.SIGTERM, mw._SIGKILL):
            alive["pid"] = False

    monkeypatch.setattr(mw.os, "kill", fake_kill)
    monkeypatch.setattr(mw, "_alive", lambda pid: alive["pid"])
    typed = []
    monkeypatch.setattr(mw, "_type_line", lambda text: typed.append(text) or True)
    return {"agent": agent, "project": project, "typed": typed}


def transcript(project, entries, idle_s):
    path = write(project / "s.jsonl", entries)
    os.utime(path, (NOW - idle_s, NOW - idle_s))
    return path


def test_big_context_and_hours_of_silence_swap_the_session_without_waking_it(box):
    transcript(box["project"], [channel(NOW - 8 * H), ok(NOW - 8 * H + 5, 730_000),
                                user(NOW - 2 * H, "SYSTEM-REMINDER: time for task #1"),
                                ok(NOW - 2 * H + 5, 731_000)], idle_s=2 * H)
    assert mw.handle_idle_reset({}) is True
    assert not list(box["project"].glob("*.jsonl"))                      # start.sh starts fresh
    pending = json.loads((box["agent"] / "data" / "session-handoff-pending.json").read_text())
    assert pending["note"].startswith("data/session-handoff-")
    assert (box["agent"] / pending["note"]).exists()
    assert box["typed"] == []                                            # nothing typed: no extra wake


@pytest.mark.parametrize("idle_s, used, last_person_h", [
    (30 * 60, 730_000, 8),        # the cache may still be warm
    (2 * H, 90_000, 8),           # small context — nothing to save
    (2 * H, 730_000, 3),          # a person wrote 3 h ago
])
def test_left_alone(box, idle_s, used, last_person_h):
    transcript(box["project"], [channel(NOW - last_person_h * H), ok(NOW - idle_s - 5, used)], idle_s=idle_s)
    assert mw.handle_idle_reset({}) is False
    assert list(box["project"].glob("*.jsonl"))


def test_a_reaction_is_not_a_person_writing(box):
    transcript(box["project"], [channel(NOW - 8 * H), ok(NOW - 8 * H + 5, 730_000),
                                channel(NOW - 2 * H, event="message_reaction"),
                                ok(NOW - 2 * H + 5, 731_000)], idle_s=2 * H)
    assert mw.handle_idle_reset({}) is True


def test_owed_reply_or_recent_reset_blocks_it(box, monkeypatch):
    entries = [channel(NOW - 8 * H), ok(NOW - 8 * H + 5, 730_000)]
    transcript(box["project"], entries, idle_s=2 * H)
    assert mw.handle_idle_reset({"idle_reset_at": NOW - 3 * H}) is False
    monkeypatch.setattr(mw, "find_stuck_inbound", lambda skip=(): {"chat_id": 1})
    assert mw.handle_idle_reset({}) is False


def test_alert_mode_only_logs(box, monkeypatch):
    monkeypatch.setattr(mw, "IDLE_MODE", "alert")
    transcript(box["project"], [channel(NOW - 8 * H), ok(NOW - 8 * H + 5, 730_000)], idle_s=2 * H)
    assert mw.handle_idle_reset({}) is False
    assert list(box["project"].glob("*.jsonl"))
