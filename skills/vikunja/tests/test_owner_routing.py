"""Нагадування мусить дійти ТІЙ людині, якій адресоване.

Раніше адресат нагадування був одним із двох:
  • у гілці «задача без опису» — жорстко `TELEGRAM_OWNER_ID`;
  • у гілці «задача з описом» — взагалі ніяк: промпт закінчувався фразою
    «маршрутизацію зроби сам через reply з chat_id», тобто адресата вгадувала модель.

На агенті з ДВОМА рівноправними власниками (Alice `111111111`, Bob `222222222`)
це означає, що будь-яке нагадування Bob приходить Alice. Тести нижче фіксують нову
поведінку: адресат читається з лейбла `for:<key>` і реєстру `data/owners.json`,
а агент без реєстру працює рівно як раніше.
"""
from datetime import datetime, timedelta, timezone
import json

import pytest

import reminder_worker as rw


OWNERS = [
    {"key": "alice", "name": "Alice", "chat_id": "111111111", "primary": True},
    {"key": "bob", "name": "Bob", "chat_id": "222222222"},
]


def _task(*labels, tid=1):
    return {"id": tid, "labels": [{"title": t} for t in labels]}


# ── label_value ──────────────────────────────────────────────────────────────

def test_label_value_reads_prefix():
    assert rw.label_value(_task("for:bob")["labels"], rw.FOR_PREFIX) == "bob"
    assert rw.label_value(_task("by:alice")["labels"], rw.BY_PREFIX) == "alice"


def test_label_value_is_case_insensitive():
    assert rw.label_value(_task("For:Bob")["labels"], rw.FOR_PREFIX) == "bob"


def test_label_value_ignores_other_labels():
    labels = _task("reminded", "rep:weekdays", "ops")["labels"]
    assert rw.label_value(labels, rw.FOR_PREFIX) is None


def test_label_value_ignores_bare_prefix():
    """`for:` без ключа — це не адресат, а сміття; воно не мусить видавати порожній рядок."""
    assert rw.label_value(_task("for:")["labels"], rw.FOR_PREFIX) is None


def test_label_value_survives_missing_labels():
    assert rw.label_value(None, rw.FOR_PREFIX) is None
    assert rw.label_value([], rw.FOR_PREFIX) is None


# ── recipient_for ────────────────────────────────────────────────────────────

def test_addressed_task_goes_to_that_person():
    chat, name = rw.recipient_for(_task("for:bob"), OWNERS, "111111111")
    assert chat == "222222222"
    assert name == "Bob"


def test_unaddressed_task_goes_to_primary():
    chat, name = rw.recipient_for(_task("reminded"), OWNERS, "000")
    assert chat == "111111111"
    assert name == "Alice"


def test_no_registry_keeps_old_behaviour():
    """Агент з одним власником: реєстру немає, адресат — TELEGRAM_OWNER_ID, як завжди."""
    chat, name = rw.recipient_for(_task("for:bob"), [], "111111111")
    assert chat == "111111111"
    assert name == ""


def test_unknown_key_falls_back_and_says_so(caplog, monkeypatch):
    """Невідомий ключ не мовчить: нагадування йде власнику, але лог це називає."""
    said = []
    monkeypatch.setattr(rw, "_log", lambda m: said.append(m))
    chat, _ = rw.recipient_for(_task("for:carol", tid=7), OWNERS, "111111111")
    assert chat == "111111111"
    assert any("for:carol" in m and "#7" in m for m in said)


def test_rep_label_still_parsed_alongside_addressing():
    """`for:` не має ламати розбір рекурентності — вони живуть на одній задачі."""
    labels = _task("for:bob", "rep:weekdays")["labels"]
    pat = rw.parse_rep_label(labels)
    assert pat == {"kind": "weekday", "days": {1, 2, 3, 4, 5}}
    assert rw.label_value(labels, rw.FOR_PREFIX) == "bob"


# ── load_owners ──────────────────────────────────────────────────────────────

def _write_owners(tmp_path, monkeypatch, payload):
    f = tmp_path / "owners.json"
    f.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(rw, "OWNERS_FILE", f)
    return f


def test_load_owners_reads_list(tmp_path, monkeypatch):
    _write_owners(tmp_path, monkeypatch, OWNERS)
    got = rw.load_owners()
    assert [o["key"] for o in got] == ["alice", "bob"]
    assert got[0]["primary"] is True
    assert got[1]["primary"] is False


def test_load_owners_accepts_wrapped_object(tmp_path, monkeypatch):
    _write_owners(tmp_path, monkeypatch, {"owners": OWNERS})
    assert len(rw.load_owners()) == 2


