"""Offline tests: a fake `codex` script stands in for the real CLI (no network, no login)."""
import json
import os
import stat
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import handler as h  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64

FAKE = textwrap.dedent('''\
    #!{python}
    import json, os, sys, time
    from pathlib import Path
    mode = os.environ.get("FAKE_MODE", "ok")
    Path(os.environ["FAKE_LOG"]).write_text(json.dumps({{"argv": sys.argv[1:], "stdin": sys.stdin.read(),
        "env": {{k: os.environ.get(k) for k in ("OPENAI_API_KEY", "CODEX_HOME", "TZ")}}}}))
    if mode == "hang":
        time.sleep(30)
    print(json.dumps({{"type": "thread.started", "thread_id": "t1"}}))
    if mode == "limit":
        print(json.dumps({{"type": "error", "message": "You've hit your usage limit. try again at Nov 25th, 2026 8:23 AM"}}))
        sys.exit(1)
    if mode == "auth":
        print(json.dumps({{"type": "error", "message": "401 Unauthorized"}}))
        sys.exit(1)
    out = Path(os.environ["CODEX_HOME"]) / "generated_images" / "t1"
    out.mkdir(parents=True, exist_ok=True)
    n = {{"ok": 1, "two": 2, "zero": 0}}[mode]
    for i in range(n):
        (out / f"img{{i}}.png").write_bytes(open(os.environ["FAKE_PNG"], "rb").read())
''')


@pytest.fixture
def box(tmp_path, monkeypatch):
    home = tmp_path / "codexhome"
    home.mkdir()
    (home / "auth.json").write_text("{}")
    binary = tmp_path / "codex"
    binary.write_text(FAKE.format(python=sys.executable))
    binary.chmod(binary.stat().st_mode | stat.S_IEXEC)
    png = tmp_path / "out.png"
    png.write_bytes(PNG)
    monkeypatch.setenv("CODEX_BIN", str(binary))
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("FAKE_LOG", str(tmp_path / "log.json"))
    monkeypatch.setenv("FAKE_PNG", str(png))
    monkeypatch.setenv("CODEX_IMAGE_SERIES_DIR", str(tmp_path / "series"))
    monkeypatch.setenv("CODEX_IMAGE_RETRY_DELAY_S", "0")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-be-removed")
    monkeypatch.setattr(h, "BOT_TOKEN", "123:abc")
    return tmp_path


def log(box):
    return json.loads((box / "log.json").read_text())


def test_not_installed(box, monkeypatch):
    monkeypatch.setenv("CODEX_BIN", str(box / "nope"))
    out = h.make_image("cat")
    assert out.startswith("IMAGE_GENERATION_FAILED") and "npm i -g @openai/codex" in out


def test_not_logged_in(box):
    (box / "codexhome" / "auth.json").unlink()
    out = h.make_image("cat")
    assert out.startswith("IMAGE_GENERATION_FAILED") and "codex login" in out


def test_generate_saves_file_and_cleans_env(box):
    out = h.make_image("a red cat")
    assert out.startswith("Image saved: ")
    path = Path(out.split("Image saved: ")[1].split(" (")[0])
    assert path.read_bytes() == PNG
    seen = log(box)
    assert seen["env"]["OPENAI_API_KEY"] is None and seen["env"]["TZ"] == "UTC"
    argv = seen["argv"]
    assert argv[:2] == ["exec", "--ephemeral"] and "--ignore-user-config" in argv and argv[-1] == "-"
    assert "a red cat" in seen["stdin"]
    assert not (box / "codexhome" / "generated_images" / "t1").exists()


def test_refs_passed_as_image_flags(box):
    ref = box / "in.png"
    ref.write_bytes(PNG)
    h.make_image("edit", refs=[str(ref), str(ref)])
    argv = log(box)["argv"]
    assert argv.count("--image") == 2


def test_too_many_refs(box):
    ref = box / "in.png"
    ref.write_bytes(PNG)
    assert "at most 16" in h.make_image("x", refs=[str(ref)] * 17)


def test_bad_ref(box):
    bad = box / "bad.png"
    bad.write_bytes(b"not an image")
    assert "not a valid" in h.make_image("x", refs=[str(bad)])


def test_two_images_fail_after_retry(box, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "two")
    out = h.make_image("x")
    assert out.startswith("IMAGE_GENERATION_FAILED") and "exactly one" in out and "retried once" in out


def test_zero_images_declined_hint(box, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "zero")
    assert "CONTENT_DECLINED_LIKELY" in h.make_image("x")


def test_usage_limit_hint_not_retried(box, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "limit")
    monkeypatch.setenv("AGENT_TIMEZONE", "UTC")
    out = h.make_image("x")
    assert "IMAGE_QUOTA_LIMIT until 25.11 08:23" in out


def test_auth_failure_message(box, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "auth")
    assert "CODEX_NOT_LOGGED_IN" in h.make_image("x")


def test_timeout(box, monkeypatch):
    monkeypatch.setenv("FAKE_MODE", "hang")
    monkeypatch.setenv("CODEX_IMAGE_TIMEOUT_S", "1")
    out = h.make_image("x")
    assert out.startswith("IMAGE_GENERATION_FAILED") and "did not finish within 1 s" in out


def test_telegram_delivery_and_series(box, monkeypatch):
    sent = []
    monkeypatch.setattr(h, "_tg_send_photo", lambda chat, data, cap, mime: sent.append((chat, cap)) or "Photo sent.")
    # no series, no ref: fails closed
    assert "REFERENCE_REQUIRED" in h.make_image("x", "42")
    out = h.make_image("a logo", "42", new_series=True)
    assert "IMAGE_DELIVERY_CONFIRMED" in out and sent == [("42", "a logo")]
    # the next revision reuses the saved draft as a reference
    out = h.make_image("make it blue", "42")
    assert "IMAGE_DELIVERY_CONFIRMED" in out and "references=1" in out
    assert "current draft" in log(box)["stdin"]
    # --new-series forgets it
    h.make_image("other", "42", new_series=True)
    assert "current draft" not in log(box)["stdin"]


def test_telegram_failure_not_confirmed(box, monkeypatch):
    monkeypatch.setattr(h, "_tg_send_photo", lambda *a: "Error: {'ok': False}")
    out = h.make_image("x", "42", new_series=True)
    assert out.startswith("IMAGE_GENERATION_FAILED: TELEGRAM_DELIVERY_FAILED")


def test_limit_reset_clock_only():
    from datetime import datetime, timezone
    now = datetime(2026, 11, 25, 9, 0, tzinfo=timezone.utc)
    assert h._limit_reset("try again at 8:49 PM", now).hour == 20
    assert h._limit_reset("try again at 8:49 AM", now).day == 26
    assert h._limit_reset("nothing") is None
