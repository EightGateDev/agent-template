#!/usr/bin/env python3
"""Tests for reply_guard delivery accounting.

Self-contained: `python test_reply_guard.py`; also pytest-collectable.
Importing the module is safe because main() is guarded by __main__.
"""
import io
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import reply_guard as rg  # noqa: E402


REPLY_TOOL = "mcp__plugin_telegram_telegram__reply"


def _assistant(*blocks):
    return ({"message": {"role": "assistant", "content": list(blocks)}}, "")


def _results(*blocks):
    # tool_result blocks arrive on a `user` entry, not an assistant one
    return ({"message": {"role": "user", "content": list(blocks)}}, "")


def _call(tool_id, name=REPLY_TOOL):
    return {"type": "tool_use", "id": tool_id, "name": name, "input": {}}


def _result(tool_id, is_error):
    block = {"type": "tool_result", "tool_use_id": tool_id}
    if is_error:
        block["is_error"] = True
    return block


def test_successful_reply_is_not_errored():
    entries = [_assistant(_call("t1")), _results(_result("t1", is_error=False))]
    assert rg._errored_deliveries(entries, {"t1"}) == set()


def test_failed_reply_is_errored():
    entries = [_assistant(_call("t1")), _results(_result("t1", is_error=True))]
    assert rg._errored_deliveries(entries, {"t1"}) == {"t1"}


def test_missing_result_stays_fail_open():
    """No result at all must NOT count as an error — the caller stays permissive."""
    entries = [_assistant(_call("t1"))]
    assert rg._errored_deliveries(entries, {"t1"}) == set()


def test_retry_after_failure_counts_as_delivered():
    """First call errors, second lands: delivery_ids - errored is non-empty => answered."""
    entries = [
        _assistant(_call("t1")),
        _results(_result("t1", is_error=True)),
        _assistant(_call("t2")),
        _results(_result("t2", is_error=False)),
    ]
    delivery_ids = {"t1", "t2"}
    assert delivery_ids - rg._errored_deliveries(entries, delivery_ids) == {"t2"}


def test_all_attempts_failed_leaves_nothing_delivered():
    entries = [
        _assistant(_call("t1")),
        _results(_result("t1", is_error=True)),
        _assistant(_call("t2")),
        _results(_result("t2", is_error=True)),
    ]
    delivery_ids = {"t1", "t2"}
    assert delivery_ids - rg._errored_deliveries(entries, delivery_ids) == set()


def test_unrelated_error_is_ignored():
    """An error from some other tool must not revoke the reply."""
    entries = [
        _assistant(_call("t1")),
        _results(_result("t1", is_error=False), _result("other", is_error=True)),
    ]
    assert rg._errored_deliveries(entries, {"t1"}) == set()


def test_empty_delivery_set_short_circuits():
    entries = [_results(_result("t1", is_error=True))]
    assert rg._errored_deliveries(entries, set()) == set()


def test_voice_reply_counts_as_a_delivery_attempt():
    """tg_voice_output goes out via Bash, so it must be collected as a delivery id."""
    voice = {
        "type": "tool_use",
        "id": "v1",
        "name": "Bash",
        "input": {"command": "~/skills/tg_voice_output/handler.py --chat 1 --text hi"},
    }
    entries = [_assistant(voice), _results(_result("v1", is_error=False))]
    assert rg._errored_deliveries(entries, {"v1"}) == set()


def _run_guard(tmp_path, monkeypatch, entries, *, stop_hook_active=True):
    transcript = tmp_path / "turn.jsonl"
    transcript.write_text("\n".join(json.dumps(entry, ensure_ascii=False) for entry in entries), encoding="utf-8")
    monkeypatch.setattr(rg, "_STATE_FILE", str(tmp_path / "reply_guard_state.json"))
    monkeypatch.setattr(
        sys,
        "stdin",
        io.StringIO(json.dumps({"transcript_path": str(transcript), "stop_hook_active": stop_hook_active})),
    )
    stdout = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout)
    rg.main()
    return json.loads(stdout.getvalue())


