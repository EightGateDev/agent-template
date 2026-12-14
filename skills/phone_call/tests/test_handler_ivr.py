"""--ivr: the menu rule and the dtmf tool ride in the call itself (a hotline with a voice menu)."""
import importlib
import io
import json
import os
import sys
import urllib.error

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

SAVED = {"id": "asst", "firstMessage": "Добрий день!",
         "model": {"provider": "groq", "model": "llama-3.3-70b-versatile", "temperature": 0.7,
                   "messages": [{"role": "system", "content": "МЕТА: {{task}} мовою {{language}}"}]}}


class _Resp(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@pytest.fixture
def h(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for k, v in {"VAPI_API_KEY": "k", "VAPI_PHONE_NUMBER_ID": "pn", "VAPI_ASSISTANT_ID": "asst",
                 "VAPI_BASE_URL": "https://api.vapi.ai", "VAPI_DEFAULT_LANG": "uk"}.items():
        monkeypatch.setenv(k, v)
    mod = importlib.import_module("handler")
    mod = importlib.reload(mod)
    mod.sent = []
    mod.assistant = json.loads(json.dumps(SAVED))

    def fake_urlopen(req, timeout=0):
        mod.sent.append(req)
        if req.get_method() == "GET":
            if mod.assistant is None:
                raise urllib.error.URLError("down")
            return _Resp(json.dumps(mod.assistant).encode())
        return _Resp(b'{"id": "call1"}')

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    return mod


def _payload(h):
    post = [r for r in h.sent if r.get_method() == "POST"]
    assert len(post) == 1
    return json.loads(post[0].data)


def test_plain_call_unchanged(h):
    out = h.make_call("+10000300545", "з'єднати з оператором", "uk")
    assert "call1" in out
    o = _payload(h)["assistantOverrides"]
    assert o["firstMessageMode"] == "assistant-speaks-first" and o["firstMessage"]
    assert "model" not in o and o["variableValues"]["ivr_mode"] == "ні"
    assert not [r for r in h.sent if r.get_method() == "GET"]


def test_ivr_adds_dtmf_and_rule_on_top(h):
    out = h.make_call("+10000300545", "з'єднати з оператором", "uk", ivr=True)
    o = _payload(h)["assistantOverrides"]
    assert "firstMessage" not in o and o["firstMessageMode"] == "assistant-waits-for-user"
    m = o["model"]
    assert m["provider"] == "groq" and m["model"] == "llama-3.3-70b-versatile" and m["temperature"] == 0.7
    assert {"type": "dtmf"} in m["tools"]
    sysmsg = m["messages"][0]["content"]
    assert sysmsg.startswith(h.IVR_RULE) and sysmsg.endswith("МЕТА: {{task}} мовою {{language}}")
    assert o["variableValues"]["task"] == "з'єднати з оператором" and o["variableValues"]["ivr_mode"] == "так"
    assert "додано" in out


def test_ivr_keeps_existing_dtmf_once(h):
    h.assistant["model"]["tools"] = [{"type": "dtmf"}, {"type": "endCall"}]
    out = h.make_call("+10000300545", "оператор", "uk", ivr=True)
    tools = _payload(h)["assistantOverrides"]["model"]["tools"]
    assert tools.count({"type": "dtmf"}) == 1 and {"type": "endCall"} in tools
    assert "є в асистента" in out


def test_ivr_assistant_unreadable_falls_back_to_task(h):
    h.assistant = None
    out = h.make_call("+10000300545", "оператор", "uk", ivr=True)
    o = _payload(h)["assistantOverrides"]
    assert "model" not in o and o["variableValues"]["task"].startswith(h.IVR_RULE)
    assert "Call initiated" in out and "не прочитано" in out


def test_status_shows_pressed_digits(h):
    call = {"status": "ended", "endedReason": "silence-timed-out", "startedAt": "2026-10-28T13:11:00Z",
            "endedAt": "2026-10-28T13:12:05Z", "transcript": "User: меню",
            "messages": [{"role": "tool_calls", "toolCalls": [
                {"function": {"name": "dtmf", "arguments": "{\"keys\": \"0\"}"}}]}]}
    h.assistant = call
    assert "Натиснуто цифри: 0" in h.get_status("call1")
    call["messages"] = [{"role": "bot", "message": "Добрий день"}]
    assert "Цифр не натискав" in h.get_status("call1")


def test_status_explains_sip_480(h):
    h.assistant = {"status": "ended", "startedAt": "2026-11-09T08:46:50Z", "endedAt": "2026-11-09T08:47:20Z",
                   "endedReason": "call.in-progress.error-providerfault-outbound-sip-480-temporarily-unavailable"}
    out = h.get_status("call1")
    assert "❌" in out and "недосяжний" in out and "Апарат НЕ дзвонив" in out
    h.assistant = {"status": "ended", "endedReason": "customer-ended-call",
                   "startedAt": "2026-11-09T08:46:50Z", "endedAt": "2026-11-09T08:47:50Z"}
    assert "Що це означає" not in h.get_status("call1")


def test_call_started_is_not_a_conversation(h):
    out = h.make_call("+10000300545", "привітатись", "uk")
    assert "лише ЗАПУЩЕНО" in out and "розмова йде" in out
