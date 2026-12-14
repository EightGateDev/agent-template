"""Персона й історія — один раз, а не на кожен prompt (ctx_dedup).

Флуд із сотень пересланих повідомлень за кілька хвилин несе по ~20K символів контексту хуків
на кожне, і вікно переповнюється. Тести пінять:
повтор не йде, нове йде завжди, компакт і нова сесія повертають усе, слоти одного prompt-а
отримують однаковий текст, а будь-яка поломка = повна секція, як було.
"""
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

HOOKS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HOOKS))
import ctx_dedup as d  # noqa: E402

IDENTITY = "YOUR IDENTITY (persona/SOUL.md — …):\n# Ліра\n\nГоворю українською.\n\nКоротко і по ділу."
MEMORY_HEAD = "YOUR DURABLE MEMORY (persona/ — AUTHORITATIVE; …):"
INDEX = "Memory index (persona/MEMORY.md):\n- [Клієнти](clients.md)\n\n- [Ціни](prices.md)"


def persona(*topics):
    mem = [INDEX] + [f"[memory:{name}]\n{body}" for name, body in topics]
    return IDENTITY + "\n\n" + MEMORY_HEAD + "\n\n" + "\n\n".join(mem)


def window(lines):
    head = ("Last 10 messages in this chat (RECENT WINDOW ONLY — not the full history; "
            "to check/search older or other-chat messages use `read_messages --search`):")
    return head + "\n" + "\n".join(lines)


@pytest.fixture
def state(tmp_path, monkeypatch):
    monkeypatch.setattr(d, "STATE_DIR", tmp_path / "ctx_dedup")
    monkeypatch.setattr(d, "ENABLED", True)
    return tmp_path


def payload(prompt, session="s1", transcript=""):
    return {"prompt": prompt, "session": session, "transcript": transcript}


def tg(text, chat="123456789", mid=1):
    return f'<channel source="plugin:telegram:telegram" chat_id="{chat}" message_id="{mid}">{text}</channel>'


# ── units ────────────────────────────────────────────────────────────────────────────────────

def test_persona_is_cut_into_identity_index_and_topic_files():
    blocks = d.persona_blocks(persona(("prices", "Ціна 7%"), ("ttn", "ТТН\n\nз пробілом")))
    assert blocks[0] == ("", [IDENTITY], "plain")        # blank lines inside SOUL stay one unit
    head, units, _ = blocks[1]
    assert head == MEMORY_HEAD
    assert units == [INDEX, "[memory:prices]\nЦіна 7%", "[memory:ttn]\nТТН\n\nз пробілом"]


def test_chat_lines_keep_their_continuation_lines():
    head, items = d._list_paragraph(window(["[15:25] alex: (voice message)\n  📎 голосове", "[15:26] you: так"]))
    assert head.startswith("Last 10 messages")
    assert items == ["[15:25] alex: (voice message)\n  📎 голосове", "[15:26] you: так"]


def test_unknown_text_is_kept_whole_by_paragraph():
    text = "Щось нове від форку інжектора\n\nдругий абзац"
    assert d.select("history", text, {}, 0)[0] == text


# ── select ───────────────────────────────────────────────────────────────────────────────────

def test_second_prompt_within_ttl_gets_no_persona_repeat():
    emitted = {}
    text, fresh = d.select("persona", persona(("prices", "Ціна 7%")), emitted, now=1000)
    assert text == persona(("prices", "Ціна 7%"))
    emitted.update({k: 1000 for k in fresh})
    assert d.select("persona", persona(("prices", "Ціна 7%")), emitted, now=1060)[0] == ""


def test_new_topic_file_arrives_with_its_header_only():
    emitted = {}
    _, fresh = d.select("persona", persona(("prices", "Ціна 7%")), emitted, now=1000)
    emitted.update({k: 1000 for k in fresh})
    text, _ = d.select("persona", persona(("prices", "Ціна 7%"), ("ttn", "Номер ТТН")), emitted, now=1010)
    assert text == MEMORY_HEAD + "\n\n[memory:ttn]\nНомер ТТН"


