"""Нутриціолог v2: нові події таймера (docs/nutrition-v2-plan.md, «Таймер (tick.py) — нові події»)."""
import json
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import nutrition as n
import tick

KYIV = ZoneInfo("Europe/Kyiv")
SCHEDULE = n.validate_schedule({
    "wake": "07:30", "sleep": "23:00",
    "meals": {"breakfast": "08:00", "lunch": "13:00", "snack": "16:30", "dinner": "19:00"},
    "weekly_day": "fri", "weekly_time": "18:00", "prep_days": ["sun"], "prep_time": "15:00", "summary_day": "mon",
})
EMPTY = {"meals": [], "skipped": [], "protein": 0}
TARGETS = {"kcal": 1940, "protein_g": 135}
ENV = {"AGENT_TIMEZONE": "Europe/Kyiv", "AGENT_NAME": "my-agent", "TELEGRAM_OWNER_ID": "555"}
DAY = "2026-10-16"                       # п'ятниця; 18-те — неділя (день заготовки), 19-те — понеділок


def at(day, hhmm):
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 10, day, h, m, tzinfo=KYIV)


def ms(moment: datetime) -> int:
    return int(moment.timestamp() * 1000)


def keys(events):
    return [k for k, _ in events]


def due(now, ctx=None, sent=(), summary=EMPTY, targets=TARGETS, schedule=SCHEDULE):
    return tick.due_events(schedule, now, set(sent), summary, targets, ctx)


def text_of(events, key):
    return dict(events)[key]


def dish(meal, name="Сирники з ягодами", **kw):
    return {"id": 1, "meal": meal, "dish": name, "kcal": 420, "protein": 28, "cook_min": 20, "mode": "cook", "defrost": False,
            "status": "planned", **kw}


def menu_of(day=DAY, *dishes):
    return {"week_start": day, "days": {day: list(dishes)}}


def profile_with(**settings):
    return {"weight_kg": 70, "height_cm": 170, "age": 30, "sex": "f", "activity": "light", "settings": settings}


# ── тексти ────────────────────────────────────────────────────────────────────────────────────

HEADINGS = {"recipe_ping": "Рецепт перед прийомом", "menu_defrost": "Розморозка з меню", "evening_review": "Вечірній підсумок",
            "water": "Вода", "log_gap": "Тиша в щоденнику", "pause_offer": "Пропозиція паузи",
            "app_changes": "Зміни із застосунку"}


def test_new_texts_use_the_contract_headings_and_the_sentinel():
    for event, heading in HEADINGS.items():
        template = tick.TEXTS[event]
        assert template.startswith(f"{tick.SENTINEL} {event}")
        assert template.endswith(f"Протокол — «{heading}» в skills/nutrition/SKILL.md.")


def test_every_event_name_the_timer_can_send_is_known_to_the_schedule_validator():
    assert set(HEADINGS) <= set(n.EVENTS)


# ── recipe_ping ───────────────────────────────────────────────────────────────────────────────

def lunch_ctx(**kw):
    return {"menu": menu_of(DAY, dish("lunch", "Курка з рисом", cook_min=30, **kw)), "profile": profile_with()}


def test_recipe_ping_comes_an_hour_before_a_cook_dish():
    ctx = lunch_ctx()
    assert "recipe_ping:lunch" not in keys(due(at(16, "11:55"), ctx, sent={"day_plan"}))
    text = text_of(due(at(16, "12:05"), ctx, sent={"day_plan"}), "recipe_ping:lunch")
    assert "Курка з рисом" in text and "30 хв" in text and "13:00" in text
    assert "«Рецепт / Замінити / Сьогодні замовлю»" in text and "«Рецепт перед прийомом» в skills/nutrition/SKILL.md" in text


def test_recipe_ping_for_a_long_dish_comes_an_hour_and_a_half_before():
    ctx = {"menu": menu_of(DAY, dish("lunch", "Борщ", cook_min=45)), "profile": profile_with()}
    assert "recipe_ping:lunch" not in keys(due(at(16, "11:25"), ctx, sent={"day_plan"}))
    text = text_of(due(at(16, "11:35"), ctx, sent={"day_plan"}), "recipe_ping:lunch")
    assert "за 90 хв" in text and "45 хв" in text
    short = {"menu": menu_of(DAY, dish("lunch", "Салат", cook_min=44)), "profile": profile_with()}
    assert "recipe_ping:lunch" not in keys(due(at(16, "11:35"), short, sent={"day_plan"}))


def test_recipe_ping_only_for_cook_dishes_not_done_not_eaten_and_with_reminders_on():
    base = {"day_plan"}
    assert "recipe_ping:lunch" not in keys(due(at(16, "12:05"), {"menu": menu_of(DAY, dish("lunch", mode="order")),
                                                                 "profile": profile_with()}, sent=base))
    assert "recipe_ping:lunch" not in keys(due(at(16, "12:05"), lunch_ctx(status="done"), sent=base))
    assert "recipe_ping:lunch" not in keys(due(at(16, "12:05"), lunch_ctx(status="skipped"), sent=base))
    assert "recipe_ping:lunch" not in keys(due(at(16, "12:05"), lunch_ctx(), sent=base, summary={**EMPTY, "meals": ["lunch"]}))
    assert "recipe_ping:lunch" not in keys(due(at(16, "12:05"), {"menu": lunch_ctx()["menu"],
                                                                 "profile": profile_with(meal_reminders=False)}, sent=base))
    assert "recipe_ping:lunch" not in keys(due(at(16, "12:05"), {"menu": menu_of("2026-10-15", dish("lunch"))}, sent=base))
    assert "recipe_ping:lunch" in keys(due(at(16, "12:05"), lunch_ctx(), sent=base))


def test_recipe_ping_is_not_sent_once_the_meal_time_has_come():
    ctx = lunch_ctx()
    assert "recipe_ping:lunch" not in keys(due(at(16, "13:00"), ctx, sent={"day_plan"}))
    assert "recipe_ping:lunch" not in keys(due(at(16, "13:30"), ctx, sent={"day_plan"}))


def test_recipe_ping_can_be_switched_off_in_the_schedule():
    off = {**SCHEDULE, "off": ["recipe_ping"]}
    assert "recipe_ping:lunch" not in keys(due(at(16, "12:05"), lunch_ctx(), sent={"day_plan"}, schedule=off))


def test_no_recipe_ping_for_breakfast_the_plan_of_the_day_carries_it():
    ctx = {"menu": menu_of(DAY, dish("breakfast", "Сирники", cook_min=20)), "profile": profile_with()}
    assert not any(k.startswith("recipe_ping") for k in keys(due(at(16, "07:35"), ctx)) + keys(due(at(16, "08:05"), ctx)))
    plan = text_of(due(at(16, "08:05"), ctx), "day_plan")
    assert "Сніданок за меню: Сирники" in plan and "«Рецепт / Замінити / Сьогодні замовлю»" in plan
    order = {"menu": menu_of(DAY, dish("breakfast", mode="order")), "profile": profile_with()}
    assert "Сніданок за меню" not in text_of(due(at(16, "08:05"), order), "day_plan")


def test_breakfast_recipe_ping_never_comes_before_the_plan_of_the_day():
    early = {**SCHEDULE, "meals": {**SCHEDULE["meals"], "breakfast": "08:10"}, "wake": "07:30"}
    ctx = {"menu": menu_of(DAY, dish("breakfast")), "profile": profile_with()}
    found = dict(tick.candidates(early, at(16, "07:35"), ctx))
    assert "recipe_ping:breakfast" not in found
    late_wake = {**early, "wake": "06:00"}
    assert dict(tick.candidates(late_wake, at(16, "07:35"), ctx)).get("recipe_ping:breakfast") is None


