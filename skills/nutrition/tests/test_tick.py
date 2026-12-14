import json
from datetime import datetime
from zoneinfo import ZoneInfo

import nutrition as n
import tick

KYIV = ZoneInfo("Europe/Kyiv")
SCHEDULE = n.validate_schedule({
    "wake": "07:30", "sleep": "23:00",
    "meals": {"breakfast": "08:00", "lunch": "13:00", "snack": "16:30", "dinner": "19:00"},
    "weekly_day": "fri", "weekly_time": "18:00", "prep_days": ["sun"], "prep_time": "15:00", "summary_day": "mon",
})
EMPTY = {"meals": [], "skipped": [], "protein": 0}
FED = {"meals": ["breakfast", "lunch", "snack", "dinner"], "skipped": [], "protein": 140}
TARGETS = {"kcal": 1940, "protein_g": 135}
HOLD = {"kcal": 1940, "protein_g": 135, "medical_hold": True}
ENV = {"AGENT_TIMEZONE": "Europe/Kyiv", "AGENT_NAME": "my-agent", "TELEGRAM_OWNER_ID": "555"}


def at(day, hhmm):          # 2026-10-16 — п'ятниця, 17 — субота, 18 — неділя (день заготовки), 19 — понеділок
    h, m = map(int, hhmm.split(":"))
    return datetime(2026, 10, day, h, m, tzinfo=KYIV)


def keys(events):
    return [k for k, _ in events]


def due(schedule, now, sent=(), summary=EMPTY, targets=TARGETS, ctx=None):
    return tick.due_events(schedule, now, set(sent), summary, targets, ctx)


def text_of(events, key):
    return dict(events)[key]


def followup_item(**kw):
    return {"id": 1, "kind": "fridge_check", "note": "сковорідка з гречкою", "next_at": "2026-10-16T14:00",
            "every_min": 30, "until": None, "status": "open", "fired": 0, "created": "2026-10-16T13:00:00+03:00", **kw}


def fridge_item(**kw):
    return {"id": 3, "product": "суші", "where": "холодильник", "left": "", "opened": None, "eat_by": "2026-10-17",
            "eat_by_source": "оцінка", "remind_at": None, "status": "active", "asks": 0, "reminded_at": None,
            "closed": None, **kw}


# ── план дня ──────────────────────────────────────────────────────────────────────────────────

def test_day_plan_comes_at_breakfast_once():
    assert keys(due(SCHEDULE, at(16, "08:05"))) == ["day_plan"]
    assert "day_plan" not in keys(due(SCHEDULE, at(16, "08:05"), sent={"day_plan"}))
    assert due(SCHEDULE, at(16, "07:55")) == []                                    # до сніданку — тиша


def test_day_plan_is_sent_even_when_breakfast_is_already_logged():
    done = {"meals": ["breakfast"], "skipped": [], "protein": 25}
    plan = text_of(due(SCHEDULE, at(16, "08:05"), summary=done), "day_plan")
    assert "(вже)" in plan


def test_no_breakfast_means_the_plan_half_an_hour_after_wake_and_no_breakfast_ping():
    no_bf = {**SCHEDULE, "meals": {"lunch": "13:00", "dinner": "19:00"}}
    found = dict(tick.candidates(no_bf, at(16, "06:00")))
    assert found["day_plan"] == at(16, "08:00") and "meal_ping:breakfast" not in found


def test_breakfast_never_gets_a_ping_of_its_own():
    found = dict(tick.candidates(SCHEDULE, at(16, "06:00")))
    assert "meal_ping:breakfast" not in found and {"meal_ping:lunch", "meal_ping:snack", "meal_ping:dinner"} <= set(found)


def test_breakfast_before_wake_never_pings_before_wake():
    odd = {**SCHEDULE, "wake": "08:30"}                                            # сніданок 08:00 раніше за підйом
    assert dict(tick.candidates(odd, at(16, "06:00")))["day_plan"] == at(16, "08:30")


def test_a_stale_event_is_dropped_after_two_hours():
    assert "day_plan" not in keys(due(SCHEDULE, at(16, "10:30")))
    assert "day_plan" in keys(due(SCHEDULE, at(16, "09:59")))


def test_nothing_before_wake_or_after_sleep():
    assert due(SCHEDULE, at(16, "07:00")) == []
    assert due(SCHEDULE, at(16, "22:50")) == []


# ── пінги на прийоми ──────────────────────────────────────────────────────────────────────────

def test_a_ping_for_every_meal_at_the_meal_time():
    for hhmm, meal in (("13:05", "lunch"), ("16:35", "snack"), ("19:05", "dinner")):
        assert f"meal_ping:{meal}" in keys(due(SCHEDULE, at(16, hhmm), sent={"day_plan"})), meal
    assert "meal_ping:lunch" not in keys(due(SCHEDULE, at(16, "12:55"), sent={"day_plan"}))


def test_a_meal_ping_names_the_meal_and_the_protocol():
    text = text_of(due(SCHEDULE, at(16, "13:05"), sent={"day_plan"}), "meal_ping:lunch")
    assert text.startswith("СИСТЕМА-НУТРИЦІОЛОГ meal_ping lunch") and "обід" in text and "13:00" in text
    assert "«Прийом їжі» в skills/nutrition/SKILL.md" in text


