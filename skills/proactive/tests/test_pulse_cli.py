import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import pulse  # noqa: E402

TZ = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 7, 2, 12, 0, tzinfo=timezone.utc)


def test_parse_relative_hours():
    assert pulse.parse_when("+18h", TZ, NOW) == NOW + timedelta(hours=18)
    assert pulse.parse_when("+2d", TZ, NOW) == NOW + timedelta(days=2)
    assert pulse.parse_when("+30m", TZ, NOW) == NOW + timedelta(minutes=30)


def test_parse_iso_local_converts_to_utc():
    got = pulse.parse_when("2026-07-03T10:00", TZ, NOW)
    assert got == datetime(2026, 7, 3, 10, 0, tzinfo=TZ).astimezone(timezone.utc)


def test_parse_tomorrow():
    got = pulse.parse_when("tomorrow 09:30", TZ, NOW)
    local = got.astimezone(TZ)
    assert (local.hour, local.minute) == (9, 30)
    assert local.date() == (NOW.astimezone(TZ) + timedelta(days=1)).date()


def test_parse_rejects_past_and_garbage():
    import pytest
    with pytest.raises(ValueError):
        pulse.parse_when("2020-01-01T00:00", TZ, NOW)
    with pytest.raises(ValueError):
        pulse.parse_when("щось таке", TZ, NOW)


def test_state_roundtrip_and_next_cmd(tmp_path):
    rc = pulse.main(["next", "+18h", "--note", "тест"], agent_dir=tmp_path, tz=TZ, now_utc=NOW)
    assert rc == 0
    state = json.loads((tmp_path / "proactive" / "pulse_state.json").read_text(encoding="utf-8"))
    assert state["set_by"] == "agent"
    assert state["note"] == "тест"
    assert pulse.parse_iso(state["next_pulse_at"]) == NOW + timedelta(hours=18)


def test_log_cmd_appends_and_trims(tmp_path):
    rc = pulse.main(["log", "silent: тиша характерна"], agent_dir=tmp_path, tz=TZ, now_utc=NOW)
    assert rc == 0
    text = (tmp_path / "logs" / "proactive.log").read_text(encoding="utf-8")
    assert "silent: тиша характерна" in text
    # ring: inflate past the cap, then one more line must trim
    big = tmp_path / "logs" / "proactive.log"
    big.write_text("x" * (pulse.LOG_MAX_BYTES + 100), encoding="utf-8")
    pulse.main(["log", "wrote: після трима"], agent_dir=tmp_path, tz=TZ, now_utc=NOW)
    assert big.stat().st_size < pulse.LOG_MAX_BYTES
