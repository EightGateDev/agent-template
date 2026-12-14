import importlib.util
import sys
import urllib.error
from pathlib import Path

HANDLER_PATH = Path(__file__).resolve().parents[1] / "handler.py"
SPEC = importlib.util.spec_from_file_location("youtube_handler", HANDLER_PATH)
handler = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = handler
SPEC.loader.exec_module(handler)


class Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


def test_frames_take_the_largest_available_still_per_slot(monkeypatch, tmp_path):
    # a video without captions must still yield stills: cover + ~25/50/75%.
    available = {"maxresdefault": 50000, "maxres1": 40000, "sd2": 30000, "hq3": 20000, "maxres2": 900}
    seen = []

    def fake_urlopen(request, timeout):
        name = request.full_url.rsplit("/", 1)[1][:-4]
        seen.append(name)
        if name not in available:
            raise urllib.error.HTTPError(request.full_url, 404, "Not Found", {}, None)
        return Response(b"x" * available[name])

    monkeypatch.setattr(handler.urllib.request, "urlopen", fake_urlopen)
    frames = handler.video_frames("https://www.youtube.com/watch?v=tUbZEA2-FzA", str(tmp_path))
    assert [f["at"] for f in frames] == ["cover", "~25%", "~50%", "~75%"]
    assert [Path(f["path"]).name for f in frames] == [
        "cover_maxresdefault.jpg", "25_maxres1.jpg", "50_sd2.jpg", "75_hq3.jpg"]
    assert "maxres2" in seen  # the grey 120×90 stub is skipped, not saved
    assert all(Path(f["path"]).exists() for f in frames)


def test_agent_env_file_is_read_without_exported_env(tmp_path):
    env = tmp_path / ".env"
    env.write_text('A=1\nexport YOUTUBE_API_KEY="test-key"\n')
    assert handler._agent_env_value("YOUTUBE_API_KEY", env) == "test-key"
    assert handler._agent_env_value("MISSING", env) == ""


def test_yt_get_uses_the_users_key_directly(monkeypatch):
    monkeypatch.setenv("YOUTUBE_API_KEY", "test-key")
    calls = []

    def fake_get(url, headers=None):
        calls.append(url)
        return 200, {"items": []}

    monkeypatch.setattr(handler, "_get", fake_get)
    assert handler.yt_get("search", {"q": "x"}, "search.list") == {"items": []}
    assert calls[0].startswith("https://www.googleapis.com/youtube/v3/search?") and "key=test-key" in calls[0]


def test_analyze_keeps_metadata_and_frames_when_transcript_quota_is_exhausted(monkeypatch, capsys):
    import json
    monkeypatch.setenv("SUPADATA_API_KEY", "test-key")
    monkeypatch.setattr(handler, "yt_videos", lambda ids: [{"id": ids[0], "title": "t"}])
    monkeypatch.setattr(handler, "_get", lambda url, headers: (429, {
        "error": "limit-exceeded", "message": "Limit Exceeded"}))
    monkeypatch.setattr(handler, "video_frames", lambda vid: [{"at": "cover", "path": "/tmp/x.jpg", "bytes": 9}])
    monkeypatch.setattr(sys, "argv", ["handler.py", "analyze", "https://www.youtube.com/watch?v=S2_aVg8DtsM"])
    handler.main()
    out = json.loads(capsys.readouterr().out)
    assert out["metadata"]["id"] == "S2_aVg8DtsM"
    assert out["transcript"] is None
    assert "limit reached" in out["transcript_error"]
    assert out["frames"] and out["frames_hint"].startswith("No transcript")
