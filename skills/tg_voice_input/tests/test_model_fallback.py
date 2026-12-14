"""Groq rate-limits each Whisper model separately, so a per-model 429 is retried once on the other model."""
import io
import json
import pathlib
import sys
import urllib.error

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import handler  # noqa: E402

GROQ_RPD = json.dumps({"error": {"message": "Rate limit reached for model `whisper-large-v3-turbo` "
                                            "in organization `org_test` service tier `on_demand` on requests "
                                            "per day (RPD): Limit 100, Used 100, Requested 1.",
                                 "type": "requests", "code": "rate_limit_exceeded"}}).encode()
OTHER_429 = json.dumps({"message": "quota exhausted"}).encode()


def _err(code, body):
    return urllib.error.HTTPError("https://x/openai/v1/audio/transcriptions", code, "err", {}, io.BytesIO(body))


def _fake_post(fail_models, code, body, calls):
    def post(filename, mime, audio_bytes, model="", key=""):
        calls.append(model)
        if model in fail_models:
            raise _err(code, body)
        return f"text via {model}"
    return post


def test_model_rate_limit_retries_on_fallback(monkeypatch):
    calls = []
    monkeypatch.setattr(handler, "MODEL", "whisper-large-v3-turbo")
    monkeypatch.setattr(handler, "FALLBACK_MODEL", "whisper-large-v3")
    monkeypatch.setattr(handler, "_groq_post", _fake_post({"whisper-large-v3-turbo"}, 429, GROQ_RPD, calls))
    assert handler._groq_post_any_model("a.ogg", "audio/ogg", b"x") == "text via whisper-large-v3"
    assert calls == ["whisper-large-v3-turbo", "whisper-large-v3"]
    assert handler.LAST_MODEL == "whisper-large-v3"


def test_both_models_limited_reports_groq_reason(monkeypatch):
    calls = []
    monkeypatch.setattr(handler, "MODEL", "whisper-large-v3-turbo")
    monkeypatch.setattr(handler, "FALLBACK_MODEL", "whisper-large-v3")
    monkeypatch.setattr(handler, "_groq_post",
                        _fake_post({"whisper-large-v3-turbo", "whisper-large-v3"}, 429, GROQ_RPD, calls))
    try:
        handler._groq_post_any_model("a.ogg", "audio/ogg", b"x")
        raise AssertionError("expected HTTPError")
    except urllib.error.HTTPError as e:
        assert b"Rate limit reached" in e.read()
    assert calls == ["whisper-large-v3-turbo", "whisper-large-v3"]


def test_400_is_passed_through_for_the_mp3_retry(monkeypatch):
    calls = []
    monkeypatch.setattr(handler, "_groq_post", _fake_post({handler.MODEL}, 400, b'{"error":"bad"}', calls))
    try:
        handler._groq_post_any_model("a.ogg", "audio/ogg", b"x")
        raise AssertionError("expected HTTPError")
    except urllib.error.HTTPError as e:
        assert e.code == 400
    assert calls == [handler.MODEL]


def test_env_falls_back_to_agent_dotenv(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text('GROQ_BASE_URL="https://groq.example/base"\nOTHER=1\n')
    monkeypatch.setattr(handler, "AGENT_DIR", str(tmp_path))
    monkeypatch.delenv("GROQ_BASE_URL", raising=False)
    assert handler._env("GROQ_BASE_URL") == "https://groq.example/base"
    monkeypatch.setenv("GROQ_BASE_URL", "https://exported")
    assert handler._env("GROQ_BASE_URL") == "https://exported"
    assert handler._env("MISSING", "d") == "d"


def test_other_429_is_not_retried(monkeypatch):
    calls = []
    monkeypatch.setattr(handler, "MODEL", "whisper-large-v3-turbo")
    monkeypatch.setattr(handler, "FALLBACK_MODEL", "whisper-large-v3")
    monkeypatch.setattr(handler, "_groq_post", _fake_post({"whisper-large-v3-turbo"}, 429, OTHER_429, calls))
    try:
        handler._groq_post_any_model("a.ogg", "audio/ogg", b"x")
        raise AssertionError("expected HTTPError")
    except urllib.error.HTTPError as e:
        assert e.code == 429
    assert calls == ["whisper-large-v3-turbo"]