def test_no_dinner_recipe_ping_on_a_prep_day():
    ctx = {"menu": menu_of("2026-10-18", dish("dinner", "Плов", cook_min=40)), "profile": profile_with()}
    assert not any(k.startswith("recipe_ping") for k in keys(due(at(18, "18:00"), ctx, sent={"day_plan"})))
    friday = {"menu": menu_of(DAY, dish("dinner", "Плов", cook_min=40)), "profile": profile_with()}
    assert "recipe_ping:dinner" in keys(due(at(16, "18:05"), friday, sent={"day_plan"}))


# ── meal_ping з меню ──────────────────────────────────────────────────────────────────────────

def test_meal_ping_carries_the_menu_dish_and_asks_how_it_went_for_cook_dishes():
    ctx = lunch_ctx()
    text = text_of(due(at(16, "13:05"), ctx, sent={"day_plan"}), "meal_ping:lunch")
    assert "За меню: Курка з рисом" in text and "«Як вийшло? Залишилось?»" in text
    assert text.endswith("«Прийом їжі» в skills/nutrition/SKILL.md.")
    order = {"menu": menu_of(DAY, dish("lunch", "Піца", mode="order")), "profile": profile_with()}
    text = text_of(due(at(16, "13:05"), order, sent={"day_plan"}), "meal_ping:lunch")
    assert "За меню: Піца" in text and "Як вийшло" not in text
    plain = text_of(due(at(16, "13:05"), {}, sent={"day_plan"}), "meal_ping:lunch")
    assert "За меню" not in plain and "  " not in plain


def test_meal_ping_text_without_a_menu_is_the_old_one():
    text = text_of(due(at(16, "13:05"), None, sent={"day_plan"}), "meal_ping:lunch")
    assert text == ("СИСТЕМА-НУТРИЦІОЛОГ meal_ping lunch: час обід (13:00), цього прийому в щоденнику ще немає. Протокол — "
                    "«Прийом їжі» в skills/nutrition/SKILL.md.")


# ── menu_defrost ──────────────────────────────────────────────────────────────────────────────

def tomorrow_ctx(count=1):
    dishes = [dish("dinner", f"Страва {i}", defrost=True, id=i) for i in range(1, count + 1)]
    return {"menu": menu_of("2026-10-17", *dishes), "profile": profile_with()}


def test_menu_defrost_comes_three_hours_before_sleep_when_tomorrows_menu_needs_it():
    ctx = tomorrow_ctx()
    assert "menu_defrost" not in keys(due(at(16, "19:55"), ctx, sent={"day_plan"}))
    text = text_of(due(at(16, "20:05"), ctx, sent={"day_plan"}), "menu_defrost")
    assert "Страва 1" in text and "«Розморозка з меню» в skills/nutrition/SKILL.md" in text


def test_menu_defrost_lists_at_most_three_dishes_and_needs_the_flag():
    text = text_of(due(at(16, "20:05"), tomorrow_ctx(5), sent={"day_plan"}), "menu_defrost")
    assert "Страва 3" in text and "Страва 4" not in text
    plain = {"menu": menu_of("2026-10-17", dish("dinner", defrost=False)), "profile": profile_with()}
    assert "menu_defrost" not in keys(due(at(16, "20:05"), plain, sent={"day_plan"}))
    today_only = {"menu": menu_of(DAY, dish("dinner", defrost=True)), "profile": profile_with()}
    assert "menu_defrost" not in keys(due(at(16, "20:05"), today_only, sent={"day_plan"}))


def test_menu_defrost_still_fits_before_the_end_of_pings_for_an_early_sleeper():
    early = {**SCHEDULE, "sleep": "21:30", "meals": {"breakfast": "08:00", "lunch": "12:00", "dinner": "17:00"}}
    found = dict(tick.candidates(early, at(16, "10:00"), tomorrow_ctx()))
    until = tick._until(early, tick._day_bounds(early, at(16, "10:00"))[0])
    assert found["menu_defrost"] < until


# ── evening_review ────────────────────────────────────────────────────────────────────────────

def entry(day=DAY, meal="lunch", kcal=600, protein=30):
    return {"date": day, "meal": meal, "what": "їжа", "kcal": kcal, "protein": protein}


def review_ctx(**kw):
    return {"profile": profile_with(), "entries": [entry()], **kw}


LOGGED = {"meals": ["lunch"], "skipped": [], "protein": 30, "kcal": 600}


def test_evening_review_follows_dinner_by_ninety_minutes_and_only_after_a_log_entry():
    ctx = review_ctx()
    assert "evening_review" not in keys(due(at(16, "20:10"), ctx, sent={"day_plan"}, summary=LOGGED))
    text = text_of(due(at(16, "20:25"), ctx, sent={"day_plan"}, summary=LOGGED), "evening_review")
    assert "«Вечірній підсумок» в skills/nutrition/SKILL.md" in text and "600 з 1940 ккал" in text and "білок 30 з 135 г" in text
    assert "evening_review" not in keys(due(at(16, "20:25"), {"profile": profile_with(), "entries": []}, sent={"day_plan"}))
    other_day = {"profile": profile_with(), "entries": [entry(day="2026-10-15")]}
    assert "evening_review" not in keys(due(at(16, "20:25"), other_day, sent={"day_plan"}))


def test_evening_review_without_a_dinner_is_forty_five_minutes_before_the_end_of_pings():
    no_dinner = {**SCHEDULE, "meals": {"breakfast": "08:00", "lunch": "13:00"}}
    found = dict(tick.candidates(no_dinner, at(16, "10:00"), review_ctx()))
    until = tick._until(no_dinner, tick._day_bounds(no_dinner, at(16, "10:00"))[0])
    assert found["evening_review"] == until - timedelta(minutes=45)


def test_evening_review_is_skipped_when_the_protein_ping_was_sent_today():
    ctx = review_ctx()
    assert "evening_review" not in keys(due(at(16, "20:25"), ctx, sent={"day_plan", "protein_evening"}, summary=LOGGED))
    on = {**SCHEDULE, "off": []}
    events = due(at(16, "20:25"), ctx, sent={"day_plan"}, summary={**LOGGED, "protein": 20}, schedule=on)
    assert "protein_evening" in keys(events) and "evening_review" not in keys(events)      # обидва одразу не шлемо


def test_evening_review_names_no_numbers_under_a_medical_flag_or_no_numbers_mode():
    hold = text_of(due(at(16, "20:25"), review_ctx(), sent={"day_plan"}, summary=LOGGED,
                       targets={**TARGETS, "medical_hold": True}), "evening_review")
    assert "ккал" not in hold and "Цифр не називай" in hold
    nn = text_of(due(at(16, "20:25"), {"profile": profile_with(no_numbers=True), "entries": [entry()]}, sent={"day_plan"},
                     summary=LOGGED), "evening_review")
    assert "ккал" not in nn and "Цифр не називай" in nn


# ── water ─────────────────────────────────────────────────────────────────────────────────────

def water_ctx(reminders=2, enabled=True, rows=()):
    return {"profile": profile_with(water={"enabled": enabled, "glass_ml": 250, "reminders": reminders}),
            "water_rows": list(rows)}