def test_a_ping_is_silent_when_the_meal_is_logged_or_skipped():
    logged = {"meals": ["lunch"], "skipped": [], "protein": 40}
    skipped = {"meals": [], "skipped": ["lunch"], "protein": 0}
    for summary in (logged, skipped):
        assert "meal_ping:lunch" not in keys(due(SCHEDULE, at(16, "13:05"), sent={"day_plan"}, summary=summary))


def test_a_ping_survives_a_summary_without_the_skipped_key():
    assert "meal_ping:lunch" in keys(due(SCHEDULE, at(16, "13:05"), sent={"day_plan"}, summary={"meals": [], "protein": 0}))


def test_no_dinner_ping_on_a_prep_day_the_prep_ping_carries_it():
    assert "meal_ping:dinner" not in keys(due(SCHEDULE, at(18, "19:05"), sent={"day_plan", "prep"}))
    assert "meal_ping:lunch" in keys(due(SCHEDULE, at(18, "13:05"), sent={"day_plan"}))
    assert "prep" in keys(due(SCHEDULE, at(18, "14:35"), sent={"day_plan"}))
    assert "meal_ping:dinner" in keys(due(SCHEDULE, at(16, "19:05"), sent={"day_plan"}))


def test_prep_comes_half_an_hour_before_the_prep_time():
    assert "prep" not in keys(due(SCHEDULE, at(18, "14:25"), sent={"day_plan"}, summary=FED))
    text = text_of(due(SCHEDULE, at(18, "14:35"), sent={"day_plan"}, summary=FED), "prep")
    assert "«Заготовка» в skills/nutrition/SKILL.md" in text and "15:00" in text
    assert "prep" not in keys(due(SCHEDULE, at(17, "14:35"), sent={"day_plan"}, summary=FED))


def test_defrost_the_day_before_a_prep_day_is_a_separate_message_after_the_plan():
    assert keys(due(SCHEDULE, at(17, "08:15"), sent={"day_plan"})) == ["defrost"]
    assert "defrost" not in keys(due(SCHEDULE, at(17, "08:05"), sent={"day_plan"}))
    assert "defrost" not in keys(due(SCHEDULE, at(16, "08:15"), sent={"day_plan"}))
    assert "«Розморожування» в skills/nutrition/SKILL.md" in text_of(due(SCHEDULE, at(17, "08:15"), sent={"day_plan"}), "defrost")


def test_weekly_plan_follows_the_day_and_time():
    assert "weekly_plan" in keys(due(SCHEDULE, at(16, "18:05"), sent={"day_plan"}, summary=FED))
    assert "weekly_plan" not in keys(due(SCHEDULE, at(15, "18:05"), sent={"day_plan"}, summary=FED))
    assert "weekly_plan" not in keys(due(SCHEDULE, at(16, "17:55"), sent={"day_plan"}, summary=FED))


def test_there_is_no_separate_weekly_summary_any_more():
    for day in range(15, 22):
        for hhmm in ("08:05", "10:05", "13:05", "18:05"):
            assert "weekly_summary" not in keys(due(SCHEDULE, at(day, hhmm)))


# ── вікно: до ping_until і не далі ────────────────────────────────────────────────────────────

def test_nothing_after_the_effective_ping_until():
    explicit = {**SCHEDULE, "ping_until": "19:30"}
    assert "meal_ping:dinner" in keys(due(explicit, at(16, "19:20"), sent={"day_plan"}))
    assert due(explicit, at(16, "19:40"), sent={"day_plan"}) == []          # дві години свіжості ще не минули, вікно вже закрите
    assert due(SCHEDULE, at(16, "20:40")) == []                              # за замовчуванням — 20:30


def test_the_window_follows_a_late_dinner():
    late = {**SCHEDULE, "meals": {"breakfast": "09:00", "dinner": "21:00"}, "sleep": "23:30"}
    assert "meal_ping:dinner" in keys(due(late, at(16, "21:10"), sent={"day_plan"}))
    assert due(late, at(16, "21:20"), sent={"day_plan"}) == []               # вечеря 21:00 + 15 хв = 21:15 — кінець


def test_sleep_after_midnight_keeps_the_evening_open():
    owl = {**SCHEDULE, "wake": "10:30", "sleep": "01:00", "meals": {"breakfast": "11:00", "dinner": "23:00"}}
    assert "meal_ping:dinner" in keys(due(owl, at(16, "23:10"), sent={"day_plan"}))
    assert due(owl, at(17, "03:00")) == []


def test_a_dinner_after_midnight_is_still_the_same_client_day():
    owl = {**SCHEDULE, "wake": "10:30", "sleep": "02:30", "meals": {"breakfast": "11:00", "dinner": "00:30"}}
    assert "meal_ping:dinner" in keys(due(owl, at(17, "00:40"), sent={"day_plan"}))
    assert due(owl, at(17, "00:50"), sent={"day_plan"}) == []                 # вікно до 00:45


