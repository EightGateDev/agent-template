"""Argument handling — the shape agents actually call this handler with.

Models often invent a `--local <path>` flag. A missing local file must never be sent to
Telegram getFile as a file_id (it comes back as a misleading bare HTTP 400).
"""
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import handler  # noqa: E402


@pytest.mark.parametrize("argv, expected", [
    (["/tmp/voice.oga"], "/tmp/voice.oga"),            # documented positional form
    (["--local", "/tmp/voice.oga"], "/tmp/voice.oga"),  # the flag form models tend to use
    (["--local=/tmp/voice.oga"], "/tmp/voice.oga"),
    (["--file", "/tmp/voice.oga"], "/tmp/voice.oga"),
    (["--file-id", "AgAD7MQAAldKkUs"], "AgAD7MQAAldKkUs"),
    (["--file_id", "AgAD7MQAAldKkUs"], "AgAD7MQAAldKkUs"),
])
def test_parse_arg_accepts_positional_and_flag_forms(argv, expected):
    assert handler._parse_arg(argv) == expected


def test_parse_arg_rejects_unknown_flag():
    with pytest.raises(ValueError) as exc:
        handler._parse_arg(["--transcribe", "/tmp/voice.oga"])
    assert "--transcribe" in str(exc.value)


def test_missing_local_file_never_reaches_telegram(monkeypatch):
    """A path-shaped argument that does not exist is a broken path, not a file_id.

    Sending it to getFile is what produced the misleading 400.
    """
    calls = []
    monkeypatch.setattr(handler, "_tg_get_file_path", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(handler, "GROQ_KEY", "test-key")
    monkeypatch.setattr(handler, "BOT_TOKEN", "test-token")

    out = handler.transcribe_voice("/tmp/inbox/gone.oga")

    assert calls == [], "path-shaped argument must not be sent to Telegram as a file_id"
    assert "not found" in out.lower()
    assert "gone.oga" in out


def test_flag_leftover_never_reaches_telegram(monkeypatch):
    """Belt and braces: a bare flag must not be transcribed as a file_id either."""
    calls = []
    monkeypatch.setattr(handler, "_tg_get_file_path", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(handler, "GROQ_KEY", "test-key")
    monkeypatch.setattr(handler, "BOT_TOKEN", "test-token")

    out = handler.transcribe_voice("--local")

    assert calls == []
    assert "--local" in out
