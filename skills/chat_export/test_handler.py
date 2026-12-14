"""chat_export: the WhatsApp parser across locales, attachments, archive safety, links, and the
voice stage (cache, retries, a rejected key). Synthetic chats only; transcription is mocked."""
import errno
import importlib.util
import io
import json
import os
import re
import time
import urllib.error
import zipfile
from datetime import datetime, timezone
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("chat_export_handler", Path(__file__).with_name("handler.py"))
handler = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(handler)

LRM, NNBSP = "\u200e", "\u202f"
VOICE_IOS = "00000012-AUDIO-2026-09-27-14-02-11.opus"
PHOTO_IOS = "00000013-PHOTO-2026-09-27-14-03-00.jpg"

IOS_CHAT = "\n".join([
    f"{LRM}[27.09.26, 14:00:00] Менеджер Тест: {LRM}Повідомлення та дзвінки захищені наскрізним "
    "шифруванням. Ніхто поза цим чатом, навіть WhatsApp, не може їх прочитати чи прослухати.",
    "[27.09.26, 14:01:05] Тестова Клієнтка: Доброго дня! Коли рейс?",
    "[27.09.26, 14:01:40] Менеджер Тест: Рейс у пʼятницю",
    "о 06:00, збір біля офісу",
    f"{LRM}[27.09.26, 14:02:11] Менеджер Тест: {LRM}<додано: {VOICE_IOS}>",
    f"{LRM}[27.09.26, 14:03:00] Тестова Клієнтка: {LRM}<додано: {PHOTO_IOS}>",
    f"{LRM}[28.09.26, 09:15:00] Тестова Клієнтка: {LRM}аудіо відсутнє",
    "[28.09.26, 09:16:00] Менеджер Тест: Добре",
    "",
])


class FakeVoice:
    """Stands in for skills/tg_voice_input/handler.py (the attributes chat_export uses)."""
    GROQ_OK = {".flac", ".mp3", ".mp4", ".m4a", ".ogg", ".opus", ".wav", ".webm"}

    def __init__(self, fail=None):
        self.calls, self.converted, self.langs = [], [], []
        self.fail = fail or {}          # file name → exceptions to raise, in order (None = answer)

    def _groq_transcribe(self, path):
        name = Path(path).name
        self.calls.append(name)
        self.langs.append(os.environ.get("VOICE_LANG"))
        errors = self.fail.get(name)
        if errors:
            err = errors.pop(0)
            if err is not None:
                raise err
        return f"розшифровка {Path(path).stem}"

    def _ffmpeg_to_mp3(self, src):
        self.converted.append(Path(src).name)
        Path(src + ".conv.mp3").write_bytes(b"ID3")
        return src + ".conv.mp3"


def http_error(code, body=b"", headers=None):
    return urllib.error.HTTPError("https://api.example.test/groq", code, "err", headers or {}, io.BytesIO(body))


def make_zip(path, files):
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return path


def kv(out):
    """KEY=value lines of stdout (first occurrence wins)."""
    found = {}
    for line in out.splitlines():
        m = re.match(r"^([A-Z_]+)=(.*)$", line)
        if m:
            found.setdefault(m.group(1), m.group(2))
    return found


@pytest.fixture
def exports(tmp_path, monkeypatch):
    d = tmp_path / "agent" / "files" / "chat_exports"
    monkeypatch.setattr(handler, "EXPORTS_DIR", d)
    monkeypatch.setattr(handler, "AGENT_DIR", tmp_path / "agent")       # no real .env is read
    monkeypatch.setattr(handler, "_duration", lambda path: 42.0)
    monkeypatch.setattr(handler, "_sleep", lambda seconds: None)
    monkeypatch.delenv("VOICE_LANG", raising=False)
    return d


@pytest.fixture
def voice(monkeypatch):
    fake = FakeVoice()
    monkeypatch.setattr(handler, "_voice_backend", lambda: fake)
    return fake


# ── the parser, locale by locale ──────────────────────────────────────────────────────────────

def test_ios_ukrainian_24h_with_lrm_and_a_four_digit_year():
    chat = handler.parse_chat(f"{LRM}[27.09.2026, 14:01:05] Тестова Клієнтка: Доброго дня\n"
                              "[27.09.2026, 14:02:00] Менеджер Тест: Вітаю\n")
    assert (chat["platform"], chat["order"]) == ("ios", "DMY")
    first = chat["messages"][0]
    assert first["ts"] == datetime(2026, 9, 27, 14, 1, 5)
    assert (first["sender"], first["text"], first["system"]) == ("Тестова Клієнтка", "Доброго дня", False)


def test_ios_english_12h_with_a_narrow_space_before_pm():
    chat = handler.parse_chat(f"[9/27/26, 2:01:05{NNBSP}PM] Test Client: Hello\n"
                              f"[9/28/26, 12:15:00{NNBSP}AM] Test Manager: Late reply\n")
    assert chat["order"] == "MDY"
    assert [m["ts"] for m in chat["messages"]] == [datetime(2026, 9, 27, 14, 1, 5),
                                                   datetime(2026, 9, 28, 0, 15)]


def test_ios_ukrainian_12h_clock_writes_dp_and_pp():
    chat = handler.parse_chat("[27.09.26, 2:01:05 пп] Тестова Клієнтка: Привіт\n"
                              "[28.09.26, 9:10:00 дп] Менеджер Тест: Доброго ранку\n")
    assert [m["ts"].hour for m in chat["messages"]] == [14, 9]


def test_android_russian_dots_24h():
    chat = handler.parse_chat("27.09.26, 14:01 - Тестовая Клиентка: Добрый день\n"
                              "27.09.26, 14:05 - Менеджер Тест: Здравствуйте\n")
    assert (chat["platform"], chat["order"]) == ("android", "DMY")
    assert chat["messages"][1]["ts"] == datetime(2026, 9, 27, 14, 5)
    assert chat["messages"][1]["sender"] == "Менеджер Тест"


def test_android_english_12h():
    chat = handler.parse_chat("9/27/26, 2:01 PM - Test Client: Hello\n9/27/26, 11:59 AM - Test Manager: Hi\n")
    assert [m["ts"] for m in chat["messages"]] == [datetime(2026, 9, 27, 14, 1), datetime(2026, 9, 27, 11, 59)]


