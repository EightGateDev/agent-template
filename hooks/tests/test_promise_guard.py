#!/usr/bin/env python3
"""Тести promise_guard — гарда на обіцяний клієнту час.

Типові випадки, коли кілька ETA поспіль згорають на тому, що між турнами агент не працює.

Self-contained: `python test_promise_guard.py`; також збирається pytest-ом.
"""
import sys
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import promise_guard as pg  # noqa: E402

REPLY_TOOL = "mcp__plugin_telegram_telegram__reply"


def _assistant(*blocks):
    return ({"message": {"role": "assistant", "content": list(blocks)}}, "")


def _reply(text):
    return {"type": "tool_use", "id": "t1", "name": REPLY_TOOL, "input": {"text": text}}


def _tool(name, **inp):
    return {"type": "tool_use", "id": "t2", "name": name, "input": inp}


def _scheduled_result(error=False):
    due = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat()
    return ({"message": {"role": "user", "content": [{"type": "tool_result",
             "tool_use_id": "t2", "is_error": error,
             "content": json.dumps({"id": 5, "due_date": due, "done": False})}]}}, "")


# ── що вважається обіцянкою з часом ───────────────────────────────────────────

def test_real_promises_from_a_chat_are_caught():
    for text in (
        "Попередження до 14:00: файл-пачка не встигаю, доведу до 17:00.",
        "Прийняв — сьогодні. Роблю.",
        "за ~30 хв надішлю те, що готово + пакет питань",
        "Ранковий за 28.08 роблю зараз — надішлю за 15 хв.",
        "Нагадаю завтра о 8:20.",
    ):
        assert pg.promises_a_time(text), text


def test_ordinary_sentences_are_not_promises():
    for text in (
        "Вечірнє питання — були сьогодні готівкові витрати? Якщо так, куди і скільки?",
        "Учора, 03.09 (чт) Витрати: 623,06 ₴ — Транспорт (×3): 374,00 ₴",
        "Банк за сьогодні 31.08 — нуль операцій, бачу.",
        "Готівка нуль записав. На добраніч 🌙",
        "Роблю, надішлю коли буде готово.",          # чесна форма БЕЗ часу
    ):
        assert not pg.promises_a_time(text), text


def test_a_data_range_is_not_a_deadline():
    """«до 31.07» — межа періоду виписки, а не час. Крапка тут дата, не година."""
    assert not pg.promises_a_time(
        "Знайду що не занесено, зроблю великий імпорт-файл (там записи до 31.07 включно).")
    assert pg.promises_a_time("зроблю імпорт-файл до 17:00")


def test_past_tense_about_someone_else_is_not_a_promise():
    assert not pg.promises_a_time(
        "Катерина повернула тобі 1 200, чиста твоя частка 300 ₴. Сьогодні вранці ти сказала занести її.")


def test_two_sentences_split_by_a_question_do_not_pair_up():
    assert not pg.promises_a_time("Додав обидві до пачки, яку доробляю? І витрати сьогодні були")


def test_empty_text_is_not_a_promise():
    assert not pg.promises_a_time("")
    assert not pg.promises_a_time(None)


# ── що хук бачить у турні ─────────────────────────────────────────────────────

def test_only_delivered_text_counts_not_terminal_thinking():
    """Клієнтка читає лише те, що пішло тулом. Роздуми в терміналі — не обіцянка."""
    entries = [_assistant({"type": "text", "text": "надішлю сьогодні"},
                          _reply("Дивлюсь, повернусь із відповіддю."))]
    sent, scheduled = pg.scan_turn(entries)
    assert sent == ["Дивлюсь, повернусь із відповіддю."] and scheduled is False


def test_vikunja_task_counts_as_an_alarm():
    entries = [_assistant(_reply("надішлю до 17:00"),
                          _tool("mcp__vikunja__task_create", title="доробити пачку")), _scheduled_result()]
    sent, scheduled = pg.scan_turn(entries)
    assert scheduled is True and sent == ["надішлю до 17:00"]


def test_vikunja_update_also_counts():
    entries = [_assistant(_tool("mcp__vikunja__tasks_update", id=5)), _scheduled_result()]
    assert pg.scan_turn(entries)[1] is True


def test_vikunja_via_bash_counts():
    entries = [_assistant(_tool("Bash", command="python3 skills/vikunja/vikunja_cli.py add …")), _scheduled_result()]
    assert pg.scan_turn(entries)[1] is True


def test_unrelated_tools_are_not_an_alarm():
    entries = [_assistant(_tool("Bash", command="python3 skills/ifteam/ifteam_client.py find --from … --to …"),
                          _tool("Read", file_path="/opt/x/persona/RULES.md"))]
    assert pg.scan_turn(entries)[1] is False


# ── рішення ───────────────────────────────────────────────────────────────────

def _decide(entries):
    """Проганяє логіку рішення так, як це робить main() після пошуку вхідного."""
    sent, scheduled = pg.scan_turn(entries)
    if scheduled:
        return "allow"
    return "block" if [t for t in sent if pg.promises_a_time(t)] else "allow"


def test_promise_without_an_alarm_is_blocked():
    """«Прийняв — сьогодні. Роблю.» → турн закінчився, довга тиша."""
    assert _decide([_assistant(_reply("Прийняв — сьогодні. Роблю."))]) == "block"


def test_promise_with_an_alarm_is_allowed():
    assert _decide([_assistant(_reply("Нагадаю завтра о 8:20 про токен."),
                               _tool("mcp__vikunja__task_create", title="токен")), _scheduled_result()]) == "allow"


def test_failed_schedule_is_not_an_alarm():
    entries = [_assistant(_tool("mcp__vikunja__task_create", title="токен")), _scheduled_result(error=True)]
    assert pg.scan_turn(entries)[1] is False


def test_answer_without_a_time_is_allowed():
    assert _decide([_assistant(_reply("Приват за сьогодні — нуль операцій, бачу."))]) == "allow"


def test_turn_with_no_delivery_is_allowed():
    assert _decide([_assistant({"type": "text", "text": "внутрішня робота"})]) == "allow"


if __name__ == "__main__":
    failed = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"  ok  {name}")
            except AssertionError as e:
                failed += 1
                print(f"FAIL  {name}: {e}")
    print("усі пройшли" if not failed else f"{failed} впало")
    sys.exit(1 if failed else 0)