def test_load_owners_drops_incomplete_rows(tmp_path, monkeypatch):
    _write_owners(tmp_path, monkeypatch, [
        {"key": "alice", "chat_id": "111111111"},
        {"key": "", "chat_id": "1"},          # без ключа
        {"key": "bob"},                      # без чату
        "не об'єкт",
    ])
    got = rw.load_owners()
    assert [o["key"] for o in got] == ["alice"]
    assert got[0]["name"] == "alice"             # ім'я за замовчуванням = ключ


def test_missing_file_is_an_empty_registry(tmp_path, monkeypatch):
    monkeypatch.setattr(rw, "OWNERS_FILE", tmp_path / "nope.json")
    assert rw.load_owners() == []


def test_broken_json_is_an_empty_registry(tmp_path, monkeypatch):
    """Битий файл не має валити воркер — нагадування важливіші за реєстр."""
    f = tmp_path / "owners.json"
    f.write_text("{ це не json", encoding="utf-8")
    monkeypatch.setattr(rw, "OWNERS_FILE", f)
    assert rw.load_owners() == []


def test_keys_are_normalised_to_lowercase(tmp_path, monkeypatch):
    _write_owners(tmp_path, monkeypatch, [{"key": "BOB", "chat_id": "222222222"}])
    assert rw.load_owners()[0]["key"] == "bob"
    chat, _ = rw.recipient_for(_task("for:Bob"), rw.load_owners(), "0")
    assert chat == "222222222"


# ── the injected prompt itself ───────────────────────────────────────────────
# Delivery is the agent's Telegram `reply` call, and that call is steered by one thing:
# the chat_id written into the wake-up prompt. So assert on the prompt. No message is
# sent anywhere by these tests — the transport is stubbed out entirely, which is the
# point: proving routing must never cost a real client a real message.

def _run_with(monkeypatch, task, owners=OWNERS, owner_env="111111111", ready=True):
    """Drive run() over exactly one task, capturing the prompt instead of sending it."""
    sent = {}

    def fake_vikunja(env, method, path, body=None):
        if path == "/projects":
            return [{"id": 4, "title": "Tasks", "is_archived": False}]
        if path.startswith("/projects/4/tasks"):
            return [task]
        return {}

    monkeypatch.setattr(rw, "vikunja", fake_vikunja)
    monkeypatch.setattr(rw, "consolidate_to_mon", lambda *a, **k: None)
    monkeypatch.setattr(rw, "session_ready", lambda s: ready)
    monkeypatch.setattr(rw, "load_owners", lambda: owners)
    monkeypatch.setattr(rw, "load_state", lambda: {})
    monkeypatch.setattr(rw, "save_state", lambda s: None)
    monkeypatch.setattr(rw, "_task_update", lambda *a, **k: None)
    monkeypatch.setattr(rw, "_log", lambda m: None)

    def fake_wake(session, text):
        sent["session"] = session
        sent["text"] = text
        return True

    monkeypatch.setattr(rw, "wake_session", fake_wake)
    rw.run({
        "TELEGRAM_OWNER_ID": owner_env,
        "AGENT_NAME": "test-agent",
        "VIKUNJA_PROJECT_ID": "4",
        "AGENT_TIMEZONE": "America/New_York",
        "_jwt": "x",
    })
    return sent


# Recently past, not 2020: a recurring slot that far behind is now SKIPPED by the stale-slot
# gate (see slot_grace — an occurrence hours past its time of day doubles up with the day's
# real firing). These tests are about ROUTING, so they need a slot that genuinely fires.
PAST = (datetime.now(timezone.utc) - timedelta(minutes=2)).strftime("%Y-%m-%dT%H:%M:%SZ")


def test_described_task_carries_the_addressees_chat_id(monkeypatch):
    """The regression. A task WITH a description used to end with «маршрутизацію зроби
    сам» and no chat_id at all — the model guessed, and on a two-owner agent it guessed
    the one it hears from most."""
    sent = _run_with(monkeypatch, {
        "id": 42, "title": "Забрати рецепт", "due_date": PAST, "done": False,
        "repeat_after": 0, "description": "Аптека на розі, до 18:00.",
        "labels": [{"title": "for:bob"}],
    })
    assert "chat_id=222222222" in sent["text"]
    assert "Bob" in sent["text"]
    assert "111111111" not in sent["text"]
    assert "Аптека на розі" in sent["text"]      # the contract still travels


def test_described_task_for_the_other_owner_goes_the_other_way(monkeypatch):
    sent = _run_with(monkeypatch, {
        "id": 43, "title": "Апдейт по машинах", "due_date": PAST, "done": False,
        "repeat_after": 86400, "description": "Питаю коротко: що по машинах?",
        "labels": [{"title": "for:alice"}],
    })
    assert "chat_id=111111111" in sent["text"]
    assert "222222222" not in sent["text"]