def test_water_checkpoints_are_eleven_fifteen_eighteen_up_to_the_reminder_count():
    for reminders, expected in ((1, ["water:1"]), (2, ["water:1", "water:2"]), (3, ["water:1", "water:2", "water:3"])):
        found = dict(tick.candidates(SCHEDULE, at(16, "10:00"), water_ctx(reminders)))
        water = sorted(k for k in found if k.startswith("water"))
        assert water == expected, reminders
        assert found["water:1"] == at(16, "11:00")
        if reminders >= 2:
            assert found["water:2"] == at(16, "15:00")
        if reminders >= 3:
            assert found["water:3"] == at(16, "18:00")


def test_no_water_when_disabled_or_zero_reminders():
    for ctx in (water_ctx(enabled=False), water_ctx(reminders=0), {"profile": profile_with()}, {}):
        assert not any(k.startswith("water") for k in dict(tick.candidates(SCHEDULE, at(16, "10:00"), ctx)))
    assert "water:1" not in keys(due(at(16, "11:05"), water_ctx(enabled=False), sent={"day_plan"}))


def test_water_comes_only_when_the_client_is_behind_the_norm_for_this_time_of_day():
    norm = n.water_norm_ml(water_ctx()["profile"])
    assert norm > 0
    behind = text_of(due(at(16, "11:05"), water_ctx(), sent={"day_plan"}), "water:1")
    assert f"{norm} мл" in behind and "випито 0 мл" in behind and "«Вода» в skills/nutrition/SKILL.md" in behind
    plenty = [{"date": DAY, "at": "10:00", "ml": norm}]
    assert "water:1" not in keys(due(at(16, "11:05"), water_ctx(rows=plenty), sent={"day_plan"}))
    # 15:05 — 0,48 доби: поріг 0,6 × 0,48 × норма
    enough = [{"date": DAY, "at": "12:00", "ml": int(0.6 * 0.5 * norm)}]
    assert "water:2" not in keys(due(at(16, "15:05"), water_ctx(rows=enough), sent={"day_plan", "water:1"}))
    little = [{"date": DAY, "at": "12:00", "ml": int(0.6 * 0.3 * norm)}]
    assert "water:2" in keys(due(at(16, "15:05"), water_ctx(rows=little), sent={"day_plan", "water:1"}))
    yesterday = [{"date": "2026-10-15", "at": "20:00", "ml": norm}]
    assert "water:1" in keys(due(at(16, "11:05"), water_ctx(rows=yesterday), sent={"day_plan"}))


def test_water_is_silent_under_a_medical_flag_and_counts_negative_rows_as_undo():
    assert "water:1" not in keys(due(at(16, "11:05"), water_ctx(), sent={"day_plan"}, targets={**TARGETS, "medical_hold": True}))
    norm = n.water_norm_ml(water_ctx()["profile"])
    undone = [{"date": DAY, "at": "10:00", "ml": norm}, {"date": DAY, "at": "10:01", "ml": -norm}]
    assert "water:1" in keys(due(at(16, "11:05"), water_ctx(rows=undone), sent={"day_plan"}))


def test_water_checkpoint_outside_the_ping_window_is_skipped():
    short = {**SCHEDULE, "meals": {"breakfast": "08:00", "lunch": "12:00"}, "ping_until": "16:30"}
    found = dict(tick.candidates(short, at(16, "10:00"), water_ctx(3)))
    assert "water:1" in found and "water:2" in found and "water:3" not in found
    late = {**SCHEDULE, "wake": "11:30", "meals": {"breakfast": "12:00", "dinner": "19:00"}}
    found = dict(tick.candidates(late, at(16, "12:10"), water_ctx(3)))
    assert "water:1" not in found                                         # 11:00 раніше за план дня


# ── log_gap ───────────────────────────────────────────────────────────────────────────────────

def gap_ctx(inbound_days=(), entries=(), start="2026-10-10", last=None, nudges=None, inbound=True):
    return {"profile": {**profile_with(), "journey_start": start},
            "entries": list(entries),
            "inbound": ({"last": last, "days": set(inbound_days)} if inbound else None), "nudges": nudges}


def test_log_gap_after_two_silent_bio_days_comes_after_the_day_plan():
    ctx = gap_ctx(entries=[entry(day="2026-10-13")])                      # 14-те й 15-те порожні
    found = dict(tick.candidates(SCHEDULE, at(16, "08:00"), ctx))
    assert found["day_plan"] < found["log_gap"]
    assert keys(due(at(16, "08:05"), ctx)) == ["day_plan"]
    text = text_of(due(at(16, "08:20"), ctx, sent={"day_plan"}), "log_gap")
    assert "2 доби" in text and "«Тиша в щоденнику» в skills/nutrition/SKILL.md" in text


def test_log_gap_needs_both_days_empty_in_the_log_and_in_the_chat():
    assert "log_gap" not in keys(due(at(16, "08:20"), gap_ctx(entries=[entry(day="2026-10-15")]), sent={"day_plan"}))
    assert "log_gap" not in keys(due(at(16, "08:20"), gap_ctx(entries=[entry(day="2026-10-14")]), sent={"day_plan"}))
    assert "log_gap" not in keys(due(at(16, "08:20"), gap_ctx(inbound_days=["2026-10-15"]), sent={"day_plan"}))
    assert "log_gap" not in keys(due(at(16, "08:20"), gap_ctx(inbound_days=["2026-10-14"]), sent={"day_plan"}))
    assert "log_gap" in keys(due(at(16, "08:20"), gap_ctx(inbound_days=["2026-10-13"]), sent={"day_plan"}))
    assert "log_gap" not in keys(due(at(16, "08:20"), gap_ctx(inbound_days=[DAY]), sent={"day_plan"}))      # уже написав сьогодні
    assert "log_gap" not in keys(due(at(16, "08:20"), gap_ctx(entries=[entry(day=DAY)]), sent={"day_plan"}))


def test_log_gap_is_unknown_without_the_chat_database_or_onboarding():
    assert "log_gap" not in keys(due(at(16, "08:20"), gap_ctx(inbound=False), sent={"day_plan"}))
    assert "log_gap" not in keys(due(at(16, "08:20"), {"profile": profile_with(), "entries": [], "inbound": {"last": None, "days": set()}},
                                     sent={"day_plan"}))              # без journey_start / onboarding
    assert "log_gap" not in keys(due(at(16, "08:20"), {"profile": profile_with(), "inbound": {"last": None, "days": set()}},
                                     sent={"day_plan"}))              # без щоденника взагалі невідомо


def test_log_gap_counts_only_days_since_the_client_started():
    assert "log_gap" not in keys(due(at(16, "08:20"), gap_ctx(start="2026-10-15"), sent={"day_plan"}))      # лише одна доба знайомства
    assert "log_gap" in keys(due(at(16, "08:20"), gap_ctx(start="2026-10-14"), sent={"day_plan"}))
    onboarded = {**gap_ctx(start="2026-10-01"), "profile": {**profile_with(), "onboarding": {"done": True, "at": "2026-10-13T12:00"}}}
    assert "log_gap" in keys(due(at(16, "08:20"), onboarded, sent={"day_plan"}))