def test_lines_without_a_header_continue_the_message_above():
    chat = handler.parse_chat("27.09.26, 14:01 - Менеджер Тест: Рейс у пʼятницю\nо 06:00, збір біля офісу\n\n"
                              "27.09.26, 14:02 - Тестова Клієнтка: Добре\n")
    assert [m["text"] for m in chat["messages"]] == ["Рейс у пʼятницю\nо 06:00, збір біля офісу", "Добре"]


def test_whatsapp_notices_are_system_lines_not_people():
    android = handler.parse_chat("\n".join([
        "27.09.26, 14:00 - Повідомлення та дзвінки захищені наскрізним шифруванням. Ніхто поза цим чатом, "
        "навіть WhatsApp, не може їх прочитати чи прослухати. Торкніться, щоб дізнатися більше.",
        "27.09.26, 14:01 - Тестова Клієнтка: Привіт",
        "27.09.26, 14:02 - Менеджер Тест змінив(-ла) номер телефону на новий номер.",
        "27.09.26, 14:03 - Менеджер Тест змінив(-ла) тему з «Рейс» на «Рейс: Київ»",
    ]))
    assert [m["system"] for m in android["messages"]] == [True, False, True, True]
    assert android["messages"][0]["sender"] is None
    # iOS files the notice under the CHAT's name, and a group event under the group's name.
    ios = handler.parse_chat("\n".join([
        f"[27.09.26, 14:00:00] Менеджер Тест: {LRM}Messages and calls are end-to-end encrypted. No one "
        "outside of this chat, not even WhatsApp, can read or listen to them.",
        "[27.09.26, 14:01:00] Менеджер Тест: Добрий день",
        f"[27.09.26, 14:02:00] Тестова група: {LRM}Менеджер Тест додав(-ла) Тестова Клієнтка",
    ]))
    assert [(m["sender"], m["system"]) for m in ios["messages"]] == [
        (None, True), ("Менеджер Тест", False), (None, True)]
    # Without U+200E the notice's own opening words still mark it.
    plain = handler.parse_chat("[27.09.26, 14:00:00] Менеджер Тест: Повідомлення та дзвінки захищені "
                               "наскрізним шифруванням.\n[27.09.26, 14:01:00] Менеджер Тест: Добрий день\n")
    assert [(m["sender"], m["system"]) for m in plain["messages"]] == [(None, True), ("Менеджер Тест", False)]


def test_day_and_month_order_comes_from_the_numbers():
    assert handler.date_order([("13", "01", "26", "/", False)]) == "DMY"
    assert handler.date_order([("01", "13", "26", "/", True)]) == "MDY"
    assert handler.date_order([("05", "06", "26", "/", True)]) == "MDY"    # ambiguous, US clock
    assert handler.date_order([("05", "06", "26", "/", False)]) == "DMY"   # ambiguous, 24 h
    assert handler.date_order([("05", "06", "26", ".", True)]) == "DMY"    # dots are day-first
    assert handler.date_order([("2026", "06", "05", "-", False)]) == "YMD"
    # One decisive line settles the whole file, including its ambiguous lines.
    dmy = handler.parse_chat("5/6/26, 14:01 - Test Client: x\n13/6/26, 14:02 - Test Manager: y\n")
    assert dmy["messages"][0]["ts"] == datetime(2026, 6, 5, 14, 1)
    mdy = handler.parse_chat("5/6/26, 2:01 PM - Test Client: x\n5/13/26, 2:02 PM - Test Manager: y\n")
    assert mdy["messages"][0]["ts"] == datetime(2026, 5, 6, 14, 1)


def test_text_that_is_not_a_chat_is_refused():
    with pytest.raises(handler.NotWhatsApp):
        handler.parse_chat("Список покупок\nмолоко\nхліб\n")
    with pytest.raises(handler.NotWhatsApp):     # dated lines, but nobody ever says anything
        handler.parse_chat("27.09.26, 14:00 - Messages and calls are end-to-end encrypted.\n")


# ── attachments ───────────────────────────────────────────────────────────────────────────────

def test_attachments_are_found_by_a_file_name_that_is_in_the_archive():
    media = handler.MediaIndex(["PTT-20260927-WA0001.opus", "IMG-20260927-WA0002.jpg",
                                "00000015-Договір оренди.pdf", VOICE_IOS])
    doc = handler.classify_attachment("<додано: 00000015-Договір оренди.pdf>", True, media)
    assert doc == {"name": "00000015-Договір оренди.pdf", "kind": "document", "present": True, "caption": ""}
    photo = handler.classify_attachment("IMG-20260927-WA0002.jpg (файл добавлен)\nПідпис до фото", False, media)
    assert (photo["name"], photo["kind"], photo["caption"]) == ("IMG-20260927-WA0002.jpg", "photo", "Підпис до фото")
    assert handler.classify_attachment(f"<attached: {VOICE_IOS}>", True, media)["kind"] == "audio"
    # A language we have never seen: the label means nothing to us, the file name does.
    odd = handler.classify_attachment("PTT-20260927-WA0001.opus 附件", False, media)
    assert (odd["name"], odd["kind"], odd["present"]) == ("PTT-20260927-WA0001.opus", "audio", True)
    # A sentence that merely mentions a file stays a message; short words beside the name are kept.
    assert handler.classify_attachment("я вчора надсилала IMG-20260927-WA0002.jpg, подивіться будь ласка "
                                       "уважно до вечора", False, media) is None
    look = handler.classify_attachment("дивись IMG-20260927-WA0002.jpg", False, media)
    assert (look["name"], look["caption"]) == ("IMG-20260927-WA0002.jpg", "дивись")
    labelled = handler.classify_attachment("IMG-20260927-WA0002.jpg (fichier joint)", False, handler.MediaIndex(
        ["IMG-20260927-WA0002.jpg"]))
    assert labelled["caption"] == ""


def test_an_ios_file_named_like_a_notice_stays_the_senders_attachment():
    chat = handler.parse_chat("\n".join([
        "[27.09.26, 14:01:00] Тестова Клієнтка: Надішліть, будь ласка, лист",
        f"{LRM}[27.09.26, 14:02:00] Менеджер Тест: {LRM}<attached: 00000016-Лист адміністрації.pdf>",
        f"{LRM}[27.09.26, 14:03:00] Менеджер Тест: {LRM}<прикреплено: 00000018-Администрация.pdf>",
        f"{LRM}[27.09.26, 14:04:00] Менеджер Тест: {LRM}Лист адміністрації.pdf • 3 pages {LRM}document omitted",
        f"[27.09.26, 14:05:00] Тестова група: {LRM}Менеджер Тест додав(-ла) Тестова Клієнтка",
    ]))
    assert [(m["sender"], m["system"]) for m in chat["messages"]] == [
        ("Тестова Клієнтка", False)] + [("Менеджер Тест", False)] * 3 + [(None, True)]
    media = handler.MediaIndex(["00000016-Лист адміністрації.pdf"])
    atts = [handler.classify_attachment(m["text"], m["marked"], media) for m in chat["messages"][1:4]]
    assert [(a["name"], a["present"]) for a in atts] == [
        ("00000016-Лист адміністрації.pdf", True), ("00000018-Администрация.pdf", False),
        ("Лист адміністрації.pdf", False)]