def test_everything_comes_back_after_ttl():
    emitted = {}
    full = persona(("prices", "Ціна 7%"))
    _, fresh = d.select("persona", full, emitted, now=1000)
    emitted.update({k: 1000 for k in fresh})
    assert d.select("persona", full, emitted, now=1000 + d.TTL_S)[0] == full


def test_chat_window_sends_only_new_lines_and_says_what_it_left_out():
    emitted = {}
    old = ["[15:00] alex: привіт", "[15:01] you: вітаю"]
    _, fresh = d.select("history", window(old), emitted, now=1000, scope="1")
    emitted.update({k: 1000 for k in fresh})
    text, _ = d.select("history", window(old + ["[15:02] alex: Повідомлення 81 Фото 27"]), emitted,
                       now=1005, scope="1")
    lines = text.split("\n")
    assert lines[0].startswith("Last 10 messages")
    assert lines[1] == d._OMITTED.format(n=2)
    assert lines[2:] == ["[15:02] alex: Повідомлення 81 Фото 27"]


def test_mempalace_hits_are_deduped_line_by_line():
    emitted = {}
    first = "MemPalace context:\nRelevant history (2 messages):\n[10-09 15:38] you: A\n[10-09 15:40] alex: B"
    _, fresh = d.select("history", first, emitted, now=1000, scope="1")
    emitted.update({k: 1000 for k in fresh})
    second = "MemPalace context:\nRelevant history (2 messages):\n[10-09 15:40] alex: B\n[10-10 09:00] you: C"
    text, _ = d.select("history", second, emitted, now=1001, scope="1")
    assert text.endswith("\n[10-10 09:00] you: C") and "alex: B" not in text


def test_same_line_in_another_chat_is_not_a_repeat():
    emitted = {}
    _, fresh = d.select("history", window(["[15:00] you: ок"]), emitted, now=1000, scope="chat-a")
    emitted.update({k: 1000 for k in fresh})
    assert "you: ок" in d.select("history", window(["[15:00] you: ок"]), emitted, now=1001, scope="chat-b")[0]


# ── reset ────────────────────────────────────────────────────────────────────────────────────

def test_new_session_compaction_and_rewrite_reset_the_memory(tmp_path):
    t = tmp_path / "s.jsonl"
    t.write_text('{"type":"user"}\n', encoding="utf-8")
    st = {"session": None, "offset": 0}
    assert d.transcript_reset(st, "s1", str(t)) == "new session"
    assert d.transcript_reset(st, "s1", str(t)) == ""
    with t.open("a", encoding="utf-8") as fh:
        fh.write('{"type":"assistant"}\n')
    assert d.transcript_reset(st, "s1", str(t)) == ""
    with t.open("a", encoding="utf-8") as fh:
        fh.write('{"type":"system","subtype":"compact_boundary"}\n')
    assert d.transcript_reset(st, "s1", str(t)) == "compaction"
    t.write_text("{}\n", encoding="utf-8")
    assert d.transcript_reset(st, "s1", str(t)) == "transcript rewritten"
    assert d.transcript_reset(st, "s2", str(t)) == "new session"


# ── section_text: what the slots actually get ───────────────────────────────────────────────

def test_flood_of_forwarded_messages_carries_a_fraction_of_the_old_context(state, tmp_path):
    """380 prompts in a flood: before — the full block each time, now — persona once + new lines."""
    t = tmp_path / "s.jsonl"
    t.write_text("{}\n", encoding="utf-8")
    soul = persona(("direct_playbook", "плейбук " * 300), ("prices", "ціни " * 200))
    lines, sent, full_total = [], 0, 0
    for i in range(380):
        lines = (lines + [f"[19:{i // 60:02d}] alex: Повідомлення {i} Фото {i // 3}"])[-10:]
        p = payload(tg(f"Повідомлення {i} Фото {i // 3}", mid=i), transcript=str(t))
        for section, full in (("persona", soul), ("history", window(lines))):
            got = d.section_text(section, p, lambda f=full: f)
            assert got is not None
            sent += len(got)
            full_total += len(full)
    assert sent < full_total / 15, (sent, full_total)


