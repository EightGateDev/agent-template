"""Offline checks for tg_big_file — nothing here talks to Telegram or needs Telethon."""
import importlib.util
import json
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("tg_big_file_handler", Path(__file__).with_name("handler.py"))
h = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(h)


def test_safe_name_keeps_cyrillic_and_extension():
    assert h.safe_name("Відео з екрана (1).mp4", "video.mp4") == "Відео_з_екрана_1_.mp4"


def test_safe_name_falls_back_when_empty_or_hostile():
    assert h.safe_name(None, "video.mp4") == "video.mp4"
    assert h.safe_name("../../..", "file") == "file"
    assert "/" not in h.safe_name("a/b\\c.mov", "x")


def test_safe_name_caps_length_but_keeps_extension():
    out = h.safe_name("x" * 200 + ".mp4", "f")
    assert len(out) <= 80 and out.endswith(".mp4")


def test_dest_path_lands_in_the_plugin_inbox_outside_dot_claude(monkeypatch, tmp_path):
    monkeypatch.setattr(h, "AGENT_DIR", tmp_path)
    monkeypatch.delenv("TELEGRAM_INBOX_DIR", raising=False)
    p = h.dest_path(111111111, 756, "video.mp4", now_ms=1)
    assert p == tmp_path / "inbox" / "telegram" / "1-111111111-756-video.mp4"
    assert ".claude" not in p.parts


def test_dest_path_honours_an_explicit_inbox_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_INBOX_DIR", str(tmp_path / "x"))
    assert h.dest_path(1, 2, "a.mp4", now_ms=3) == tmp_path / "x" / "3-1-2-a.mp4"


def test_private_chats_and_basic_groups_need_no_peer():
    assert h.peer_for(111111111) is None
    assert h.peer_for(-4000000001) is None


def test_supergroup_gets_a_channel_peer():
    pytest.importorskip("telethon")
    peer = h.peer_for(-100123456)
    assert type(peer).__name__ == "PeerChannel" and peer.channel_id == 123456


def test_missing_api_credentials_fail_closed(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(h, "AGENT_DIR", tmp_path)          # no .env there
    monkeypatch.setattr(h, "SESSION_DIR", tmp_path / "s")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "123456:" + "A" * 35)
    monkeypatch.delenv("TELETHON_API_ID", raising=False)
    monkeypatch.delenv("TELETHON_API_HASH", raising=False)
    with pytest.raises(h.Fail) as e:
        h.credentials()
    assert e.value.code == 2 and "TELETHON_API_ID" in e.value.error