def test_media_the_export_left_out_is_marked_not_dropped():
    media = handler.MediaIndex([])
    long_doc = "Договір оренди квартири на 2026 рік.pdf • 12 сторінок документ відсутній"
    for text, marked, kind in [("<Media omitted>", False, "media"), ("audio omitted", True, "audio"),
                               ("image omitted", False, "photo"),
                               ("<Без медіафайлів>", False, "media"), ("<Медиа отсутствуют>", False, "media"),
                               ("аудіо відсутнє", True, "audio"), ("зображення відсутнє", True, "photo"),
                               ("<attached: 00000099-PHOTO-2026-09-27-14-03-00.jpg>", True, "photo"),
                               ("IMG-20260927-WA0009.jpg (file attached)", False, "photo"),
                               ("Contract.pdf • 3 pages document omitted", False, "document"),
                               (long_doc, True, "document")]:
        att = handler.classify_attachment(text, marked, media)
        assert att and att["present"] is False and att["kind"] == kind, text
    # People's own words, however close to a placeholder: the complaint the owner is after may be one.
    for text in ("Я відсутня завтра", "Відправлю аудіо пізніше", "Фото відсутнє", "Аудіо відсутнє",
                 "Договір.pdf • відсутній підпис"):
        assert handler.classify_attachment(text, False, media) is None, text
    doc = handler.classify_attachment(long_doc, True, media)
    msg = {"ts": datetime(2026, 9, 27, 14, 4), "sender": "Менеджер Тест", "system": False, "text": long_doc,
           "att": doc}
    assert handler.render_line(msg, {}) == \
        "14:04 Менеджер Тест: 📄 (медіа не експортовано: Договір оренди квартири на 2026 рік.pdf)"


def test_names_and_folder_slugs():
    assert handler.title_from_filename("WhatsApp Chat - Менеджер Тест.zip") == "Менеджер Тест"
    assert handler.title_from_filename("WhatsApp Chat with Test Manager.txt") == "Test Manager"
    assert handler.title_from_filename("Чат WhatsApp з Менеджер Тест.txt") == "Менеджер Тест"
    assert handler.title_from_filename("Чат WhatsApp с Менеджер Тест.txt") == "Менеджер Тест"
    assert handler.title_from_filename("_chat.txt") == ""
    assert handler.title_from_filename("1790000000000-AgADBAADtest.zip") == ""   # download_attachment's name
    assert handler.title_from_name("WhatsApp Chat - Менеджер Тест.zip") == "Менеджер Тест"
    assert handler.title_from_name("Менеджер Тест") == "Менеджер Тест"
    assert handler.title_from_name("Менеджер/рейси") == "Менеджер рейси"
    assert handler.title_from_name("_chat.txt") == handler.title_from_name("WhatsApp Chat.zip") == ""
    assert handler.slugify("Менеджер Тест") == "менеджер-тест"
    assert handler.slugify("../../etc/passwd") == "etc-passwd"
    assert handler.slugify("🙂") == "chat"
    assert handler.fmt_duration(42.0) == "0:42" and handler.fmt_duration(3725) == "1:02:05"


# ── links ─────────────────────────────────────────────────────────────────────────────────────

def test_share_links_become_direct_downloads():
    direct = "https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOpQr&export=download&confirm=t"
    for link in ("https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQr/view?usp=sharing",
                 "https://drive.google.com/open?id=1AbCdEfGhIjKlMnOpQr",
                 "https://drive.google.com/uc?id=1AbCdEfGhIjKlMnOpQr&export=download",
                 "drive.google.com/file/d/1AbCdEfGhIjKlMnOpQr/view"):
        assert handler.normalize_url(link) == direct, link
    assert handler.normalize_url("https://www.dropbox.com/s/abc123/chat.zip?dl=0") == \
        "https://www.dropbox.com/s/abc123/chat.zip?dl=1"
    assert handler.normalize_url("https://www.dropbox.com/scl/fi/xyz/chat.zip?rlkey=k1&dl=0") == \
        "https://www.dropbox.com/scl/fi/xyz/chat.zip?rlkey=k1&dl=1"
    assert handler.normalize_url("https://www.dropbox.com/scl/fi/xyz/chat.zip?rlkey=k1") == \
        "https://www.dropbox.com/scl/fi/xyz/chat.zip?rlkey=k1&dl=1"
    assert handler.normalize_url("https://files.example.com/chat.zip") == "https://files.example.com/chat.zip"
    with pytest.raises(handler.ChatExportError) as folder:
        handler.normalize_url("https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQr")
    assert folder.value.key == "drive_folder"


class FakeResponse(io.BytesIO):
    def __init__(self, data, headers, url):
        super().__init__(data)
        self.headers, self._url = headers, url

    def geturl(self):
        return self._url


def _zip_bytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for name, data in files.items():
            zf.writestr(name, data)
    return buf.getvalue()


def test_a_drive_link_is_downloaded_named_and_cleaned_up(exports, voice, monkeypatch, capsys):
    data = _zip_bytes({"_chat.txt": IOS_CHAT, VOICE_IOS: b"OggS-voice"})
    asked = []

    def urlopen(req, timeout):
        asked.append(req.full_url)
        return FakeResponse(data, {"Content-Type": "application/zip", "Content-Length": str(len(data)),
                                   "Content-Disposition": "attachment; filename*=UTF-8''WhatsApp%20Chat%20-%20"
                                                          "%D0%A2%D0%B5%D1%81%D1%82.zip"}, req.full_url)
    monkeypatch.setattr(handler, "_urlopen", urlopen)
    assert handler.main(["ingest", "https://drive.google.com/file/d/1AbCdEfGhIjKlMnOpQr/view?usp=sharing"]) == 0
    assert asked == ["https://drive.usercontent.google.com/download?id=1AbCdEfGhIjKlMnOpQr&export=download&confirm=t"]
    out = kv(capsys.readouterr().out)
    assert out["OUT"] == str(exports / "тест" / "transcript.md") and out["VOICE"] == "1/1"
    meta = json.loads((exports / "тест" / "meta.json").read_text(encoding="utf-8"))
    assert meta["source"] == "drive.google.com: WhatsApp Chat - Тест.zip"     # no file id kept
    assert list((exports / ".downloads").iterdir()) == []


