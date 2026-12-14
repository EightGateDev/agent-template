"""Offline checks for youtube_upload — a fake YouTube instead of the network, no gog, no tokens."""
import importlib.util
import json
from pathlib import Path

import pytest

_SPEC = importlib.util.spec_from_file_location("youtube_upload_handler", Path(__file__).with_name("handler.py"))
h = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(h)


class FakeYouTube:
    """Resumable upload server: keeps what it got, can drop one chunk with a 503."""

    def __init__(self, privacy_back="private", fail_once_at=None):
        self.got = 0
        self.size = None
        self.meta = None
        self.privacy_back = privacy_back
        self.fail_once_at = fail_once_at
        self.sessions = 0

    def __call__(self, method, url, *, data=None, headers=None, timeout=60):
        headers = headers or {}
        if url.startswith(h.UPLOAD_URL):
            self.sessions += 1
            self.meta = json.loads(data)
            self.size = int(headers["X-Upload-Content-Length"])
            return 200, {"Location": "https://upload.example/s1"}, b""
        if url == "https://upload.example/s1":
            rng = headers["Content-Range"]
            if rng.startswith("bytes */"):
                return self._progress()
            start = int(rng.split()[1].split("-")[0])
            if self.fail_once_at is not None and start >= self.fail_once_at:
                self.fail_once_at = None
                return 503, {}, b""
            assert start == self.got, "client must resume from what the server has"
            self.got += len(data)
            return self._progress()
        if url.startswith(h.API + "/channels"):
            return 200, {}, json.dumps({"items": [{"id": "UC1", "snippet": {"title": "Test Channel"}}]}).encode()
        if url.startswith(h.API + "/playlists") or url.startswith(h.API + "/playlistItems"):
            return self._playlists(method, url, data)
        raise AssertionError(url)

    playlists: list = None
    items: list = None
    can_manage = True

    def _playlists(self, method, url, data):
        from urllib.parse import parse_qs, urlparse
        self.playlists = self.playlists if self.playlists is not None else []
        self.items = self.items if self.items is not None else []
        q = {k: v[0] for k, v in parse_qs(urlparse(url).query).items()}
        denied = (403, {}, json.dumps({"error": {"message": "Insufficient Permission",
                                                 "errors": [{"reason": "insufficientPermissions"}]}}).encode())
        if "/playlistItems" in url:
            if method == "GET":
                hit = [i for i in self.items if i == (q["playlistId"], q.get("videoId"))]
                return 200, {}, json.dumps({"items": [{"id": "pi"}] if hit else []}).encode()
            if not self.can_manage:
                return denied
            sn = json.loads(data)["snippet"]
            self.items.append((sn["playlistId"], sn["resourceId"]["videoId"]))
            return 200, {}, json.dumps({"id": "pi"}).encode()
        if method == "GET":
            return 200, {}, json.dumps({"items": [{
                "id": pid, "snippet": {"title": t}, "status": {"privacyStatus": pr},
                "contentDetails": {"itemCount": sum(1 for i in self.items if i[0] == pid)}}
                for pid, t, pr in self.playlists]}).encode()
        if not self.can_manage:
            return denied
        body = json.loads(data)
        pid = f"PL{len(self.playlists) + 1}"
        self.playlists.append((pid, body["snippet"]["title"], body["status"]["privacyStatus"]))
        return 200, {}, json.dumps({"id": pid, "snippet": body["snippet"], "status": body["status"]}).encode()

    def _progress(self):
        if self.got >= self.size:
            return 200, {}, json.dumps({"id": "vid123", "status": {
                "privacyStatus": self.privacy_back, "uploadStatus": "uploaded"}}).encode()
        return 308, ({"Range": f"bytes=0-{self.got - 1}"} if self.got else {}), b""


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setattr(h, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(h, "CHUNK", 256 * 1024)
    monkeypatch.setattr(h, "access_token", lambda account: "tok")
    monkeypatch.setattr(h, "granted_scopes", lambda token: {h.SCOPE_UPLOAD, h.SCOPE_READ})
    monkeypatch.setattr(h.time, "sleep", lambda s: None)
    yt = FakeYouTube()
    monkeypatch.setattr(h, "http", yt)
    video = tmp_path / "lecture.mp4"
    video.write_bytes(b"v" * (256 * 1024 * 3 + 1000))
    return yt, video


def run(argv, capsys):
    code = h.main(argv)
    return code, json.loads(capsys.readouterr().out)


def test_upload_private_by_default_in_chunks(env, capsys):
    yt, video = env
    code, out = run(["upload", str(video), "--title", "Lecture 1", "--tags", "history, science",
                     "--account", "you@example.com"], capsys)
    assert code == 0 and out["ok"] and out["video_id"] == "vid123"
    assert out["url"] == "https://youtu.be/vid123" and out["privacy"] == "private"
    assert yt.got == video.stat().st_size
    assert yt.meta["status"] == {"privacyStatus": "private", "selfDeclaredMadeForKids": False}
    assert yt.meta["snippet"]["tags"] == ["history", "science"]


def test_resumes_after_a_dropped_chunk(env, capsys):
    yt, video = env
    yt.fail_once_at = 256 * 1024
    code, out = run(["upload", str(video), "--title", "T", "--account", "you@example.com"], capsys)
    assert code == 0 and out["video_id"] == "vid123" and yt.got == video.stat().st_size


def test_same_file_and_title_is_not_uploaded_twice(env, capsys):
    yt, video = env
    run(["upload", str(video), "--title", "T", "--account", "you@example.com"], capsys)
    code, out = run(["upload", str(video), "--title", "T", "--account", "you@example.com"], capsys)
    assert code == 0 and out["already_uploaded"] and yt.sessions == 1


def test_privacy_downgrade_is_reported(env, capsys):
    yt, video = env
    yt.privacy_back = "private"
    code, out = run(["upload", str(video), "--title", "T", "--privacy", "unlisted",
                     "--account", "you@example.com"], capsys)
    assert code == 0 and out["privacy"] == "private" and "unlisted" in out["note"]


def test_dry_run_uploads_nothing(env, capsys):
    yt, video = env
    code, out = run(["upload", str(video), "--title", "T", "--dry-run", "--account", "you@example.com"], capsys)
    assert code == 0 and out["dry_run"] and out["channel"] == "Test Channel"
    assert yt.sessions == 0 and yt.got == 0


def test_missing_upload_scope_asks_to_reconnect(env, monkeypatch, capsys):
    _, video = env
    monkeypatch.setattr(h, "granted_scopes", lambda token: {h.SCOPE_READ})
    code, out = run(["upload", str(video), "--title", "T", "--account", "you@example.com"], capsys)
    assert code == 3 and out["action"] == "connect"


def test_missing_file_and_bad_metadata(env, capsys):
    _, video = env
    assert run(["upload", "/nope.mp4", "--title", "T", "--account", "a"], capsys)[0] == 4
    assert run(["upload", str(video), "--title", "x" * 101, "--account", "a"], capsys)[0] == 2
    assert run(["upload", str(video), "--title", "a <b>", "--account", "a"], capsys)[0] == 2
    assert run(["upload", str(video), "--title", "T", "--privacy", "secret", "--account", "a"], capsys)[0] == 2


def test_no_channel_is_its_own_error(env, monkeypatch, capsys):
    _, video = env
    monkeypatch.setattr(h, "http", lambda *a, **k: (200, {}, b'{"items": []}'))
    code, out = run(["upload", str(video), "--title", "T", "--dry-run", "--account", "a"], capsys)
    assert code == 6


def test_set_privacy_sends_the_whole_status_back(monkeypatch, capsys):
    monkeypatch.setattr(h, "access_token", lambda account: "tok")
    sent = {}

    def fake(method, url, *, data=None, headers=None, timeout=60):
        if method == "GET":
            return 200, {}, json.dumps({"items": [{"id": "v1", "status": {
                "privacyStatus": "private", "uploadStatus": "processed", "license": "youtube",
                "embeddable": True, "selfDeclaredMadeForKids": False, "madeForKids": False}}]}).encode()
        sent.update(json.loads(data))
        return 200, {}, json.dumps({"id": "v1", "status": {"privacyStatus": sent["status"]["privacyStatus"]}}).encode()

    monkeypatch.setattr(h, "http", fake)
    code, out = run(["video", "v1", "--set-privacy", "unlisted", "--account", "a"], capsys)
    assert code == 0 and out["ok"] and out["privacy"] == "unlisted" and out["before"] == "private"
    assert sent["status"] == {"privacyStatus": "unlisted", "license": "youtube", "embeddable": True,
                              "selfDeclaredMadeForKids": False}


def test_set_privacy_reports_what_youtube_kept(monkeypatch, capsys):
    monkeypatch.setattr(h, "access_token", lambda account: "tok")
    monkeypatch.setattr(h, "http", lambda method, url, **k: (200, {}, json.dumps(
        {"items": [{"id": "v1", "status": {"privacyStatus": "private"}}]} if method == "GET"
        else {"id": "v1", "status": {"privacyStatus": "private"}}).encode()))
    code, out = run(["video", "v1", "--set-privacy", "unlisted", "--account", "a"], capsys)
    assert code == 0 and out["ok"] is False and "Studio" in out["note"]


def test_connect_code_becomes_callback_url(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(h, "STATE_DIR", tmp_path)
    monkeypatch.setattr(h, "REDIRECT_HOST", "auth.example.com")
    monkeypatch.setattr(h, "ensure_gog_client", lambda: tmp_path / "c.json")
    monkeypatch.setattr(h, "check_ready", lambda acc: ("t", {"channel": "C", "channel_id": "UC1"}))
    calls = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(h, "gog", lambda *a, **k: calls.append(a) or R())
    code, out = run(["connect", "--account", "you@example.com", "--code", "4/0Ab-xyz"], capsys)
    assert code == 0 and out["connected"]
    args = calls[-1]
    assert args[args.index("--auth-url") + 1] == "https://auth.example.com/oauth2/callback?code=4%2F0Ab-xyz"
    assert args[args.index("--client") + 1] == "youtube"
    assert json.loads((tmp_path / "config.json").read_text())["account"] == "you@example.com"


def test_connect_step1_parses_gog_auth_url(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(h, "ensure_gog_client", lambda: tmp_path / "c.json")

    class R:
        returncode, stderr = 0, ""
        stdout = "auth_url\thttps://accounts.google.com/o/oauth2/auth?x=1\nstate_reused\tfalse\n"

    monkeypatch.setattr(h, "gog", lambda *a, **k: R())
    code, out = run(["connect", "--account", "you@example.com"], capsys)
    assert code == 0 and out["auth_url"] == "https://accounts.google.com/o/oauth2/auth?x=1"


def test_upload_into_playlist_creates_it_once(env, capsys):
    yt, video = env
    code, out = run(["upload", str(video), "--title", "Weekly 1", "--playlist", "Weekly news",
                     "--playlist-privacy", "unlisted", "--account", "a"], capsys)
    assert code == 0 and out["playlist"]["ok"] and out["playlist"]["created"] and out["playlist"]["added"]
    assert out["playlist"]["privacy"] == "unlisted"
    assert yt.playlists == [("PL1", "Weekly news", "unlisted")] and yt.items == [("PL1", "vid123")]
    # same file again: not re-uploaded, not added twice, no second playlist
    code, out = run(["upload", str(video), "--title", "Weekly 1", "--playlist", "weekly  news",
                     "--account", "a"], capsys)
    assert code == 0 and out["already_uploaded"] and out["playlist"]["added"] is False
    assert len(yt.playlists) == 1 and len(yt.items) == 1 and yt.sessions == 1


def test_playlist_without_permission_keeps_the_upload(env, capsys):
    yt, video = env
    yt.can_manage = False
    code, out = run(["upload", str(video), "--title", "T", "--playlist", "Weekly news", "--account", "a"], capsys)
    assert code == 0 and out["video_id"] == "vid123"
    assert out["playlist"]["ok"] is False and out["playlist"]["action"] == "connect"


def test_dry_run_says_playlist_needs_reconnect(env, monkeypatch, capsys):
    yt, video = env
    code, out = run(["upload", str(video), "--title", "T", "--playlist", "P", "--dry-run", "--account", "a"], capsys)
    assert code == 0 and out["playlist"]["action"] == "connect" and out["playlists_allowed"] is False
    monkeypatch.setattr(h, "granted_scopes", lambda token: {h.SCOPE_UPLOAD, h.SCOPE_READ, h.SCOPE_MANAGE})
    code, out = run(["upload", str(video), "--title", "T", "--playlist", "P", "--dry-run", "--account", "a"], capsys)
    assert out["playlist"]["will_create"] and yt.playlists == [] and yt.sessions == 0


def test_playlist_commands(env, capsys):
    yt, _ = env
    code, out = run(["playlist-create", "--title", "Weekly news", "--privacy", "unlisted", "--account", "a"], capsys)
    assert code == 0 and out["created"] and out["playlist_id"] == "PL1"
    code, out = run(["playlist-create", "--title", "Weekly news", "--account", "a"], capsys)
    assert code == 0 and out["created"] is False and len(yt.playlists) == 1
    code, out = run(["playlist-add", "v1", "--playlist", "Other", "--account", "a"], capsys)
    assert code == 4 and out["playlists"] == ["Weekly news"]
    code, out = run(["playlist-add", "v1", "--playlist", "PL1", "--account", "a"], capsys)
    assert code == 0 and out["added"]
    code, out = run(["playlist-add", "v1", "--playlist", "Weekly news", "--account", "a"], capsys)
    assert code == 0 and out["added"] is False
    code, out = run(["playlists", "--account", "a"], capsys)
    assert out["playlists"][0]["videos"] == 1 and out["playlists"][0]["privacy"] == "unlisted"
    yt.can_manage = False
    code, out = run(["playlist-create", "--title", "New list", "--account", "a"], capsys)
    assert code == 3 and out["action"] == "connect"


def test_connect_asks_for_playlist_permission(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(h, "ensure_gog_client", lambda: tmp_path / "c.json")
    calls = []

    class R:
        returncode, stderr = 0, ""
        stdout = "auth_url\thttps://accounts.google.com/o/oauth2/auth?x=1\n"

    monkeypatch.setattr(h, "gog", lambda *a, **k: calls.append(a) or R())
    run(["connect", "--account", "you@example.com"], capsys)
    scopes = calls[-1][calls[-1].index("--extra-scopes") + 1].split(",")
    assert h.SCOPE_MANAGE in scopes and h.SCOPE_UPLOAD in scopes


def test_connect_keeps_default_client_for_gmail(monkeypatch, tmp_path, capsys):
    # gog auth add --client youtube remaps the account to `youtube` → Gmail/Calendar lose access
    monkeypatch.setenv("GOG_HOME", str(tmp_path / "gog"))
    monkeypatch.setattr(h, "STATE_DIR", tmp_path / "state")
    monkeypatch.setattr(h, "ensure_gog_client", lambda: tmp_path / "c.json")
    monkeypatch.setattr(h, "check_ready", lambda acc: ("t", {"channel": "C", "channel_id": "UC1"}))
    cfg = tmp_path / "gog" / "config.json"
    cfg.parent.mkdir()
    cfg.write_text(json.dumps({"keyring_backend": "file", "account_clients": {"other@example.com": "work"}}))

    class R:
        returncode, stdout, stderr = 0, "auth_url https://accounts.google.com/o?x=1", ""

    def fake_gog(*a, **k):
        d = json.loads(cfg.read_text())
        d.setdefault("account_clients", {})["you@example.com"] = "youtube"
        cfg.write_text(json.dumps(d))
        return R()

    monkeypatch.setattr(h, "gog", fake_gog)
    assert run(["connect", "--account", "you@example.com"], capsys)[0] == 0
    assert run(["connect", "--account", "you@example.com", "--code", "http://localhost:1/oauth2/callback?code=4%2F0x"], capsys)[0] == 0
    d = json.loads(cfg.read_text())
    assert d["account_clients"] == {"other@example.com": "work"} and d["keyring_backend"] == "file"


def test_bare_code_without_redirect_host_is_rejected_full_url_is_passed_through(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(h, "STATE_DIR", tmp_path)
    monkeypatch.setattr(h, "REDIRECT_HOST", "")
    monkeypatch.setattr(h, "ensure_gog_client", lambda: tmp_path / "c.json")
    monkeypatch.setattr(h, "check_ready", lambda acc: ("t", {"channel": "C", "channel_id": "UC1"}))
    calls = []

    class R:
        returncode, stdout, stderr = 0, "", ""

    monkeypatch.setattr(h, "gog", lambda *a, **k: calls.append(a) or R())
    assert run(["connect", "--account", "you@example.com", "--code", "4/0Ab-xyz"], capsys)[0] == 2
    url = "http://localhost:1/oauth2/callback?code=4%2F0Ab-xyz"
    assert run(["connect", "--account", "you@example.com", "--code", url], capsys)[0] == 0
    args = calls[-1]
    assert args[args.index("--auth-url") + 1] == url and "--redirect-host" not in args
