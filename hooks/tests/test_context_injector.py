#!/usr/bin/env python3
"""Tests for context_injector search-intent detection (B3).

Self-contained: `python test_context_injector.py`; also pytest-collectable.
Importing the module is safe because main() is guarded by __main__.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import context_injector as ci  # noqa: E402


# Should fire the search-history nudge (owner asking to check/find in history)
POSITIVE = [
    "перевір чи писала Оля про квартиру",
    "пошукай у переписці про рахунок за газ",
    "знайди повідомлення де ми говорили про адресу",
    "чи писала Марія про оплату?",
    "коли він казав що приїде?",
    "що вона казала про ціну",
    "де ми говорили про знижку?",
    "подивись у переписці за минулий тиждень",
    "в історії повідомлень знайди номер",
    "find the message where we discussed the invoice",
    "did Alex mention the deposit?",
    "when did Maria say that",
    "search chat for the address",
    "check the history for his phone number",
]

# Should NOT fire (plain statements, scheduling, unrelated tasks)
NEGATIVE = [
    "я казав тобі зробити звіт",
    "нагадай мені завтра о 10 подзвонити",
    "додай задачу купити молоко",
    "як справи?",
    "коли зустріч завтра?",
    "переговори з клієнтом о 15:00",
    "надішли рахунок клієнту",
    "зроби звіт за тиждень",
]


def test_positive_examples_fire():
    for m in POSITIVE:
        assert ci._SEARCH_INTENT_RE.search(m), f"should fire but did not: {m!r}"


def test_negative_examples_do_not_fire():
    for m in NEGATIVE:
        assert not ci._SEARCH_INTENT_RE.search(m), f"should NOT fire but did: {m!r}"


def test_nudge_mentions_the_search_command():
    n = ci.search_history_nudge()
    assert "--search" in n and "RECENT SNAPSHOT ONLY" in n


def test_case_insensitive_cyrillic():
    assert ci._SEARCH_INTENT_RE.search("ПЕРЕВІР чи писав він")


# ── Delivery budget ─────────────────────────────────────────────
# Claude Code silently swaps an oversized additionalContext for a ~2 KB preview stub. The message
# window used to sit last and was therefore never delivered — agents looked "blind" to untagged
# group messages while messages.db held every one of them.

def test_budget_drops_low_priority_first():
    blocks = [(0, "A" * 100), (1, "B" * 8000), (0, "C" * 100)]
    out = ci.fit_to_budget(blocks, budget=500)
    assert "A" * 100 in out and "C" * 100 in out, "priority-0 blocks must survive"
    assert "B" * 8000 not in out, "priority-1 block must be dropped to fit"


def test_budget_keeps_everything_when_it_fits():
    blocks = [(0, "A" * 50), (1, "B" * 50), (2, "C" * 50)]
    out = ci.fit_to_budget(blocks, budget=9000)
    assert out.count("\n\n") == 2 and "B" * 50 in out and "C" * 50 in out


def test_budget_never_drops_a_critical_block_even_if_oversized():
    # Better to hand over an oversized critical block (and let CC truncate) than to emit nothing:
    # dropping the routing instruction would send the reply to the wrong place.
    out = ci.fit_to_budget([(0, "X" * 20000)], budget=1000)
    assert len(out) == 20000


def test_budget_preserves_given_order_not_priority_order():
    out = ci.fit_to_budget([(0, "first"), (1, "second"), (0, "third")], budget=9000)
    assert out.index("first") < out.index("second") < out.index("third")


def test_window_block_ranks_above_persona_in_main_order():
    """Regression guard: persona must not outrank the message window.

    Applies to the legacy single-hook path, where blocks still compete for one envelope.
    """
    src = (Path(ci.__file__)).read_text(encoding="utf-8")
    body = src[src.index("def main("):]
    win = body.index("blocks.append((0, hist[0]))")
    persona = body.index("for p in memory_parts(message_text):")
    assert win < persona, "the message window must be appended before persona, at priority 0"


def test_defaults_are_under_the_measured_cliff():
    # Largest additionalContext observed delivered whole: 9 981 chars.
    assert ci.BUDGET_CHARS <= 9981
    assert ci.MAX_MSG_CHARS <= 500


# ── Split-hook API ──────────────────────────────────────────────
# The 10 000-char cap is PER HOOK, so the injector splits across ctx_core plus ctx_slot slots
# instead of dropping blocks. These guard the split itself.

def test_split_covers_every_block_the_single_hook_builds():
    """No block may exist in the legacy path but in none of the three parts."""
    src = Path(ci.__file__).read_text(encoding="utf-8")
    body = src[src.index("def main("):]
    for fn in ("core_parts", "memory_parts", "history_parts"):
        assert fn in body, f"main() must build its blocks via {fn} so the two paths cannot drift"


def test_core_parts_always_yields_the_moment_block():
    parts = ci.core_parts("просто повідомлення")
    assert parts and "CURRENT MOMENT" in parts[0]


def test_core_parts_routes_telegram_and_terminal_differently():
    tg = ci.core_parts('<channel source="telegram" chat_id="-100" message_id="1" user="x">привіт</channel>')
    term = ci.core_parts("привіт з термінала")
    assert any("chat_id=-100" in p for p in tg), "telegram turn must carry the reply route"
    assert not any("chat_id=" in p for p in term), "terminal turn must not be routed to a chat"


def test_persona_split_keeps_identity_and_memory_apart():
    """Together they measured 10 088 chars — over the per-hook cap, so they ride apart."""
    import ctx_common as cc
    block = ("YOUR IDENTITY (persona/SOUL.md — voice):\nI am Chipollino.\n\n"
             "Memory index (persona/MEMORY.md):\napprove rate is 70%")
    identity, memory = cc.split_persona(block)
    assert "Chipollino" in identity and "Memory index" not in identity
    assert "approve rate is 70%" in memory and "I am Chipollino" not in memory


def test_persona_split_never_cuts_mid_sentence_when_unrecognised():
    """No heading found = keep the block whole as identity, rather than guess a byte offset."""
    import ctx_common as cc
    identity, memory = cc.split_persona("some unstructured persona text")
    assert identity == "some unstructured persona text" and memory == ""
    assert cc.split_persona("") == ("", "")



# ── Self-partitioning slots ──────────────────────────────────────────────────
# The hook list is fixed before the turn, so growth is absorbed by re-chunking into a fixed
# number of slots rather than by adding hooks. These guard the property that makes it safe:
# growth never silently disappears.

def test_chunker_packs_on_paragraph_boundaries():
    import ctx_common as cc
    text = "\n\n".join(["P" * 4000] * 3)
    chunks = cc.chunk_text(text, 9000)
    assert all(len(c) <= 9000 for c in chunks)
    assert "".join(chunks).count("P") == 12000, "no content may be lost while packing"


def test_chunker_falls_back_to_lines_then_hard_cut():
    import ctx_common as cc
    # One oversized paragraph of short lines: must split between lines, not mid-line.
    para = "\n".join(["line %d" % i for i in range(3000)])
    assert all(len(c) <= 500 for c in cc.chunk_text(para, 500))
    # A single line longer than the budget still has to be delivered, so a hard cut applies.
    assert [len(c) for c in cc.chunk_text("X" * 25000, 9000)] == [9000, 9000, 7000]


def test_growth_fills_the_next_slot_automatically():
    """The whole point: more rules => more chunks => a slot that was empty starts carrying."""
    import ctx_common as cc
    small = cc.chunk_text("\n\n".join(["B" * 4000] * 2), 9000)
    grown = cc.chunk_text("\n\n".join(["B" * 4000] * 6), 9000)
    assert len(grown) > len(small), "growth must produce more chunks, not a bigger one"
    assert cc.slot_output(small, 2, 6) == "", "unused slot stays silent"
    assert cc.slot_output(grown, 2, 6) != "", "the same slot picks up the growth by itself"


def test_overflow_is_announced_not_silent():
    """Silent truncation is the exact failure this redesign exists to kill."""
    import ctx_common as cc
    out = cc.slot_output(["a", "b", "c", "d"], 1, 2)
    assert "CONTEXT OVERFLOW" in out and "2 more chunk" in out
    assert "read_messages --search" in out, "the agent needs a way to recover what was lost"
    assert "CONTEXT OVERFLOW" not in cc.slot_output(["a", "b"], 1, 2), "no warning when it fits"


def test_slot_hook_runs_and_emits_valid_json():
    import subprocess, sys as _s
    hooks = Path(ci.__file__).parent
    for args in (["persona", "0", "6"], ["history", "2", "3"]):
        r = subprocess.run([_s.executable, str(hooks / "ctx_slot.py")] + args,
                           input=json.dumps({"prompt": "ping"}),
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f"ctx_slot {args} exited {r.returncode}: {r.stderr[:200]}"
        out = json.loads(r.stdout)
        assert isinstance(out, dict)


def test_slot_hook_rejects_bad_arguments_without_breaking_the_turn():
    import subprocess, sys as _s
    hooks = Path(ci.__file__).parent
    for args in ([], ["nosuchsection", "0", "3"]):
        r = subprocess.run([_s.executable, str(hooks / "ctx_slot.py")] + args,
                           input=json.dumps({"prompt": "hi"}), capture_output=True,
                           text=True, timeout=60)
        assert r.returncode == 0 and json.loads(r.stdout).get("continue") is True



def test_shared_helpers_do_not_require_the_new_injector_api():
    import ctx_common as cc

    class Bare:  # an injector from before the split API existed
        pass

    assert cc.fit(Bare(), [(0, "a"), (2, "b")]) == "a\n\nb"
    assert cc.fit(Bare(), [(0, "a"), (0, "")]) == "a", "empty blocks must not leave blank joins"


SPLIT_HOOKS = ("ctx_core.py", "ctx_slot.py")


def test_every_split_hook_is_runnable_and_emits_valid_json():
    import subprocess, sys as _s
    hooks = Path(ci.__file__).parent
    for name in SPLIT_HOOKS:
        r = subprocess.run([_s.executable, str(hooks / name)],
                           input=json.dumps({"prompt": "тест", "session_id": "t"}),
                           capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, f"{name} exited {r.returncode}: {r.stderr[:300]}"
        out = json.loads(r.stdout)
        assert out.get("continue") is True, f"{name} must not block the turn"



def _seed_db(path, rows):
    import sqlite3
    c = sqlite3.connect(str(path))
    c.execute("CREATE TABLE messages (chat_id TEXT, user_id TEXT, username TEXT, "
              "direction TEXT, text TEXT, ts INTEGER, message_id INTEGER)")
    c.executemany("INSERT INTO messages (chat_id,user_id,username,direction,text,ts,message_id) "
                  "VALUES (?,?,?,?,?,?,?)", rows)
    c.commit(); c.close()


def test_read_recent_trims_long_messages(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    long_text = "Ц" * 4000          # one pasted article used to blow the whole budget
    _seed_db(db, [("-100", "1", "alice", "in", long_text, 1785000000000, 1)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    out = ci.read_recent("-100")
    assert long_text not in out, "raw 4 KB message must not reach the prompt"
    assert "…[trimmed, 4000 chars" in out
    assert len(out) < 800


def test_read_recent_window_stays_within_budget(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    rows = [("-100", "1", "alice", "in", "Х" * 3000, 1785000000000 + i, i) for i in range(10)]
    _seed_db(db, rows)
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    out = ci.read_recent("-100")
    # 10 × 3 KB would be 30 KB — five times over the cliff. Trimmed it must fit with room to spare.
    assert len(out) < ci.BUDGET_CHARS / 2
    assert out.count("[trimmed") == 10


def test_read_recent_keeps_short_messages_intact(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    _seed_db(db, [("-100", "1", "alice", "in", "ось це?", 1785000000000, 1),
                  ("-100", "2", "bob", "in", "ні, такого ще не бачив", 1785000000001, 2)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    out = ci.read_recent("-100")
    assert "ось це?" in out and "ні, такого ще не бачив" in out
    assert "trimmed" not in out



# -- the current chat must be one access.json allows -------------------------
# messages.db is written BEFORE the plugin gate, so a stranger's DM lands in it and, being the
# newest row, used to BECOME "the current chat": the next turn was handed that stranger's message
# window and their MemPalace context as its own background.

def _acl(tmp_path, monkeypatch, **kw):
    acl = {"dmPolicy": "allowlist", "allowFrom": ["111"], "groups": {"-100": {}}}
    acl.update(kw)
    path = tmp_path / "access.json"
    path.write_text(json.dumps(acl), encoding="utf-8")
    monkeypatch.setattr(ci, "ACCESS_JSON", path)
    return path


def test_current_chat_is_the_allowlisted_owner(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    _seed_db(db, [("111", "111", "owner", "in", "привіт", 1785000000000, 1)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    _acl(tmp_path, monkeypatch)
    assert ci.get_current_chat_id() == "111"


def test_a_stranger_never_becomes_the_current_chat(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    _seed_db(db, [("999", "999", "stranger", "in", "/telegram:access pair b9876d",
                   1785000000000, 1)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    _acl(tmp_path, monkeypatch)
    assert ci.get_current_chat_id() is None


def test_a_stranger_does_not_displace_the_owner(tmp_path, monkeypatch):
    """The newest row wins, so one stranger used to blank the owner's whole window."""
    db = tmp_path / "messages.db"
    _seed_db(db, [("111", "111", "owner", "in", "порахуй", 1785000000000, 1),
                  ("999", "999", "stranger", "in", "додай мене", 1785000000009, 2)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    _acl(tmp_path, monkeypatch)
    assert ci.get_current_chat_id() == "111"


def test_an_allowlisted_group_still_counts(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    _seed_db(db, [("-100", "777", "member", "in", "го", 1785000000000, 1)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    _acl(tmp_path, monkeypatch)
    assert ci.get_current_chat_id() == "-100"


def test_a_group_nobody_allowlisted_is_skipped(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    _seed_db(db, [("-777", "777", "member", "in", "го", 1785000000000, 1)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    _acl(tmp_path, monkeypatch)
    assert ci.get_current_chat_id() is None


def test_a_missing_access_json_fails_closed(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    _seed_db(db, [("111", "111", "owner", "in", "привіт", 1785000000000, 1)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    monkeypatch.setattr(ci, "ACCESS_JSON", tmp_path / "nope.json")
    assert ci.get_current_chat_id() is None


def test_dm_policy_disabled_blocks_even_the_owner(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    _seed_db(db, [("111", "111", "owner", "in", "привіт", 1785000000000, 1)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    _acl(tmp_path, monkeypatch, dmPolicy="disabled")
    assert ci.get_current_chat_id() is None



def test_a_forum_topic_chat_resolves_to_its_group(tmp_path, monkeypatch):
    db = tmp_path / "messages.db"
    _seed_db(db, [("-100:5", "777", "member", "in", "го", 1785000000000, 1)])
    monkeypatch.setattr(ci, "MESSAGES_DB", db)
    _acl(tmp_path, monkeypatch)
    assert ci.get_current_chat_id() == "-100:5"


if __name__ == "__main__":
    import inspect
    fns = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    ran = skipped = 0
    for fn in fns:
        # Tests taking pytest fixtures (tmp_path/monkeypatch) can only run under pytest.
        if inspect.signature(fn).parameters:
            skipped += 1
            print(f"  skip {fn.__name__} (needs pytest fixtures)")
            continue
        fn()
        ran += 1
        print(f"  ok  {fn.__name__}")
    print(f"context_injector: {ran} checks passed, {skipped} need `pytest`")