def test_a_page_instead_of_a_file_or_a_closed_link_is_a_download_error(exports, monkeypatch, capsys):
    monkeypatch.setattr(handler, "_urlopen", lambda req, timeout: FakeResponse(
        b"<!DOCTYPE html><html><body>Sign in</body></html>", {"Content-Type": "text/html"}, req.full_url))
    assert handler.main(["ingest", "https://www.dropbox.com/s/abc123/chat.zip?dl=0"]) == handler.EXIT_DOWNLOAD
    assert "ERROR=not_a_file" in capsys.readouterr().out
    assert list((exports / ".downloads").iterdir()) == []

    def closed(req, timeout):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)
    monkeypatch.setattr(handler, "_urlopen", closed)
    assert handler.main(["ingest", "https://files.example.com/chat.zip"]) == handler.EXIT_DOWNLOAD
    assert "Усі, хто має посилання" in capsys.readouterr().out


def test_a_download_over_the_ceiling_stops(exports, monkeypatch, capsys):
    monkeypatch.setattr(handler, "MAX_DOWNLOAD", 100)
    big = b"PK" + b"x" * 5000
    monkeypatch.setattr(handler, "_urlopen", lambda req, timeout: FakeResponse(
        big, {"Content-Length": "5002"}, req.full_url))
    assert handler.main(["ingest", "https://files.example.com/chat.zip"]) == handler.EXIT_TOO_BIG
    monkeypatch.setattr(handler, "_urlopen", lambda req, timeout: FakeResponse(big, {}, req.full_url))
    assert handler.main(["ingest", "https://files.example.com/chat.zip"]) == handler.EXIT_TOO_BIG
    assert "ERROR=too_big" in capsys.readouterr().out
    assert list((exports / ".downloads").iterdir()) == []


def test_a_download_or_a_nested_zip_never_fills_the_shared_disk(exports, voice, tmp_path, monkeypatch, capsys):
    data = _zip_bytes({"_chat.txt": IOS_CHAT})
    # Told up front (nothing is fetched), or found out while streaming a file with no Content-Length.
    for declared, room in (("5000", 1000), (None, 100)):
        monkeypatch.setattr(handler, "_space_left", lambda where: room)
        headers = {"Content-Length": declared} if declared else {}
        monkeypatch.setattr(handler, "_urlopen", lambda req, timeout: FakeResponse(data, headers, req.full_url))
        assert handler.main(["ingest", "https://files.example.com/chat.zip"]) == handler.EXIT_TOO_BIG
        assert "ERROR=no_space" in capsys.readouterr().out
    # A zip inside the zip is weighed before it is unpacked, not while.
    outer = make_zip(tmp_path / "outer.zip", {"WhatsApp Chat - Тест.zip": data})
    room = iter([100] + [10 ** 9] * 10)
    monkeypatch.setattr(handler, "_space_left", lambda where: next(room))
    assert handler.main(["ingest", str(outer)]) == handler.EXIT_TOO_BIG
    assert "ERROR=no_space" in capsys.readouterr().out
    assert list((exports / ".downloads").iterdir()) == []
    # The declared sizes fit, but the disk fills up while unpacking: other agents write to it too.
    room = iter([10 ** 9] + [0] * 10)
    monkeypatch.setattr(handler, "_space_left", lambda where: next(room))
    assert handler.main(["ingest", str(make_zip(tmp_path / "a.zip", ANDROID_FILES))]) == handler.EXIT_TOO_BIG
    assert "ERROR=no_space" in capsys.readouterr().out
    assert not list(exports.glob("*/media.new"))


# ── the archive ───────────────────────────────────────────────────────────────────────────────

def test_zip_slip_is_refused_before_anything_is_written(exports, voice, tmp_path, capsys):
    for evil in ("../evil.txt", "/abs/evil.txt", "C:/evil.txt", "media/../../evil.txt"):
        z = make_zip(tmp_path / "evil.zip", {"_chat.txt": IOS_CHAT, evil: "boom"})
        assert handler.main(["ingest", str(z)]) == handler.EXIT_BAD_ARCHIVE, evil
        assert "ERROR=unsafe_archive" in capsys.readouterr().out
    assert not list(tmp_path.rglob("evil.txt"))
    assert voice.calls == []


def test_a_zip_bomb_hits_the_unpacked_ceiling(exports, voice, tmp_path, monkeypatch, capsys):
    z = make_zip(tmp_path / "bomb.zip", {"_chat.txt": IOS_CHAT, PHOTO_IOS: b"\0" * (1024 * 1024)})
    assert z.stat().st_size < 64 * 1024
    monkeypatch.setattr(handler, "MAX_UNPACKED", 64 * 1024)
    with pytest.raises(handler.ChatExportError) as declared:     # the declared sizes alone refuse it
        handler.ZipExport(z)
    assert declared.value.key == "too_big"
    assert handler.main(["ingest", str(z)]) == handler.EXIT_TOO_BIG
    assert "ERROR=too_big" in capsys.readouterr().out
    assert not list(exports.rglob("*.jpg"))
    # Declared sizes can lie: the running total is checked while unpacking too.
    monkeypatch.setattr(handler, "MAX_UNPACKED", 10 * 1024 * 1024)
    export = handler.ZipExport(z)
    monkeypatch.setattr(handler, "MAX_UNPACKED", 1000)
    with pytest.raises(handler.ChatExportError) as err:
        export.extract(tmp_path / "out")
    export.close()
    assert err.value.key == "too_big"


def test_a_password_protected_or_broken_zip_is_an_error_not_a_traceback(exports, tmp_path, monkeypatch, capsys):
    z = make_zip(tmp_path / "locked.zip", {"_chat.txt": IOS_CHAT})
    original = zipfile.ZipFile.open

    def locked(self, *args, **kwargs):
        raise RuntimeError("File <ZipInfo '_chat.txt'> is encrypted, password required for extraction")
    monkeypatch.setattr(handler.zipfile.ZipFile, "open", locked)
    assert handler.main(["ingest", str(z)]) == handler.EXIT_BAD_ARCHIVE
    assert "ERROR=bad_archive" in capsys.readouterr().out
    monkeypatch.setattr(handler.zipfile.ZipFile, "open", original)
    broken = tmp_path / "broken.zip"
    broken.write_bytes(z.read_bytes()[:-30])           # a half-uploaded file: no central directory
    assert handler.main(["ingest", str(broken)]) == handler.EXIT_BAD_ARCHIVE
    assert "ERROR=bad_archive" in capsys.readouterr().out