def test_the_day_plan_of_a_late_riser_waits_for_his_breakfast():
    owl = {**SCHEDULE, "wake": "10:30", "sleep": "02:00", "meals": {"breakfast": "11:00", "lunch": "15:00", "dinner": "19:30"}}
    assert due(owl, at(16, "08:00")) == [] and due(owl, at(16, "10:40")) == []
    assert keys(due(owl, at(16, "11:05"))) == ["day_plan"]


# ── вимкнене й медичне ────────────────────────────────────────────────────────────────────────

def test_switched_off_events_never_fire():
    off = {**SCHEDULE, "off": ["meal_ping", "day_plan"]}
    assert due(off, at(16, "08:05")) == []
    assert not [k for k in keys(due(off, at(16, "13:05"))) if k.startswith("meal_ping")]


def test_medical_hold_keeps_plans_but_never_counts():
    assert "day_plan" in keys(due(SCHEDULE, at(16, "08:05"), targets=HOLD))
    assert not [k for k in keys(due(SCHEDULE, at(16, "13:05"), targets=HOLD)) if k.startswith("meal_ping")]
    enabled = {**SCHEDULE, "off": []}
    short = {"meals": ["dinner"], "skipped": [], "protein": 10}
    assert "protein_evening" not in keys(due(enabled, at(16, "20:20"), sent={"day_plan"}, summary=short, targets=HOLD))
    assert "prep" in keys(due(SCHEDULE, at(18, "14:35"), sent={"day_plan"}, targets=HOLD))
    assert "defrost" in keys(due(SCHEDULE, at(17, "08:15"), sent={"day_plan"}, targets=HOLD))


def test_medical_hold_day_plan_has_no_numbers_and_no_weigh_in():
    ctx = {"yesterday": {"date": "2026-10-18", "kcal": 1850, "protein": 120, "meals": ["lunch"], "skipped": []},
           "fridge": [fridge_item(eat_by="2026-10-19")]}
    text = text_of(due(SCHEDULE, at(19, "08:05"), targets=HOLD, ctx=ctx), "day_plan")
    assert "ккал" not in text and "підсумок тижня" not in text and "зважитись" not in text
    assert "#3" in text and "суші" in text                                   # холодильник — не підрахунок


def test_protein_evening_is_off_by_default_and_works_when_switched_on():
    short = {"meals": ["dinner"], "skipped": [], "protein": 50}
    enough = {"meals": ["dinner"], "skipped": [], "protein": 120}
    assert "protein_evening" not in keys(due(SCHEDULE, at(16, "20:20"), sent={"day_plan"}, summary=short))
    on = {**SCHEDULE, "off": []}
    assert keys(due(on, at(16, "20:20"), sent={"day_plan"}, summary=short)) == ["protein_evening"]
    assert "protein_evening" not in keys(due(on, at(16, "20:20"), sent={"day_plan"}, summary=enough))
    assert "50 г з 135 г" in text_of(due(on, at(16, "20:20"), sent={"day_plan"}, summary=short), "protein_evening")


# ── порядок усередині тіку ────────────────────────────────────────────────────────────────────

def test_day_plan_first_then_followup_and_spoilage_then_the_rest_by_time():
    sched = {**SCHEDULE, "meals": {"breakfast": "12:30", "lunch": "13:00", "dinner": "19:00"}}
    ctx = {"fridge": [fridge_item(remind_at="2026-10-16T13:00")],
           "followups": [followup_item(next_at="2026-10-16T13:00")]}
    assert keys(due(sched, at(16, "13:05"), ctx=ctx)) == ["day_plan", "followup", "spoil", "meal_ping:lunch"]


# ── нагадування (followup) ────────────────────────────────────────────────────────────────────

def test_followup_fires_when_due_and_not_before():
    ctx = {"followups": [followup_item(next_at="2026-10-16T14:00")]}
    assert "followup" not in keys(due(SCHEDULE, at(16, "13:55"), sent={"day_plan"}, ctx=ctx))
    text = text_of(due(SCHEDULE, at(16, "14:00"), sent={"day_plan"}, ctx=ctx), "followup")
    assert "#1" in text and "fridge_check" in text and "сковорідка з гречкою" in text
    assert "«Нагадування» в skills/nutrition/SKILL.md" in text


def test_followup_ignores_closed_items_and_the_hours_outside_the_window():
    done = followup_item(status="done")
    carried = followup_item(status="carried")
    assert "followup" not in keys(due(SCHEDULE, at(16, "14:00"), sent={"day_plan"}, ctx={"followups": [done, carried]}))
    morning = {"followups": [followup_item(next_at="2026-10-16T06:00")]}
    assert "followup" not in keys(due(SCHEDULE, at(16, "07:00"), ctx=morning))          # до плану дня — тиша
    assert "followup" in keys(due(SCHEDULE, at(16, "08:05"), sent={"day_plan"}, ctx=morning))     # а далі — тієї ж миті


def test_one_followup_event_lists_everything_that_is_due():
    ctx = {"followups": [followup_item(), followup_item(id=2, kind="cart_pending", note="кошик")]}
    text = text_of(due(SCHEDULE, at(16, "14:05"), sent={"day_plan"}, ctx=ctx), "followup")
    assert "#1" in text and "#2" in text and "cart_pending" in text


