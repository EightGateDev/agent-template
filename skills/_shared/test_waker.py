"""Tests for the shared tmux waker primitives.

These two functions used to exist as four hand-copied clones (pulse, vikunja
reminder, followup, dealership repost). Nothing tested them, which is why the
copies could drift apart unnoticed. These tests pin the exact behaviour the four
copies shared, so the shared module cannot quietly change it:

  - the readiness gate's marker strings, including its case asymmetry
  - the send-keys → 0.3s → Enter sequence and its subprocess flags
  - failure returns False and reports through the CALLER'S logger, never a
    shared one, and a logger that raises still raises (dealership's does)

    python -m pytest skills/_shared/test_waker.py -q
"""
import subprocess

import pytest

import waker


READY_PANE = "> \n? for shortcuts                    bypass permissions on"
BUSY_PANE = READY_PANE + "\n✻ Thinking… (esc to interrupt)"


class _Proc:
    def __init__(self, stdout):
        self.stdout = stdout


def _fake_capture(pane, calls=None):
    def run(args, **kwargs):
        if calls is not None:
            calls.append((args, kwargs))
        return _Proc(pane)
    return run


# --- session_ready -----------------------------------------------------------

def test_ready_when_prompt_marker_present(monkeypatch):
    monkeypatch.setattr(waker.subprocess, "run", _fake_capture(READY_PANE))
    assert waker.session_ready("agent") is True


def test_busy_when_esc_to_interrupt_present(monkeypatch):
    """Claude is mid-turn — injecting now would land inside its answer."""
    monkeypatch.setattr(waker.subprocess, "run", _fake_capture(BUSY_PANE))
    assert waker.session_ready("agent") is False


def test_not_ready_when_marker_absent(monkeypatch):
    monkeypatch.setattr(waker.subprocess, "run", _fake_capture("$ bash-4.2# \n"))
    assert waker.session_ready("agent") is False


def test_none_stdout_is_treated_as_empty(monkeypatch):
    """`.stdout or ""` — a run with no captured output must not raise."""
    monkeypatch.setattr(waker.subprocess, "run", lambda *a, **k: _Proc(None))
    assert waker.session_ready("agent") is False


def test_case_asymmetry_is_preserved(monkeypatch):
    """Positive marker is case-SENSITIVE, negative marker is case-INsensitive.

    All four copies had this asymmetry. It is odd but it is the shipped
    behaviour, so it is pinned rather than tidied.
    """
    monkeypatch.setattr(waker.subprocess, "run", _fake_capture("Bypass Permissions On"))
    assert waker.session_ready("agent") is False

    monkeypatch.setattr(
        waker.subprocess, "run", _fake_capture(READY_PANE + "\n(ESC TO INTERRUPT)")
    )
    assert waker.session_ready("agent") is False


def test_capture_pane_command_and_timeout(monkeypatch):
    calls = []
    monkeypatch.setattr(waker.subprocess, "run", _fake_capture(READY_PANE, calls))
    waker.session_ready("my-agent")
    args, kwargs = calls[0]
    assert args == ["tmux", "capture-pane", "-t", "my-agent", "-p"]
    assert kwargs == {"capture_output": True, "text": True, "timeout": 5}


def test_tmux_failure_is_not_ready_and_stays_silent(monkeypatch):
    """No tmux / dead session / timeout == "not ready". Never raises, never logs."""
    def boom(*a, **k):
        raise FileNotFoundError("tmux")
    monkeypatch.setattr(waker.subprocess, "run", boom)
    assert waker.session_ready("agent") is False


def test_timeout_expired_is_not_ready(monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired(cmd="tmux", timeout=5)
    monkeypatch.setattr(waker.subprocess, "run", slow)
    assert waker.session_ready("agent") is False


# --- wake_session ------------------------------------------------------------

def _record(monkeypatch, fail_on=None):
    """Capture the send-keys calls in order, with a 'sleep' marker interleaved."""
    events = []

    def run(args, **kwargs):
        events.append((args, kwargs))
        if fail_on is not None and args[-1] == fail_on:
            raise subprocess.CalledProcessError(1, args)
        return _Proc("")

    monkeypatch.setattr(waker.subprocess, "run", run)
    monkeypatch.setattr(waker.time, "sleep", lambda s: events.append(("sleep", s)))
    return events


def test_sends_text_then_waits_then_enter(monkeypatch):
    events = _record(monkeypatch)
    logged = []
    assert waker.wake_session("agent", "СИСТЕМА-ПУЛЬС", logged.append) is True

    assert events[0][0] == ["tmux", "send-keys", "-t", "agent", "-l", "СИСТЕМА-ПУЛЬС"]
    assert events[1] == ("sleep", 0.3)
    assert events[2][0] == ["tmux", "send-keys", "-t", "agent", "Enter"]
    assert len(events) == 3
    assert logged == []


def test_send_keys_flags(monkeypatch):
    events = _record(monkeypatch)
    waker.wake_session("agent", "text", lambda m: None)
    for _args, kwargs in (events[0], events[2]):
        assert kwargs == {"check": True, "capture_output": True, "timeout": 5}


def test_enter_is_not_sent_when_text_fails(monkeypatch):
    """A half-typed prompt must not be submitted."""
    events = _record(monkeypatch, fail_on="boom-text")
    logged = []
    assert waker.wake_session("agent", "boom-text", logged.append) is False
    assert [e for e in events if e[0] != "sleep" and e[0][-1] == "Enter"] == []


def test_failure_returns_false_and_calls_the_callers_logger(monkeypatch):
    logged = []
    _record(monkeypatch, fail_on="Enter")
    assert waker.wake_session("agent", "text", logged.append) is False
    assert len(logged) == 1
    assert logged[0].startswith("wake failed: ")


def test_logger_gets_the_message_without_a_prefix(monkeypatch):
    """The caller owns its prefix (dealership prepends 'repost: ' in its own log)."""
    logged = []
    monkeypatch.setattr(waker.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("nope")))
    waker.wake_session("agent", "text", logged.append)
    assert logged == ["wake failed: nope"]


def test_a_raising_logger_still_raises(monkeypatch):
    """dealership's log() has no try/except — a broken log must fail the unit loudly.

    The shared helper calls the logger bare, so that behaviour survives. Three of
    the four callers pass a logger that swallows its own errors; this one does not.
    """
    monkeypatch.setattr(waker.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("nope")))

    def angry_log(_msg):
        raise OSError("read-only file system")

    with pytest.raises(OSError, match="read-only file system"):
        waker.wake_session("agent", "text", angry_log)


def test_logger_is_required():
    """No default logger: a silent waker breeds invented explanations."""
    with pytest.raises(TypeError):
        waker.wake_session("agent", "text")
