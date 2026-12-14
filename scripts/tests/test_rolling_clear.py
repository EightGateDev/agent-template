"""Rolling clear: `/clear` the live session when its context is big and everyone is quiet.
All texts are synthetic."""
import importlib
import json
import re
import os
import sys
from pathlib import Path

import pytest

import mcp_watchdog as mw
import rolling_clear as rc
import session_handoff
from test_context_overflow import ok, user, write

NOW = 1_791_700_000.0
IDLE_PANE = "────\n❯ \n────\n  ⏵⏵ bypass permissions on · 9 shells · ← for agents · ↓ to manage\n"
BUSY_PANE = "✻ Working… (12s · esc to interrupt)\n────\n❯ \n────\n  ⏵⏵ bypass permissions on · esc to interrupt\n"
CFG = rc.Config(mode="on", tokens=160_000, quiet_s=90, staff_quiet_s=600, every_s=600)


def channel(t, chat="123", text="hello"):
    return user(t, f'<channel source="telegram" chat_id="{chat}" user="x">{text}</channel>')


# ── pure decision ────────────────────────────────────────────────────────────

def test_due_when_big_and_quiet():
    facts = {"tokens": 300_000, "last_entry": NOW - 120}
    assert rc.due(CFG, facts, NOW, last_clear=0, last_inbound=NOW - 200, last_staff=NOW - 3600)


@pytest.mark.parametrize("facts, last_clear, last_inbound, last_staff", [
    ({"tokens": 120_000, "last_entry": NOW - 999}, 0, 0, 0),              # small context
    ({"tokens": 300_000, "last_entry": NOW - 30}, 0, 0, 0),               # the session just moved
    ({"tokens": 300_000, "last_entry": NOW - 999}, 0, NOW - 20, 0),       # someone just wrote
    ({"tokens": 300_000, "last_entry": NOW - 999}, 0, 0, NOW - 300),      # owner/staff DM 5 min ago
    ({"tokens": 300_000, "last_entry": NOW - 999}, NOW - 300, 0, 0),      # cooldown
])
def test_not_due(facts, last_clear, last_inbound, last_staff):
    assert rc.due(CFG, facts, NOW, last_clear=last_clear, last_inbound=last_inbound,
                  last_staff=last_staff) is None


def test_config_from_env_defaults_off_and_parses():
    assert rc.Config.from_env({}).mode == "off"
    assert rc.Config.from_env({"ROLLING_CLEAR": "bogus"}).mode == "off"
    c = rc.Config.from_env({"ROLLING_CLEAR": "On", "ROLLING_CLEAR_TOKENS": "170000",
                            "ROLLING_CLEAR_QUIET_S": "x"})
    assert (c.mode, c.tokens, c.quiet_s) == ("on", 170_000, 90)


def test_pane_reading():
    assert rc.input_box_empty(IDLE_PANE)
    assert rc.input_box_empty('❯ Try "fix lint errors"\n  ⏵⏵ bypass permissions on')
    assert not rc.input_box_empty("❯ /cle\n  ⏵⏵ bypass permissions on")
    assert rc.background_work(IDLE_PANE) is None                       # shells are judged by age
    assert rc.background_work("❯ \n  ⏵⏵ bypass permissions on · 2 agents · ↓ to manage") == "2 agents"


def test_prompt_suggestion_is_not_typed_text():
    """Claude Code draws a guessed next message DIM after «❯»; it must not count as typed text."""
    esc = "\x1b"
    ghost = f"{esc}[39m❯\xa0{esc}[2mGive the link{esc}[0m{esc}[39m{esc}[49m\n  ⏵⏵ bypass permissions on"
    plain = re.sub(r"\x1b\[[0-9;]*m", "", ghost)
    assert not rc.input_box_empty(plain)                 # without attributes it reads as typed
    assert rc.input_box_empty(plain, ghost)
    typed = f"{esc}[39m❯\xa0Give the link{esc}[39m\n  ⏵⏵ bypass permissions on"
    assert not rc.input_box_empty(re.sub(r"\x1b\[[0-9;]*m", "", typed), typed)
    half = f"{esc}[39m❯\xa0Give{esc}[2m the link{esc}[0m\n"   # typed start + suggested rest
    assert not rc.input_box_empty("❯ Give the link\n", half)


def test_only_young_shells_block():
    snap = "/bin/bash -c source /opt/a/.claude/shell-snapshots/snapshot-bash-1.sh && eval 'sleep 9'"
    rows = [(1, 99_999, snap), (2, 60, snap), (3, 10, "bun run --cwd telegram start")]
    assert rc.young_shells(rows, 1800) == [2]


