#!/usr/bin/env python3
"""Tests for brevity_guard — long chat replies are bounced, short ones pass, delivery is
never blocked outright.

The two long fixtures are synthetic but follow the shapes the hook is built to bounce:
a decorated long-read (separator rules, stacked bold headers) and an evidence dump.

Run: `python test_brevity_guard.py`; also pytest-collectable.
"""
import importlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

_RULE = "━" * 20
_FIX = {
    # >2000 chars: decorative rules, stacked bold headers, one section per thought.
    "longread": "\n\n".join(
        [f"Привіт, як обіцяв — деталі по інтеграції.", _RULE]
        + [f"**{i}. Розділ про крок {i}:**\n{_RULE}\n"
           + "Тут довгий опис кроку з усіма подробицями, які нікому не потрібні у чаті. " * 5
           for i in range(1, 6)]),
    # ~650 chars: field:value evidence lines.
    "evidence": "Перевірив задачу через API:\n\n" + "\n".join(
        f"- **{k}:** значення поля {k} перевірено двічі і збігається з тим, що очікувалось у задачі"
        for k in ("updatedAt", "completedAt", "Description", "Status", "Assignee", "Priority")),
}


def _fresh(**env):
    """Re-import the module with a private state file, log and thresholds."""
    tmp = tempfile.mkdtemp()
    os.environ["AGENT_DIR"] = tmp
    os.environ.pop("BREVITY_LOG", None)
    for k, v in env.items():
        os.environ[k] = str(v)
    import brevity_guard
    importlib.reload(brevity_guard)
    return brevity_guard


def _log(bg):
    try:
        return Path(bg.LOG_FILE).read_text("utf-8")
    except Exception:
        return ""


# >2000 chars: decorative rules, stacked bold headers, one section per thought.
LONGREAD = _FIX["longread"]

# ~650 chars: the evidence dump that "VERIFY BEFORE REPORTING" produces when it wins
# over the brevity rule.
EVIDENCE_DUMP = _FIX["evidence"]

SHORT = "Дякую, передав колезі — розклав по 4 пунктах. Нагадав дати зворотний відгук."


def _run(bg, text, chat_id="123", **extra):
    """Drive main() the way Claude Code does and return the parsed hook response."""
    payload = json.dumps({
        "tool_name": "mcp__plugin_telegram_telegram__reply",
        "tool_input": {"chat_id": chat_id, "text": text, **extra},
    })
    old_in, old_out = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(payload), io.StringIO()
    try:
        try:
            bg.main()
        except SystemExit:
            pass
        return json.loads(sys.stdout.getvalue() or "{}")
    finally:
        sys.stdin, sys.stdout = old_in, old_out


def _denied(resp):
    return (resp.get("hookSpecificOutput") or {}).get("permissionDecision") == "deny"


def test_short_reply_passes():
    bg = _fresh()
    assert not _denied(_run(bg, SHORT))


def test_the_real_longread_is_bounced():
    bg = _fresh()
    resp = _run(bg, LONGREAD)
    assert _denied(resp)
    reason = resp["hookSpecificOutput"]["permissionDecisionReason"]
    assert "decorative separator" in reason
    assert "bold section headers" in reason


def test_bounce_keeps_the_message_order():
    """A later message must not overtake the bounced one while it is being rewritten."""
    bg = _fresh()
    reason = _run(bg, "х" * 700)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "Re-send THIS message before any other `reply`" in reason


def test_evidence_dump_is_named():
    bg = _fresh()
    reason = _run(bg, EVIDENCE_DUMP)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "evidence lines" in reason


def test_soft_band_gets_exactly_one_bounce():
    """500-900 chars: one chance to compress, then it ships whatever it is."""
    bg = _fresh()
    mid = "х" * 700
    assert _denied(_run(bg, mid))
    assert not _denied(_run(bg, mid))


def test_hard_band_gets_two_then_ships():
    """Over the hard ceiling the guard costs rewrite passes, never the answer."""
    bg = _fresh()
    assert _denied(_run(bg, LONGREAD))
    assert _denied(_run(bg, LONGREAD))
    assert not _denied(_run(bg, LONGREAD))


def test_budget_is_per_chat():
    bg = _fresh()
    assert _denied(_run(bg, LONGREAD, chat_id="111"))
    assert _denied(_run(bg, LONGREAD, chat_id="222"))


def test_code_block_is_not_water():
    """A pasted command is content the reader asked for — it must not spend the budget."""
    bg = _fresh()
    assert not _denied(_run(bg, "Запусти ось це:\n\n```\n" + "x" * 2000 + "\n```\n"))


def test_exempt_chat_is_never_gated():
    bg = _fresh(BREVITY_EXEMPT_CHATS="999")
    assert not _denied(_run(bg, LONGREAD, chat_id="999"))