def test_log_gap_is_one_per_gap_marker_in_tick_state(tmp_path):
    root = agent(tmp_path, profile={**profile_with(), "journey_start": "2026-10-05"})
    n.save_json(tmp_path / "nutrition" / "log.jsonl.tmp", {})            # шум поруч не заважає
    (tmp_path / "nutrition" / "log.jsonl").write_text(json.dumps(entry(day="2026-10-12")) + "\n", encoding="utf-8")
    db(tmp_path, [])                                                     # база є, вхідних нема
    s = Session()
    assert s.run(root, at(16, "08:05")) == ["day_plan"]
    assert s.run(root, at(16, "08:20")) == ["log_gap"]
    assert stored(tmp_path, "tick_state.json")["nudges"]["log_gap"] == "2026-10-13"
    assert "3 доби" in s.sent[-1][1]
    # наступні доби прогалина та сама — другого нагадування нема
    assert s.run(root, at(17, "08:05")) == ["day_plan"]
    assert "log_gap" not in s.run(root, at(17, "08:20"))
    assert stored(tmp_path, "tick_state.json")["nudges"]["log_gap"] == "2026-10-13"
    # клієнт повернувся на добу і зник знову — нова прогалина, нове нагадування
    db(tmp_path, [(ms(at(18, "12:00")), "555", "in")])
    assert s.run(root, at(18, "08:05")) == ["day_plan"] and "log_gap" not in s.run(root, at(18, "08:20"))
    (tmp_path / "nutrition" / "log.jsonl").write_text(json.dumps(entry(day="2026-10-18")) + "\n", encoding="utf-8")
    assert s.run(root, at(21, "08:05")) == ["day_plan"] and s.run(root, at(21, "08:20")) == ["log_gap"]
    assert stored(tmp_path, "tick_state.json")["nudges"]["log_gap"] == "2026-10-19"


# ── pause_offer ───────────────────────────────────────────────────────────────────────────────

def pause_ctx(days_ago, **kw):
    last = ms(at(16, "08:00")) - int(days_ago * 86400 * 1000)
    return {"profile": profile_with(), "inbound": {"last": last, "days": set()}, **kw}, last


def test_pause_offer_replaces_the_day_plan_after_seven_days_of_silence():
    ctx, _ = pause_ctx(8)
    assert keys(due(at(16, "08:05"), ctx)) == ["pause_offer"]
    text = text_of(due(at(16, "08:05"), ctx), "pause_offer")
    assert "«Пропозиція паузи» в skills/nutrition/SKILL.md" in text
    ctx, _ = pause_ctx(6.5)
    assert keys(due(at(16, "08:05"), ctx)) == ["day_plan"]
    ctx, _ = pause_ctx(7.01)
    assert "pause_offer" in keys(due(at(16, "08:05"), ctx))


def test_pause_offer_is_unknown_without_inbound_data():
    assert "pause_offer" not in keys(due(at(16, "08:05"), {"profile": profile_with(), "inbound": None}))
    assert "pause_offer" not in keys(due(at(16, "08:05"), {"profile": profile_with(), "inbound": {"last": None, "days": set()}}))


def test_after_the_pause_offer_everything_but_followups_is_silent_until_a_newer_inbound():
    ctx, last = pause_ctx(8, nudges={"pause_offer": 0})
    ctx["nudges"] = {"pause_offer": pause_ctx(8)[1]}
    ctx["fridge"] = [{"id": 3, "product": "суші", "eat_by": "2026-10-17", "remind_at": "2026-10-16T07:00", "status": "active",
                      "asks": 0, "reminded_at": None}]
    ctx["followups"] = [{"id": 1, "kind": "fridge_check", "note": "x", "next_at": "2026-10-16T13:00", "every_min": 30, "until": None,
                         "status": "open", "fired": 0}]
    assert keys(due(at(16, "08:05"), ctx)) == []                                  # ні плану, ні pause_offer удруге, ні spoil
    assert keys(due(at(16, "13:05"), ctx, sent={"day_plan"})) == ["followup"]      # нагадування клієнта живе
    assert "meal_ping:lunch" not in keys(due(at(16, "13:05"), ctx, sent={"day_plan"}))
    assert "pause_offer" not in keys(due(at(17, "08:05"), ctx))


def test_a_newer_inbound_ends_the_silence():
    old = ms(at(10, "08:00"))
    ctx = {"profile": profile_with(), "nudges": {"pause_offer": old}, "inbound": {"last": ms(at(15, "20:00")), "days": set()}}
    assert keys(due(at(16, "08:05"), ctx)) == ["day_plan"]
    unknown = {"profile": profile_with(), "nudges": {"pause_offer": old}, "inbound": None}
    assert keys(due(at(16, "08:05"), unknown)) == []                                # невідомо — не будимо


def test_pause_offer_comes_again_only_after_another_week_of_silence():
    old = ms(at(1, "08:00"))
    newer = ms(at(5, "08:00"))
    ctx = {"profile": profile_with(), "nudges": {"pause_offer": old}, "inbound": {"last": newer, "days": set()}}
    assert keys(due(at(16, "08:05"), ctx)) == ["pause_offer"]


def test_pause_offer_through_run_is_one_message_then_total_quiet(tmp_path):
    root = agent(tmp_path)
    last = ms(at(7, "20:00"))
    db(tmp_path, [(last, "555", "in"), (last + 1000, "555", "out")])
    s = Session()
    assert s.run(root, at(16, "08:05")) == ["pause_offer"]
    assert stored(tmp_path, "tick_state.json")["nudges"] == {"pause_offer": last}
    assert [s.run(root, at(16, hh)) for hh in ("08:10", "13:05", "19:05")] == [[], [], []]
    assert s.run(root, at(17, "08:05")) == [] and s.run(root, at(18, "08:05")) == []
    assert stored(tmp_path, "tick_state.json")["nudges"] == {"pause_offer": last}          # переживає чистку днів
    db(tmp_path, [(last, "555", "in"), (ms(at(19, "07:00")), "555", "in")])                  # власник написав
    assert s.run(root, at(19, "08:05")) == ["day_plan"]


def test_pause_offer_busy_session_keeps_the_marker_unset(tmp_path):
    root = agent(tmp_path)
    db(tmp_path, [(ms(at(7, "20:00")), "555", "in")])
    assert Session(ready=False).run(root, at(16, "08:05")) == []
    assert "nudges" not in stored(tmp_path, "tick_state.json")
    assert Session().run(root, at(16, "08:10")) == ["pause_offer"]


# ── app_changes ───────────────────────────────────────────────────────────────────────────────

def change(i, hhmm, what="water_add", detail="+1 склянка", seen=False):
    return {"id": i, "at": f"2026-10-16T{hhmm}:00+03:00", "what": what, "detail": detail, "seen": seen}


def test_app_changes_waits_for_the_oldest_ten_minutes_and_the_newest_three():
    ctx = {"profile": profile_with(), "changes": [change(1, "12:00"), change(2, "12:08")]}
    sent = {"day_plan"}
    assert "app_changes" not in keys(due(at(16, "12:09"), ctx, sent=sent))         # найстарша 9 хв
    assert "app_changes" not in keys(due(at(16, "12:10"), ctx, sent=sent))         # найновіша лише 2 хв
    text = text_of(due(at(16, "12:11"), ctx, sent=sent), "app_changes")
    assert "water_add: +1 склянка" in text and "«Зміни із застосунку» в skills/nutrition/SKILL.md" in text


def test_app_changes_keeps_collecting_while_the_client_is_still_tapping():
    ctx = {"profile": profile_with(), "changes": [change(1, "12:00"), change(2, "12:20")]}
    assert "app_changes" not in keys(due(at(16, "12:22"), ctx, sent={"day_plan"}))
    assert "app_changes" in keys(due(at(16, "12:24"), ctx, sent={"day_plan"}))


