import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pulse_worker as w  # noqa: E402

NOW = datetime(2026, 7, 2, 12, 0, tzinfo=timezone.utc)
ACTIVE_HIST = [0] * 8 + [10] * 14 + [0, 0]   # активний 08–21, 140 msg → історії досить


def test_not_due_when_next_in_future():
    assert w.decide(NOW, NOW + timedelta(hours=2), None, 12, ACTIVE_HIST) == "not-due"


def test_wake_when_due_and_awake():
    assert w.decide(NOW, NOW - timedelta(minutes=1), None, 12, ACTIVE_HIST) == "wake"


def test_wake_on_missing_state_first_run():
    assert w.decide(NOW, None, None, 12, ACTIVE_HIST) == "wake"


def test_min_rail_blocks_rapid_repulse():
    last = NOW - timedelta(minutes=10)
    assert w.decide(NOW, NOW - timedelta(minutes=1), last, 12, ACTIVE_HIST) == "min-rail"


def test_sleep_window_blocks():
    assert w.decide(NOW, NOW - timedelta(minutes=1), None, 3, ACTIVE_HIST) == "sleep"


def test_sleep_conservative_when_no_history():
    assert w.decide(NOW, None, None, 23, [0] * 24) == "sleep"
    assert w.decide(NOW, None, None, 12, [0] * 24) == "wake"


def test_next_awake_hour_skips_sleep():
    # заснув о 23 (сон 22–07 у ACTIVE_HIST) → наступна активна година 08
    assert w.next_awake_hour(23, ACTIVE_HIST) == 8
    assert w.next_awake_hour(12, ACTIVE_HIST) == 12   # уже активна — без зсуву


def test_build_prompt_single_line_and_content():
    p = w.build_prompt("111222333", "Тиша: від власника 28 год · за 7 дн ініціатив: 0")
    assert "\n" not in p
    assert "СИСТЕМА-ПУЛЬС" in p
    assert "chat_id=111222333" in p
    assert "pulse.py log" in p and "pulse.py next" in p


def test_run_saves_fallback_state_before_inject(tmp_path, monkeypatch):
    """The core safety invariant: a wedged agent can never stall the loop,
    because next_pulse_at=+24h (worker-safety) is on disk BEFORE send-keys."""
    monkeypatch.setattr(w, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(w, "MESSAGES_DB", tmp_path / "nope.db")  # no history path
    monkeypatch.setattr(w, "load_env", lambda: {
        "TELEGRAM_OWNER_ID": "111222333", "AGENT_NAME": "test-agent",
        "AGENT_TIMEZONE": "Europe/Kyiv",
    })
    monkeypatch.setattr(w, "decide", lambda *a, **k: "wake")  # gates tested separately
    monkeypatch.setattr(w, "session_ready", lambda session: True)

    captured = {}
    def fake_wake(session, text):
        state_path = tmp_path / "proactive" / "pulse_state.json"
        captured["state_at_inject"] = json.loads(state_path.read_text(encoding="utf-8"))
        captured["prompt"] = text
        return True
    monkeypatch.setattr(w, "wake_session", fake_wake)

    w.run()

    st = captured["state_at_inject"]
    assert st["set_by"] == "worker-safety"          # fallback written pre-inject
    assert st["next_pulse_at"] and st["last_pulse_at"]
    assert "\n" not in captured["prompt"]           # single-line reaches tmux
    assert "історії повідомлень ще нема" in captured["prompt"]  # no-db digest branch