def test_all_slots_of_one_prompt_get_the_same_text_and_compute_runs_once(state):
    calls = []

    def compute():
        calls.append(1)
        return persona(("prices", "Ціна 7%"))

    d.section_text("persona", payload(tg("перше")), compute)   # the persona is now "given"
    calls.clear()
    results = []
    threads = [threading.Thread(target=lambda: results.append(
        d.section_text("persona", payload(tg("друге", mid=2)), compute))) for _ in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    assert len(calls) == 1
    assert results == [""] * 6


def test_compaction_in_the_transcript_brings_the_full_section_back(state, tmp_path):
    t = tmp_path / "s.jsonl"
    t.write_text("{}\n", encoding="utf-8")
    full = persona(("prices", "Ціна 7%"))
    assert d.section_text("persona", payload(tg("1"), transcript=str(t)), lambda: full) == full
    assert d.section_text("persona", payload(tg("2", mid=2), transcript=str(t)), lambda: full) == ""
    with t.open("a", encoding="utf-8") as fh:
        fh.write('{"type":"system","subtype":"compact_boundary"}\n')
    assert d.section_text("persona", payload(tg("3", mid=3), transcript=str(t)), lambda: full) == full


def test_off_switch_and_any_failure_mean_the_full_section(state, monkeypatch):
    def boom():
        raise RuntimeError("sqlite locked")
    assert d.section_text("history", payload(tg("x")), boom) is None
    monkeypatch.setattr(d, "ENABLED", False)
    assert d.section_text("persona", payload(tg("y")), lambda: "text") is None


def test_stats_show_what_was_saved(state):
    full = persona(("prices", "Ціна 7%"))
    d.section_text("persona", payload(tg("1")), lambda: full)
    d.section_text("persona", payload(tg("2", mid=2)), lambda: full)
    st = json.loads((d.STATE_DIR / "persona.json").read_text(encoding="utf-8"))
    assert st["stats"] == {"prompts": 2, "full_chars": 2 * len(full), "sent_chars": len(full)}


# ── the real hook, end to end ────────────────────────────────────────────────────────────────

def _run_slot(home, dedup_dir, prompt, index, session="s1", extra_env=None):
    env = dict(os.environ, HOME=str(home), USERPROFILE=str(home), CTX_DEDUP_DIR=str(dedup_dir),
               PYTHONIOENCODING="utf-8", PYTHONUTF8="1", **(extra_env or {}))  # boxes run a UTF-8 locale
    env.pop("MEMEPALACE_URL", None)
    stdin = json.dumps({"prompt": prompt, "session_id": session, "transcript_path": ""})
    out = subprocess.run([sys.executable, str(HOOKS / "ctx_slot.py"), "persona", str(index), "6"],
                         input=stdin.encode("utf-8"), capture_output=True, env=env, timeout=60)
    assert out.returncode == 0, out.stderr.decode("utf-8", "replace")
    data = json.loads(out.stdout.decode("utf-8"))
    return (data.get("hookSpecificOutput") or {}).get("additionalContext", "")


def test_ctx_slot_sends_the_persona_once_then_stays_quiet(tmp_path):
    home = tmp_path / "home"
    (home / "persona").mkdir(parents=True)
    (home / "persona" / "SOUL.md").write_text("# Ліра\nГоворю українською.", encoding="utf-8")
    first = _run_slot(home, tmp_path / "dd", tg("привіт"), 0)
    assert "YOUR IDENTITY" in first and "Ліра" in first
    assert _run_slot(home, tmp_path / "dd", tg("ще одне", mid=2), 0) == ""
    off = _run_slot(home, tmp_path / "dd", tg("третє", mid=3), 0, extra_env={"CTX_DEDUP": "off"})
    assert "YOUR IDENTITY" in off
