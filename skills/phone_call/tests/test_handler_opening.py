"""--greeting / --wait: who speaks first and with what line (calling a hotel reception)."""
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
         "model": {"provider": "openai", "model": "gpt-4.1", "temperature": 0.7,
                   "messages": [{"role": "system", "content": "ти ВЖЕ привіталася. МЕТА: {{task}}"}]}}
HOTEL = "Добрий вечір! Це Робі, асистент компанії RentBAZA. Хочу дізнатися про вільні номери."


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
    mod = importlib.reload(importlib.import_module("handler"))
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


def _overrides(h):
    post = [r for r in h.sent if r.get_method() == "POST"]
    assert len(post) == 1
    return json.loads(post[0].data)["assistantOverrides"]


def test_default_greeting_is_named_in_the_output(h):
    out = h.make_call("+10000422444", "дізнатися про номери", "uk")
    o = _overrides(h)
    assert o["firstMessage"] == h.LANGS["uk"]["greeting"] and o["firstMessageMode"] == "assistant-speaks-first"
    assert f"Перший рядок: «{h.LANGS['uk']['greeting']}»" in out


def test_greeting_replaces_the_fixed_line(h):
    out = h.make_call("+10000422444", "дізнатися про номери", "uk", greeting="  " + HOTEL + "\n")
    o = _overrides(h)
    assert o["firstMessage"] == HOTEL and o["firstMessageMode"] == "assistant-speaks-first"
    assert "model" not in o and HOTEL in out
    assert not [r for r in h.sent if r.get_method() == "GET"]


def test_wait_lets_the_other_side_speak_first_then_says_the_greeting(h):
    out = h.make_call("+10000422444", "дізнатися про номери", "uk", greeting=HOTEL, wait=True)
    o = _overrides(h)
    assert "firstMessage" not in o and o["firstMessageMode"] == "assistant-waits-for-user"
    m = o["model"]
    assert m["provider"] == "openai" and m["model"] == "gpt-4.1" and "tools" not in m
    sysmsg = m["messages"][0]["content"]
    assert sysmsg.startswith("ЗАРАЗ ТИ ДЗВОНИШ В ОРГАНІЗАЦІЮ") and f"дослівно: «{HOTEL}»" in sysmsg
    assert "НЕ діє" in sysmsg and sysmsg.endswith("МЕТА: {{task}}")
    assert o["variableValues"]["task"] == "дізнатися про номери"
    assert "Першою говорить людина" in out and HOTEL in out


def test_wait_without_greeting_still_names_who_calls(h):
    h.make_call("+10000422444", "дізнатися про номери", "uk", wait=True)
    sysmsg = _overrides(h)["model"]["messages"][0]["content"]
    assert "хто дзвонить" in sysmsg and "дослівно" not in sysmsg


def test_wait_assistant_unreadable_puts_rule_into_task(h):
    h.assistant = None
    out = h.make_call("+10000422444", "дізнатися про номери", "uk", greeting=HOTEL, wait=True)
    o = _overrides(h)
    assert "model" not in o and o["variableValues"]["task"].startswith("ЗАРАЗ ТИ ДЗВОНИШ В ОРГАНІЗАЦІЮ")
    assert o["variableValues"]["task"].endswith("МЕТА: дізнатися про номери")
    assert "Call initiated" in out


def test_ivr_wins_over_wait(h):
    h.make_call("+10000300545", "оператор", "uk", ivr=True, wait=True)
    o = _overrides(h)
    assert o["model"]["messages"][0]["content"].startswith(h.IVR_RULE)
    assert {"type": "dtmf"} in o["model"]["tools"]


def test_too_long_greeting_is_refused_before_dialling(h):
    out = h.make_call("+10000422444", "x", "uk", greeting="а" * 301)
    assert "задовгий" in out and not h.sent


def test_cli_parses_greeting_and_wait(h, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(h, "make_call", lambda *a: seen.setdefault("a", a) and "ok")
    monkeypatch.setattr(sys, "argv", ["handler.py", "+10000422444", "дізнатися", "про", "номери",
                                      "--greeting", HOTEL, "--wait", "--lang", "uk"])
    src = open(h.__file__, encoding="utf-8").read().split('if __name__ == "__main__":', 1)[1]
    import textwrap
    exec(textwrap.dedent(src), h.__dict__)
    assert seen["a"] == ("+10000422444", "дізнатися про номери", "uk", False, HOTEL, True)