def test_private_dm_answer_without_reply_is_blocked_even_after_soft_nudge(tmp_path, monkeypatch):
    """Regression: agent 22 wrote an Instagram answer only in terminal and the DM got nothing."""
    entries = [
        {"message": {"role": "user", "content": '<channel source="telegram" chat_id="777" message_id="10" user="vika">чи матимеш доступ до директу?</channel>'}},
        {"message": {"role": "assistant", "content": [{"type": "text", "text": "Так, після підключення Instagram я матиму доступ до Direct і зможу розбирати вхідні повідомлення та готувати відповіді."}]}},
    ]

    result = _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=True)

    assert result["decision"] == "block"
    assert "chat_id=777" in result["reason"]


def test_short_progress_text_does_not_force_a_private_dm_reply(tmp_path, monkeypatch):
    entries = [
        {"message": {"role": "user", "content": '<channel source="telegram" chat_id="777" message_id="10" user="vika">перевір</channel>'}},
        {"message": {"role": "assistant", "content": [{"type": "text", "text": "Перевіряю"}]}},
    ]

    assert _run_guard(tmp_path, monkeypatch, entries) == {}


IG_DM = ('<channel source="plugin:instagram-dm:instagram-dm" kind="dm" chat_id="1234567890123456" '
         'user_id="1234567890123456" user="client" ts="2026-01-01T09:00:00.000Z" message_id="aWdf">'
         'Скільки коштує картина 40х50?</channel>')


def _turn(user_content, answer):
    return [{"message": {"role": "user", "content": user_content}},
            {"message": {"role": "assistant", "content": [{"type": "text", "text": answer}]}}]


def test_an_instagram_direct_message_is_not_a_telegram_one(tmp_path, monkeypatch):
    """Every Direct message ended in STOP-GUARD (PRIVATE DM) demanding a Telegram reply to
    the customer's IGSID — while the owner had said not to answer in Direct at all."""
    entries = _turn(IG_DM, "Клієнтка питає ціну 40х50 у Direct. Відповіді там власник ще не вмикав, тож не "
                           "відповідаю — лише фіксую питання.")
    assert _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=False) == {}
    assert _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=True) == {}


def test_a_direct_event_after_a_telegram_turn_is_judged_on_its_own(tmp_path, monkeypatch):
    entries = (_turn('<channel source="plugin:telegram:telegram" chat_id="123456789" message_id="5" '
                     'user="alex">як справи?</channel>', "Працюю над звітом.")
               + _turn(IG_DM, "Це клієнт у Direct, відповіді там вимкнені — нічого не надсилаю, лише бачу "
                              "питання про ціну."))
    assert _run_guard(tmp_path, monkeypatch, entries) == {}


def test_the_telegram_plugin_source_and_a_tag_without_source_are_still_guarded(tmp_path, monkeypatch):
    answer = "Звіт за сьогодні: 12 замовлень на 14 300 грн, реклама 2 100 грн, ціна продажу 175 грн."
    for tag in ('<channel source="plugin:telegram:telegram" chat_id="123456789" message_id="5" user="d">звіт</channel>',
                '<channel chat_id="123456789" message_id="5" user="d">звіт</channel>'):
        result = _run_guard(tmp_path, monkeypatch, _turn(tag, answer))
        assert result["decision"] == "block" and "chat_id=123456789" in result["reason"]


CLIENT_MSG = '<channel source="plugin:telegram:telegram" chat_id="222222222" message_id="23" user="n">Поки що хотіла тільки поцікавитись чи зможеш</channel>'
SUMMARY = ("Відповіла Наталі: без поспіху, коли знадобиться запис до лікаря, їй достатньо написати, до якого саме, і я "
           "займуся. Нічого не замовляла й не планувала. Повернула розмову до податків ФОП 2 групи: спитала, які "
           "найближчі терміни вона знає, чи розкладемо їх разом. Чекаю відповіді.")


def _reply(tool_id, text, chat_id="222222222"):
    return {"type": "tool_use", "id": tool_id, "name": REPLY_TOOL, "input": {"chat_id": chat_id, "text": text}}


