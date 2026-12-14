"""tg_voice_output: a native voice per reply language (Slovak/German/English replies),
the agent's own voice settings from .env, and a library voice that vanished falling back to the default."""
import importlib.util
import io
import os
import urllib.error
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("tg_voice_output_handler", Path(__file__).with_name("handler.py"))
handler = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(handler)

SK = "Ahoj Alex, dnes máš na obed kuracie prsia s ryžou a zeleninou. Spolu je to približne šesťsto kalórií."
DE = "Hallo Alex, heute gibt es zum Mittagessen Hähnchenbrust mit Reis und Gemüse. Das sind ungefähr sechshundert Kalorien."
EN = "Hi Alex, for lunch today you have chicken breast with rice and vegetables. That's about six hundred calories."
RU = "Олексій, на обед курица с рисом и овощами, примерно 600 ккал. Вечером не забудь про прогулку и Whoop."
VOICES = "ELEVENLABS_VOICE_ID_SK=voice-sk\nELEVENLABS_VOICE_ID_DE=voice-de\nELEVENLABS_VOICE_ID_EN=voice-en\n"


@pytest.fixture
def dotenv(monkeypatch, tmp_path):
    """The agent's .env — what the handler reads on every message, no restart."""
    for key in list(os.environ):
        if key.startswith("ELEVENLABS_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)

    def write(text: str) -> None:
        (tmp_path / ".env").write_text(text, encoding="utf-8")
    write("")
    return write


@pytest.mark.parametrize("text, lang", [(SK, "sk"), (DE, "de"), (EN, "en"), (RU, None),
                                         ("Danke schön!", "de"), ("OK", None)])
def test_the_language_of_a_reply_is_recognised(text, lang):
    assert handler._detect_lang(text) == lang


def test_a_foreign_name_or_borrowed_word_does_not_flip_an_english_reply():
    assert handler._detect_lang("Your appointment with Dr. Müller at the café is at five, don't be late.") == "en"


def test_each_language_gets_its_own_voice(dotenv):
    dotenv(VOICES)
    assert handler._pick_voice(SK) == ("voice-sk", "sk")
    assert handler._pick_voice(DE) == ("voice-de", "de")
    assert handler._pick_voice(EN) == ("voice-en", "en")
    assert handler._pick_voice(RU) == (handler.VOICE_ID, None)


def test_the_lang_flag_wins_over_detection(dotenv):
    dotenv(VOICES)
    assert handler._pick_voice(EN, "de") == ("voice-de", "de")
    assert handler._pick_voice(DE, "RU") == (handler.VOICE_ID, None)   # no Russian voice → the agent's own


def test_a_process_env_voice_beats_the_dotenv_one(dotenv, monkeypatch):
    dotenv(VOICES)
    monkeypatch.setenv("ELEVENLABS_VOICE_ID_DE", "voice-de-env")
    assert handler._pick_voice(DE) == ("voice-de-env", "de")


def test_without_language_voices_nothing_changes(dotenv):
    dotenv("ELEVENLABS_VOICE_ID=whatever\n")
    assert handler._pick_voice(DE, "de") == (handler.VOICE_ID, None)
    assert handler._pick_voice(SK) == (handler.VOICE_ID, None)


def test_the_agents_own_voice_settings_come_from_dotenv(dotenv):
    assert handler._voice_settings() == {"stability": 0.5, "similarity_boost": 0.75}
    dotenv("ELEVENLABS_VOICE_SETTINGS=stability:0.55,similarity_boost:0.8,style:0.35,use_speaker_boost:true\n")
    assert handler._voice_settings() == {"stability": 0.55, "similarity_boost": 0.8, "style": 0.35,
                                         "use_speaker_boost": True}


def test_malformed_voice_settings_keep_the_defaults(dotenv):
    dotenv("ELEVENLABS_VOICE_SETTINGS=stability0.55\n")
    assert handler._voice_settings() == {"stability": 0.5, "similarity_boost": 0.75}


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://api.elevenlabs.io/v1/text-to-speech/x", code, "err", {},
                                  io.BytesIO(b'{"detail":{"status":"voice_not_found"}}'))


def test_a_vanished_library_voice_falls_back_to_the_default(monkeypatch):
    calls = []

    def fake_tts(text, voice):
        calls.append(voice)
        if voice != handler.VOICE_ID:
            raise _http_error(400)
        return b"mp3", 42
    monkeypatch.setattr(handler, "_elevenlabs_tts", fake_tts)
    assert handler._tts_with_fallback("Hallo", "voice-de") == (b"mp3", 42, handler.VOICE_ID)
    assert calls == ["voice-de", handler.VOICE_ID]


def test_the_default_voice_failing_is_reported_not_retried(monkeypatch):
    calls = []

    def fake_tts(text, voice):
        calls.append(voice)
        raise _http_error(401)
    monkeypatch.setattr(handler, "_elevenlabs_tts", fake_tts)
    with pytest.raises(urllib.error.HTTPError):
        handler._tts_with_fallback("Hallo", handler.VOICE_ID)
    assert calls == [handler.VOICE_ID]


def test_the_lang_flag_is_not_spoken():
    assert handler._parse_args(["123", "Guten", "Tag", "--lang", "de"]) == ("123", "Guten Tag", "de")
    assert handler._parse_args(["123", "--lang", "sk", "Ahoj"]) == ("123", "Ahoj", "sk")
    assert handler._parse_args(["123", "Hello there"]) == ("123", "Hello there", None)


class _Audio(io.BytesIO):
    headers = {"character-cost": "5"}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _spoken_model(monkeypatch) -> str:
    sent = []
    monkeypatch.setattr(handler.urllib.request, "urlopen", lambda req, timeout=0: sent.append(req) or _Audio(b"mp3"))
    handler._elevenlabs_tts("Ahoj", "voice-sk")
    return __import__("json").loads(sent[0].data)["model_id"]


def test_voice_replies_speak_eleven_v4_by_default(dotenv, monkeypatch):
    """The default model is ElevenLabs v4."""
    assert _spoken_model(monkeypatch) == "eleven_v4"


def test_an_agent_model_in_dotenv_applies_on_the_next_reply(dotenv, monkeypatch):
    dotenv("ELEVENLABS_MODEL_ID=eleven_flash_v2_5\n")
    assert _spoken_model(monkeypatch) == "eleven_flash_v2_5"