def test_a_followup_past_its_until_is_not_sent_but_carried():
    late = followup_item(next_at="2026-10-16T19:00", until="2026-10-16T19:30")
    assert "followup" in keys(due(SCHEDULE, at(16, "19:20"), sent={"day_plan"}, ctx={"followups": [late]}))
    assert "followup" not in keys(due(SCHEDULE, at(16, "19:40"), sent={"day_plan"}, ctx={"followups": [late]}))
    rolled = tick.roll_followups([late], at(16, "19:40"), SCHEDULE)
    assert rolled[0]["status"] == "carried" and late["status"] == "open"           # оригінал не міняємо


def test_a_followup_without_until_stops_at_the_end_of_the_window():
    item = followup_item(next_at="2026-10-16T20:20")
    assert "followup" in keys(due(SCHEDULE, at(16, "20:25"), sent={"day_plan"}, ctx={"followups": [item]}))
    assert tick.roll_followups([item], at(16, "20:40"), SCHEDULE)[0]["status"] == "carried"
    assert tick.roll_followups([item], at(16, "20:25"), SCHEDULE)[0]["status"] == "open"


def test_the_day_plan_lists_only_what_was_carried_over():
    ctx = {"followups": [followup_item(id=1, status="done", note="закрите"),
                         followup_item(id=2, next_at="2026-10-17T19:00", note="на вечір"),
                         followup_item(id=3, status="carried", note="лишилось")]}
    text = text_of(due(SCHEDULE, at(17, "08:05"), ctx=ctx), "day_plan")
    assert "лишилось" in text and "закрите" not in text and "на вечір" not in text


def test_an_item_for_tomorrow_is_not_carried_today():
    tomorrow = followup_item(next_at="2026-10-17T19:00")
    assert tick.roll_followups([tomorrow], at(16, "23:30"), SCHEDULE)[0]["status"] == "open"
    assert tick.roll_followups([tomorrow], at(18, "09:00"), SCHEDULE)[0]["status"] == "carried"


def test_carried_followups_ride_in_the_next_day_plan():
    carried = followup_item(status="carried", next_at="2026-10-16T19:00")
    text = text_of(due(SCHEDULE, at(17, "08:05"), ctx={"followups": [carried]}), "day_plan")
    assert "fridge_check" in text and "сковорідка з гречкою" in text
    stale_open = followup_item(next_at="2026-10-16T19:00")                                # таймер не встиг переписати статус
    assert "сковорідка з гречкою" in text_of(due(SCHEDULE, at(17, "08:05"), ctx={"followups": [stale_open]}), "day_plan")
    quiet = {**SCHEDULE, "off": ["followup", "protein_evening"]}
    assert "сковорідка" not in text_of(due(quiet, at(17, "08:05"), ctx={"followups": [carried]}), "day_plan")


# ── псується ──────────────────────────────────────────────────────────────────────────────────

def test_spoil_waits_for_remind_at_and_is_not_repeated():
    item = fridge_item(remind_at="2026-10-16T14:00")
    assert "spoil" not in keys(due(SCHEDULE, at(16, "13:55"), sent={"day_plan"}, summary=FED, ctx={"fridge": [item]}))
    events = due(SCHEDULE, at(16, "14:05"), sent={"day_plan"}, summary=FED, ctx={"fridge": [item]})
    assert keys(events) == ["spoil"]
    assert "#3" in events[0][1] and "суші" in events[0][1] and "завтра" in events[0][1]
    assert "«Псується» в skills/nutrition/SKILL.md" in events[0][1]
    stamped = fridge_item(remind_at="2026-10-16T14:00", reminded_at="2026-10-16T14:00:05+03:00")
    assert "spoil" not in keys(due(SCHEDULE, at(16, "14:10"), sent={"day_plan"}, summary=FED, ctx={"fridge": [stamped]}))


def test_spoil_only_concerns_active_items_with_a_reminder():
    others = [fridge_item(id=1, remind_at="2026-10-16T14:00", status="closed"),
              fridge_item(id=2, remind_at="2026-10-16T14:00", status="plan", eat_by=None),
              fridge_item(id=4, remind_at=None)]
    assert "spoil" not in keys(due(SCHEDULE, at(16, "14:05"), sent={"day_plan"}, summary=FED, ctx={"fridge": others}))
    quiet = {**SCHEDULE, "off": ["spoil", "protein_evening"]}
    due_item = fridge_item(remind_at="2026-10-16T14:00")
    assert "spoil" not in keys(due(quiet, at(16, "14:05"), sent={"day_plan"}, summary=FED, ctx={"fridge": [due_item]}))


# ── текст плану дня ───────────────────────────────────────────────────────────────────────────

YESTERDAY = {"date": "2026-10-15", "kcal": 1850, "protein": 120, "meals": ["breakfast", "lunch", "dinner"],
             "skipped": ["snack"]}


