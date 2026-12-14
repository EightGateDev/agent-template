"""Вихідні файли в Telegram: правильний метод, названі ліміти, слід у messages.db."""
import io
import json
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import handler  # noqa: E402


@pytest.fixture
def tg(monkeypatch, tmp_path):
    """Замінюємо мережу й HOME. Повертає список викликів Telegram API."""
    calls = []

    def fake_urlopen(req, timeout=None):
        # _bot_username() passes a bare URL string, _post() passes a Request — handle both,
        # otherwise the mirror step blows up on req.full_url and the test lies about why.
        url = req if isinstance(req, str) else req.full_url
        body = b"" if isinstance(req, str) else (req.data or b"")
        calls.append({"url": url, "body": body})
        payload = json.dumps({"ok": True, "result": {"message_id": 4242}}).encode()
        return io.BytesIO(payload)

    monkeypatch.setattr(handler.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(handler, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(handler, "TG_API", "https://api.telegram.org/bottest-token")
    monkeypatch.setenv("HOME", str(tmp_path))
    db_dir = tmp_path / ".claude" / "channels" / "telegram"
    db_dir.mkdir(parents=True)
    con = sqlite3.connect(db_dir / "messages.db")
    con.execute("CREATE TABLE messages (chat_id TEXT, user_id TEXT, username TEXT, "
                "direction TEXT, text TEXT, ts INTEGER, message_id TEXT)")
    con.commit()
    con.close()
    return calls


def _file(tmp_path, name, size=32):
    p = tmp_path / name
    p.write_bytes(b"x" * size)
    return p


def test_a_pdf_goes_as_a_document(tg, tmp_path):
    handler.send_file("777", str(_file(tmp_path, "report.pdf")), caption="Звіт за березень")
    assert tg[0]["url"].endswith("/sendDocument")
    assert b'name="document"' in tg[0]["body"]
    assert "Звіт за березень".encode() in tg[0]["body"]


def test_a_png_goes_as_a_photo_so_it_shows_in_the_chat(tg, tmp_path):
    """Графік документом — це вкладення, яке треба відкривати. Картинка видна одразу."""
    handler.send_file("777", str(_file(tmp_path, "chart.png")))
    assert tg[0]["url"].endswith("/sendPhoto")


def test_as_document_forces_the_document_method_for_an_image(tg, tmp_path):
    """sendPhoto тисне картинку. Коли потрібен оригінал (скан підпису) — --as-document."""
    handler.send_file("777", str(_file(tmp_path, "sig.png")), as_document=True)
    assert tg[0]["url"].endswith("/sendDocument")


def test_the_filename_reaches_telegram_not_a_tmp_path(tg, tmp_path):
    handler.send_file("777", str(_file(tmp_path, "operations-2026-03.xlsx")))
    assert b'filename="operations-2026-03.xlsx"' in tg[0]["body"]


def test_the_send_is_mirrored_into_messages_db(tg, tmp_path):
    """Ground-truth доставки на платформі — «out після in» у messages.db. Без цього рядка
    агент, який відповів файлом, виглядає як агент, що промовчав, і його можуть
    «добудити» вдруге."""
    handler.send_file("777", str(_file(tmp_path, "report.pdf")), caption="Звіт")
    con = sqlite3.connect(Path(tmp_path) / ".claude" / "channels" / "telegram" / "messages.db")
    row = con.execute("SELECT chat_id, direction, text, message_id FROM messages").fetchone()
    assert row[0] == "777" and row[1] == "out"
    assert "report.pdf" in row[2] and "Звіт" in row[2]
    assert str(row[3]) == "4242"


def test_a_missing_file_is_named_not_a_traceback(tmp_path, monkeypatch):
    monkeypatch.setattr(handler, "BOT_TOKEN", "test-token")
    with pytest.raises(handler.SendError, match="[Нн]е знайшов"):
        handler.send_file("777", str(tmp_path / "nope.pdf"))


def test_an_oversize_document_is_named_before_the_upload(tmp_path, monkeypatch):
    """Telegram ріже sendDocument на 50 МБ. Сказати це заздалегідь дешевше, ніж чекати
    хвилину на завантаження й отримати HTTP 413."""
    monkeypatch.setattr(handler, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(handler, "MAX_DOCUMENT_BYTES", 64)
    with pytest.raises(handler.SendError, match="50 МБ|завеликий"):
        handler.send_file("777", str(_file(tmp_path, "big.pdf", size=128)))


def test_an_oversize_image_falls_back_to_document(tg, tmp_path, monkeypatch):
    """sendPhoto ріже на 10 МБ, sendDocument — на 50. Велика картинка має ДОЇХАТИ, хай і
    вкладенням: відмовити клієнту в графіку через десять мегабайтів — це не рішення."""
    monkeypatch.setattr(handler, "MAX_PHOTO_BYTES", 64)
    handler.send_file("777", str(_file(tmp_path, "chart.png", size=128)))
    assert tg[0]["url"].endswith("/sendDocument")


def test_no_token_is_a_clean_error(tmp_path, monkeypatch):
    monkeypatch.setattr(handler, "BOT_TOKEN", "")
    with pytest.raises(handler.SendError, match="TELEGRAM_BOT_TOKEN"):
        handler.send_file("777", str(_file(tmp_path, "r.pdf")))


def test_telegram_error_is_relayed_verbatim(tmp_path, monkeypatch):
    monkeypatch.setattr(handler, "BOT_TOKEN", "test-token")
    monkeypatch.setattr(
        handler.urllib.request, "urlopen",
        lambda req, timeout=None: io.BytesIO(json.dumps(
            {"ok": False, "description": "chat not found"}).encode()))
    with pytest.raises(handler.SendError, match="chat not found"):
        handler.send_file("777", str(_file(tmp_path, "r.pdf")))


# ── додано до плану ─────────────────────────────────────────────────────────

def test_a_long_caption_is_trimmed_not_rejected_by_telegram(tg, tmp_path):
    """Ліміт підпису — 1024 символи; довший дає 400 і НЕдоставлений звіт."""
    handler.send_file("777", str(_file(tmp_path, "r.pdf")), caption="я" * 2000)
    body = tg[0]["body"].decode("utf-8", "replace")
    caption = body.split('name="caption"\r\n\r\n', 1)[1].split("\r\n--", 1)[0]
    assert len(caption) == handler.MAX_CAPTION_CHARS


def test_a_broken_message_log_does_not_swallow_a_delivered_file(tg, tmp_path, capsys):
    """Файл уже в чаті. Впасти на дзеркалі = сказати агенту «не доставлено» про доставлене."""
    (tmp_path / ".claude" / "channels" / "telegram" / "messages.db").unlink()
    (tmp_path / ".claude" / "channels" / "telegram").rmdir()
    out = handler.send_file("777", str(_file(tmp_path, "r.pdf")))
    assert out["message_id"] == 4242
    assert "tg_file_out:log:sqlite" in capsys.readouterr().err


def test_the_message_log_follows_the_agent_home_not_the_unix_account(tmp_path, monkeypatch):
    """HOME агента — /opt/<name>, а passwd-HOME фонового користувача може бути іншим.
    Запис не в ту книгу = невидима доставка."""
    monkeypatch.setenv("HOME", str(tmp_path / "opt" / "my-agent"))
    assert handler.messages_db() == (tmp_path / "opt" / "my-agent"
                                     / ".claude" / "channels" / "telegram" / "messages.db")