def test_a_short_final_reply_then_a_summary_in_the_terminal_is_answered(tmp_path, monkeypatch):
    """The reply went out (`sent (id: 24)`), the terminal summary after it was longer,
    and the guard twice demanded a re-send — the model then wrote «Якщо попередні повідомлення раптом не дійшли…»."""
    entries = [
        {"message": {"role": "user", "content": CLIENT_MSG}},
        _assistant(_reply("r1", "Зрозуміла, без поспіху 🙂 Коли знадобиться, просто напиши, до якого лікаря, і я займуся."))[0],
        _results(_result("r1", is_error=False))[0],
        _assistant({"type": "text", "text": SUMMARY})[0],
    ]
    assert _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=False) == {}
    assert _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=True) == {}


def test_an_ack_then_work_then_the_answer_left_in_the_terminal_is_still_blocked(tmp_path, monkeypatch):
    """«Гляну» went out first; the real answer came after the work and stayed in the terminal."""
    entries = [
        {"message": {"role": "user", "content": CLIENT_MSG}},
        _assistant(_reply("r1", "Гляну"))[0],
        _results(_result("r1", is_error=False))[0],
        _assistant({"type": "tool_use", "id": "b1", "name": "Bash", "input": {"command": "gog calendar events"}})[0],
        _results(_result("b1", is_error=False))[0],
        _assistant({"type": "text", "text": SUMMARY})[0],
    ]
    result = _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=True)
    assert result["decision"] == "block" and "chat_id=222222222" in result["reason"]


def test_an_ack_as_the_last_call_does_not_mask_the_answer_left_in_the_terminal(tmp_path, monkeypatch):
    for i, ack in enumerate(("Гляну", "Секунду)", "Ок, роблю", "Слухаю голосове", "Дивлюся")):
        (tmp_path / str(i)).mkdir()
        entries = [
            {"message": {"role": "user", "content": CLIENT_MSG}},
            _assistant(_reply("r1", ack))[0],
            _results(_result("r1", is_error=False))[0],
            _assistant({"type": "text", "text": SUMMARY})[0],
        ]
        result = _run_guard(tmp_path / str(i), monkeypatch, entries, stop_hook_active=True)
        assert result.get("decision") == "block", ack


OWNER_MSG = '<channel source="plugin:telegram:telegram" chat_id="333333333" message_id="301" user="n">Повтори звонок прям сейчас</channel>'
REMINDER = ('<pasted_content id="deec"> СИСТЕМА-НАГАДУВАННЯ: настав час задачі #21 «Проверить результат второго звонка». '
            '--- ОПИС ЗАДАЧІ --- перевір статус дзвінка --- кінець опису --- Це системний тригер без channel-тегу. '
            'Достав через Telegram reply-тул з chat_id=333333333 — саме туди, і нікуди більше. Після доставки виконай '
            'python3 skills/vikunja/reminder_receipt.py --event k --message-id <ID>.')
REPORT = ("Другий дзвінок Олі вдався, і про це я написала Максу (повідомлення 318, доставку підтверджено). Оля "
          "відповіла, що прокинулась, розмова тривала 26 секунд. Квитанцію нагадування підтверджено, задачу #21 "
          "закрито, наступних дзвінків на сьогодні не заплановано, нічого більше не роблю.")


def _owner_turn_answered():
    return [
        {"message": {"role": "user", "content": OWNER_MSG}},
        _assistant(_reply("a1", "Набрала Олю ещё раз, скоро напишу результат", chat_id="333333333"))[0],
        _results(_result("a1", is_error=False))[0],
    ]


def test_a_reminder_delivered_then_receipted_is_not_judged_by_the_owners_older_message(tmp_path, monkeypatch):
    """The result went out (`sent (id: 318)`), then reminder_receipt ran, and the
    guard — measuring against the owner's earlier message — twice demanded a duplicate."""
    entries = _owner_turn_answered() + [
        {"message": {"role": "user", "content": REMINDER}},
        _assistant(_reply("r1", "Получилось: Оля взяла трубку и сказала, что проснулась.", chat_id="333333333"))[0],
        _results(_result("r1", is_error=False))[0],
        _assistant({"type": "tool_use", "id": "b1", "name": "Bash",
                    "input": {"command": "python3 skills/vikunja/reminder_receipt.py --event k --message-id 318"}})[0],
        _results(_result("b1", is_error=False))[0],
        _assistant({"type": "text", "text": REPORT})[0],
    ]
    assert _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=False) == {}
    assert _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=True) == {}