def test_a_re_import_on_a_tight_disk_makes_room_from_its_own_old_media(exports, voice, tmp_path, monkeypatch,
                                                                        capsys):
    z = make_zip(tmp_path / "a.zip", ANDROID_FILES)
    assert handler.main(["ingest", str(z), "--no-voice"]) == 0
    media = exports / "менеджер-тест" / "media"
    need = sum(len(data) for name, data in ANDROID_FILES.items() if name.endswith(".opus"))
    monkeypatch.setattr(handler, "_space_left", lambda where: need - 1)   # enough once the old media/ goes
    assert handler.main(["ingest", str(z), "--no-voice"]) == 0
    monkeypatch.setattr(handler, "_space_left", lambda where: -1)         # not even then: nothing is touched
    capsys.readouterr()
    assert handler.main(["ingest", str(z), "--no-voice"]) == handler.EXIT_TOO_BIG
    assert "ERROR=no_space" in capsys.readouterr().out
    assert len(list(media.iterdir())) == 3


def test_disk_errors_are_an_error_line_not_a_traceback(exports, voice, tmp_path, monkeypatch, capsys):
    z = make_zip(tmp_path / "a.zip", ANDROID_FILES)
    for err, key, code in [(OSError(errno.ENOSPC, "No space left on device"), "no_space", handler.EXIT_TOO_BIG),
                           (PermissionError(errno.EACCES, "Permission denied"), "disk_error", handler.EXIT_DISK)]:
        def fail(self, info, target, budget, err=err):
            raise err
        monkeypatch.setattr(handler.ZipExport, "_copy", fail)
        assert handler.main(["ingest", str(z)]) == code
        assert f"ERROR={key}" in capsys.readouterr().out
    assert not list(exports.glob("*/media.new")) and not (exports / ".ingest.lock").exists()

    class DiskFull(FakeResponse):
        def read(self, *args):
            raise OSError(errno.ENOSPC, "No space left on device")
    monkeypatch.setattr(handler, "_urlopen", lambda req, timeout: DiskFull(b"", {}, req.full_url))
    assert handler.main(["ingest", "https://files.example.com/chat.zip"]) == handler.EXIT_TOO_BIG
    assert "ERROR=no_space" in capsys.readouterr().out          # the disk, not «the download broke off»
    assert list((exports / ".downloads").iterdir()) == []


def test_ingest_writes_the_transcript_the_meta_and_machine_lines(exports, voice, tmp_path, capsys):
    z = make_zip(tmp_path / "1790000000000-AgADBAADtest.zip", {
        "_chat.txt": IOS_CHAT, VOICE_IOS: b"OggS-voice", PHOTO_IOS: b"\xff\xd8photo",
        f"__MACOSX/._{PHOTO_IOS}": b"junk", ".DS_Store": b"junk"})
    assert handler.main(["ingest", str(z), "--name", "WhatsApp Chat - Менеджер Тест.zip"]) == 0
    out_text = capsys.readouterr().out
    out = kv(out_text)
    folder = exports / "менеджер-тест"
    assert out["OUT"] == str(folder / "transcript.md") and out["META"] == str(folder / "meta.json")
    assert out["MESSAGES"] == "6"
    assert dict(p.rsplit(":", 1) for p in out["PARTICIPANTS"].split(",")) == {
        "Тестова Клієнтка": "3", "Менеджер Тест": "3"}
    assert (out["FROM"], out["TO"], out["VOICE"], out["FAILED"]) == ("2026-09-27", "2026-09-28", "1/1", "0")
    assert out["MEDIA"] == "audio:1,photo:1,not_exported:1"
    assert "читай transcript.md частинами".lower() in out_text.lower()

    raw = (folder / "transcript.md").read_bytes()
    assert b"\r\n" not in raw
    text = raw.decode("utf-8")
    assert int(out["LINES"]) == text.count("\n")
    for line in ("## 2026-09-27", "## 2026-09-28",
                 "14:00 ⚙ Повідомлення та дзвінки захищені наскрізним шифруванням.",
                 "14:01 Тестова Клієнтка: Доброго дня! Коли рейс?",
                 "14:01 Менеджер Тест: Рейс у пʼятницю\n  о 06:00, збір біля офісу",
                 f"14:02 Менеджер Тест: 🎤 (0:42) «розшифровка {Path(VOICE_IOS).stem}»",
                 f"14:03 Тестова Клієнтка: 📷 media/{PHOTO_IOS}",
                 "09:15 Тестова Клієнтка: 🎤 (медіа не експортовано)",
                 "09:16 Менеджер Тест: Добре"):
        assert line in text, line
    assert LRM not in text

    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    assert meta["title"] == "Менеджер Тест" and meta["platform"] == "ios" and meta["system"] == 1
    assert meta["voice"]["total"] == 1 and meta["voice"]["transcribed"] == 1 and meta["voice"]["failed"] == []
    assert sorted(p.name for p in (folder / "media").iterdir()) == sorted([PHOTO_IOS, VOICE_IOS])


def test_a_repeated_ingest_takes_voices_from_the_cache(exports, voice, tmp_path, monkeypatch, capsys):
    z = make_zip(tmp_path / "export.zip", {"_chat.txt": IOS_CHAT, VOICE_IOS: b"OggS-voice"})
    assert handler.main(["ingest", str(z), "--name", "Менеджер Тест"]) == 0
    assert voice.calls == [VOICE_IOS]
    again = FakeVoice()
    monkeypatch.setattr(handler, "_voice_backend", lambda: again)
    capsys.readouterr()
    assert handler.main(["ingest", str(z), "--name", "Менеджер Тест"]) == 0
    assert again.calls == []
    assert kv(capsys.readouterr().out)["VOICE"] == "1/1"
    assert f"«розшифровка {Path(VOICE_IOS).stem}»" in (exports / "менеджер-тест" / "transcript.md").read_text(
        encoding="utf-8")
    cache = json.loads((exports / "voice_cache.json").read_text(encoding="utf-8"))
    assert list(cache) == [f"{VOICE_IOS}|{len(b'OggS-voice')}|auto"]