def test_app_changes_ignores_seen_rows_and_empty_lists():
    assert "app_changes" not in keys(due(at(16, "13:00"), {"changes": []}, sent={"day_plan"}))
    seen = {"changes": [change(1, "12:00", seen=True)]}
    assert "app_changes" not in keys(due(at(16, "13:00"), seen, sent={"day_plan"}))
    junk = {"changes": [None, 5, {"id": "x"}]}
    assert "app_changes" not in keys(due(at(16, "13:00"), junk, sent={"day_plan"}))


def test_app_changes_text_is_compact_and_acks_only_what_it_listed():
    rows = [change(i, "11:00", what="cart_add", detail="продукт з довгою назвою " * 3) for i in range(1, 30)]
    events = tick._collect(SCHEDULE, at(16, "13:00"), {"day_plan"}, EMPTY, TARGETS, {"profile": profile_with(), "changes": rows})
    key, text, fx = next(e for e in events if e[0] == "app_changes")
    body = text.split("застосунку — ", 1)[1].split(" Протокол")[0]
    assert len(body) <= 560 and body.rstrip(".").endswith("…") and "\n" not in text
    shown = body.count("cart_add")
    assert fx["ack"] == shown                                                       # id йдуть підряд від 1


def test_app_changes_is_off_for_on_demand_and_important_intensity():
    ctx = {"profile": profile_with(intensity="on_demand"), "changes": [change(1, "12:00")]}
    assert "app_changes" not in keys(due(at(16, "13:00"), ctx, sent={"day_plan"}))
    ctx = {"profile": profile_with(intensity="daily"), "changes": [change(1, "12:00")]}
    assert "app_changes" in keys(due(at(16, "13:00"), ctx, sent={"day_plan"}))


def write_changes(tmp_path, rows):
    (tmp_path / "nutrition" / "changes.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_app_changes_wakes_once_and_acks_after_the_wake(tmp_path):
    root = agent(tmp_path)
    write_changes(tmp_path, [change(1, "12:00"), change(2, "12:02")])
    s = Session()
    assert s.run(root, at(16, "08:05")) == ["day_plan"]
    assert s.run(root, at(16, "12:09")) == []                                       # найстарша ще свіжа (9 хв)
    assert s.run(root, at(16, "12:10")) == ["app_changes"]
    assert [c["id"] for c in n.pending_changes(tmp_path / "nutrition")] == []
    assert s.run(root, at(16, "12:20")) == []
    assert "woke app_changes" in (tmp_path / "nutrition" / "tick.log").read_text(encoding="utf-8")
    assert "app_changes" not in stored(tmp_path, "tick_state.json")["2026-10-16"]   # стан у changes.jsonl, не в розкладі
    write_changes(tmp_path, [change(1, "12:00", seen=True), change(2, "12:02", seen=True), change(3, "15:00")])
    assert s.run(root, at(16, "15:15")) == ["app_changes"]                          # нові зміни — нове повідомлення


def test_a_busy_session_or_failed_wake_does_not_ack(tmp_path):
    root = agent(tmp_path)
    write_changes(tmp_path, [change(1, "12:00")])
    s = Session()
    s.run(root, at(16, "08:05"))
    assert Session(ready=False).run(root, at(16, "12:30")) == []
    assert tick.run(root, ENV, now=at(16, "12:31"), ready=lambda x: True, wake=lambda x, t: False) == []
    assert len(n.pending_changes(tmp_path / "nutrition")) == 1
    assert s.run(root, at(16, "12:32")) == ["app_changes"]


# ── інтенсивність ─────────────────────────────────────────────────────────────────────────────

def full_ctx(intensity):
    return {"profile": profile_with(intensity=intensity, water={"enabled": True, "glass_ml": 250, "reminders": 3}),
            "menu": menu_of(DAY, dish("lunch")), "entries": [entry()],
            "fridge": [{"id": 3, "product": "суші", "eat_by": "2026-10-17", "remind_at": "2026-10-16T07:00", "status": "active",
                        "asks": 0, "reminded_at": None}],
            "followups": [{"id": 1, "kind": "fridge_check", "note": "x", "next_at": "2026-10-16T13:00", "every_min": 30,
                           "until": None, "status": "open", "fired": 0}]}


def day_events(ctx, schedule=SCHEDULE):
    seen = []
    for hh in range(8, 21):
        for mm in (0, 5, 30, 35):
            now = at(16, f"{hh:02d}:{mm:02d}")
            seen += keys(tick.due_events(schedule, now, set(), EMPTY, TARGETS, ctx))
    return set(seen)


def test_daily_intensity_allows_everything():
    found = day_events(full_ctx("daily"))
    assert {"day_plan", "meal_ping:lunch", "recipe_ping:lunch", "spoil", "followup", "weekly_plan", "water:1",
            "evening_review"} <= found


def test_important_intensity_keeps_only_the_important_events():
    found = day_events(full_ctx("important"))
    assert {"day_plan", "followup", "spoil", "weekly_plan", "recipe_ping:lunch"} <= found
    assert not any(k.startswith(("meal_ping", "water", "evening_review", "protein_evening", "log_gap", "pause_offer")) for k in found)


def test_important_intensity_keeps_prep_and_defrost_too():
    ctx = full_ctx("important")
    assert "prep" in keys(due(at(18, "14:35"), ctx, sent={"day_plan"}))
    assert "defrost" in keys(due(at(17, "08:15"), ctx, sent={"day_plan"}))
    assert "meal_ping:lunch" not in keys(due(at(18, "13:05"), ctx, sent={"day_plan"}))


def test_on_demand_intensity_is_silent_except_for_the_clients_own_reminders():
    found = day_events(full_ctx("on_demand"))
    assert found == {"followup"}


def test_the_day_plan_of_an_important_client_does_not_carry_what_the_schedule_switched_off():
    ctx = full_ctx("important")
    plan = text_of(due(at(16, "08:05"), ctx), "day_plan")
    assert "Псується" in plan                                                       # spoil у «важливому»


def test_intensity_missing_or_garbage_means_daily():
    for ctx in ({}, {"profile": {"settings": {"intensity": "wild"}}}, {"profile": "ні"}, {"profile": {"settings": 5}}):
        assert "day_plan" in keys(due(at(16, "08:05"), ctx))


# ── no_numbers ────────────────────────────────────────────────────────────────────────────────

YESTERDAY = {"kcal": 1650, "protein": 80, "skipped": []}


def test_no_numbers_setting_removes_the_numbers_from_the_day_plan_like_a_medical_flag():
    ctx = {"profile": profile_with(no_numbers=True), "yesterday": YESTERDAY}
    plan = text_of(due(at(19, "08:05"), ctx), "day_plan")
    assert "Вчора" not in plan and "ккал" not in plan and "підсумок тижня" not in plan
    normal = text_of(due(at(19, "08:05"), {"profile": profile_with(), "yesterday": YESTERDAY}), "day_plan")
    assert "Вчора: 1650 з 1940 ккал" in normal and "підсумок тижня" in normal


def test_no_numbers_setting_switches_the_protein_ping_off_but_keeps_the_meal_pings():
    on = {**SCHEDULE, "off": []}
    low = {**EMPTY, "protein": 10}
    ctx = {"profile": profile_with(no_numbers=True)}
    assert "protein_evening" not in keys(due(at(16, "20:25"), ctx, sent={"day_plan"}, summary=low, schedule=on))
    assert "protein_evening" in keys(due(at(16, "20:25"), {"profile": profile_with()}, sent={"day_plan"}, summary=low, schedule=on))
    assert "meal_ping:lunch" in keys(due(at(16, "13:05"), ctx, sent={"day_plan"}))


# ── знайомство (journey) ──────────────────────────────────────────────────────────────────────

# ── знайомство вилучено ──────────────────────────────────────────────────────────

def test_removed_events_and_journey_helpers_are_gone():
    assert "review" not in tick.TEXTS and "review" not in n.EVENTS
    assert not hasattr(n, "journey_state") and not hasattr(n, "program_state")


def test_day_plan_has_no_journey_line_in_the_first_week():
    for start in (DAY, "2026-10-12", "2026-10-10"):                       # дні 1, 5 і 7 від початку
        profile = {**profile_with(), "journey_start": start}
        plan = text_of(due(at(16, "08:05"), {"profile": profile}), "day_plan")
        assert "День знайомства" not in plan and "Перше замовлення" not in plan


def test_summary_part_only_on_the_summary_day_even_on_the_seventh_day():
    profile = {**profile_with(), "journey_start": "2026-10-10"}            # 16.10 = день 7, п'ятниця; summary_day = пн
    plan = text_of(due(at(16, "08:05"), {"profile": profile}), "day_plan")
    assert "підсумок тижня" not in plan
    monday = text_of(due(at(19, "08:05"), {"profile": profile}), "day_plan")
    assert "підсумок тижня" in monday


def test_old_schedule_with_the_review_event_switched_off_still_loads(tmp_path):
    root = agent(tmp_path)
    sched = tmp_path / "nutrition" / "schedule.json"
    data = json.loads(sched.read_text(encoding="utf-8"))
    sched.write_text(json.dumps({**data, "off": ["review", "meal_ping"]}), encoding="utf-8")
    loaded = n.load_schedule(root)
    assert sorted(loaded["off"]) == ["meal_ping"] and loaded["wake"] == data["wake"]


# ── читання messages.db ───────────────────────────────────────────────────────────────────────

def db(tmp_path, rows):
    path = tmp_path / ".claude" / "channels" / "telegram" / "messages.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, chat_id TEXT, user_id TEXT, direction TEXT, ts INTEGER, text TEXT)")
    con.executemany("INSERT INTO messages (chat_id, user_id, direction, ts, text) VALUES ('555', ?, ?, ?, 'x')",
                    [(user, direction, ts) for ts, user, direction in rows])
    con.commit()
    con.close()
    return path