def test_nightly_reflection_is_internal_work(tmp_path, monkeypatch):
    """«власнику НІЧОГО не писати», and the guard demanded a reply anyway."""
    entries = _owner_turn_answered() + [
        {"message": {"role": "user", "content":
            "СИСТЕМА-РЕФЛЕКСІЯ: нічна консолідація памʼяті — ВНУТРІШНЯ робота, власнику НІЧОГО не писати."}},
        _assistant({"type": "tool_use", "id": "b1", "name": "Bash",
                    "input": {"command": "python3 skills/proactive/pulse.py log 'reflection: open_loops'"}})[0],
        _results(_result("b1", is_error=False))[0],
        _assistant({"type": "text", "text":
        "Нічну рефлексію зробила, Максу нічого не писала. open_loops: лишила три живі нитки — код теми 2 ще не "
        "прийшов, дзвінок Каті перенесли на п'ятницю, Оля просила будити о 11:38. goals оновила, motivation_profile "
        "без змін, у MEMORY.md занотувала, що дзвінки — російською."})[0],
    ]
    assert _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=False) == {}
    assert _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=True) == {}


def test_a_silent_pulse_or_task_may_end_in_the_terminal(tmp_path, monkeypatch):
    entries = _turn("СИСТЕМА-ПУЛЬС: твій момент вирішити, чи написати власнику першим (chat_id=333333333). "
                    "Дефолт — МОВЧАТИ.", "Вирішила мовчати: власник щойно отримав результат дзвінка, нового приводу немає.")
    assert _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=False) == {}


def test_a_worker_turn_with_a_tool_call_printed_as_text_is_still_forced(tmp_path, monkeypatch):
    entries = _owner_turn_answered() + _turn(
        REMINDER, '<invoke name="mcp__plugin_telegram_telegram__reply"><parameter name="chat_id">333333333</parameter>')
    result = _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=True)
    assert result["decision"] == "block" and "chat_id=333333333" in result["reason"]


def test_a_catchup_answer_left_in_the_terminal_is_still_blocked(tmp_path, monkeypatch):
    """[PLATFORM-CATCHUP] exists to get a reply out — it keeps the full check, against the chat it names."""
    entries = _owner_turn_answered() + _turn(
        "[PLATFORM-CATCHUP] VERIFIED local recovery: Telegram accepted this private message has no outbound answer. "
        "chat_id=333333333; user=n; message=«а що там з Олею?». Answer its substance now through the Telegram "
        "`reply` tool with that chat_id.",
        "Оля прокинулась: взяла трубку з другої спроби і сказала, що вже встала, розмова була 26 секунд.")
    result = _run_guard(tmp_path, monkeypatch, entries, stop_hook_active=True)
    assert result["decision"] == "block" and "chat_id=333333333" in result["reason"]


def test_the_private_dm_cap_holds_while_the_transcript_grows_past_the_tail(tmp_path, monkeypatch):
    """The retry key used the inbound's index inside the 200 KB tail. Each Stop
    appended lines, the tail start moved, the index changed — and the cap of 2 reset on every block (7 in a row)."""
    filler = [{"uuid": f"f{i}", "message": {"role": "assistant", "content": [{"type": "text", "text": "x" * 900}]}}
              for i in range(300)]
    owner = {"uuid": "in-1", "message": {"role": "user", "content":
             '<channel source="telegram" chat_id="777" message_id="10" user="v">скільки там?</channel>'}}
    answer = {"type": "text", "text": "Там 4164: накладна 2932 і два худі по 616, записала в таблицю."}
    entries = filler + [owner]
    decisions = []
    for n in range(5):
        entries = entries + [{"uuid": f"a{n}", "message": {"role": "assistant", "content": [answer]}},
                             {"uuid": f"h{n}", "message": {"role": "user", "content": "Stop hook feedback: " + "y" * 900}}]
        decisions.append(_run_guard(tmp_path, monkeypatch, entries, stop_hook_active=True).get("decision"))
    assert decisions == ["block", "block", None, None, None]


def _run():
    failures = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"ok   {name}")
            except AssertionError:
                failures += 1
                print(f"FAIL {name}")
    return failures


if __name__ == "__main__":
    sys.exit(1 if _run() else 0)