def test_env_reads_the_agent_dotenv(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text('TELETHON_API_ID="12345"\nOTHER=1\n', encoding="utf-8")
    monkeypatch.setattr(h, "AGENT_DIR", tmp_path)
    monkeypatch.delenv("TELETHON_API_ID", raising=False)
    assert h.env("TELETHON_API_ID") == "12345"


def test_env_falls_back_to_the_telegram_channel_dotenv(monkeypatch, tmp_path):
    # the bot token lives only in the plugin's .claude/channels/telegram/.env
    (tmp_path / ".env").write_text("TELETHON_API_ID=1\n", encoding="utf-8")
    chan = tmp_path / ".claude" / "channels" / "telegram"
    chan.mkdir(parents=True)
    (chan / ".env").write_text("TELEGRAM_BOT_TOKEN=123:abc\n", encoding="utf-8")
    monkeypatch.setattr(h, "AGENT_DIR", tmp_path)
    monkeypatch.delenv("TELEGRAM_STATE_DIR", raising=False)
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    assert h.env("TELEGRAM_BOT_TOKEN") == "123:abc"
    assert h.env("TELETHON_API_ID") == "1"


def test_main_prints_json_error_without_credentials(monkeypatch, tmp_path, capsys):
    pytest.importorskip("fcntl")
    pytest.importorskip("telethon")
    monkeypatch.setattr(h, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(h, "SESSION_DIR", tmp_path / "s")
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN", raising=False)
    rc = h.main(["--chat", "1", "--message", "2"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["ok"] is False


def test_venv_python_runs_here_when_telethon_is_importable(tmp_path):
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python3").write_text("")
    assert h.venv_python(tmp_path, have_telethon=True, reexeced=False) is None


def test_venv_python_hands_over_to_the_agent_venv(tmp_path):
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python3").write_text("")
    assert h.venv_python(tmp_path, have_telethon=False, reexeced=False) == tmp_path / ".venv" / "bin" / "python3"


def test_venv_python_never_loops_and_needs_a_venv(tmp_path):
    assert h.venv_python(tmp_path, have_telethon=False, reexeced=False) is None
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python3").write_text("")
    assert h.venv_python(tmp_path, have_telethon=False, reexeced=True) is None


def test_main_without_telethon_prints_json_error(monkeypatch, capsys):
    monkeypatch.setitem(__import__("sys").modules, "telethon", None)  # import telethon → ImportError
    rc = h.main(["--chat", "1", "--message", "2"])
    out = json.loads(capsys.readouterr().out)
    assert rc == 2 and out["ok"] is False and "Telethon" in out["error"]


# --- --send ------------------------------------------------------------------

FFMPEG_I = """Input #0, mov,mp4,m4a,3gp,3g2,mj2, from 'lecture.mp4':
  Duration: 00:40:12.48, start: 0.000000, bitrate: 912 kb/s
  Stream #0:0[0x1](und): Video: h264 (High) (avc1 / 0x31637661), yuv420p(progressive), 1280x720 [SAR 1:1 DAR 16:9], 780 kb/s, 25 fps
  Stream #0:1[0x2](und): Audio: aac (LC) (mp4a / 0x6134706D), 44100 Hz, stereo, fltp, 128 kb/s"""


def test_parse_ffmpeg_info_reads_duration_and_size():
    assert h.parse_ffmpeg_info(FFMPEG_I) == {"duration": 2412, "w": 1280, "h": 720}


def test_parse_ffmpeg_info_without_video_stream():
    assert h.parse_ffmpeg_info("garbage") == {"duration": 0, "w": 0, "h": 0}


def test_send_dedup_within_the_hour_only(monkeypatch, tmp_path):
    monkeypatch.setattr(h, "SESSION_DIR", tmp_path)
    f = tmp_path / "v.mp4"; f.write_bytes(b"x" * 10)
    key = h.send_key(-100123456, f, "Лекція 1", False)
    assert h.recent_send(key) is None
    h.remember_send(key, -100123456, 77)
    assert h.recent_send(key)["message_id"] == 77
    assert h.recent_send(key, now=__import__("time").time() + h.SEND_DEDUP_S + 5) is None
    assert h.send_key(-100123456, f, "Лекція 2", False) != key


def _args(**kw):
    import argparse
    base = dict(send=None, chat=1, caption="", caption_file=None, as_file=False, dry_run=False,
                force=False, timeout=60)
    base.update(kw)
    return argparse.Namespace(**base)


def test_send_refuses_missing_file(tmp_path, capsys):
    assert h.run_send(_args(send=str(tmp_path / "nope.mp4"))) == 3
    assert json.loads(capsys.readouterr().out)["ok"] is False


def test_send_refuses_over_2gb(monkeypatch, tmp_path, capsys):
    f = tmp_path / "v.mp4"; f.write_bytes(b"x")
    monkeypatch.setattr(h, "MAX_SEND_BYTES", 0)
    assert h.run_send(_args(send=str(f))) == 2
    assert "up to" in json.loads(capsys.readouterr().out)["error"]


def test_send_refuses_long_caption(tmp_path, capsys):
    f = tmp_path / "v.mp4"; f.write_bytes(b"x")
    assert h.run_send(_args(send=str(f), caption="я" * 1025)) == 2
    assert "1024" in json.loads(capsys.readouterr().out)["error"]


def test_send_repeat_is_not_sent_twice(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(h, "SESSION_DIR", tmp_path)
    f = tmp_path / "v.mp4"; f.write_bytes(b"x")
    h.remember_send(h.send_key(5, f, "", False), 5, 901)
    def boom(*a, **k):
        raise AssertionError("must not reach Telegram")
    monkeypatch.setattr(h, "send", boom)
    assert h.run_send(_args(send=str(f), chat=5)) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["dedup"] is True and out["message_id"] == 901


def test_send_and_message_are_mutually_exclusive(capsys):
    pytest.importorskip("telethon")  # without it main() stops before argparse
    with pytest.raises(SystemExit):
        h.main(["--chat", "1"])
    with pytest.raises(SystemExit):
        h.main(["--chat", "1", "--message", "2", "--send", "x.mp4"])


def test_send_peer_kinds():
    pytest.importorskip("telethon")
    assert type(h.send_peer(-100123456)).__name__ == "PeerChannel"
    assert type(h.send_peer(-4000000001)).__name__ == "PeerChat"
    assert type(h.send_peer(656945373)).__name__ == "PeerUser"