ANDROID_VOICES = "\n".join([
    "27.09.26, 14:00 - Тестова Клієнтка: Добрий день! Їдемо в пʼятницю? Є ще місця?",
    "27.09.26, 14:01 - Менеджер Тест: Здравствуйте, это рейс в пятницу. Вы успеете? Объясню голосом",
    "27.09.26, 14:02 - Менеджер Тест: PTT-20260927-WA0001.opus (файл добавлен)",
    "27.09.26, 14:03 - Тестова Клієнтка: PTT-20260927-WA0002.opus (файл додано)",
    "27.09.26, 14:04 - Менеджер Тест: PTT-20260927-WA0003.opus (файл добавлен)",
    "",
])
ANDROID_FILES = {"WhatsApp Chat with Менеджер Тест.txt": ANDROID_VOICES,
                 "PTT-20260927-WA0001.opus": b"OggS-1", "PTT-20260927-WA0002.opus": b"OggS-22",
                 "PTT-20260927-WA0003.opus": b"OggS-333"}


def test_retries_back_off_and_one_bad_file_does_not_stop_the_rest(exports, tmp_path, monkeypatch, capsys):
    slept = []
    monkeypatch.setattr(handler, "_sleep", slept.append)
    monkeypatch.setattr(handler, "VOICE_ATTEMPTS", 3)
    fake = FakeVoice(fail={
        "PTT-20260927-WA0001.opus": [http_error(429, b'{"error": {"message": "Rate limit reached"}}',
                                                {"Retry-After": "7"}), None],
        "PTT-20260927-WA0002.opus": [http_error(500)] * 3,
    })
    monkeypatch.setattr(handler, "_voice_backend", lambda: fake)
    z = make_zip(tmp_path / "android.zip", ANDROID_FILES)
    assert handler.main(["ingest", str(z)]) == 0
    out = kv(capsys.readouterr().out)
    assert (out["VOICE"], out["FAILED"]) == ("2/3", "1")
    assert out["FAILED_FILE"] == "media/PTT-20260927-WA0002.opus: HTTP 500"
    assert slept == [7.0, 2.0, 4.0]          # Retry-After, then 2 s doubling
    text = (exports / "менеджер-тест" / "transcript.md").read_text(encoding="utf-8")
    assert "14:03 Тестова Клієнтка: 🎤 (0:42) (не розшифровано: HTTP 500) media/PTT-20260927-WA0002.opus" in text
    # The next run asks only for the one that failed.
    retry = FakeVoice()
    monkeypatch.setattr(handler, "_voice_backend", lambda: retry)
    assert handler.main(["ingest", str(z)]) == 0
    assert retry.calls == ["PTT-20260927-WA0002.opus"]
    assert kv(capsys.readouterr().out)["VOICE"] == "3/3"


def test_a_rejected_key_stops_asking_for_the_rest(exports, tmp_path, monkeypatch, capsys):
    slept = []
    monkeypatch.setattr(handler, "_sleep", slept.append)
    fake = FakeVoice(fail={"PTT-20260927-WA0001.opus": [http_error(401, b"{}")]})
    monkeypatch.setattr(handler, "_voice_backend", lambda: fake)
    assert handler.main(["ingest", str(make_zip(tmp_path / "a.zip", ANDROID_FILES))]) == 0
    out = kv(capsys.readouterr().out)
    assert fake.calls == ["PTT-20260927-WA0001.opus"] and slept == []
    assert (out["VOICE"], out["VOICE_SKIPPED"], out["FAILED"]) == ("0/3", "3", "0")
    assert out["VOICE_STOPPED"].startswith("auth:")


def test_a_manager_writing_russian_gets_auto_language_for_his_voices(exports, voice, tmp_path, monkeypatch):
    monkeypatch.setenv("VOICE_LANG", "uk")
    assert handler.main(["ingest", str(make_zip(tmp_path / "a.zip", ANDROID_FILES))]) == 0
    assert list(zip(voice.calls, voice.langs)) == [("PTT-20260927-WA0001.opus", None),
                                                   ("PTT-20260927-WA0002.opus", "uk"),
                                                   ("PTT-20260927-WA0003.opus", None)]
    assert os.environ["VOICE_LANG"] == "uk"
    cache = json.loads((exports / "voice_cache.json").read_text(encoding="utf-8"))
    assert sorted(k.rsplit("|", 1)[1] for k in cache) == ["auto", "auto", "uk"]
    # An explicit --lang wins for everybody.
    voice.langs.clear()
    assert handler.main(["ingest", str(make_zip(tmp_path / "a.zip", ANDROID_FILES)), "--lang", "ru"]) == 0
    assert voice.langs == ["ru", "ru", "ru"]


def test_no_voice_and_max_voice_cap_only_new_transcriptions(exports, voice, tmp_path, capsys):
    z = make_zip(tmp_path / "a.zip", ANDROID_FILES)
    assert handler.main(["ingest", str(z), "--no-voice"]) == 0
    assert voice.calls == []
    out = kv(capsys.readouterr().out)
    assert (out["VOICE"], out["VOICE_SKIPPED"]) == ("0/3", "3")
    assert handler.main(["ingest", str(z), "--max-voice", "1"]) == 0
    assert voice.calls == ["PTT-20260927-WA0001.opus"]
    assert kv(capsys.readouterr().out)["VOICE"] == "1/3"
    assert handler.main(["ingest", str(z)]) == 0
    assert voice.calls == ["PTT-20260927-WA0001.opus", "PTT-20260927-WA0002.opus", "PTT-20260927-WA0003.opus"]


def test_formats_groq_rejects_are_converted_first_and_the_copy_removed(exports, voice, tmp_path):
    chat = "27.09.26, 14:02 - Менеджер Тест: AUD-20260927-WA0003.amr (файл додано)\n" \
           "27.09.26, 14:03 - Тестова Клієнтка: Дякую\n"
    z = make_zip(tmp_path / "a.zip", {"WhatsApp Chat with Менеджер Тест.txt": chat,
                                      "AUD-20260927-WA0003.amr": b"#!AMR"})
    assert handler.main(["ingest", str(z)]) == 0
    assert voice.converted == ["AUD-20260927-WA0003.amr"]
    assert voice.calls == ["AUD-20260927-WA0003.amr.conv.mp3"]
    assert [p.name for p in (exports / "менеджер-тест" / "media").iterdir()] == ["AUD-20260927-WA0003.amr"]