def test_inbound_reads_only_the_owners_incoming_messages(tmp_path):
    db(tmp_path, [(ms(at(14, "12:00")), "555", "in"), (ms(at(15, "13:00")), "555", "in"), (ms(at(15, "14:00")), "555", "out"),
                  (ms(at(15, "15:00")), "999", "in")])
    got = tick._inbound(tmp_path, ENV, SCHEDULE, at(16, "08:00"))
    assert got["last"] == ms(at(15, "13:00")) and got["days"] == {"2026-10-14", "2026-10-15"}


def test_inbound_puts_after_midnight_messages_on_the_previous_bio_day(tmp_path):
    db(tmp_path, [(ms(at(16, "00:30")), "555", "in")])
    got = tick._inbound(tmp_path, ENV, SCHEDULE, at(16, "08:00"))
    assert got["days"] == {"2026-10-15"}


def test_inbound_is_unknown_on_any_trouble_and_never_writes(tmp_path):
    assert tick._inbound(tmp_path, ENV, SCHEDULE, at(16, "08:00")) is None                      # бази нема
    assert not (tmp_path / ".claude").exists()                                                  # і не створено
    path = db(tmp_path, [])
    assert tick._inbound(tmp_path, {**ENV, "TELEGRAM_OWNER_ID": ""}, SCHEDULE, at(16, "08:00")) is None
    assert tick._inbound(tmp_path, {}, SCHEDULE, at(16, "08:00")) is None
    path.write_bytes(b"this is not a database at all" * 50)
    assert tick._inbound(tmp_path, ENV, SCHEDULE, at(16, "08:00")) is None
    path.unlink()
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE other (x)")
    con.commit()
    con.close()
    assert tick._inbound(tmp_path, ENV, SCHEDULE, at(16, "08:00")) is None                      # немає таблиці messages


def test_a_database_with_no_owner_rows_gives_known_empty_data(tmp_path):
    db(tmp_path, [(ms(at(15, "13:00")), "999", "in")])
    assert tick._inbound(tmp_path, ENV, SCHEDULE, at(16, "08:00")) == {"last": None, "days": set()}


def test_a_broken_messages_db_never_fires_log_gap_or_pause_offer(tmp_path):
    root = agent(tmp_path, profile={**profile_with(), "journey_start": "2026-10-01"})
    path = db(tmp_path, [])
    path.write_bytes(b"garbage" * 100)
    s = Session()
    assert s.run(root, at(16, "08:05")) == ["day_plan"]
    assert s.run(root, at(16, "08:20")) == []


# ── run: розрахунок разом ─────────────────────────────────────────────────────────────────────

def agent(tmp_path, schedule=SCHEDULE, profile=None):
    d = tmp_path / "nutrition"
    d.mkdir(exist_ok=True)
    (d / "schedule.json").write_text(json.dumps(schedule), encoding="utf-8")
    (d / "profile.json").write_text(json.dumps({**(profile or profile_with()), "targets": TARGETS}), encoding="utf-8")
    return tmp_path


class Session:
    def __init__(self, ready=True):
        self.ready, self.sent = ready, []

    def run(self, root, now, env=ENV):
        return tick.run(root, env, now=now, ready=lambda s: self.ready, wake=lambda s, t: self.sent.append((s, t)) or True)


def stored(tmp_path, name):
    return json.loads((tmp_path / "nutrition" / name).read_text(encoding="utf-8"))


def test_run_sends_one_new_event_per_tick_after_the_plan(tmp_path):
    root = agent(tmp_path, profile={**profile_with(water={"enabled": True, "glass_ml": 250, "reminders": 1})})
    (tmp_path / "nutrition" / "menu.json").write_text(json.dumps(menu_of(DAY, dish("lunch", "Курка", cook_min=30))), encoding="utf-8")
    s = Session()
    assert s.run(root, at(16, "08:05")) == ["day_plan"]
    assert s.run(root, at(16, "11:05")) == ["water:1"]
    assert s.run(root, at(16, "12:05")) == ["recipe_ping:lunch"]
    assert s.run(root, at(16, "12:10")) == []
    assert s.run(root, at(16, "13:05")) == ["meal_ping:lunch"]
    assert "Курка" in s.sent[-1][1]
    assert stored(tmp_path, "tick_state.json")["2026-10-16"] == ["day_plan", "meal_ping:lunch", "recipe_ping:lunch", "water:1"]


def test_run_survives_garbage_in_the_new_files(tmp_path):
    root = agent(tmp_path)
    nd = tmp_path / "nutrition"
    for name in ("menu.json", "water.jsonl", "changes.jsonl", "cart.json"):
        (nd / name).write_text("{broken\n\x00", encoding="utf-8")
    n.save_json(nd / "profile.json", {"settings": "ні", "program": 5, "journey_start": 7, "targets": TARGETS})
    assert Session().run(root, at(16, "08:05")) == ["day_plan"]


def test_purge_trash_runs_once_per_run_and_its_failure_is_ignored(tmp_path, monkeypatch):
    root = agent(tmp_path)
    calls = []
    monkeypatch.setattr(n, "purge_trash", lambda ndir, now: calls.append((ndir, now)))
    Session().run(root, at(16, "08:05"))
    assert len(calls) == 1 and calls[0][0] == tmp_path / "nutrition"

    def boom(ndir, now):
        raise OSError("диск")
    monkeypatch.setattr(n, "purge_trash", boom)
    assert Session().run(root, at(16, "13:05")) == ["meal_ping:lunch"]