def test_transcript_facts_reads_last_call_and_compaction(tmp_path):
    p = write(tmp_path / "s.jsonl", [channel(NOW - 100), ok(NOW - 90, 310_000)])
    f = rc.transcript_facts(p)
    assert f["tokens"] == 310_000 and abs(f["last_entry"] - (NOW - 90)) < 1
    boundary = {"type": "system", "subtype": "compact_boundary", "timestamp": ok(NOW - 50, 1)["timestamp"],
                "compactMetadata": {"preTokens": 467_000, "postTokens": 15_000}}
    p = write(tmp_path / "s2.jsonl", [ok(NOW - 90, 467_000), boundary])
    assert rc.transcript_facts(p)["tokens"] == 15_000


# ── handoff note ─────────────────────────────────────────────────────────────

def test_rolling_handoff_note_stays_small(tmp_path):
    entries = []
    for i in range(400):
        entries += [channel(NOW - 4000 + i * 10, chat=str(i % 7), text="text " * 200)]
    p = write(tmp_path / "s.jsonl", entries)
    out = tmp_path / "note.md"
    session_handoff.build(str(p), str(out), "session-archive-rolling", "rolling")
    body = out.read_text(encoding="utf-8")
    assert body.count("\n- ") <= 60 and len(body) < 35_000          # whole messages, one Read
    assert "cleared" in body


# ── watchdog integration ─────────────────────────────────────────────────────

@pytest.fixture
def box(tmp_path, monkeypatch):
    agent = tmp_path / "opt" / "agent"
    project = agent / ".claude" / "projects" / "-opt-agent"
    project.mkdir(parents=True)
    for name, value in {"AGENT_DIR": agent, "PROJECTS_DIR": agent / ".claude" / "projects",
                        "STATE_PATH": agent / "logs" / "mcp_watchdog.state",
                        "LOG_PATH": agent / "logs" / "mcp_watchdog.log",
                        "IDLE_PENDING": agent / "data" / "session-handoff-pending.json",
                        "ROLLING_ARCHIVE": agent / ".claude" / "session-archive-rolling",
                        "ROLLING_NOTES": agent / "data" / "session-handoff",
                        "ROLLING": CFG}.items():
        monkeypatch.setattr(mw, name, value)
    pane = {"text": IDLE_PANE}
    monkeypatch.setattr(mw, "_pane_text", lambda: pane["text"])
    monkeypatch.setattr(mw, "_pane_raw", lambda: "")          # no attributes → the plain-text reading
    monkeypatch.setattr(mw, "_claude_children", lambda: [])
    monkeypatch.setattr(mw, "_last_people_activity", lambda: (NOW - 600, NOW - 7200))
    monkeypatch.setattr(mw, "find_stuck_inbound", lambda skip=(): None)
    monkeypatch.setattr(mw.time, "time", lambda: NOW)
    monkeypatch.setattr(mw.time, "sleep", lambda s: None)
    typed = []
    behaviour = {"clears": True}

    class Done:
        returncode = 0

    def fake_run(args, **kw):
        typed.append(args[-1])
        if args[-1] == "Enter" and behaviour["clears"]:
            fresh = write(project / "new.jsonl", [])
            os.utime(fresh, (NOW + 1, NOW + 1))
        return Done()

    monkeypatch.setattr(mw.subprocess, "run", fake_run)
    return {"agent": agent, "project": project, "typed": typed, "pane": pane, "behaviour": behaviour}


def transcript(project, entries, idle_s=300):
    path = write(project / "old.jsonl", entries)
    os.utime(path, (NOW - idle_s, NOW - idle_s))
    return path


def test_clears_big_quiet_session_and_archives_old_transcript(box):
    old = transcript(box["project"], [channel(NOW - 400), ok(NOW - 390, 320_000)])
    assert mw.handle_rolling_clear({}) is True
    assert box["typed"] == ["/clear", "Enter"]
    assert not old.exists()
    assert (box["agent"] / ".claude" / "session-archive-rolling" / "old.jsonl").exists()
    pending = json.loads((box["agent"] / "data" / "session-handoff-pending.json").read_text(encoding="utf-8"))
    assert pending["kind"] == "rolling" and (box["agent"] / pending["note"]).exists()
    assert any("hello" in line for line in pending["digest"])
    state = json.loads((box["agent"] / "logs" / "mcp_watchdog.state").read_text())
    assert state["rolling_count"] == 1 and state["rolling_clear_at"] == NOW


