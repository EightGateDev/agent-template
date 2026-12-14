"""ctx_core hands the idle-reset note to the first real prompt, once Synthetic texts."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ctx_core  # noqa: E402


def test_note_is_handed_over_once(tmp_path, monkeypatch):
    pending = tmp_path / "session-handoff-pending.json"
    pending.write_text(json.dumps({"note": "data/session-handoff-20260101-0900.md", "at": 1}), encoding="utf-8")
    monkeypatch.setattr(ctx_core, "HANDOFF_PENDING", pending)
    block = ctx_core.handoff_block()
    assert "data/session-handoff-20260101-0900.md" in block and "SESSION RENEWED" in block
    assert not pending.exists()
    assert ctx_core.handoff_block() == ""


def test_no_marker_no_block(tmp_path, monkeypatch):
    monkeypatch.setattr(ctx_core, "HANDOFF_PENDING", tmp_path / "missing.json")
    assert ctx_core.handoff_block() == ""