def test_purge_trash_runs_even_without_a_schedule(tmp_path, monkeypatch):
    (tmp_path / "nutrition").mkdir()
    calls = []
    monkeypatch.setattr(n, "purge_trash", lambda ndir, now: calls.append(ndir))
    assert Session().run(tmp_path, at(16, "08:05")) == []
    assert calls == [tmp_path / "nutrition"]


def test_nudges_survive_the_state_pruning_and_corrupt_values_are_dropped(tmp_path):
    root = agent(tmp_path)
    n.save_json(tmp_path / "nutrition" / "tick_state.json", {"2026-10-01": ["day_plan"], "nudges": {"log_gap": "2026-10-03"}})
    Session().run(root, at(16, "08:05"))
    assert stored(tmp_path, "tick_state.json") == {"2026-10-16": ["day_plan"], "nudges": {"log_gap": "2026-10-03"}}
    n.save_json(tmp_path / "nutrition" / "tick_state.json", {"nudges": "ні"})
    Session().run(root, at(16, "08:05"))
    assert stored(tmp_path, "tick_state.json") == {"2026-10-16": ["day_plan"]}


def test_intensity_through_run_reads_the_profile(tmp_path):
    root = agent(tmp_path, profile=profile_with(intensity="on_demand"))
    s = Session()
    assert s.run(root, at(16, "08:05")) == [] and s.run(root, at(16, "13:05")) == []
    n.remind_add(root, kind="fridge_check", note="x", at="2026-10-16T14:00", now=at(16, "13:30"))
    assert s.run(root, at(16, "14:05")) == ["followup"]


# ── tick.py --onboarding (форма параметрів у застосунку) ──────────────────────────────────────

class Waker:
    def __init__(self, ready=True, ok=True):
        self.ready, self.ok, self.sent = ready, ok, []

    def onboarding(self, root, env=ENV, now=None):
        return tick.run_onboarding(root, env, now=now or at(16, "10:00"), ready=lambda s: self.ready,
                                   wake=lambda s, t: self.sent.append((s, t)) or self.ok)


def app_change(tmp_path, what="profile_set", detail="стать, вік, зріст, вага, активність", when=None):
    return n.record_change(tmp_path, "app", what, detail, now=when or at(16, "10:00"))


def tick_log(tmp_path):
    return (tmp_path / "nutrition" / "tick.log").read_text(encoding="utf-8")


def test_onboarding_wakes_at_once_without_a_schedule_and_without_the_batching_delay(tmp_path):
    (tmp_path / "nutrition").mkdir()
    app_change(tmp_path)                                               # щойно: app_changes чекав би 10/3 хв
    w = Waker()
    assert w.onboarding(tmp_path) == ["onboarding_params"]
    (session, text), = w.sent
    assert session == "my-agent"
    assert text.startswith("СИСТЕМА-НУТРИЦІОЛОГ onboarding_params: клієнт заповнив анкету (у застосунку) — profile_set: стать, вік, "
                           "зріст, вага, активність. Прочитай nutrition/profile.json і продовжуй знайомство з наступного кроку, "
                           "не перепитуй заповнене.")
    assert text.endswith(" Надішли власнику одне повідомлення інструментом reply (chat_id=555).")
    assert n.pending_changes(tmp_path / "nutrition") == []             # позначено баченими
    assert "woke onboarding_params #1" in tick_log(tmp_path)
    assert w.onboarding(tmp_path) == [] and len(w.sent) == 1           # вдруге — тиша


def test_onboarding_acks_every_change_it_mentioned_and_not_later_ones(tmp_path):
    (tmp_path / "nutrition").mkdir()
    for i in range(3):
        app_change(tmp_path, detail=f"поле {i}")
    w = Waker()
    assert w.onboarding(tmp_path) == ["onboarding_params"]
    assert all(f"поле {i}" in w.sent[0][1] for i in range(3))
    assert n.pending_changes(tmp_path / "nutrition") == []
    app_change(tmp_path, detail="пізніше")
    assert [c["detail"] for c in n.pending_changes(tmp_path / "nutrition")] == ["пізніше"]


def test_onboarding_is_silent_without_pending_changes(tmp_path):
    w = Waker()
    assert w.onboarding(tmp_path) == [] and w.sent == []               # нема навіть теки nutrition
    (tmp_path / "nutrition").mkdir()
    app_change(tmp_path)
    n.ack_changes(tmp_path / "nutrition", 1)
    assert w.onboarding(tmp_path) == [] and w.sent == []
    assert not (tmp_path / "nutrition" / "tick.log").exists()


def test_onboarding_with_a_busy_session_logs_a_note_and_keeps_the_changes(tmp_path):
    (tmp_path / "nutrition").mkdir()
    app_change(tmp_path)
    w = Waker(ready=False)
    assert w.onboarding(tmp_path) == [] and w.sent == []
    assert "onboarding_params: сесія не готова" in tick_log(tmp_path)
    assert len(n.pending_changes(tmp_path / "nutrition")) == 1         # звичайний app_changes ще підхопить
    assert Waker().onboarding(tmp_path) == ["onboarding_params"]


def test_onboarding_failed_wake_keeps_the_changes(tmp_path):
    (tmp_path / "nutrition").mkdir()
    app_change(tmp_path)
    w = Waker(ok=False)
    assert w.onboarding(tmp_path) == []
    assert "не вдалося розбудити onboarding_params" in tick_log(tmp_path)
    assert len(n.pending_changes(tmp_path / "nutrition")) == 1


def test_onboarding_session_name_falls_back_to_tmux_session_then_agent_name_then_the_directory(tmp_path):
    (tmp_path / "nutrition").mkdir()
    for env, expected in (({"TMUX_SESSION": "sess-1", "AGENT_NAME": "a"}, "sess-1"), ({"AGENT_NAME": "a"}, "a"), ({}, tmp_path.name)):
        app_change(tmp_path)
        w = Waker()
        assert w.onboarding(tmp_path, env={"AGENT_TIMEZONE": "Europe/Kyiv", **env}) == ["onboarding_params"]
        assert w.sent[0][0] == expected
        assert "TELEGRAM_OWNER_ID з .env" in w.sent[0][1]


def test_load_env_reads_dotenv_and_the_shell_wins(tmp_path):
    (tmp_path / ".env").write_text("# коментар\nTMUX_SESSION=from-file\nexport AGENT_NAME='quoted'\n"
                                   "TELEGRAM_OWNER_ID=\"777\"\n\nbroken line\n", encoding="utf-8")
    env = tick.load_env(tmp_path, {"TMUX_SESSION": "from-shell"})
    assert env["TMUX_SESSION"] == "from-shell" and env["AGENT_NAME"] == "quoted" and env["TELEGRAM_OWNER_ID"] == "777"
    assert tick.load_env(tmp_path / "нема", {"X": "1"}) == {"X": "1"}