def test_a_text_only_export_a_folder_and_a_zip_inside_a_zip(exports, voice, tmp_path, capsys):
    txt = tmp_path / "WhatsApp Chat with Test Manager.txt"
    txt.write_text("9/27/26, 2:01 PM - Test Client: Hello\n9/27/26, 2:02 PM - Test Manager: <Media omitted>\n",
                   encoding="utf-8")
    assert handler.main(["ingest", str(txt)]) == 0
    out_text = capsys.readouterr().out
    assert "експорт без медіа" in out_text
    body = (exports / "test-manager" / "transcript.md").read_text(encoding="utf-8")
    assert "14:02 Test Manager: 📎 (медіа не експортовано)" in body
    assert not (exports / "test-manager" / "media").exists()

    folder = tmp_path / "export-folder"
    folder.mkdir()
    for name, data in ANDROID_FILES.items():
        (folder / name).write_bytes(data.encode() if isinstance(data, str) else data)
    assert handler.main(["ingest", str(folder), "--no-voice"]) == 0
    assert kv(capsys.readouterr().out)["VOICE"] == "0/3"

    inner = _zip_bytes({"_chat.txt": IOS_CHAT, VOICE_IOS: b"OggS-voice"})
    outer = make_zip(tmp_path / "outer.zip", {"WhatsApp Chat - Тест.zip": inner})
    assert handler.main(["ingest", str(outer), "--name", "Вкладений"]) == 0
    assert kv(capsys.readouterr().out)["VOICE"] == "1/1"
    assert not list((exports / ".downloads").iterdir())


def test_a_text_only_update_never_erases_an_import_that_has_the_media(exports, voice, tmp_path, capsys):
    z = make_zip(tmp_path / "full.zip", {"_chat.txt": IOS_CHAT, VOICE_IOS: b"OggS-voice"})
    assert handler.main(["ingest", str(z), "--name", "Менеджер Тест"]) == 0
    update = tmp_path / "update.txt"
    update.write_text(IOS_CHAT.replace(f"<додано: {VOICE_IOS}>", "audio omitted")
                      + "[29.09.26, 10:00:00] Тестова Клієнтка: Нове повідомлення\n", encoding="utf-8")
    capsys.readouterr()
    assert handler.main(["ingest", str(update), "--name", "Менеджер Тест"]) == 0
    out_text = capsys.readouterr().out
    assert kv(out_text)["OUT"] == str(exports / "менеджер-тест-text" / "transcript.md")
    assert "уже імпортовано З МЕДІА" in out_text
    # iOS «Without media» is still a zip — just one with _chat.txt alone.
    text_zip = make_zip(tmp_path / "text-only.zip", {"_chat.txt": update.read_text(encoding="utf-8")})
    assert handler.main(["ingest", str(text_zip), "--name", "Менеджер Тест"]) == 0
    assert kv(capsys.readouterr().out)["OUT"] == str(exports / "менеджер-тест-text" / "transcript.md")
    full = (exports / "менеджер-тест" / "transcript.md").read_text(encoding="utf-8")
    assert f"«розшифровка {Path(VOICE_IOS).stem}»" in full


def test_a_file_name_never_names_the_folder_and_a_linked_txt_keeps_one(exports, voice, tmp_path, monkeypatch,
                                                                       capsys):
    z = make_zip(tmp_path / "1790000000000-AgADBAADtest.zip", {"_chat.txt": IOS_CHAT})
    people = exports / "менеджер-тест-тестова-клієнтка"          # from the participants, in a stable order
    for name in ("_chat.txt", "WhatsApp Chat.zip", "1790000000000-AgADBAADtest.zip", None):
        assert handler.main(["ingest", str(z)] + (["--name", name] if name else [])) == 0
        assert kv(capsys.readouterr().out)["OUT"] == str(people / "transcript.md"), name
    text = "9/27/26, 2:01 PM - Test Client: Hello\n9/27/26, 2:02 PM - Test Manager: Hi\n".encode()
    monkeypatch.setattr(handler, "_urlopen", lambda req, timeout: FakeResponse(text, {
        "Content-Disposition": 'attachment; filename="WhatsApp Chat with Test Manager.txt"'}, req.full_url))
    for _ in range(2):          # named by the link, not by our temp «<pid>-<epoch>.part»: one folder
        assert handler.main(["ingest", "https://files.example.com/export"]) == 0
        assert kv(capsys.readouterr().out)["OUT"] == str(exports / "test-manager" / "transcript.md")
    assert sorted(p.name for p in exports.iterdir() if not p.name.startswith(".")) == [
        "test-manager", "менеджер-тест-тестова-клієнтка"]


def test_missing_files_and_things_that_are_not_an_export(exports, tmp_path, capsys):
    assert handler.main(["ingest", str(tmp_path / "nope.zip")]) == handler.EXIT_NOT_FOUND
    assert "ERROR=not_found" in capsys.readouterr().out
    assert handler.main(["ingest", "BQACAgIAAxkBAAIBtestFileIdOnly"]) == handler.EXIT_NOT_FOUND
    assert "download_attachment" in capsys.readouterr().out
    notes = tmp_path / "notes.txt"
    notes.write_text("Список покупок\nмолоко\n", encoding="utf-8")
    assert handler.main(["ingest", str(notes)]) == handler.EXIT_NOT_WHATSAPP
    photos = make_zip(tmp_path / "photos.zip", {"IMG_0001.jpg": b"\xff\xd8"})
    assert handler.main(["ingest", str(photos)]) == handler.EXIT_NOT_WHATSAPP
    assert "ERROR=not_whatsapp" in capsys.readouterr().out
    assert handler.main(["ingest", str(notes), "--lang", "ukrainian"]) == handler.EXIT_USAGE


def test_a_second_ingest_waits_for_the_first_and_a_dead_ones_lock_is_taken_over(exports, voice, tmp_path,
                                                                                 monkeypatch, capsys):
    z = make_zip(tmp_path / "a.zip", {"_chat.txt": IOS_CHAT})
    exports.mkdir(parents=True)
    lock = exports / ".ingest.lock"
    lock.write_text(str(os.getpid()))
    assert handler.main(["ingest", str(z)]) == handler.EXIT_BUSY
    assert "ERROR=busy" in capsys.readouterr().out and lock.exists()
    lock.write_text("999999999")
    old = time.time() - 7 * 3600
    os.utime(lock, (old, old))
    assert handler.main(["ingest", str(z)]) == 0
    assert not lock.exists()
    # `list` holds the lock only while it prunes: an ingest started beside it waits, it does not fail.
    lock.write_text(str(os.getpid()))
    monkeypatch.setattr(handler, "_sleep", lambda seconds: lock.unlink())
    assert handler.main(["ingest", str(z)]) == 0