def test_undescribed_task_also_addresses_by_label(monkeypatch):
    """The old branch already named a chat, but always TELEGRAM_OWNER_ID."""
    sent = _run_with(monkeypatch, {
        "id": 44, "title": "Подзвонити в школу", "due_date": PAST, "done": False,
        "repeat_after": 0, "description": "", "labels": [{"title": "for:bob"}],
    })
    assert "chat_id=222222222" in sent["text"]
    assert "task_get" in sent["text"]            # still the fetch-it-yourself branch


def test_unaddressed_task_still_reaches_the_primary_owner(monkeypatch):
    sent = _run_with(monkeypatch, {
        "id": 45, "title": "Продовжити страховку", "due_date": PAST, "done": False,
        "repeat_after": 0, "description": "", "labels": [],
    })
    assert "chat_id=111111111" in sent["text"]


def test_single_owner_agent_prompt_is_unchanged(monkeypatch):
    """No registry: the prompt must name TELEGRAM_OWNER_ID and carry no person name —
    exactly what the fleet's other agents have always received."""
    sent = _run_with(monkeypatch, {
        "id": 46, "title": "Щоденний звіт", "due_date": PAST, "done": False,
        "repeat_after": 0, "description": "", "labels": [],
    }, owners=[])
    assert "chat_id=111111111)" in sent["text"]
    assert "(" not in sent["text"].split("chat_id=111111111")[1][:2]


def test_nothing_is_sent_when_the_session_is_busy(monkeypatch):
    """A prompt typed into a busy pane lands inside whatever the agent is mid-sentence
    on. The readiness gate is the only thing standing between a reminder and that."""
    sent = _run_with(monkeypatch, {
        "id": 47, "title": "Щось", "due_date": PAST, "done": False,
        "repeat_after": 0, "description": "", "labels": [{"title": "for:bob"}],
    }, ready=False)
    assert sent == {}


# ── chat:<група> ─────────────────────────────────────────────────────────────
# Опис ранкового й вечірнього нагадування велить слати в гілку групи власника, а
# тригер казав «chat_id=<власник>, саме туди», і квитанція чекала outbound у ДМ. Агент слав у
# групу (опис правий) — і жодна квитанція не приймалась.

GROUP = "-1001234567890"


def _acl(tmp_path, monkeypatch, groups):
    (tmp_path / "access.json").write_text(json.dumps(
        {"dmPolicy": "allowlist", "allowFrom": ["471083580"], "groups": groups}), encoding="utf-8")
    monkeypatch.setattr(rw, "TG_STATE_DIR", tmp_path)


def test_chat_label_routes_to_allowed_group(tmp_path, monkeypatch):
    _acl(tmp_path, monkeypatch, {GROUP: {"requireMention": False, "allowFrom": []}})
    chat, name = rw.recipient_for(_task(f"chat:{GROUP}"), [], "471083580")
    assert chat == GROUP
    assert name == "група"


def test_chat_label_beats_for_label(tmp_path, monkeypatch):
    _acl(tmp_path, monkeypatch, {GROUP: {}})
    chat, _ = rw.recipient_for(_task("for:bob", f"chat:{GROUP}"), OWNERS, "111111111")
    assert chat == GROUP


def test_chat_label_for_unknown_group_falls_back_and_says_so(tmp_path, monkeypatch):
    """Група, якої gate() не пускає, — не адресат: лейбл не відкриває агенту нових чатів."""
    _acl(tmp_path, monkeypatch, {"-100111": {}})
    said = []
    monkeypatch.setattr(rw, "_log", lambda m: said.append(m))
    chat, name = rw.recipient_for(_task(f"chat:{GROUP}", tid=9), [], "471083580")
    assert (chat, name) == ("471083580", "")
    assert any(GROUP in m and "#9" in m for m in said)


def test_chat_label_without_acl_file_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(rw, "TG_STATE_DIR", tmp_path / "nope")
    monkeypatch.setattr(rw, "_log", lambda m: None)
    assert rw.recipient_for(_task(f"chat:{GROUP}"), [], "471083580")[0] == "471083580"


def test_group_task_prompt_and_receipt_name_the_group(tmp_path, monkeypatch):
    _acl(tmp_path, monkeypatch, {GROUP: {}})
    task = {"id": 11, "title": "Як день", "due_date": PAST, "done": False, "repeat_after": 86400,
            "description": "У гілку 267 групи.", "labels": [{"title": f"chat:{GROUP}"}]}
    sent = _run_with(monkeypatch, task, owners=[], owner_env="471083580")
    assert f"chat_id={GROUP} (група)" in sent["text"]
    assert "471083580" not in sent["text"]
    key = rw.receipts.event_key(task, GROUP)
    assert f"--event {key}" in sent["text"]
    assert rw.receipts.read(rw.AGENT_DIR, key)["chat_id"] == GROUP
