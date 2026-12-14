"""recording: the audio of an ended call as a file, never the dead recordingUrl."""
import importlib
import io
import json
import os
import shutil
import sys
import urllib.error

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

SIGNED = "https://r2.example/rec.wav?X-Amz-Signature=abc"
CALL = {"id": "01a1-call", "status": "ended", "assistantId": "asst", "phoneNumberId": "pn",
        "startedAt": "2026-11-18T11:44:10Z", "endedAt": "2026-11-18T11:48:53Z",
        "endedReason": "customer-ended-call", "customer": {"number": "+10000003106"},
        "transcript": "AI: Добрий день\nUser: " + "так " * 800,
        "recordingUrl": "https://hipaa-recordings.r2.cloudflarestorage.com/x.wav"}


class _Resp(io.BytesIO):
    def __init__(self, data, headers=None):
        super().__init__(data)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def h(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for k, v in {"VAPI_API_KEY": "k", "VAPI_PHONE_NUMBER_ID": "pn", "VAPI_ASSISTANT_ID": "asst",
                 "VAPI_BASE_URL": "https://api.vapi.ai"}.items():
        monkeypatch.setenv(k, v)
    mod = importlib.reload(importlib.import_module("handler"))
    mod.call = dict(CALL)
    mod.seen = []

    def fake_urlopen(req, timeout=0):
        mod.seen.append(req)
        if req.full_url == SIGNED:
            assert "Authorization" not in req.headers, "signed URL must go without the key"
            return _Resp(b"RIFF" + b"\0" * 4000)
        return _Resp(json.dumps(mod.call).encode())

    class _Opener:
        def open(self, req, timeout=0):
            mod.seen.append(req)
            assert req.full_url.endswith("/call/01a1-call/mono-recording")
            raise urllib.error.HTTPError(req.full_url, 302, "Found", {"Location": SIGNED}, None)

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(mod.urllib.request, "build_opener", lambda *a: _Opener())
    monkeypatch.setattr(shutil, "which", lambda n: None)
    return mod


def test_recording_saved_as_file_with_full_transcript(h, tmp_path):
    out = h.get_recording("01a1-call")
    assert "✅ Запис дзвінка збережено" in out
    rec = tmp_path / "files" / "call_recordings" / "dzvinok_2026-11-18_3106_01a1-cal.wav"
    assert rec.exists() and rec.read_bytes().startswith(b"RIFF")
    txt = rec.with_suffix(".txt").read_text(encoding="utf-8")
    assert txt == CALL["transcript"]          # not cut at 2000 like status
    assert "hipaa-recordings" not in out


def test_foreign_call_refused(h):
    h.call["assistantId"] = "someone-else"
    assert "не твій дзвінок" in h.get_recording("01a1-call")
    assert not any(getattr(r, "full_url", "") == SIGNED for r in h.seen)


def test_not_connected_has_no_recording(h):
    h.call.pop("recordingUrl")
    h.call["endedReason"] = "call.in-progress.error-providerfault-outbound-sip-480-temporarily-unavailable"
    assert "Запису цього дзвінка немає" in h.get_recording("01a1-call")


def test_status_points_to_recording_not_dead_url(h):
    out = h.get_status("01a1-call")
    assert "hipaa-recordings" not in out
    assert "handler.py recording 01a1-call" in out
    assert "повний транскрипт збереже" in out