def test_day_plan_carries_yesterday_the_fridge_and_the_protocol():
    ctx = {"yesterday": YESTERDAY,
           "fridge": [fridge_item(id=3, product="суші", eat_by="2026-10-17"),
                      fridge_item(id=5, product="сир", eat_by="2026-10-16T20:00", asks=2),
                      fridge_item(id=6, product="курка", eat_by="2026-10-20"),
                      fridge_item(id=7, product="борщ", eat_by="2026-10-15"),
                      fridge_item(id=8, product="олія", status="nonperishable", eat_by=None)]}
    text = text_of(due(SCHEDULE, at(16, "08:05"), ctx=ctx), "day_plan")
    assert text.startswith("СИСТЕМА-НУТРИЦІОЛОГ day_plan")
    assert "1850 з 1940 ккал" in text and "білок 120 з 135 г" in text and "перекус" in text
    assert "#3 суші — завтра" in text and "#5 сир — сьогодні до 20:00" in text and "asks 2" in text
    assert "#7 борщ — прострочено" in text
    assert "курка" not in text and "олія" not in text
    assert text.endswith("Протокол — «План дня» в skills/nutrition/SKILL.md.")
    assert "\n" not in text


def test_day_plan_without_data_is_just_the_nudge():
    text = text_of(due(SCHEDULE, at(16, "08:05")), "day_plan")
    assert "Вчора" not in text and "Псується" not in text and "підсумок тижня" not in text
    assert text.endswith("skills/nutrition/SKILL.md.")


def test_day_plan_on_the_summary_day_asks_for_the_week_and_the_weigh_in():
    monday = text_of(due(SCHEDULE, at(19, "08:05")), "day_plan")
    assert "підсумок тижня" in monday and "зважитись натщесерце" in monday
    assert "підсумок тижня" not in text_of(due(SCHEDULE, at(16, "08:05")), "day_plan")
    no_summary = {**SCHEDULE, "summary_day": None}
    assert "підсумок тижня" not in text_of(due(no_summary, at(19, "08:05")), "day_plan")


def test_day_plan_mentions_todays_prep_and_tomorrows_defrost_in_one_line():
    sunday = text_of(due(SCHEDULE, at(18, "08:05")), "day_plan")
    assert "заготовка" in sunday and "15:00" in sunday and "розморожування" not in sunday
    saturday = text_of(due(SCHEDULE, at(17, "08:05")), "day_plan")
    assert "розморожування" in saturday
    friday = text_of(due(SCHEDULE, at(16, "08:05")), "day_plan")
    assert "заготовк" not in friday and "розморож" not in friday
    no_prep = {**SCHEDULE, "off": ["prep", "defrost", "protein_evening"]}
    assert "заготовк" not in text_of(due(no_prep, at(18, "08:05")), "day_plan")
    assert "розморож" not in text_of(due(no_prep, at(17, "08:05")), "day_plan")


def test_day_plan_stays_one_short_line_however_much_there_is_to_say():
    many = [fridge_item(id=i, product=f"дуже довга назва продукту номер {i}", eat_by="2026-10-16", asks=2) for i in range(1, 40)]
    pending = [followup_item(id=i, status="carried", note="довга примітка " * 10) for i in range(1, 15)]
    ctx = {"yesterday": YESTERDAY, "fridge": many, "followups": pending}
    text = text_of(due(SCHEDULE, at(19, "08:05"), ctx=ctx), "day_plan")
    assert len(text) <= 800 and "\n" not in text and "…" in text
    assert "Вчора" in text and "підсумок тижня" in text                               # головне не з'їдено списками
    assert text.endswith("Протокол — «План дня» в skills/nutrition/SKILL.md.")


def test_text_from_the_files_cannot_break_the_line():
    ctx = {"fridge": [fridge_item(product="суші\nще рядок {x} \t\x07")],
           "followups": [followup_item(status="carried", note="a\r\nb")]}
    text = text_of(due(SCHEDULE, at(17, "08:05"), ctx=ctx), "day_plan")
    assert "\n" not in text and "\r" not in text and "\x07" not in text and "\t" not in text


def test_long_names_from_the_files_are_cut_in_the_line():
    ctx = {"fridge": [fridge_item(product="а" * 80)], "followups": [followup_item(status="carried", note="б" * 120)]}
    text = text_of(due(SCHEDULE, at(17, "08:05"), ctx=ctx), "day_plan")
    assert "а" * 31 not in text and "б" * 51 not in text and "…" in text


def test_every_text_carries_the_sentinel_and_the_protocol_phrase():
    for event, template in tick.TEXTS.items():
        assert template.startswith(tick.SENTINEL + " " + event)
        if event != "onboarding_params":                       # разова подія `tick.py --onboarding`, без «Протокол — …»
            assert "Протокол — «" in template and "в skills/nutrition/SKILL.md" in template


# ── run: файли, стан, журнал ──────────────────────────────────────────────────────────────────

def make_agent(tmp_path, schedule=SCHEDULE):
    d = tmp_path / "nutrition"
    d.mkdir()
    if schedule is not None:
        (d / "schedule.json").write_text(json.dumps(schedule), encoding="utf-8")
    (d / "profile.json").write_text(json.dumps({"targets": TARGETS}), encoding="utf-8")
    return tmp_path


