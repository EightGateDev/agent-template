"""mem_guard.watch(): clock, grace period, dry-run vs kill, off."""
import mem_guard as mg

OVER = {"over": True, "current_mb": 3900, "high_mb": 3500, "stall_pct": 40,
        "hog": {"pid": 123, "start": 1, "rss_mb": 900, "args": "python big.py", "etimes": 900}}


def _arm(monkeypatch, tmp_path, mode):
    monkeypatch.setattr(mg, "STATE_FILE", tmp_path / "state.json")
    monkeypatch.setattr(mg, "LOG_FILE", tmp_path / "mem_guard.log")
    monkeypatch.setattr(mg, "_tell_owner", lambda *_a, **_k: None)
    monkeypatch.setenv("MEM_GUARD", mode)


def test_off_does_nothing(monkeypatch, tmp_path):
    _arm(monkeypatch, tmp_path, "off")
    assert mg.watch(now=0, memory=OVER) == "off"
    assert not (tmp_path / "state.json").exists()


def test_under_limit_clears_state(monkeypatch, tmp_path):
    _arm(monkeypatch, tmp_path, "dry")
    assert mg.watch(now=0, memory=OVER) == "clock started"
    assert mg.watch(now=10, memory={"over": False}) == "ok"
    assert not (tmp_path / "state.json").exists()


def test_waits_for_grace_period(monkeypatch, tmp_path):
    _arm(monkeypatch, tmp_path, "kill")
    killed = []
    monkeypatch.setattr(mg, "kill", lambda pid, start: killed.append(pid) or {"killed": True})
    assert mg.watch(now=0, memory=OVER) == "clock started"
    assert mg.watch(now=60, memory=OVER) == "waiting"
    assert killed == []


def test_dry_run_never_kills(monkeypatch, tmp_path):
    _arm(monkeypatch, tmp_path, "dry")
    monkeypatch.setattr(mg, "kill", lambda *_a: (_ for _ in ()).throw(AssertionError("killed")))
    mg.watch(now=0, memory=OVER)
    msg = mg.watch(now=700, memory=OVER)
    assert "Would kill" in msg and "nothing killed" in msg


def test_kill_mode_kills_the_hog(monkeypatch, tmp_path):
    _arm(monkeypatch, tmp_path, "kill")
    killed = []
    monkeypatch.setattr(mg, "kill", lambda pid, start: killed.append((pid, start)) or {"killed": True, "after_mb": 1000})
    mg.watch(now=0, memory=OVER)
    msg = mg.watch(now=700, memory=OVER)
    assert killed == [(123, 1)] and "Killed" in msg
