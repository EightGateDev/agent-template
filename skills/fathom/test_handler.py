"""Offline checks for the fathom skill — a fake Fathom API instead of the network, no real key."""
import importlib.util
import json
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("fathom_handler", Path(__file__).with_name("handler.py"))
h = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(h)


class FakeFathom:
    def __init__(self, ready_after=1, post_status=202, poll_status="completed"):
        self.posts = 0
        self.polls = 0
        self.ready_after = ready_after
        self.post_status = post_status
        self.poll_status = poll_status

    def __call__(self, method, path, key, body=None, timeout=60):
        if path.startswith("/meetings"):
            if "cursor=c2" in path:
                return 200, {"items": [{"recording_id": 2, "title": "Медіа план",
                                        "recording_start_time": "2026-11-24T09:00:00Z",
                                        "recording_end_time": "2026-11-24T10:00:00Z", "share_url": "s2"}],
                             "next_cursor": None}
            return 200, {"items": [{"recording_id": 1, "title": "Фінанси",
                                    "recording_start_time": "2026-11-30T10:00:00Z",
                                    "recording_end_time": "2026-11-30T11:30:00Z", "share_url": "s1"}],
                         "next_cursor": "c2"}
        if method == "POST":
            self.posts += 1
            if self.post_status != 202:
                return self.post_status, "nope"
            return 202, {"download_id": f"dl_{self.posts}", "recording_id": 1, "status": "processing"}
        self.polls += 1
        if self.polls < self.ready_after:
            return 200, {"status": "processing"}
        if self.poll_status != "completed":
            return 200, {"status": self.poll_status, "failure_reason": "generation_failed"}
        return 200, {"status": "completed", "video": {"url": "https://media.example/v.mp4",
                                                     "content_type": "video/mp4", "file_size_bytes": 5,
                                                     "expires_at": "2099-01-01T00:00:00Z"}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(h, "CONF_DIR", tmp_path / "conf")
    monkeypatch.setattr(h, "CREDS", tmp_path / "conf" / "credentials.json")
    monkeypatch.setattr(h, "LEGACY_KEY", tmp_path / "conf" / "api_key")
    monkeypatch.setattr(h, "PENDING", tmp_path / "conf" / "downloads.json")
    monkeypatch.setattr(h, "OUT_DIR", tmp_path / "out")
    monkeypatch.setattr(h, "POLL_S", 0)
    monkeypatch.delenv("FATHOM_API_KEY", raising=False)

    def fake_fetch(url, dest, size):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"x" * size)
        return dest

    monkeypatch.setattr(h, "fetch", fake_fetch)
    return tmp_path


def run(capsys, *argv):
    code = h.main(list(argv))
    lines = capsys.readouterr().out.strip().splitlines()
    return code, json.loads(lines[-1])


def test_no_key_is_exit_3(env, capsys):
    code, res = run(capsys, "list")
    assert code == 3 and res["state"] == "no_key"


def test_legacy_key_file_is_read(env):
    (env / "conf").mkdir()
    (env / "conf" / "api_key").write_text("k1\n")
    assert h.load_key() == "k1"


def test_save_key_is_private(env):
    h.save_key("secret")
    assert oct(h.CREDS.stat().st_mode & 0o777) == "0o600"
    assert h.load_key() == "secret"


def test_list_paginates_and_filters(env, capsys, monkeypatch):
    h.save_key("k")
    monkeypatch.setattr(h, "http", FakeFathom())
    code, res = run(capsys, "list", "--query", "медіа")
    assert code == 0 and [r["recording_id"] for r in res["recordings"]] == [2]
    assert res["recordings"][0]["minutes"] == 60


def test_download_waits_and_saves(env, capsys, monkeypatch):
    h.save_key("k")
    fake = FakeFathom(ready_after=3)
    monkeypatch.setattr(h, "http", fake)
    code, res = run(capsys, "download", "1", "--wait", "60")
    assert code == 0 and res["ok"] and Path(res["path"]).name == "fathom_1.mp4"
    assert fake.posts == 1 and fake.polls == 3


def test_still_processing_is_75_and_repeat_reuses_download(env, capsys, monkeypatch):
    h.save_key("k")
    fake = FakeFathom(ready_after=10 ** 6)
    monkeypatch.setattr(h, "http", fake)
    code, res = run(capsys, "download", "1", "--wait", "0")
    assert code == 75 and res["state"] == "processing"
    code, _ = run(capsys, "download", "1", "--wait", "0")
    assert code == 75 and fake.posts == 1, "the repeat must poll the same download, not request a new one"


def test_forbidden_is_exit_6(env, capsys, monkeypatch):
    h.save_key("k")
    monkeypatch.setattr(h, "http", FakeFathom(post_status=403))
    code, _ = run(capsys, "download", "1")
    assert code == 6


def test_failed_generation_is_exit_5(env, capsys, monkeypatch):
    h.save_key("k")
    monkeypatch.setattr(h, "http", FakeFathom(poll_status="failed"))
    code, res = run(capsys, "download", "1", "--wait", "5")
    assert code == 5 and "generation_failed" in res["error"]


def test_send_hands_file_to_tg_big_file_and_cleans_up(env, capsys, monkeypatch):
    h.save_key("k")
    monkeypatch.setattr(h, "http", FakeFathom())
    seen = {}

    class P:
        returncode = 0
        stdout = '{"ok": true, "chat": 5, "message_id": 9}\n'
        stderr = ""

    def fake_run(cmd, **kw):
        seen["cmd"] = cmd
        return P()

    monkeypatch.setattr(h.subprocess, "run", fake_run)
    code, res = run(capsys, "send", "1", "--chat", "5")
    assert code == 0 and res["telegram"]["message_id"] == 9
    assert "--send" in seen["cmd"] and "5" in seen["cmd"]
    assert seen["cmd"][seen["cmd"].index("--caption") + 1] == "Фінанси"
    assert not (env / "out" / "fathom_1.mp4").exists()


def test_send_over_2gb_refused(env, capsys, monkeypatch):
    h.save_key("k")
    monkeypatch.setattr(h, "http", FakeFathom())
    monkeypatch.setattr(h, "TG_MAX", 3)
    code, res = run(capsys, "send", "1", "--chat", "5")
    assert code == 7 and res["ok"] is False