class Session:
    def __init__(self, ready=True):
        self.ready, self.sent = ready, []

    def run(self, root, now, env=ENV):
        return tick.run(root, env, now=now, ready=lambda s: self.ready, wake=lambda s, t: self.sent.append((s, t)) or True)


def stored(tmp_path, name):
    return json.loads((tmp_path / "nutrition" / name).read_text(encoding="utf-8"))


def test_run_wakes_once_and_remembers(tmp_path):
    root = make_agent(tmp_path)
    s = Session()
    first, second = s.run(root, at(16, "08:05")), s.run(root, at(16, "08:10"))
    assert first == ["day_plan"] and second == []
    session, text = s.sent[0]
    assert session == "my-agent" and text.startswith("СИСТЕМА-НУТРИЦІОЛОГ day_plan")
    assert "reply" in text and "chat_id=555" in text
    assert stored(tmp_path, "tick_state.json") == {"2026-10-16": ["day_plan"]}


def test_run_sends_one_event_per_tick_in_order(tmp_path):
    root = make_agent(tmp_path, {**SCHEDULE, "meals": {"breakfast": "12:30", "lunch": "13:00", "dinner": "19:00"}})
    s = Session()
    assert [s.run(root, at(16, "13:05")), s.run(root, at(16, "13:10")), s.run(root, at(16, "13:15"))] == \
        [["day_plan"], ["meal_ping:lunch"], []]


def test_busy_session_keeps_the_event_for_the_next_tick_and_says_so_once(tmp_path):
    root = make_agent(tmp_path)
    busy, free = Session(ready=False), Session()
    assert busy.run(root, at(16, "08:05")) == [] and busy.run(root, at(16, "08:10")) == []
    assert free.run(root, at(16, "08:15")) == ["day_plan"]
    log = (tmp_path / "nutrition" / "tick.log").read_text(encoding="utf-8").splitlines()
    assert len([line for line in log if "відкладено" in line]) == 1 and "day_plan" in log[0] and "зайнята" in log[0]
    assert "woke day_plan" in log[-1]


def test_a_failed_wake_is_logged_and_retried(tmp_path):
    root = make_agent(tmp_path)
    assert tick.run(root, ENV, now=at(16, "08:05"), ready=lambda s: True, wake=lambda s, t: False) == []
    assert tick.run(root, ENV, now=at(16, "08:10"), ready=lambda s: True, wake=lambda s, t: True) == ["day_plan"]
    log = (tmp_path / "nutrition" / "tick.log").read_text(encoding="utf-8")
    assert "не вдалося" in log and "woke day_plan" in log