# ── cleanup ───────────────────────────────────────────────────────────────────────────────────

def _import(exports, slug, days_ago, media_days_ago=None):
    d = exports / slug
    (d / "media").mkdir(parents=True)
    (d / "media" / PHOTO_IOS).write_bytes(b"\xff\xd8")
    (d / "transcript.md").write_text("# t\n", encoding="utf-8")
    unpacked = time.time() - (days_ago if media_days_ago is None else media_days_ago) * 86400
    os.utime(d / "media", (unpacked, unpacked))
    born = datetime.fromtimestamp(time.time() - days_ago * 86400).astimezone().isoformat(timespec="seconds")
    (d / "meta.json").write_text(json.dumps({"title": slug, "ingested_at": born, "media_dir": "media",
                                             "from": "2026-09-01T10:00:00", "to": "2026-09-02T10:00:00",
                                             "messages": 2, "voice": {"total": 0, "transcribed": 0}}),
                                 encoding="utf-8")
    return d


def test_a_prune_beside_a_re_import_leaves_its_fresh_media_alone(exports, tmp_path, monkeypatch, capsys):
    """The chat was first imported 15 days ago. While its re-import transcribes, a bare prune, a
    `list` and a second ingest all run: the media/ just unpacked must survive every one of them."""
    z = make_zip(tmp_path / "android.zip", ANDROID_FILES)
    assert handler.main(["ingest", str(z), "--no-voice"]) == 0
    folder = exports / "менеджер-тест"
    old = time.time() - 15 * 86400
    meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
    meta["ingested_at"] = datetime.fromtimestamp(old, timezone.utc).isoformat(timespec="seconds")
    (folder / "meta.json").write_text(json.dumps(meta), encoding="utf-8")
    os.utime(folder / "media", (old, old))
    beside = []

    class Racing(FakeVoice):
        def _groq_transcribe(self, path):
            if not self.calls:
                beside.append(handler.prune_media())
                beside.append(handler.main(["list"]))
                beside.append(handler.main(["ingest", str(z)]))
                capsys.readouterr()                  # their lines are not the re-import's
            return super()._groq_transcribe(path)
    racing = Racing()
    monkeypatch.setattr(handler, "_voice_backend", lambda: racing)
    capsys.readouterr()
    assert handler.main(["ingest", str(z)]) == 0
    out = kv(capsys.readouterr().out)
    assert beside == [[], 0, handler.EXIT_BUSY]
    assert (out["VOICE"], out["FAILED"]) == ("3/3", "0")
    assert sorted(p.name for p in (folder / "media").iterdir()) == sorted(
        n for n in ANDROID_FILES if n.endswith(".opus"))


def test_prune_runs_only_under_the_ingest_lock(exports, voice, tmp_path, monkeypatch):
    held = []
    monkeypatch.setattr(handler, "prune_media", lambda now=None: held.append(
        (exports / ".ingest.lock").read_text()) or [])
    z = make_zip(tmp_path / "a.zip", {"_chat.txt": IOS_CHAT})
    assert handler.main(["ingest", str(z)]) == 0
    assert handler.main(["list"]) == 0
    assert held == [str(os.getpid())] * 2
    # A live ingest holds the lock: `list` still lists, the pruning is left to that ingest.
    (exports / ".ingest.lock").write_text(str(os.getpid()))
    assert handler.main(["list"]) == 0
    assert handler.main(["ingest", str(z)]) == handler.EXIT_BUSY
    assert len(held) == 2


def test_a_voice_whose_file_is_gone_is_not_blamed_on_ffmpeg(exports, tmp_path):
    class NoFfmpeg(FakeVoice):
        def _ffmpeg_to_mp3(self, src):
            raise FileNotFoundError(2, "No such file or directory", "ffmpeg")

    class Vanishing(FakeVoice):
        def _groq_transcribe(self, path):
            Path(path).unlink()
            raise FileNotFoundError(2, "No such file or directory", path)
    gone = tmp_path / "PTT-20260927-WA0001.opus"
    with pytest.raises(handler.VoiceFailed) as err:
        handler._transcribe_retrying(FakeVoice(), gone)
    assert "media/ видалено" in err.value.reason and "ffmpeg" not in err.value.reason
    gone.write_bytes(b"OggS-1")
    with pytest.raises(handler.VoiceFailed) as err:
        handler._transcribe_retrying(Vanishing(), gone)
    assert "media/ видалено" in err.value.reason
    amr = tmp_path / "AUD-20260927-WA0003.amr"
    lost = FakeVoice()                          # nothing is converted or sent for a file that is gone
    with pytest.raises(handler.VoiceFailed) as err:
        handler._transcribe_retrying(lost, amr)
    assert "media/ видалено" in err.value.reason and lost.converted == lost.calls == []
    amr.write_bytes(b"#!AMR")
    with pytest.raises(handler.VoiceFailed) as err:
        handler._transcribe_retrying(NoFfmpeg(), amr)
    assert err.value.reason == "немає ffmpeg для перекодування"
    # Gone before its turn came: the same plain reason, and the rest are not held up.
    gone.unlink(missing_ok=True)
    out = handler.transcribe_voices([{"name": gone.name, "lang": None}], tmp_path, allow_new=False)
    assert out["failed"] == [{"file": f"media/{gone.name}", "error": handler._GONE}]
    assert out["results"][gone.name] == {"status": "failed", "error": handler._GONE}


def test_unpacked_media_older_than_14_days_is_pruned_the_transcript_stays(exports, capsys):
    old, fresh = _import(exports, "old-chat", 15), _import(exports, "fresh-chat", 1)
    # The newer of the two dates counts: an old meta.json with a just-unpacked media/, and back.
    _import(exports, "re-unpacked", 15, media_days_ago=0)
    _import(exports, "re-dated", 0, media_days_ago=15)
    assert handler.prune_media() == ["old-chat"]
    assert not (old / "media").exists() and (old / "transcript.md").exists()
    assert json.loads((old / "meta.json").read_text(encoding="utf-8"))["media_pruned_at"]
    assert (fresh / "media" / PHOTO_IOS).exists()
    assert handler.main(["list"]) == 0
    listing = capsys.readouterr().out
    assert "old-chat: «old-chat»" in listing and "медіа вже видалено" in listing
    assert "fresh-chat: «fresh-chat»" in listing and "медіа до " in listing
    assert f"OUT={old / 'transcript.md'}" in listing