@pytest.mark.parametrize("change", ["busy", "typed", "young_shell", "owed", "small", "idle_note"])
def test_left_alone(box, monkeypatch, change):
    tokens = 100_000 if change == "small" else 320_000
    old = transcript(box["project"], [channel(NOW - 400), ok(NOW - 390, tokens)])
    if change == "busy":
        box["pane"]["text"] = BUSY_PANE
    elif change == "typed":
        box["pane"]["text"] = IDLE_PANE.replace("❯ \n", "❯ half\n")
    elif change == "young_shell":
        monkeypatch.setattr(mw, "_claude_children",
                            lambda: [(5, 30, "bash -c source /x/shell-snapshots/snapshot-1.sh")])
    elif change == "owed":
        monkeypatch.setattr(mw, "find_stuck_inbound", lambda skip=(): {"chat_id": 1})
    elif change == "idle_note":
        (box["agent"] / "data").mkdir(parents=True)
        (box["agent"] / "data" / "session-handoff-pending.json").write_text(json.dumps({"note": "x"}))
    assert mw.handle_rolling_clear({}) is False
    assert box["typed"] == [] and old.exists()


def test_clear_counts_when_old_transcript_is_written_after_the_new_one(box, monkeypatch):
    """SessionEnd touched the old file after /clear opened the new one."""
    old = transcript(box["project"], [channel(NOW - 400), ok(NOW - 390, 320_000)])
    real_run = mw.subprocess.run

    def run(args, **kw):
        r = real_run(args, **kw)
        if args[-1] == "Enter":
            os.utime(box["project"] / "new.jsonl", (NOW - 5, NOW - 5))
            os.utime(old, (NOW + 2, NOW + 2))
        return r

    monkeypatch.setattr(mw.subprocess, "run", run)
    assert mw.handle_rolling_clear({}) is True
    assert not old.exists()
    assert (box["agent"] / ".claude" / "session-archive-rolling" / "old.jsonl").exists()


def test_alert_mode_logs_once_per_cooldown(box, monkeypatch):
    monkeypatch.setattr(mw, "ROLLING", rc.Config(mode="alert"))
    transcript(box["project"], [channel(NOW - 400), ok(NOW - 390, 320_000)])
    state = {}
    assert mw.handle_rolling_clear(state) is False
    assert mw.handle_rolling_clear(state) is False
    log = (box["agent"] / "logs" / "mcp_watchdog.log").read_text(encoding="utf-8")
    assert log.count("rolling clear due") == 1 and box["typed"] == []


def test_failed_clear_keeps_transcript_and_backs_off(box):
    box["behaviour"]["clears"] = False
    old = transcript(box["project"], [channel(NOW - 400), ok(NOW - 390, 320_000)])
    state = {}
    assert mw.handle_rolling_clear(state) is True
    assert old.exists() and state["rolling_clear_at"] == NOW
    assert mw.handle_rolling_clear(state) is False                      # cooldown, not a retry storm


# ── ctx_core pointer ─────────────────────────────────────────────────────────

@pytest.fixture
def core(tmp_path, monkeypatch):
    hooks = Path(__file__).resolve().parents[2] / "hooks"
    monkeypatch.syspath_prepend(str(hooks))
    mod = importlib.import_module("ctx_core")
    pending = tmp_path / "pending.json"
    monkeypatch.setattr(mod, "HANDOFF_PENDING", pending)
    return mod, pending


def test_pointer_once_per_chat_within_the_hour(core, monkeypatch):
    mod, pending = core
    import time
    pending.write_text(json.dumps({"note": "data/session-handoff/rolling-1.md", "at": time.time(),
                                   "kind": "rolling", "seen": [],
                                   "digest": ["- 12:40 UTC · me → chat 555: Please send the document number"]}))
    ig = '<channel source="plugin:other:other" kind="dm" chat_id="555">photo</channel>'
    tg = '<channel source="telegram" chat_id="1001">and what about the invoice?</channel>'
    first = mod.handoff_block(ig)
    assert "rolling-1.md" in first and "Please send the document number" in first   # what it was doing, inline
    assert mod.handoff_block(ig) == ""
    second = mod.handoff_block(tg)
    assert "rolling-1.md" in second and "document number" not in second                      # digest only once
    assert pending.exists()


def test_pointer_expires(core):
    mod, pending = core
    pending.write_text(json.dumps({"note": "n.md", "at": 0, "kind": "rolling", "seen": []}))
    assert mod.handoff_block('<channel source="telegram" chat_id="1">x</channel>') == ""
    assert not pending.exists()


def test_idle_note_still_one_shot(core):
    mod, pending = core
    pending.write_text(json.dumps({"note": "data/session-handoff-x.md", "at": 1}))
    assert "session-handoff-x.md" in mod.handoff_block("hi")
    assert not pending.exists()