def test_every_wake_leaves_a_line_in_tick_log(tmp_path):
    root = make_agent(tmp_path)
    Session().run(root, at(16, "08:05"))
    lines = (tmp_path / "nutrition" / "tick.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1 and lines[0].startswith("2026-10-16T08:05") and "woke day_plan" in lines[0]


def test_tick_log_keeps_the_last_300_lines(tmp_path):
    root = make_agent(tmp_path)
    (tmp_path / "nutrition" / "tick.log").write_text("\n".join(f"old {i}" for i in range(400)) + "\n", encoding="utf-8")
    Session().run(root, at(16, "08:05"))
    lines = (tmp_path / "nutrition" / "tick.log").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 300 and lines[0] == "old 101" and "woke day_plan" in lines[-1]


def test_silent_without_a_schedule(tmp_path):
    root = make_agent(tmp_path, schedule=None)
    s = Session()
    assert s.run(root, at(16, "08:05"), env={}) == []
    assert not (tmp_path / "nutrition" / "tick.log").exists()


def test_corrupt_files_do_not_crash_the_timer(tmp_path):
    root = make_agent(tmp_path)
    nd = tmp_path / "nutrition"
    (nd / "tick_state.json").write_text("{\"2026-10-16\": [", encoding="utf-8")
    (nd / "fridge.json").write_text("{\"items\": [", encoding="utf-8")
    (nd / "followups.json").write_text("\x00\x00", encoding="utf-8")
    (nd / "log.jsonl").write_text("{broken\n[]\n", encoding="utf-8")
    s = Session()
    assert s.run(root, at(16, "08:05")) == ["day_plan"]
    assert (nd / "fridge.json").read_text(encoding="utf-8") == "{\"items\": ["            # чужого не переписуємо
    (nd / "schedule.json").write_text("{\"wake\": ", encoding="utf-8")
    assert s.run(root, at(16, "13:05")) == []


def test_files_with_the_wrong_shape_do_not_crash_the_timer(tmp_path):
    root = make_agent(tmp_path)
    nd = tmp_path / "nutrition"
    n.save_json(nd / "fridge.json", {"items": [{"id": "x", "product": None, "eat_by": 5, "remind_at": [], "status": "active"},
                                                7, "s", {"id": 2, "product": "суші", "eat_by": "ніколи", "remind_at": "колись",
                                                        "status": "active"}]})
    n.save_json(nd / "followups.json", {"items": [{"id": 1, "kind": "x", "next_at": 5, "status": "open"}, 3,
                                                   {"id": 2, "kind": "fridge_check", "next_at": "завтра", "status": "open"}]})
    n.save_json(nd / "profile.json", {"targets": {"kcal": "багато", "protein_g": None}})
    assert Session().run(root, at(16, "08:05")) == ["day_plan"]


def test_changing_the_schedule_midday_keeps_the_pings_still_ahead_of_today(tmp_path):
    root = make_agent(tmp_path)
    s = Session()
    assert s.run(root, at(16, "13:05")) == ["meal_ping:lunch"]
    (tmp_path / "nutrition" / "schedule.json").write_text(
        json.dumps({**SCHEDULE, "meals": {**SCHEDULE["meals"], "snack": "17:30"}}), encoding="utf-8")   # о 13:49 перекус зсунули
    assert s.run(root, at(16, "16:35")) == []                                       # старий час уже не діє
    assert s.run(root, at(16, "17:35")) == ["meal_ping:snack"]                      # а новий — того ж дня, не «завтра»


def test_medical_hold_does_not_silence_food_safety_reminders(tmp_path):
    root = make_agent(tmp_path)
    (tmp_path / "nutrition" / "profile.json").write_text(json.dumps({"targets": {**TARGETS, "medical_hold": True}}), encoding="utf-8")
    n.fridge_add(root, {"product": "суші", "eat_by": "2026-10-17", "remind_at": "2026-10-16T09:00"})
    n.remind_add(root, kind="fridge_check", note="x", at="2026-10-16T10:30", now=at(16, "09:30"))
    s = Session()
    assert s.run(root, at(16, "10:30")) == ["followup"]
    assert s.run(root, at(16, "10:35")) == ["spoil"]


def test_a_schedule_file_with_the_wrong_types_is_ignored_not_fatal(tmp_path):
    for number, broken in enumerate(({"meals": 5}, {"prep_days": 7}, {"off": 3}, {"wake": 7}, {"meals": ["lunch"]})):
        (tmp_path / str(number)).mkdir()
        root = make_agent(tmp_path / str(number), {**SCHEDULE, **broken})
        assert Session().run(root, at(16, "08:05")) == []


def test_a_schedule_file_with_old_event_names_still_works(tmp_path):
    root = make_agent(tmp_path, {**SCHEDULE, "off": ["meal_check", "morning_menu"]})
    s = Session()
    assert s.run(root, at(16, "08:05")) == [] and s.run(root, at(16, "13:05")) == []


def test_after_midnight_belongs_to_the_same_client_day_for_the_sent_state(tmp_path):
    owl = {**SCHEDULE, "wake": "10:30", "sleep": "02:30", "meals": {"breakfast": "11:00", "dinner": "00:30"}}
    root = make_agent(tmp_path, owl)
    s = Session()
    assert s.run(root, at(17, "00:35")) == ["meal_ping:dinner"]                       # 00:35 — ще доба 16-го
    assert list(stored(tmp_path, "tick_state.json")) == ["2026-10-16"]
    assert s.run(root, at(17, "00:40")) == []                                          # вечерю вдруге не шлемо
    assert s.run(root, at(17, "00:50")) == []                                          # вікно закрите о 00:45
    assert list(stored(tmp_path, "tick_state.json")) == ["2026-10-16"]


def test_old_days_are_pruned_from_the_state(tmp_path):
    root = make_agent(tmp_path)
    n.save_json(tmp_path / "nutrition" / "tick_state.json", {"2026-10-01": ["day_plan"], "2026-10-12": ["day_plan"], "bad": 5})
    Session().run(root, at(16, "08:05"))
    assert sorted(stored(tmp_path, "tick_state.json")) == ["2026-10-12", "2026-10-16"]


def test_day_plan_reports_yesterdays_biological_day(tmp_path):
    root = make_agent(tmp_path)
    n.log_add(root, meal="lunch", what="борщ", kcal=700, protein=30, now=at(16, "13:30"))
    n.log_add(root, meal="dinner", what="паста", kcal=800, protein=40, now=at(16, "19:30"))
    n.log_add(root, meal="snack", what="йогурт", kcal=150, protein=10, now=at(17, "00:30"))     # після опівночі — ще 16-те
    s = Session()
    assert s.run(root, at(17, "08:05")) == ["day_plan"]
    text = s.sent[0][1]
    assert "Вчора: 1650 з 1940 ккал, білок 80 з 135 г" in text and len(text) < 900


def test_day_plan_line_with_the_reply_suffix_stays_under_nine_hundred(tmp_path):
    root = make_agent(tmp_path)
    for i in range(1, 30):
        n.fridge_add(root, {"product": f"продукт з довгою назвою {i}", "eat_by": "2026-10-16"})
    for i in range(10):
        n.remind_add(root, kind="custom", note="примітка " * 10, at="2026-10-15T19:00", now=at(15, "18:00"))
    s = Session()
    s.run(root, at(16, "08:05"))
    assert len(s.sent[0][1]) < 900 and "\n" not in s.sent[0][1]


def test_a_followup_repeats_every_thirty_minutes_then_rides_in_tomorrows_plan(tmp_path):
    root = make_agent(tmp_path)
    n.remind_add(root, kind="fridge_check", note="сковорідка з гречкою", at="2026-10-16T15:00", every=30,
                 until="20:30", now=at(16, "14:00"))
    s = Session()
    assert s.run(root, at(16, "15:00")) == ["followup"]
    item = stored(tmp_path, "followups.json")["items"][0]
    assert item["fired"] == 1 and item["next_at"] == "2026-10-16T15:30" and item["status"] == "open"
    assert s.run(root, at(16, "15:05")) == []
    assert s.run(root, at(16, "15:30")) == ["followup"]
    assert stored(tmp_path, "followups.json")["items"][0]["next_at"] == "2026-10-16T16:00"
    assert s.run(root, at(16, "20:00")) == ["followup"]                              # таймер був завалений: пропущені кроки не повторюємо
    item = stored(tmp_path, "followups.json")["items"][0]
    assert item["fired"] == 3 and item["next_at"] == "2026-10-16T20:30"
    assert s.run(root, at(16, "20:30")) == ["followup"]                               # до кінця вікна включно
    assert s.run(root, at(16, "21:05")) == []
    assert stored(tmp_path, "followups.json")["items"][0]["status"] == "carried"
    assert s.run(root, at(17, "08:05")) == ["day_plan"]
    plan = s.sent[-1][1]
    assert "fridge_check" in plan and "сковорідка з гречкою" in plan
    assert stored(tmp_path, "followups.json")["items"][0]["status"] == "done"          # у плані згадано — більше не повертається
    before = len(s.sent)
    s.run(root, at(17, "08:10"))                                                       # субота: тут буде розморожування, але не сковорідка
    assert all("сковорідка" not in text for _, text in s.sent[before:])


def test_a_one_shot_followup_is_done_after_it_fires(tmp_path):
    root = make_agent(tmp_path)
    n.remind_add(root, kind="delivery_labels", note="доставка", at="2026-10-16T15:10", now=at(16, "13:00"))
    s = Session()
    assert s.run(root, at(16, "15:10")) == ["followup"]
    item = stored(tmp_path, "followups.json")["items"][0]
    assert item["status"] == "done" and item["fired"] == 1
    assert s.run(root, at(16, "15:15")) == []


def test_a_followup_closed_by_the_agent_never_fires(tmp_path):
    root = make_agent(tmp_path)
    n.remind_add(root, kind="fridge_check", note="x", at="2026-10-16T15:10", every=30, now=at(16, "13:00"))
    n.remind_done(root, kind="fridge_check")
    assert Session().run(root, at(16, "15:10")) == []


def test_spoil_fires_once_and_stamps_the_item(tmp_path):
    root = make_agent(tmp_path)
    n.log_add(root, meal="lunch", what="x", kcal=500, protein=30, day="2026-10-16", now=at(16, "13:30"))
    n.log_add(root, meal="breakfast", what="x", kcal=400, protein=30, day="2026-10-16", now=at(16, "08:30"))
    n.fridge_add(root, {"product": "суші", "eat_by": "2026-10-17", "remind_at": "2026-10-16T14:00"})
    s = Session()
    assert s.run(root, at(16, "14:00")) == ["spoil"]
    assert stored(tmp_path, "fridge.json")["items"][0]["reminded_at"].startswith("2026-10-16T14:00")
    assert "суші" in s.sent[0][1]
    assert s.run(root, at(16, "14:05")) == [] and s.run(root, at(16, "14:10")) == []
    n.fridge_update(root, 1, {"remind_at": "2026-10-16T18:00"})       # нова мить — знову можна
    assert s.run(root, at(16, "18:05")) == ["spoil"]


def test_the_day_plan_already_reminded_about_what_was_overdue_for_a_reminder(tmp_path):
    root = make_agent(tmp_path)
    n.fridge_add(root, {"product": "суші", "eat_by": "2026-10-17", "remind_at": "2026-10-16T07:00"})
    n.fridge_add(root, {"product": "сир", "eat_by": "2026-10-17", "remind_at": "2026-10-16T16:00"})
    s = Session()
    assert s.run(root, at(16, "08:05")) == ["day_plan"]
    assert "суші" in s.sent[0][1] and "сир" in s.sent[0][1]
    items = stored(tmp_path, "fridge.json")["items"]
    assert items[0]["reminded_at"] and items[1]["reminded_at"] is None                    # лише те, чия година вже минула
    assert s.run(root, at(16, "08:10")) == []                                             # другого нагадування одразу після плану немає


def test_a_followup_in_the_quiet_hours_is_carried_without_a_word(tmp_path):
    root = make_agent(tmp_path)
    n.remind_add(root, kind="fridge_check", note="x", at="2026-10-16T23:40", now=at(16, "22:40"))
    s = Session()
    assert s.run(root, at(16, "23:45")) == []
    assert stored(tmp_path, "followups.json")["items"][0]["status"] == "carried"
    assert s.sent == []


def test_the_window_gates_firing_but_housekeeping_still_runs(tmp_path):
    root = make_agent(tmp_path)
    n.remind_add(root, kind="fridge_check", note="x", at="2026-10-16T19:00", until="19:30", now=at(16, "18:00"))
    assert Session().run(root, at(17, "03:00")) == []
    assert stored(tmp_path, "followups.json")["items"][0]["status"] == "carried"
