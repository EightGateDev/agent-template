import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mentions  # noqa: E402


def test_everyone_default(tmp_path):
    f, acc = tmp_path / "a.json", tmp_path / "access.json"
    acc.write_text(json.dumps({"ackReaction": "👀"}), encoding="utf-8")
    mentions.ack_set("1000001", "🫡", path=f)
    mentions.ack_set_all("❤️", path=f)
    assert json.loads(f.read_text(encoding="utf-8")) == {"users": {"1000001": "🫡"}, "default": "❤"}
    out = mentions.ack_show(path=f, access=acc)
    assert "❤ (замість 👀" in out and "1000001: 🫡" in out
    with pytest.raises(ValueError):
        mentions.ack_set_all("🫶", path=f)
    mentions.ack_set_all(none=True, path=f)
    assert json.loads(f.read_text(encoding="utf-8"))["default"] == ""
    mentions.ack_set_all(default=True, path=f)
    assert json.loads(f.read_text(encoding="utf-8")) == {"users": {"1000001": "🫡"}}


def test_cli_all_cannot_be_mixed_with_a_target(tmp_path, monkeypatch=None):
    with pytest.raises(SystemExit):
        mentions.main(["ack", "--all", "--user", "1", "--emoji", "❤"])
