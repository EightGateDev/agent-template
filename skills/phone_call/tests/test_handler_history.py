"""history: every call on the agent's number — its own, inbound, placed by hand — not just the session's memory."""
import importlib
import io
import json
import os
import sys
import urllib.error

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

OUT_OK = {"id": "01a22c28-aaaa", "type": "outboundPhoneCall", "status": "ended", "phoneNumberId": "pn",
          "assistantId": "asst", "createdAt": "2026-11-30T11:13:24Z", "startedAt": "2026-11-30T11:13:30Z",
          "endedAt": "2026-11-30T11:15:00Z", "endedReason": "assistant-ended-call",
          "customer": {"number": "+10000002821"}, "transcript": "AI: Добрий день\nUser: Привіт, чую вас"}
OUT_SUM = dict(OUT_OK, id="01a22c2b-bbbb", startedAt="2026-11-30T11:16:12Z", endedAt="2026-11-30T11:16:42Z",
               summary="Асистентка привіталась і уточнила, зручно говорити.", transcript="довгий текст " * 100)
IN_CALL = {"id": "inb-1", "type": "inboundPhoneCall", "status": "ended", "phoneNumberId": "pn",
           "startedAt": "2026-11-29T09:00:00Z", "endedAt": "2026-11-29T09:00:20Z",
           "endedReason": "customer-ended-call", "customer": {"number": "+10000112233"}}
NO_ANSWER = {"id": "na-1", "type": "outboundPhoneCall", "status": "ended", "phoneNumberId": "pn",
             "createdAt": "2026-11-28T10:00:00Z", "endedReason": "customer-did-not-answer",
             "customer": {"number": "+10000000001"}}
LIVE = {"id": "live-1", "type": "outboundPhoneCall", "status": "in-progress", "phoneNumberId": "pn",
        "startedAt": "2026-11-30T12:00:00Z", "customer": {"number": "+10000002821"}}
FOREIGN = {"id": "foreign-1", "type": "outboundPhoneCall", "status": "ended", "phoneNumberId": "other-pn",
           "startedAt": "2026-11-30T12:30:00Z", "endedAt": "2026-11-30T12:31:00Z", "endedReason": "x",
           "customer": {"number": "+10000000003"}}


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
    for k, v in {"VAPI_API_KEY": "secret-key", "VAPI_PHONE_NUMBER_ID": "pn", "VAPI_ASSISTANT_ID": "asst",
                 "VAPI_BASE_URL": "https://api.vapi.ai", "AGENT_TIMEZONE": "Europe/Kyiv"}.items():
        monkeypatch.setenv(k, v)
    mod = importlib.reload(importlib.import_module("handler"))
    mod.reply = [OUT_OK, OUT_SUM, IN_CALL, NO_ANSWER]
    mod.seen = []

    def fake_urlopen(req, timeout=0):
        mod.seen.append(req)
        if isinstance(mod.reply, Exception):
            raise mod.reply
        return _Resp(json.dumps(mod.reply).encode())

    monkeypatch.setattr(mod.urllib.request, "urlopen", fake_urlopen)
    return mod


def test_asks_for_the_calls_of_its_own_number(h):
    h.get_history(5)
    url = h.seen[0].full_url
    assert url.startswith("https://api.vapi.ai/call?") and "limit=5" in url and "phoneNumberId=pn" in url
    assert h.seen[0].get_method() == "GET"


def test_lists_calls_the_session_never_placed_newest_first(h):
    out = h.get_history()
    # a call placed by hand shows up with time (Kyiv = UTC+2), direction, duration and the talk
    assert "30.11 13:13" in out and "ВИХІДНИЙ до …2821" in out and "розмова 1:30" in out
    assert "Привіт, чую вас" in out
    assert out.index("01a22c2b-bbbb") < out.index("01a22c28-aaaa") < out.index("inb-1") < out.index("na-1")
    assert "ВХІДНИЙ від …2233" in out
    assert "не зʼєдналось" in out and "customer-did-not-answer" in out
    assert "ВСІ дзвінки" in out


def test_summary_wins_over_transcript_and_long_text_is_cut(h):
    out = h.get_history()
    assert "Підсумок: Асистентка привіталась" in out
    assert "довгий текст " * 30 not in out


def test_full_gives_more_of_the_talk(h):
    h.reply = [dict(OUT_OK, transcript="слово " * 400)]
    short, full = h.get_history(), h.get_history(full=True)
    assert len(full) > len(short)


def test_full_phone_numbers_are_not_printed(h):
    out = h.get_history()
    assert "10000002821" not in out and "10000112233" not in out


def test_running_call_is_marked(h):
    h.reply = [LIVE]
    assert "ТРИВАЄ зараз" in h.get_history()


def test_other_numbers_calls_are_dropped_even_if_the_server_sent_them(h):
    h.reply = [OUT_OK, FOREIGN]
    out = h.get_history()
    assert "foreign-1" not in out and "01a22c28" in out


def test_no_calls(h):
    h.reply = []
    assert "поки немає" in h.get_history()


def test_forbidden_is_told_honestly_not_as_no_calls(h):
    h.reply = urllib.error.HTTPError("u", 403, "Forbidden", {}, io.BytesIO(b"{}"))
    out = h.get_history()
    assert "History error" in out and "403" in out and "поки немає" not in out


def test_limit_is_clamped(h):
    h.get_history(999)
    assert "limit=50" in h.seen[0].full_url


def test_key_is_never_in_the_output(h):
    assert "secret-key" not in h.get_history(full=True)


def test_no_key_no_number(h, monkeypatch):
    h.VAPI_KEY = ""
    assert "VAPI_API_KEY not set" in h.get_history()
    h.VAPI_KEY, h.PHONE_NUMBER_ID = "k", ""
    assert "VAPI_PHONE_NUMBER_ID" in h.get_history()


def test_skill_md_tells_to_run_history_before_denying():
    md = open(os.path.join(os.path.dirname(HERE), "SKILL.md"), encoding="utf-8").read()
    assert "handler.py history" in md and "я нікому не дзвонила" in md
