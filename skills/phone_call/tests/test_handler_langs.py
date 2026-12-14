"""Call languages beyond uk/ru/en (here: a Slovak default with German and English), ElevenLabs v4 on calls."""
import importlib
import io
import json
import os
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


class _Resp(io.BytesIO):
    headers = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _load(monkeypatch, tmp_path, **env):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    for k in list(os.environ):
        if k.startswith("VAPI_"):
            monkeypatch.delenv(k)
    base = {"VAPI_API_KEY": "tok", "VAPI_PHONE_NUMBER_ID": "pn", "VAPI_ASSISTANT_ID": "asst",
            "VAPI_BASE_URL": "https://api.vapi.ai"}
    for k, v in {**base, **env}.items():
        monkeypatch.setenv(k, v)
    mod = importlib.reload(importlib.import_module("handler"))
    mod.sent, mod.call_reply = [], {"id": "call1"}

    def fake_urlopen(req, timeout=0):
        mod.sent.append(req)
        url = req.full_url
        if req.get_method() == "GET":
            return _Resp(json.dumps(mod.call).encode())
        if isinstance(mod.call_reply, Exception):
            raise mod.call_reply
        return _Resp(json.dumps(mod.call_reply).encode())

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    return mod


SK_SETUP = {"VAPI_DEFAULT_LANG": "sk", "VAPI_GREETING_SK": "Dobrý deň! Tu je osobná asistentka.",
        "VAPI_GREETING_DE": "Guten Tag! Hier spricht eine persönliche Assistentin.",
        "VAPI_VOICE_ID_DE": "voice-de", "VAPI_VOICE_ID_EN": "voice-en"}


def _overrides(mod):
    post = [r for r in mod.sent if r.get_method() == "POST"]
    assert len(post) == 1
    return json.loads(post[0].data)["assistantOverrides"]


def test_calls_speak_eleven_v4(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path, **SK_SETUP)
    assert mod.VOICE_MODEL == "eleven_v4_turbo"


def test_a_slovak_default_call_opens_with_its_own_greeting(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path, **SK_SETUP)
    mod.make_call("+10000123456", "rezervovať stôl", "sk")
    o = _overrides(mod)
    assert o["firstMessage"] == SK_SETUP["VAPI_GREETING_SK"]
    assert o["variableValues"]["language"] == "словацком"
    assert "voice" not in o and "transcriber" not in o      # the assistant's own Slovak voice and STT


def test_a_german_call_switches_voice_stt_and_greeting(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path, **SK_SETUP)
    mod.make_call("+4930123456", "einen Tisch reservieren", "de")
    o = _overrides(mod)
    assert o["voice"]["voiceId"] == "voice-de" and o["voice"]["model"] == "eleven_v4_turbo"
    assert o["transcriber"] == {"provider": "deepgram", "model": "nova-3", "language": "de"}
    assert o["firstMessage"] == SK_SETUP["VAPI_GREETING_DE"]
    assert o["variableValues"]["language"] == "немецком"


def test_a_spanish_call_switches_voice_stt_and_greeting(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path, **SK_SETUP, VAPI_VOICE_ID_ES="voice-es",
                VAPI_GREETING_ES="¡Buenos días! Le llama una asistente personal. ¿Tiene un momento para hablar?")
    mod.make_call("+34911234567", "reservar una mesa", "es")
    o = _overrides(mod)
    assert o["voice"]["voiceId"] == "voice-es" and o["voice"]["model"] == "eleven_v4_turbo"
    assert o["transcriber"] == {"provider": "deepgram", "model": "nova-3", "language": "es"}
    assert o["firstMessage"].startswith("¡Buenos días! Le llama una asistente")
    assert o["variableValues"]["language"] == "испанском"


def test_slovak_works_on_an_agent_whose_default_is_ukrainian(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path, VAPI_DEFAULT_LANG="uk", VAPI_VOICE_ID_SK="voice-sk")
    mod.make_call("+10000123456", "úloha", "sk")
    o = _overrides(mod)
    assert o["voice"]["voiceId"] == "voice-sk" and o["transcriber"]["language"] == "sk"
    assert o["firstMessage"].startswith("Dobrý deň")


def test_a_language_with_no_setup_is_refused_not_dialled_in_the_wrong_one(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path, **SK_SETUP)
    out = mod.make_call("+33123456789", "réserver", "fr")
    assert not [r for r in mod.sent if r.get_method() == "POST"]
    assert "fr" in out and "sk" in out and "de" in out
