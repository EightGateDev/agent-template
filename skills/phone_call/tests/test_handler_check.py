"""`check`: whether calls are wired at all (no number or assistant → no promise of a call)."""
import importlib
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))


def _load(monkeypatch, tmp_path, **env):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    for k in list(os.environ):
        if k.startswith("VAPI_"):
            monkeypatch.delenv(k)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    mod = importlib.reload(importlib.import_module("handler"))
    monkeypatch.setattr(mod.urllib.request, "urlopen", lambda *a, **k: (_ for _ in ()).throw(AssertionError("no network")))
    return mod


def test_not_wired_without_number_or_assistant(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path, VAPI_API_KEY="dummy")
    wired, msg = mod.check()
    assert not wired and msg.startswith("⛔") and "НЕ підключені" in msg
    assert mod.make_call("+10000000002", "статус посилки", "en") == msg


def test_wired_lists_languages(monkeypatch, tmp_path):
    mod = _load(monkeypatch, tmp_path, VAPI_API_KEY="dummy", VAPI_PHONE_NUMBER_ID="pn", VAPI_ASSISTANT_ID="asst",
                VAPI_DEFAULT_LANG="uk")
    wired, msg = mod.check()
    assert wired and msg.startswith("✅") and "без --lang — uk" in msg


def test_not_wired_read_from_dotenv_file(monkeypatch, tmp_path):
    wired = {"VAPI_API_KEY": "dummy", "VAPI_PHONE_NUMBER_ID": "pn", "VAPI_ASSISTANT_ID": "asst"}
    (tmp_path / ".env").write_text("".join(f"{k}={v}\n" for k, v in wired.items()), encoding="utf-8")
    mod = _load(monkeypatch, tmp_path)
    assert mod.check()[0]