def test_file_only_reply_passes():
    bg = _fresh()
    assert not _denied(_run(bg, ""))


def test_other_tools_pass():
    bg = _fresh()
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "x" * 5000}})
    old_in, old_out = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO(payload), io.StringIO()
    try:
        try:
            bg.main()
        except SystemExit:
            pass
        assert not _denied(json.loads(sys.stdout.getvalue() or "{}"))
    finally:
        sys.stdin, sys.stdout = old_in, old_out


def test_malformed_input_fails_open():
    bg = _fresh()
    old_in, old_out = sys.stdin, sys.stdout
    sys.stdin, sys.stdout = io.StringIO("not json"), io.StringIO()
    try:
        try:
            bg.main()
        except SystemExit:
            pass
        assert not _denied(json.loads(sys.stdout.getvalue() or "{}"))
    finally:
        sys.stdin, sys.stdout = old_in, old_out


def test_log_records_the_bounce_and_the_shorter_resend():
    """The log is the pilot's evidence: it must show the bounce AND what came back."""
    bg = _fresh()
    _run(bg, LONGREAD)
    _run(bg, SHORT)
    lines = _log(bg).strip().splitlines()
    assert len(lines) == 2, lines
    assert "BOUNCE-1/2" in lines[0] and f"len={len(LONGREAD)}" in lines[0]
    assert "decorative separator line(s)" in lines[0]
    assert "SENT-after-1-bounce" in lines[1] and "len=%d" % len(SHORT) in lines[1]


def test_log_records_giving_up():
    bg = _fresh()
    for _ in range(3):
        _run(bg, LONGREAD)
    assert "SENT-over-ceiling" in _log(bg)


def test_short_reply_writes_no_log_noise():
    bg = _fresh()
    _run(bg, SHORT)
    assert _log(bg) == ""


# A Google sign-in link is ~900 chars on its own: counted as prose it would bounce, the agent's
# workarounds would lose it, and the user would get a link in a ``` block they cannot tap.
SIGN_IN = ("https://accounts.google.com/o/oauth2/auth?access_type=offline&client_id=1-x.apps.googleusercontent.com"
           "&scope=" + "https%3A%2F%2Fwww.googleapis.com%2Fauth%2Fexample+" * 16 + "&state=abc")


def _reason(resp):
    return resp["hookSpecificOutput"]["permissionDecisionReason"]


def _button_recipe(reason):
    # The recipe's «(<url>)» placeholder must not be copied with its brackets: Telegram drops such a
    # link as invalid and the button text arrives as plain words.
    return "reply_markup" in reason and '"url"' in reason and "<url>" not in reason.lower()


def test_the_link_on_a_button_passes():
    bg = _fresh()
    assert len(SIGN_IN) > 900
    markup = {"inline_keyboard": [[{"text": "Підключити Google", "url": SIGN_IN}]]}
    assert not _denied(_run(bg, "Натисни кнопку нижче, увійди в Google і дозволь доступ.", reply_markup=markup))


def test_a_long_link_under_short_text_is_bounced_to_a_button():
    for text in ("[Підключити Google](" + SIGN_IN + ")", "[Підключити Google](<" + SIGN_IN + ">)"):
        bg = _fresh()
        resp = _run(bg, text)
        assert _denied(resp), text[:40]
        assert _button_recipe(_reason(resp))


def test_a_short_link_under_text_passes():
    bg = _fresh()
    assert not _denied(_run(bg, "Готово: [таблиця](https://docs.google.com/spreadsheets/d/abc123/edit)"))


def test_a_long_bare_link_is_bounced_once_with_the_recipe_not_for_length():
    bg = _fresh()
    resp = _run(bg, "Вибач, що довго! Ось посилання для підключення Google:\n" + SIGN_IN)
    assert _denied(resp)
    assert _button_recipe(_reason(resp))
    assert "-char ceiling" not in _reason(resp)
    assert not _denied(_run(bg, "Вибач, що довго! Ось посилання для підключення Google:\n" + SIGN_IN))


def test_a_link_in_code_is_bounced_however_short():
    for text in ("Скопіюй і відкрий:\n```\n" + SIGN_IN + "\n```", "Таблиця: `https://docs.google.com/x`"):
        bg = _fresh()
        resp = _run(bg, text)
        assert _denied(resp), text
        assert _button_recipe(_reason(resp))


def test_a_short_bare_link_passes():
    bg = _fresh()
    assert not _denied(_run(bg, "Таблиця тут: https://docs.google.com/spreadsheets/d/abc123/edit"))


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print("ok   %s" % name)
            except AssertionError as e:
                fails += 1
                print("FAIL %s  %s" % (name, e))
    print("\n%s" % ("all passed" if not fails else "%d failed" % fails))
    sys.exit(1 if fails else 0)