def test_onboarding_cli_runs_as_a_script_with_only_dotenv_and_exits_zero(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path
    (tmp_path / "nutrition").mkdir()
    (tmp_path / ".env").write_text("TMUX_SESSION=eg-test-no-such-session\nTELEGRAM_OWNER_ID=555\n", encoding="utf-8")
    script = Path(tick.__file__)
    env = {k: v for k, v in os.environ.items() if k not in {"AGENT_DIR", "TMUX_SESSION", "AGENT_NAME", "TELEGRAM_OWNER_ID"}}
    env["AGENT_DIR"] = str(tmp_path)

    def go():
        return subprocess.run([sys.executable, str(script), "--onboarding"], cwd=tmp_path, env=env, capture_output=True,
                              text=True, timeout=60)
    assert go().returncode == 0                                        # нема змін — тиша
    n.record_change(tmp_path, "app", "profile_set", "вага", now=at(16, "10:00"))
    done = go()
    assert done.returncode == 0, done.stderr                           # сесії нема — запис у tick.log, не помилка
    assert "onboarding_params: сесія не готова" in tick_log(tmp_path)
    assert len(n.pending_changes(tmp_path / "nutrition")) == 1


# ── tick.py --changes (помітна зміна в застосунку: агент відповідає за хвилину) ───────

def changes_now(root, w, env=ENV, now=None):
    return tick.run_changes(root, env, now=now or at(16, "10:01"), ready=lambda s: w.ready,
                            wake=lambda s, t: w.sent.append((s, t)) or w.ok)


def test_changes_wake_at_once_with_every_unseen_change_in_one_event(tmp_path):
    (tmp_path / "nutrition").mkdir()                                   # ще знайомство: розкладу нема
    app_change(tmp_path, what="water_add", detail="+1 склянка")
    app_change(tmp_path, what="menu_mode", detail="спагеті: замовити")
    w = Waker()
    assert changes_now(tmp_path, w) == ["app_changes"]
    (_, text), = w.sent
    assert text.startswith("СИСТЕМА-НУТРИЦІОЛОГ app_changes: власник змінив у застосунку — water_add: +1 склянка")
    assert "menu_mode: спагеті: замовити" in text and "«Зміни із застосунку»" in text
    assert n.pending_changes(tmp_path / "nutrition") == []
    assert "woke app_changes #1,#2" in tick_log(tmp_path)
    assert changes_now(tmp_path, w) == [] and len(w.sent) == 1         # другий процес тієї ж хвилини — тиша


def test_changes_respect_the_clients_off_switch_and_intensity(tmp_path):
    root = agent(tmp_path, schedule={**SCHEDULE, "off": ["app_changes"]})
    app_change(tmp_path, what="menu_mode", detail="замовити")
    w = Waker()
    assert changes_now(root, w) == [] and w.sent == []
    root = agent(tmp_path, profile=profile_with(intensity="on_demand"))
    assert changes_now(root, w) == [] and w.sent == []
    assert len(n.pending_changes(tmp_path / "nutrition")) == 1


def test_changes_with_a_busy_session_leave_them_for_the_batched_tick(tmp_path):
    (tmp_path / "nutrition").mkdir()
    app_change(tmp_path, what="context_add", detail="поїздка")
    w = Waker(ready=False)
    assert changes_now(tmp_path, w) == [] and w.sent == []
    assert "app_changes: сесія не готова" in tick_log(tmp_path)
    assert len(n.pending_changes(tmp_path / "nutrition")) == 1


# ── серія як у Duolingo і магазини знайомства ───────────────────────────────────

def days_before(k, start=16):
    return [entry(day=f"2026-10-{start - i:02d}") for i in range(1, k + 1)]


def test_streak_info_counts_today_best_milestone_and_what_broke_yesterday():
    s = n.streak_info(["2026-10-10", "2026-10-11", "2026-10-12", "2026-10-13", "2026-10-15"], DAY)
    assert s == {"current": 1, "best": 4, "today": False, "milestone": None, "broken": 0}
    s = n.streak_info(["2026-10-13", "2026-10-14", DAY], DAY)
    assert s["current"] == 1 and s["today"] is True and s["broken"] == 2
    assert n.streak_info(["2026-10-14", "2026-10-15", DAY], DAY)["milestone"] == 3


def test_streak_save_comes_after_dinner_only_when_today_is_still_empty():
    ctx = {"profile": profile_with(), "entries": days_before(5)}
    assert "streak_save" not in keys(due(at(16, "19:40"), ctx, sent={"day_plan"}))
    text = text_of(due(at(16, "19:45"), ctx, sent={"day_plan"}), "streak_save")
    assert "серія 5 днів поспіль" in text and "«Серія» в skills/nutrition/SKILL.md" in text
    logged = {"profile": profile_with(), "entries": days_before(5) + [entry()]}
    assert "streak_save" not in keys(due(at(16, "19:45"), logged, sent={"day_plan"}, summary=LOGGED))
    assert "streak_save" not in keys(due(at(16, "19:45"), {"profile": profile_with(), "entries": []}, sent={"day_plan"}))


def test_streak_save_is_silent_under_a_medical_flag_and_outside_daily_intensity():
    ctx = {"profile": profile_with(), "entries": days_before(3)}
    assert "streak_save" not in keys(due(at(16, "19:45"), ctx, sent={"day_plan"}, targets={**TARGETS, "medical_hold": True}))
    calm = {"profile": profile_with(intensity="important"), "entries": days_before(3)}
    assert "streak_save" not in keys(due(at(16, "19:45"), calm, sent={"day_plan"}))


def test_evening_review_names_the_streak_and_celebrates_a_milestone():
    ctx = {"profile": profile_with(), "entries": days_before(6) + [entry()]}
    text = text_of(due(at(16, "20:25"), ctx, sent={"day_plan"}, summary=LOGGED), "evening_review")
    assert "Серія: 7 днів поспіль — рубіж" in text
    ctx = {"profile": profile_with(), "entries": days_before(3) + [entry()]}
    text = text_of(due(at(16, "20:25"), ctx, sent={"day_plan"}, summary=LOGGED), "evening_review")
    assert "Серія: 4 дні поспіль, це рекорд." in text and "рубіж" not in text


def test_day_plan_says_once_that_yesterday_broke_a_streak_without_reproach():
    ctx = {"profile": profile_with(), "entries": days_before(5, start=15)}       # 10–14 жовтня, 15-те порожнє
    text = text_of(due(at(16, "08:05"), ctx), "day_plan")
    assert "Учора обірвалась серія з 5 днів" in text and "без докорів" in text
    short = {"profile": profile_with(), "entries": days_before(2, start=15)}
    assert "обірвалась" not in text_of(due(at(16, "08:05"), short), "day_plan")


def test_day_plan_asks_for_the_missing_delivery_and_supermarket_until_both_are_connected():
    base = {**profile_with(), "journey_start": "2026-10-14"}
    text = text_of(due(at(16, "08:05"), {"profile": base, "entries": []}), "day_plan")
    assert "доставку (Glovo чи Bolt Food) і супермаркет (Сільпо чи АТБ)" in text
    half = {"profile": {**base, "services": ["silpo"]}, "entries": []}
    text = text_of(due(at(16, "08:05"), half), "day_plan")
    assert "не підключено доставку (Glovo чи Bolt Food)." in text and "супермаркет" not in text
    done = {"profile": {**base, "services": ["atb", "bolt"]}, "entries": []}
    assert "Знайомство ще не завершене" not in text_of(due(at(16, "08:05"), done), "day_plan")
    stop = {"profile": {**base, "settings": {"shop_hints": False}}, "entries": []}
    assert "Знайомство ще не завершене" not in text_of(due(at(16, "08:05"), stop), "day_plan")


def test_shops_missing_needs_one_delivery_and_one_supermarket():
    assert n.shops_missing({}) == ["delivery", "supermarket"]
    assert n.shops_missing({"services": ["glovo", "bolt"]}) == ["supermarket"]
    assert n.shops_missing({"services": ["atb", "glovo"]}) == []
