#!/usr/bin/env python3
"""Нутриціолог пише першим за розкладом клієнта (RULES.md §1). Таймер — раз на 5 хв.

Розклад — nutrition/schedule.json, записаний на онбордингу. Чи писати, вирішує цей скрипт без моделі: «обід уже в
щоденнику», «що псується», «нагадування настало» видно з файлів. Агента будимо лише тоді, коли повідомлення справді
потрібне: у його tmux-сесію падає «СИСТЕМА-НУТРИЦІОЛОГ <подія>…», і він пише клієнту сам за skills/nutrition/SKILL.md.

Події (по одній за тік; порядок: day_plan, followup, spoil, далі за часом):
  day_plan    на час сніданку (без сніданку — підйом + 30 хв); завжди, навіть якщо сніданок уже зʼїдено. Несе дані:
              вчорашню біодобу, що псується, заготовку/розморожування, прапорець підсумку тижня, лишені нагадування.
  meal_ping   обід, перекус, вечеря — на час прийому; мовчить, якщо прийом уже в щоденнику (зʼїдено чи пропущено).
              У день заготовки вечері нема: її несе prep.
  prep        у дні заготовки за 30 хв до prep_time.      defrost  напередодні заготовки, через 10 хв після плану дня.
  weekly_plan меню на тиждень і кошик.                     protein_evening  за замовчуванням вимкнено.
  spoil       позиція холодильника дійшла до remind_at.    followup  настав next_at нагадування з `remind add`.

v2: recipe_ping:<прийом> (рецепт за 60–90 хв до прийому з меню «готую»), menu_defrost (сон − 3 год,
  якщо завтра в меню є розморозка), evening_review (вечір, якщо сьогодні були записи), water:<n> (вода — лише коли відстає
  від норми), log_gap (2 біодоби без записів і повідомлень), pause_offer (7 діб без вхідних — і далі тиша до нового
  вхідного), app_changes (зміни із застосунку, тапи збираються в одне), goal_review (раз на місяць — чи ціль ще актуальна),
  support, streak_save (через 45 хв після вечері, якщо серія ≥ 1 дня, а сьогодні ще жодного запису — як у Duolingo:
  порожня доба обнуляє серію). Інтенсивність (settings.intensity) відсікає події за n.INTENSITY_EVENTS; followup дозволений завжди.

Поза розкладом (`tick.py --onboarding`, його запускає застосунок одразу після збереження форми параметрів):
  onboarding_params  клієнт заповнив анкету у вашому застосунку — будимо сесію негайно, щоб агент продовжив знайомство з наступного
              кроку, не чекаючи пакування `app_changes` (10/3 хв) і навіть без schedule.json. Зміни позначаються баченими.
Поза розкладом (`tick.py --changes`, застосунок запускає його за хвилину після помітної зміни — меню, ціль, контекст, вага):
  app_changes  те саме, що й на тіку, але одразу, без пакування й без schedule.json; дрібниці (вода, галочка в кошику)
              лишаються пачкою на тіку. app_changes у `off` чи інтенсивність без нього — тиша.

Мовчить: до плану дня й після кінця пінгів (nutrition.effective_ping_until: не пізніше за сон − 30 хв); після кінця пінгів
без розкладу; подія вимкнена клієнтом; запланована подія вже була сьогодні; від її часу минуло понад 2 год
(план опівдні гірше, ніж жодного). Сесія зайнята — подія чекає наступного тіку. Медичний прапорець — без підрахунку:
ні meal_ping, ні protein_evening, ні цифр у плані дня.

Кожне пробудження — рядок у nutrition/tick.log (останні 300): агент відповідає на «чому ти не нагадала?» з нього.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import nutrition as n  # noqa: E402

WINDOW = timedelta(hours=2)             # скільки запланована подія лишається свіжою
PREP_LEAD = timedelta(minutes=30)       # пінг заготовки — за 30 хв до prep_time
DEFROST_LAG = timedelta(minutes=10)     # розморожування — окремим повідомленням через 10 хв після плану дня
PROTEIN_SHORT = 0.7
LINE_MAX = 800                          # знаків у рядку події; з REPLY < ~900 (рядок падає в tmux одним шматком)
LOG_KEEP = 300
PAUSE_AFTER_MS = 7 * 86400 * 1000       # стільки без вхідних від власника — пропонуємо паузу
GAP_DAYS = 2                            # стільки біодоб без записів і без вхідних — одне легке повідомлення
GAP_CAP = 60                            # глибше назад не дивимось (і не повторюємо нудж на «вічній» прогалині)
CHANGE_OLDEST = timedelta(minutes=10)   # зміни із застосунку: найстаріша має полежати стільки...
CHANGE_NEWEST = timedelta(minutes=3)    # ...а найновіша — стільки (тапи збираються в одне повідомлення)
WATER_AT = ("11:00", "15:00", "18:00")  # контрольні точки води на осі доби клієнта
GAP_LAG = timedelta(minutes=15)         # log_gap — окремим повідомленням через 15 хв після плану дня
REVIEW_EVERY_DAYS = 30                  # goal_review: раз на 30 діб від створення анкети чи попереднього перегляду
SUPPORT_EVERY_DAYS = 14                 # support: не частіше за раз на 14 діб
CONTEXT_HINT_EVERY_DAYS = 7             # підказка про «Контекст» в плані дня: раз на 7 діб
PLATEAU_DAYS = 14                       # плато ваги: ≥3 зважування, що охоплюють щонайменше стільки діб
PLATEAU_KG = 0.3                        # ...а зміна між першим і останнім менша за це
STREAK_SAVE_LAG = timedelta(minutes=45)  # streak_save — через 45 хв після вечері, якщо за день жодного запису
SHOP_WORDS = {"delivery": "доставку (Glovo чи Bolt Food)", "supermarket": "супермаркет (Сільпо чи АТБ)"}
PLATEAU_LOOKBACK = 28                   # зважування старші за стільки діб не рахуємо
DIARY_DAYS, DIARY_EMPTY = 7, 4          # support: ≥4 з останніх 7 біодоб без жодного прийому, хоча меню є
GOAL_REVIEW_LAG = timedelta(hours=3)    # goal_review — через 3 год після плану дня
SUPPORT_LAG = timedelta(hours=4)        # support — через 4 год після плану дня (не в один тік з goal_review)
WATER_BEHIND = 0.6                      # пишемо, коли випито менше за цю частку «пропорції норми на цей час»
# Hooks route a self-inject by this word (hooks/context_injector.py, ctx_core.SELF_INJECT_SENTINELS): without it
# the turn is treated as terminal and the agent is told NOT to answer in Telegram.
SENTINEL = "СИСТЕМА-НУТРИЦІОЛОГ"
REPLY = " Надішли власнику одне повідомлення інструментом reply (chat_id={chat})."
# A medical flag means no deficit and no counting (spec §8): plans and shopping only, no «what did you eat?».
COUNTING_EVENTS = {"meal_ping", "protein_evening", "streak_save"}   # серія — тиск на «записуй їжу»: не під прапорцем
DATA_DRIVEN = {"followup", "spoil", "app_changes"}     # стан у fridge/followups/changes, а не в tick_state.json
MEAL_NAMES = {"breakfast": "сніданок", "lunch": "обід", "dinner": "вечеря", "snack": "перекус"}
TEXTS = {
    "day_plan": "СИСТЕМА-НУТРИЦІОЛОГ day_plan: час плану дня.{data} Протокол — «План дня» в skills/nutrition/SKILL.md.",
    "meal_ping": "СИСТЕМА-НУТРИЦІОЛОГ meal_ping {meal}: час {name} ({at}), цього прийому в щоденнику ще немає.{menu} Протокол — "
                 "«Прийом їжі» в skills/nutrition/SKILL.md.",
    "prep": "СИСТЕМА-НУТРИЦІОЛОГ prep: сьогодні заготовка о {at}; цей пінг несе й вечерю. Протокол — «Заготовка» в "
            "skills/nutrition/SKILL.md.",
    "defrost": "СИСТЕМА-НУТРИЦІОЛОГ defrost: завтра заготовка — час розморожувати мʼясо. Протокол — «Розморожування» в "
               "skills/nutrition/SKILL.md.",
    "weekly_plan": "СИСТЕМА-НУТРИЦІОЛОГ weekly_plan: меню на тиждень і кошик. Протокол — «Тиждень» в "
                   "skills/nutrition/SKILL.md.",
    "spoil": "СИСТЕМА-НУТРИЦІОЛОГ spoil: час подбати про те, що псується — {items}. Протокол — «Псується» в "
             "skills/nutrition/SKILL.md.",
    "followup": "СИСТЕМА-НУТРИЦІОЛОГ followup: час нагадати — {items}. Протокол — «Нагадування» в "
                "skills/nutrition/SKILL.md.",
    "protein_evening": "СИСТЕМА-НУТРИЦІОЛОГ protein_evening: білка за день {protein} г з {target} г. Протокол — «Білок "
                       "увечері» в skills/nutrition/SKILL.md.",
    "recipe_ping": "СИСТЕМА-НУТРИЦІОЛОГ recipe_ping {meal}: за {lead} хв {name} ({at}); за меню — {dish} (~{cook} хв, готуєш сам). "
                   "Запропонуй кнопки «Рецепт / Замінити / Сьогодні замовлю». Протокол — «Рецепт перед прийомом» в "
                   "skills/nutrition/SKILL.md.",
    "menu_defrost": "СИСТЕМА-НУТРИЦІОЛОГ menu_defrost: у завтрашньому меню є страви, які треба розморозити — {items}. Протокол — "
                    "«Розморозка з меню» в skills/nutrition/SKILL.md.",
    "evening_review": "СИСТЕМА-НУТРИЦІОЛОГ evening_review: час вечірнього підсумку дня.{data} Протокол — «Вечірній підсумок» в "
                      "skills/nutrition/SKILL.md.",
    "water": "СИСТЕМА-НУТРИЦІОЛОГ water {n}: випито {drunk} мл із {norm} мл (≈{glasses} склянок по {glass} мл), за часом доби це "
             "відставання. Протокол — «Вода» в skills/nutrition/SKILL.md.",
    "log_gap": "СИСТЕМА-НУТРИЦІОЛОГ log_gap: уже {days} доби без записів у щоденнику й без повідомлень від власника — одне легке "
               "повідомлення без докорів. Протокол — «Тиша в щоденнику» в skills/nutrition/SKILL.md.",
    "pause_offer": "СИСТЕМА-НУТРИЦІОЛОГ pause_offer: понад тиждень без повідомлень від власника — одна пропозиція паузи, далі "
                   "мовчи, доки не напише сам. Протокол — «Пропозиція паузи» в skills/nutrition/SKILL.md.",
    "goal_review": "СИСТЕМА-НУТРИЦІОЛОГ goal_review: минуло понад місяць, як клієнт востаннє дивився на свою ціль «{goal}» — "
                   "одне питання, чи вона ще актуальна. Протокол — «Перегляд цілі» в skills/nutrition/SKILL.md.",
    "support": "СИСТЕМА-НУТРИЦІОЛОГ support: {reason}. Без докорів, одна конкретна дрібниця. Протокол — «Підтримка» в "
               "skills/nutrition/SKILL.md.",
    "streak_save": "СИСТЕМА-НУТРИЦІОЛОГ streak_save: серія {streak} {days} поспіль, а сьогодні в щоденнику ще жодного запису — "
                   "один запис до кінця дня її зберігає, інакше завтра почнеться з нуля. Протокол — «Серія» в "
                   "skills/nutrition/SKILL.md.",
    "app_changes": "СИСТЕМА-НУТРИЦІОЛОГ app_changes: власник змінив у застосунку — {items}. Протокол — «Зміни із застосунку» в "
                   "skills/nutrition/SKILL.md.",
    # Не за розкладом: `tick.py --onboarding` (run_onboarding), одразу після форми параметрів у застосунку.
    "onboarding_params": "СИСТЕМА-НУТРИЦІОЛОГ onboarding_params: клієнт заповнив анкету (у застосунку) — {items}. Прочитай "
                         "nutrition/profile.json і продовжуй знайомство з наступного кроку, не перепитуй заповнене.",
}


# ── розрахунок доби ───────────────────────────────────────────────────────────────────────────

def _at(now: datetime, hhmm: str) -> datetime:
    h, m = (int(x) for x in hhmm.split(":"))
    return now.replace(hour=h, minute=m, second=0, microsecond=0)


def _day_bounds(schedule: dict, now: datetime) -> tuple[datetime, datetime]:
    """(підйом, сон) для «сьогоднішнього» дня клієнта. Сон після опівночі належить попередньому дню."""
    wake, sleep = _at(now, schedule["wake"]), _at(now, schedule["sleep"])
    if sleep <= wake:                       # лягає після опівночі
        if now < sleep:                     # уже ніч після опівночі: день почався вчора
            wake -= timedelta(days=1)
        else:
            sleep += timedelta(days=1)
    return wake, sleep


def _place(wake: datetime, hhmm: str) -> datetime:
    """Година доби → момент у добі клієнта, що почалась о `wake` (та сама вісь, що й у nutrition.on_axis)."""
    base = wake.replace(hour=0, minute=0)
    return base + timedelta(minutes=n.on_axis(n.minutes(hhmm), wake.hour * 60 + wake.minute))


def _plan_time(schedule: dict, wake: datetime) -> datetime:
    breakfast = (schedule.get("meals") or {}).get("breakfast")
    return _place(wake, breakfast) if breakfast else wake + timedelta(minutes=30)


def _until(schedule: dict, wake: datetime) -> datetime:
    """Кінець пінгів цієї доби."""
    return _place(wake, n.effective_ping_until(schedule))


def candidates(schedule: dict, now: datetime, ctx: dict | None = None) -> list[tuple[str, datetime]]:
    """(ключ події, коли) на сьогодні для запланованих подій. Ключ унікальний у межах доби клієнта: пінги
    прийомів несуть назву прийому. spoil і followup тут нема — вони керуються даними, а не годинником."""
    wake, _ = _day_bounds(schedule, now)
    plan_at, until = _plan_time(schedule, wake), _until(schedule, wake)
    today, tomorrow = n.DAYS[wake.weekday()], n.DAYS[(wake.weekday() + 1) % 7]
    prep_days = schedule.get("prep_days") or []
    meals = schedule.get("meals") or {}
    out = [("day_plan", plan_at)]
    for meal in ("lunch", "snack", "dinner"):            # сніданок несе план дня
        if meals.get(meal) and not (meal == "dinner" and today in prep_days):     # у день заготовки вечерю несе prep
            out.append((f"meal_ping:{meal}", _place(wake, meals[meal])))
    if today in prep_days:
        out.append(("prep", _place(wake, schedule["prep_time"]) - PREP_LEAD))
    if tomorrow in prep_days:
        out.append(("defrost", plan_at + DEFROST_LAG))
    if today == schedule.get("weekly_day"):
        out.append(("weekly_plan", _place(wake, schedule["weekly_time"])))
    evening = _place(wake, meals["dinner"]) + timedelta(minutes=90) if meals.get("dinner") else until
    out.append(("protein_evening", min(evening, until - timedelta(minutes=15))))
    if ctx is not None:
        out += _extra_candidates(schedule, now, ctx, wake, plan_at, until)
    return out


# ── дані з файлів (читаємо недовірливо: зіпсоване не валить таймер) ──────────────────────────────

def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _clean(value, width: int = 60) -> str:
    """Один рядок без керівних символів: текст з файлів потрапляє в рядок для tmux."""
    text = "".join(ch for ch in " ".join(str(value if value is not None else "").split()) if ch.isprintable())
    return text if len(text) <= width else text[: width - 1].rstrip() + "…"


def _naive(value) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip()).replace(tzinfo=None)
    except ValueError:
        return None


def _item_until(item: dict, schedule: dict) -> datetime | None:
    """Кінець життя нагадування: власний `until`, але не пізніше за кінець пінгів тієї доби, на яку припадає next_at."""
    nxt = _naive(item.get("next_at"))
    if nxt is None:
        return None
    hour, minute = divmod(n.minutes(schedule["wake"]), 60)
    wake = datetime.fromisoformat(n.bio_day(nxt, schedule)).replace(hour=hour, minute=minute)
    end = _until(schedule, wake)
    own = _naive(item.get("until"))
    return min(own, end) if own else end


def roll_followups(items: list[dict], now: datetime, schedule: dict) -> list[dict]:
    """Відкрите нагадування після свого `until` (за замовчуванням — кінця пінгів) не шлемо, а переносимо на завтра:
    status carried. Повертає копії, оригінали не міняє."""
    now_n = now.replace(tzinfo=None)
    out = []
    for item in items:
        if item.get("status") == "open":
            until = _item_until(item, schedule)
            if until is not None and now_n > until:
                item = {**item, "status": "carried"}
        out.append(item)
    return out


def _due_followups(items: list[dict], now: datetime, schedule: dict) -> list[dict]:
    now_n = now.replace(tzinfo=None)
    out = []
    for item in items:
        if item.get("status") != "open" or not isinstance(item.get("id"), int):
            continue
        at, until = _naive(item.get("next_at")), _item_until(item, schedule)
        if at is not None and until is not None and at <= now_n <= until:
            out.append(item)
    return out


def _due_spoil(items: list[dict], now: datetime) -> list[dict]:
    now_n = now.replace(tzinfo=None)
    out = []
    for item in items:
        remind = _naive(item.get("remind_at"))
        if (item.get("status") == "active" and isinstance(item.get("id"), int) and not item.get("reminded_at")
                and remind is not None and remind <= now_n):
            out.append(item)
    return sorted(out, key=lambda i: (str(i.get("remind_at")), i["id"]))


def _when_words(eat_by, today: str) -> str:
    stamp = eat_by if isinstance(eat_by, str) else ""
    day, tail = stamp[:10], stamp[11:16]
    clock = f" до {tail}" if re.fullmatch(r"\d\d:\d\d", tail) else ""
    tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    if day < today:
        return f"прострочено {day}"
    if day == today:
        return "сьогодні" + clock
    return ("завтра" if day == tomorrow else day) + clock


def _fridge_line(item: dict, today: str) -> str:
    asks = _int(item.get("asks"))
    return (f"#{_int(item.get('id'))} {_clean(item.get('product'), 30)} — {_when_words(item.get('eat_by'), today)}"
            + (f" (asks {asks})" if asks > 0 else ""))


def _list(lines: list[str], limit: int) -> tuple[str, int]:
    """«a; b; c» не довше за `limit` знаків (разом із «; …» наприкінці, якщо не все влізло).
    Повертає (текст, скільки позицій увійшло)."""
    shown, used = [], 0
    for line in lines:
        cost = len(line) + (2 if shown else 0)
        if used + cost > limit - 3:
            break
        shown.append(line)
        used += cost
    return "; ".join(shown) + ("; …" if len(shown) < len(lines) else ""), len(shown)


# ── v2: меню, вода, відтік, зміни із застосунку ─────────────────────────────────────────

def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _safe(fn, default=None):
    """Хелпер nutrition.py на зіпсованих даних не має права покласти таймер."""
    try:
        return fn()
    except Exception:                       # noqa: BLE001 — будь-яка поломка даних = «нема даних»
        return default


def _settings(ctx: dict) -> dict:
    profile = _dict(ctx.get("profile"))
    return _safe(lambda: _dict(n.settings_of(profile)), None) or _safe(lambda: _dict(n.settings_of({})), {})


def _dishes(ctx: dict, day: str) -> list[dict]:
    menu = _dict(ctx.get("menu"))
    rows = _safe(lambda: n.menu_day(menu, day), []) or []
    return [d for d in rows if isinstance(d, dict)] if isinstance(rows, list) else []


def _meal_dish(ctx: dict, day: str, meal: str) -> dict | None:
    """Страва меню на прийом, яку ще не зʼїдено й не пропущено."""
    for dish in _dishes(ctx, day):
        if dish.get("meal") == meal and dish.get("status") not in ("done", "skipped"):
            return dish
    return None


def _cook_min(dish: dict) -> int:
    return max(0, _int(dish.get("cook_min")))


def _pause(ctx: dict, now: datetime) -> tuple[bool, bool, int | None]:
    """(тиша після пропозиції паузи, пора пропонувати паузу, час останнього вхідного в мс)."""
    inbound = _dict(ctx.get("inbound"))
    last = inbound.get("last")
    last = last if isinstance(last, int) and not isinstance(last, bool) else None
    marker = _dict(ctx.get("nudges")).get("pause_offer")
    marker = marker if isinstance(marker, int) and not isinstance(marker, bool) else None
    quiet = marker is not None and (last is None or last <= marker)         # нового вхідного ще нема — мовчимо
    due = (last is not None and not quiet and marker != last and now.timestamp() * 1000 - last >= PAUSE_AFTER_MS)
    return quiet, due, last


def _gap(ctx: dict, today: str) -> tuple[str, int] | None:
    """(перша доба прогалини, скільки біодоб підряд) — якщо щоденник і чат мовчать ≥ GAP_DAYS біодоб до вчора включно."""
    profile, inbound, entries = _dict(ctx.get("profile")), ctx.get("inbound"), ctx.get("entries")
    if not isinstance(inbound, dict) or not isinstance(entries, list) or not isinstance(inbound.get("days"), (set, frozenset)):
        return None                                                          # невідомо = не нагадуємо
    start = profile.get("journey_start") or _dict(profile.get("onboarding")).get("at")
    try:
        first = date.fromisoformat(str(start)[:10])
        day = date.fromisoformat(today) - timedelta(days=1)
    except ValueError:
        return None
    active = {e.get("date") for e in entries if isinstance(e, dict)} | set(inbound["days"])
    if today in active:
        return None
    run = 0
    while day >= first and run < GAP_CAP and day.isoformat() not in active:
        run += 1
        day -= timedelta(days=1)
    if run < GAP_DAYS or run >= GAP_CAP:
        return None
    return (date.fromisoformat(today) - timedelta(days=run)).isoformat(), run


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _nudge_age(ctx: dict, name: str, today: str) -> int | None:
    """Скільки діб тому поставлено маркер `name` у state["nudges"] (None — не ставили чи там не дата)."""
    day = _day(_dict(ctx.get("nudges")).get(name))
    return (date.fromisoformat(today) - day).days if day else None


def _streak_now(ctx: dict, today: str) -> dict | None:
    entries = ctx.get("entries")
    if not isinstance(entries, list):
        return None                                                       # невідомо = не нагадуємо
    return n.streak_info((e.get("date") for e in entries if isinstance(e, dict)), today)


def _days_word(k: int) -> str:
    return "день" if k % 10 == 1 and k % 100 != 11 else "дні" if 2 <= k % 10 <= 4 and not 12 <= k % 100 <= 14 else "днів"


def _streak_tail(ctx: dict, today: str) -> str:
    """Серія в рядку вечірнього підсумку: рубіж — відзначити одним рядком, інакше просто число."""
    info = _streak_now(ctx, today)
    if not info or not info["today"] or info["current"] < 2:
        return ""
    k = info["current"]
    if info["milestone"]:
        return f" Серія: {k} {_days_word(k)} поспіль — рубіж, відзнач одним теплим рядком (🔥)."
    best = f", рекорд {info['best']}" if info["best"] > k else (", це рекорд" if k >= 3 else "")
    return f" Серія: {k} {_days_word(k)} поспіль{best}."


def _goal_review(ctx: dict, today: str) -> str | None:
    """Ціль словами клієнта, якщо настав час її переглянути: є анкета з ціллю, минуло ≥ 30 діб від попереднього
    перегляду або — вперше — від початку клієнта (`journey_start`, інакше від завершення онбордингу)."""
    profile = _dict(ctx.get("profile"))
    goal = profile.get("goal")
    if goal not in n.GOALS:
        return None
    age = _nudge_age(ctx, "goal_review", today)
    if age is None:
        base = _day(profile.get("journey_start")) or _day(_dict(profile.get("onboarding")).get("at"))
        if base is None:
            return None                                       # коли створено анкету — невідомо: не нагадуємо
        age = (date.fromisoformat(today) - base).days
    if age < REVIEW_EVERY_DAYS:
        return None
    return _clean(profile.get("goal_words") or n.GOAL_WORDS.get(goal), 50)


def _plateau(ctx: dict, today: str) -> int | None:
    """Плато ваги при цілі lose/gain: ≥ 3 зважування за останні 28 діб, що охоплюють ≥ 14 діб, останнє — не старше
    7 діб, а різниця між першим і останнім < 0,3 кг (і розмах < 1 кг, щоб не лічити стрибок і повернення плато).
    Повертає, скільки діб охоплено."""
    if _dict(ctx.get("profile")).get("goal") not in ("lose", "gain") or not isinstance(ctx.get("weights"), list):
        return None
    end = date.fromisoformat(today)
    points = sorted((d, float(r["kg"])) for r in ctx["weights"] if isinstance(r, dict)
                    and isinstance(r.get("kg"), (int, float)) and not isinstance(r.get("kg"), bool)
                    for d in [_day(r.get("date"))] if d and 0 <= (end - d).days <= PLATEAU_LOOKBACK)
    if len(points) < 3:
        return None
    span = (points[-1][0] - points[0][0]).days
    kgs = [kg for _, kg in points]
    if (span < PLATEAU_DAYS or (end - points[-1][0]).days > 7 or abs(kgs[-1] - kgs[0]) >= PLATEAU_KG
            or max(kgs) - min(kgs) >= 1.0):
        return None
    return span


def _diary_gap(ctx: dict, today: str) -> int | None:
    """Скільки з останніх 7 біодоб (до вчора) без жодного прийому, якщо їх ≥ 4 і меню на ці дні є. Менш ніж 7 діб
    знайомства — не рахуємо; прогалину, яку вже несе log_gap, — теж."""
    entries = ctx.get("entries")
    start = _day(_dict(ctx.get("profile")).get("journey_start"))
    if not isinstance(entries, list) or start is None or _gap(ctx, today):
        return None
    end = date.fromisoformat(today)
    days = [(end - timedelta(days=i)).isoformat() for i in range(1, DIARY_DAYS + 1)]
    if start > end - timedelta(days=DIARY_DAYS) or not any(_dishes(ctx, d) for d in [*days, today]):
        return None
    logged = {e.get("date") for e in entries if isinstance(e, dict) and (e.get("kind") or "meal") == "meal"}
    empty = sum(1 for d in days if d not in logged)
    return empty if empty >= DIARY_EMPTY else None


def _support(ctx: dict, today: str, numbers: bool) -> str | None:
    """Причина підтримки (рядок для агента) — не частіше за раз на 14 діб: плато ваги (лише з цифрами) або діра в щоденнику."""
    age = _nudge_age(ctx, "support", today)
    if age is not None and age < SUPPORT_EVERY_DAYS:
        return None
    span = _plateau(ctx, today) if numbers else None
    if span is not None:
        return f"вага майже не рухається вже {span} діб при цілі «{_clean(_dict(ctx.get('profile')).get('goal'), 10)}»"
    empty = _diary_gap(ctx, today)
    if empty is not None:
        return f"меню на тиждень є, але {empty} з останніх {DIARY_DAYS} діб без жодного запису в щоденнику"
    return None


def _extra_candidates(schedule: dict, now: datetime, ctx: dict, wake: datetime, plan_at: datetime,
                      until: datetime) -> list[tuple[str, datetime]]:
    """Нові події v2: час тут, а все, що залежить від випитого/записаного/summary, — у _collect."""
    out: list[tuple[str, datetime]] = []
    st = _settings(ctx)
    today = n.bio_day(now, schedule)
    tomorrow = (date.fromisoformat(today) + timedelta(days=1)).isoformat()
    meals, prep_days = schedule.get("meals") or {}, schedule.get("prep_days") or []
    weekday = n.DAYS[wake.weekday()]
    if st.get("meal_reminders") is not False:
        for meal in ("breakfast", "lunch", "snack", "dinner"):
            if not meals.get(meal) or (meal == "dinner" and weekday in prep_days):      # у день заготовки вечерю несе prep
                continue
            dish = _meal_dish(ctx, today, meal)
            if not dish or dish.get("mode") != "cook":
                continue
            when = _place(wake, meals[meal]) - timedelta(minutes=90 if _cook_min(dish) >= 45 else 60)
            if meal == "breakfast" and when < plan_at:                    # раніше за план дня не пишемо: сніданок несе він
                continue
            out.append((f"recipe_ping:{meal}", when))
    if any(d.get("defrost") is True for d in _dishes(ctx, tomorrow)):
        _, sleep = _day_bounds(schedule, now)
        out.append(("menu_defrost", min(sleep - timedelta(hours=3), until - timedelta(minutes=20))))
    evening = _place(wake, meals["dinner"]) + timedelta(minutes=90) if meals.get("dinner") else until - timedelta(minutes=45)
    out.append(("evening_review", min(evening, until - timedelta(minutes=10))))
    save_at = _place(wake, meals["dinner"]) + STREAK_SAVE_LAG if meals.get("dinner") else until - timedelta(minutes=90)
    out.append(("streak_save", min(save_at, until - timedelta(minutes=30))))   # умова (сьогодні порожньо) — у _collect
    water = _dict(st.get("water"))
    if water.get("enabled"):
        for i in range(max(0, min(_int(water.get("reminders")), len(WATER_AT)))):
            at = _place(wake, WATER_AT[i])
            if plan_at <= at <= until:
                out.append((f"water:{i + 1}", at))
    if _gap(ctx, today):
        out.append(("log_gap", plan_at + GAP_LAG))
    if _pause(ctx, now)[1]:
        out.append(("pause_offer", plan_at))
    if _goal_review(ctx, today):
        out.append(("goal_review", min(plan_at + GOAL_REVIEW_LAG, until - timedelta(minutes=20))))
    out.append(("support", min(plan_at + SUPPORT_LAG, until - timedelta(minutes=25))))   # умови (цифри під hold) — у _collect
    return out


# ── текст плану дня ───────────────────────────────────────────────────────────────────────────

def _remind_due(item: dict, now_n: datetime) -> bool:
    remind = _naive(item.get("remind_at"))
    return remind is not None and remind <= now_n and not item.get("reminded_at")


def _day_plan(schedule: dict, now: datetime, wake: datetime, summary: dict, targets: dict, ctx: dict, off: set,
              hold: bool) -> tuple[str, dict]:   # hold: без цифр (медичний прапорець або settings.no_numbers)
    """Рядок для агента з усіма даними дня: щоб до плану не знадобився жоден додатковий виклик."""
    today, now_n = n.bio_day(now, schedule), now.replace(tzinfo=None)
    weekday, tomorrow = n.DAYS[wake.weekday()], n.DAYS[(wake.weekday() + 1) % 7]
    prep_days = schedule.get("prep_days") or []
    fridge = [] if "spoil" in off else n.fridge_due_items(ctx.get("fridge") or [], today)
    carried = [] if "followup" in off else [i for i in roll_followups(ctx.get("followups") or [], now, schedule)
                                            if i.get("status") == "carried" and isinstance(i.get("id"), int)]
    yesterday = ctx.get("yesterday")
    listed: dict[str, list] = {}

    def fridge_part(room: int) -> str | None:
        text, shown = _list([_fridge_line(i, today) for i in fridge], room - 11)
        listed["fridge"] = fridge[:shown]
        return f"Псується: {text}." if shown else None

    def yesterday_part(room: int) -> str | None:
        if hold or not isinstance(yesterday, dict):                 # з медичним прапорцем цифр не називаємо
            return None
        kcal, protein = _int(yesterday.get("kcal")), _int(yesterday.get("protein"))
        goal_kcal, goal_protein = _int(targets.get("kcal")), _int(targets.get("protein_g"))
        text = f"Вчора: {kcal} з {goal_kcal} ккал" if goal_kcal else f"Вчора: {kcal} ккал"
        text += f", білок {protein} з {goal_protein} г" if goal_protein else f", білок {protein} г"
        skipped = [MEAL_NAMES.get(m, str(m)) for m in yesterday.get("skipped") or []]
        text += f"; пропущено: {', '.join(skipped)}." if skipped else "."
        return text if len(text) <= room else None

    def prep_part(room: int) -> str | None:
        lines = []
        if "prep" not in off and weekday in prep_days:
            lines.append(f"Сьогодні заготовка о {schedule['prep_time']} — одним рядком у плані, деталі окремим пінгом.")
        if "defrost" not in off and tomorrow in prep_days:
            lines.append("Сьогодні розморожування мʼяса під завтрашню заготовку — одним рядком, деталі окремим пінгом.")
        text = " ".join(lines)
        return text if text and len(text) <= room else None

    def week_part(room: int) -> str | None:
        if hold or not (schedule.get("summary_day") and weekday == schedule["summary_day"]):
            return None
        text = "Сьогодні підсумок тижня: абзацом після плану (week, weight trend) і проханням зважитись натщесерце."
        return text if len(text) <= room else None

    def carried_part(room: int) -> str | None:
        lines = [_clean(i.get("kind"), 20) + (f" — {_clean(i.get('note'), 50)}" if i.get("note") else "") for i in carried]
        text, shown = _list(lines, room - 19)
        listed["carried"] = carried[:shown]
        return f"Лишилось з учора: {text}." if shown else None

    def breakfast_part(room: int) -> str | None:
        text = "Сніданок уже в щоденнику — познач «(вже)»."
        return text if "breakfast" in (summary.get("meals") or []) and len(text) <= room else None

    def menu_part(room: int) -> str | None:
        if "recipe_ping" in off or _settings(ctx).get("meal_reminders") is False:
            return None
        dish = _meal_dish(ctx, today, "breakfast")
        if not dish or dish.get("mode") != "cook":                  # рецепт сніданку: окремого пінгу до плану дня не буває
            return None
        text = (f"Сніданок за меню: {_clean(dish.get('dish'), 40)} (~{_cook_min(dish)} хв, готуєш сам) — запропонуй кнопки "
                "«Рецепт / Замінити / Сьогодні замовлю».")
        return text if len(text) <= room else None

    def context_part(room: int) -> str | None:
        """Раз на 7 діб, з третьої доби від початку клієнта (`journey_start`): «Контекст» порожнє — одна підказка
        спитати про найближчий тиждень."""
        items, start = ctx.get("context"), _day(_dict(ctx.get("profile")).get("journey_start"))
        age = _nudge_age(ctx, "context_hint", today)
        if (not isinstance(items, list) or items or start is None or (date.fromisoformat(today) - start).days < 2
                or (age is not None and age < CONTEXT_HINT_EVERY_DAYS)):
            return None
        text = ("Підказка: «Контекст» порожнє — спитай одним реченням, чи не буде найближчим часом чогось особливого "
                "(відрядження, гості, застуда), і запиши через context add.")
        return text if len(text) <= room else None

    def streak_part(room: int) -> str | None:
        """Учора серія обірвалась (≥ 3 днів) — одним рядком без докорів: сьогоднішній запис починає нову."""
        info = _streak_now(ctx, today)
        if hold or not info or info["broken"] < 3:
            return None
        k = info["broken"]
        text = (f"Учора обірвалась серія з {k} {_days_word(k)} — одним рядком без докорів: сьогоднішній запис почне "
                f"нову (рекорд {info['best']}).")
        return text if len(text) <= room else None

    def shops_part(room: int) -> str | None:
        """Знайомство не завершене, поки нема однієї доставки й одного супермаркету — нагадка в плані дня (вимикається settings.shop_hints = false)."""
        profile = _dict(ctx.get("profile"))
        missing = (n.shops_missing(profile) if profile.get("journey_start") and _settings(ctx).get("shop_hints") is not False
                   else [])
        if not missing:
            return None
        what = " і ".join(SHOP_WORDS[k] for k in missing)
        text = (f"Знайомство ще не завершене: не підключено {what}. Наприкінці плану одним рядком запропонуй вказати "
                "(`profile set` → `services`), без тиску.")
        return text if len(text) <= room else None

    def fact_part(room: int) -> str | None:
        if not ctx.get("root"):
            return None
        fact = _safe(lambda: n.fact_of_day(ctx["root"], today, _dict(ctx.get("profile"))))
        text = f"Факт дня (можна вплести одним реченням): {_clean(fact.get('text'), 200)}" if isinstance(fact, dict) else ""
        return text if text and len(text) <= room else None

    # Пріоритет, коли рядок задовгий (їжа, що псується, важливіша за все), не збігається з порядком читання.
    caps = {"fridge": 320, "yesterday": 170, "week": 130, "prep": 230, "carried": 200, "breakfast": 60,
            "menu": 150, "streak": 140, "shops": 230, "context": 190, "fact": 260}
    builders = {"fridge": fridge_part, "yesterday": yesterday_part, "week": week_part, "prep": prep_part,
                "carried": carried_part, "breakfast": breakfast_part, "menu": menu_part, "streak": streak_part,
                "shops": shops_part,
                "context": context_part, "fact": fact_part}
    room = LINE_MAX - len(TEXTS["day_plan"].format(data=""))
    got: dict[str, str] = {}
    for name in ("fridge", "yesterday", "week", "prep", "carried", "breakfast", "menu", "streak", "shops", "context",
                 "fact"):
        text = builders[name](min(caps[name], room - 1))
        if text:
            got[name] = text
            room -= len(text) + 1
    fx = {"reminded": [i["id"] for i in listed.get("fridge", []) if "fridge" in got and _remind_due(i, now_n)
                       and isinstance(i.get("id"), int)],
          "done": [i["id"] for i in listed.get("carried", []) if "carried" in got]}
    if "context" in got:
        fx["nudges"] = {"context_hint": today}                      # підказка раз на 7 діб — після вдалого пробудження
    reading_order = ("yesterday", "fridge", "prep", "week", "carried", "breakfast", "menu", "streak", "context", "shops",
                     "fact")
    data = "".join(" " + got[name] for name in reading_order if name in got)
    return TEXTS["day_plan"].format(data=data), fx


# ── що настало ────────────────────────────────────────────────────────────────────────────────

def _collect(schedule: dict, now: datetime, sent: set[str], summary: dict, targets: dict,
             ctx: dict | None) -> list[tuple[str, str, dict]]:
    """(ключ, рядок для агента, що відмітити після пробудження) у порядку відправки."""
    ctx = ctx or {}
    wake, sleep = _day_bounds(schedule, now)
    plan_at, until = _plan_time(schedule, wake), _until(schedule, wake)
    if not (plan_at <= now <= until):
        return []
    st, profile = _settings(ctx), _dict(ctx.get("profile"))
    off = set(schedule.get("off") or [])
    hold = bool(targets.get("medical_hold"))
    no_numbers = bool(st.get("no_numbers"))
    if hold:
        off |= COUNTING_EVENTS | {"water"}                  # медичний прапорець: ні підрахунку, ні «пий більше»
    if no_numbers:
        off.add("protein_evening")
    if hold or no_numbers:
        off.add("goal_review")                              # розмова про ціль по вазі — не під прапорцем і не в режимі без цифр
    # Інтенсивність і тиша після пропозиції паузи відсікають усе, крім нагадувань, які клієнт поставив сам.
    allowed = _safe(lambda: n.INTENSITY_EVENTS.get(st.get("intensity")))
    if allowed is not None:
        off |= set(n.EVENTS) - set(allowed) - {"followup"}
    quiet, pause_due, last_in = _pause(ctx, now)
    if quiet:
        off |= set(n.EVENTS) - {"followup"}
    pause_due = pause_due and "pause_offer" not in off
    if pause_due:
        off.add("log_gap")                                   # пауза важливіша за легкий нудж
    eaten = set(summary.get("meals") or []) | set(summary.get("skipped") or [])
    protein, goal = _int(summary.get("protein")), _int(targets.get("protein_g"))
    today = n.bio_day(now, schedule)
    day_plan_hold = hold or no_numbers

    plan = None
    rest = []
    for key, when in sorted(candidates(schedule, now, ctx), key=lambda kv: kv[1]):
        event, _, meal = key.partition(":")
        if key in sent or event in off or not (when <= now < when + WINDOW):
            continue
        if event == "day_plan":
            if pause_due:                                    # день починає пропозиція паузи, а не план дня
                continue
            text, fx = _day_plan(schedule, now, wake, summary, targets, ctx, off, day_plan_hold)
            plan = (key, text, fx)
        elif event == "meal_ping":
            if meal in eaten:
                continue
            dish = _meal_dish(ctx, today, meal)
            menu = ""
            if dish and _clean(dish.get("dish"), 50):
                menu = f" За меню: {_clean(dish.get('dish'), 50)}." + (
                    " Це «готую»: спитай «Як вийшло? Залишилось?»." if dish.get("mode") == "cook" else "")
            rest.append((key, TEXTS["meal_ping"].format(meal=meal, name=MEAL_NAMES.get(meal, meal),
                                                        at=schedule["meals"][meal], menu=menu), {}))
        elif event == "recipe_ping":
            dish = _meal_dish(ctx, today, meal)
            at = (schedule.get("meals") or {}).get(meal)
            if meal in eaten or not dish or not at or now >= _place(wake, at):
                continue                                     # після прийому рецепт нікому не потрібен
            cook = _cook_min(dish)
            rest.append((key, TEXTS["recipe_ping"].format(
                meal=meal, lead=90 if cook >= 45 else 60, name=MEAL_NAMES.get(meal, meal), at=at,
                dish=_clean(dish.get("dish"), 50), cook=cook), {}))
        elif event == "protein_evening":
            if not goal or protein >= PROTEIN_SHORT * goal:
                continue
            rest.append((key, TEXTS["protein_evening"].format(protein=protein, target=goal), {}))
        elif event == "evening_review":
            entries = ctx.get("entries")
            logged = (any(isinstance(e, dict) and e.get("date") == today for e in entries) if isinstance(entries, list)
                      else bool(summary.get("meals") or summary.get("skipped") or summary.get("kcal")))
            if not logged or "protein_evening" in sent or any(k == "protein_evening" for k, *_ in rest):
                continue
            if hold or no_numbers:
                tail = " Цифр не називай (режим без цифр / медичний прапорець): лише що було, як пройшов день і завтра."
            else:
                kcal = _int(summary.get("kcal"))
                tail = (f" Дані дня: {kcal} з {_int(targets.get('kcal'))} ккал, білок {protein} з {goal} г." if goal and
                        _int(targets.get("kcal")) else f" Дані дня: {kcal} ккал, білок {protein} г.")
            tail += _streak_tail(ctx, today)
            rest.append((key, TEXTS["evening_review"].format(data=tail), {}))
        elif event == "streak_save":
            info = _streak_now(ctx, today)
            if info is None or info["today"] or info["current"] < 1:
                continue
            rest.append((key, TEXTS["streak_save"].format(streak=info["current"], days=_days_word(info["current"])), {}))
        elif event == "water":
            norm = _safe(lambda: _int(n.water_norm_ml(profile)), 0)
            span = (sleep - wake).total_seconds()
            frac = min(1.0, max(0.0, (now - wake).total_seconds() / span)) if span > 0 else 1.0
            drunk = _safe(lambda: _int(n.water_day_ml(ctx.get("water_rows") or [], today)), 0)
            if norm <= 0 or drunk >= WATER_BEHIND * norm * frac:
                continue
            glass = _int(_dict(st.get("water")).get("glass_ml"), 250) or 250
            rest.append((key, TEXTS["water"].format(n=meal, drunk=drunk, norm=norm, glasses=round(norm / glass, 1), glass=glass), {}))
        elif event == "log_gap":
            gap = _gap(ctx, today)
            if gap:
                rest.append((key, TEXTS["log_gap"].format(days=gap[1]), {"nudge": ("log_gap", gap[0])}))
        elif event == "pause_offer":
            rest.append((key, TEXTS["pause_offer"], {"nudge": ("pause_offer", last_in)}))
        elif event == "goal_review":
            goal = _goal_review(ctx, today)
            if goal:
                rest.append((key, TEXTS["goal_review"].format(goal=goal), {"nudge": ("goal_review", today)}))
        elif event == "support":
            reason = _support(ctx, today, numbers=not (hold or no_numbers))
            if reason:
                rest.append((key, TEXTS["support"].format(reason=reason), {"nudge": ("support", today)}))
        elif event == "prep":
            rest.append((key, TEXTS["prep"].format(at=schedule["prep_time"]), {}))
        elif event == "menu_defrost":
            names = [_clean(d.get("dish"), 40) for d in _dishes(ctx, (date.fromisoformat(today) + timedelta(days=1)).isoformat())
                     if d.get("defrost") is True]
            rest.append((key, TEXTS["menu_defrost"].format(items=", ".join(names[:3])), {}))
        else:
            rest.append((key, TEXTS[event], {}))

    data = []
    if "followup" not in off:
        due = _due_followups(roll_followups(ctx.get("followups") or [], now, schedule), now, schedule)
        if due:
            lines = [f"#{i['id']} {_clean(i.get('kind'), 20)}" + (f" — {_clean(i.get('note'), 50)}" if i.get("note") else "")
                     + (f" (повтор {_int(i.get('fired'))})" if _int(i.get("fired")) else "") for i in due]
            text, shown = _list(lines, 560)
            data.append(("followup", TEXTS["followup"].format(items=text), {"fired": [i["id"] for i in due[:shown]]}))
    if "spoil" not in off:
        due = _due_spoil(ctx.get("fridge") or [], now)
        if due:
            text, shown = _list([_fridge_line(i, today) for i in due], 560)
            data.append(("spoil", TEXTS["spoil"].format(items=text), {"reminded": [i["id"] for i in due[:shown]]}))
    if "app_changes" not in off:
        item = _app_changes(ctx.get("changes"), now)
        if item:
            data.append(item)
    return ([plan] if plan else []) + data + rest


def _change_lines(rows: list[dict]) -> list[str]:
    return [_clean(c.get("what"), 24) + (f": {_clean(c.get('detail'), 70)}" if c.get("detail") else "") for c in rows]


def _app_changes(changes, now: datetime) -> tuple[str, str, dict] | None:
    """Неперечитані зміни із застосунку одним рядком: найстаріша ≥ 10 хв, найновіша ≥ 3 хв (тапи збираються в одне)."""
    rows = sorted((c for c in changes or [] if isinstance(c, dict) and isinstance(c.get("id"), int) and not c.get("seen")),
                  key=lambda c: c["id"]) if isinstance(changes, list) else []
    stamps = [t for t in (_naive(c.get("at")) for c in rows) if t is not None]
    now_n = now.replace(tzinfo=None)
    if not rows or (stamps and (now_n - min(stamps) < CHANGE_OLDEST or now_n - max(stamps) < CHANGE_NEWEST)):
        return None
    text, shown = _list(_change_lines(rows), 560)
    return "app_changes", TEXTS["app_changes"].format(items=text), {"ack": rows[max(shown, 1) - 1]["id"]}


def due_events(schedule: dict, now: datetime, sent: set[str], summary: dict, targets: dict,
               ctx: dict | None = None) -> list[tuple[str, str]]:
    """Що написати зараз, у порядку відправки. ctx: fridge, followups (списки з файлів), yesterday (day_summary)."""
    return [(key, text) for key, text, _ in _collect(schedule, now, sent, summary, targets, ctx)]


# ── запис стану ───────────────────────────────────────────────────────────────────────────────

def _log(msg: str) -> None:
    print(f"[nutrition-tick] {msg}", flush=True)


def _note(ndir: Path, now: datetime, msg: str) -> None:
    """Рядок у nutrition/tick.log (останні LOG_KEEP): агент читає його, коли клієнт питає «чому ти не нагадала?»."""
    path = ndir / "tick.log"
    try:
        old = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        lines = [*old, f"{now.isoformat(timespec='seconds')} {msg}"][-LOG_KEEP:]
        tmp = path.with_suffix(".log.tmp")
        tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass                               # журнал не має права покласти таймер


def _save_state(ndir: Path, state: dict, today: str, sent: set[str], now: datetime) -> None:
    keep_from = (now.date() - timedelta(days=7)).isoformat()
    nudges = state.get("nudges")                       # «одна на прогалину / один раз до нового вхідного» — не по датах
    state = {d: v for d, v in state.items() if isinstance(v, list) and d >= keep_from}
    state[today] = sorted(sent)
    if isinstance(nudges, dict) and nudges:
        state["nudges"] = nudges
    n.save_json(ndir / "tick_state.json", state)


def _inbound(agent_dir: Path, env: dict, schedule: dict, now: datetime) -> dict | None:
    """Вхідні повідомлення власника з messages.db плагіна: {"last": мс | None, "days": {біодоби}}. Лише читання;
    будь-яка помилка = None («невідомо»): log_gap і pause_offer на невідомому не спрацьовують."""
    owner = str(env.get("TELEGRAM_OWNER_ID") or "").strip()
    path = Path(agent_dir) / ".claude/channels/telegram/messages.db"
    if not owner or not path.is_file():
        return None
    since = int((now.timestamp() - (GAP_CAP + 5) * 86400) * 1000)
    try:
        con = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=2)
        try:
            rows = con.execute("SELECT ts FROM messages WHERE user_id = ? AND direction = 'in' AND ts >= ?",
                               (owner, since)).fetchall()
            last = con.execute("SELECT MAX(ts) FROM messages WHERE user_id = ? AND direction = 'in'", (owner,)).fetchone()[0]
        finally:
            con.close()
        stamps = [int(r[0]) for r in rows if r[0] is not None]
        return {"last": int(last) if last is not None else None,
                "days": {n.bio_day(datetime.fromtimestamp(t / 1000, now.tzinfo), schedule) for t in stamps}}
    except (sqlite3.Error, OSError, ValueError, TypeError, OverflowError):
        return None


def _is(item: dict, ids: set) -> bool:
    return isinstance(item.get("id"), int) and item["id"] in ids


def _after_wake(ndir: Path, fx: dict, now: datetime) -> None:
    """Те, що відмічається ЛИШЕ після вдалого пробудження. Кожен файл читаємо наново: поки таймер будив агента, той
    міг уже щось записати."""
    stamp, now_n = now.isoformat(timespec="seconds"), now.replace(tzinfo=None)
    if fx.get("reminded"):
        ids = set(fx["reminded"])

        def mark(items: list[dict]) -> bool:
            hit = [i for i in items if _is(i, ids) and not i.get("reminded_at")]
            for item in hit:
                item["reminded_at"] = stamp
            return bool(hit)
        n.update_store(ndir / "fridge.json", mark)
    if fx.get("fired"):
        ids = set(fx["fired"])

        def advance(items: list[dict]) -> bool:
            hit = [i for i in items if _is(i, ids) and i.get("status") == "open"]
            for item in hit:
                item["fired"] = _int(item.get("fired")) + 1
                every = _int(item.get("every_min"))
                if every <= 0:
                    item["status"] = "done"
                    continue
                nxt = (_naive(item.get("next_at")) or now_n) + timedelta(minutes=every)
                while nxt <= now_n:                       # таймер був завалений — пропущені кроки не повторюємо
                    nxt += timedelta(minutes=every)
                item["next_at"] = nxt.isoformat(timespec="minutes")
            return bool(hit)
        n.update_store(ndir / "followups.json", advance)
    if fx.get("ack"):
        _safe(lambda: n.ack_changes(ndir, fx["ack"]))        # зміни із застосунку прочитані лише після вдалого пробудження
    if fx.get("done"):
        ids = set(fx["done"])

        def close(items: list[dict]) -> bool:
            hit = [i for i in items if _is(i, ids) and i.get("status") == "carried"]
            for item in hit:
                item["status"] = "done"
            return bool(hit)
        n.update_store(ndir / "followups.json", close)


def _waker(ready=None, wake=None):
    """(ready, wake): передані (тести) або спільний waker із skills/_shared."""
    if ready is None or wake is None:
        sys.path.insert(0, str(HERE.parent / "_shared"))
        from waker import session_ready, wake_session
        ready = ready or session_ready
        wake = wake or (lambda s, t: wake_session(s, t, _log))
    return ready, wake


def run(agent_dir: Path, env: dict, now: datetime | None = None, ready=None, wake=None) -> list[str]:
    ndir = Path(agent_dir) / "nutrition"
    _safe(lambda: n.purge_trash(ndir, now or datetime.now(n.tz(env))))      # кошик «Видалити мої дані» старший за 7 днів
    raw = n.load_json(ndir / "schedule.json")
    if not raw:
        return []
    try:
        schedule = n.validate_schedule(raw)
    except (ValueError, AttributeError, TypeError):           # InputError — теж ValueError; руками зіпсований розклад
        return []
    now = now or datetime.now(n.tz(env))
    state = n.load_json(ndir / "tick_state.json") or {}
    # The client's day starts at wake-up: at 00:20 before a 01:00 bedtime it is still «yesterday», so the
    # sent-state and the meal log are read for that day and a dinner ping is never sent twice.
    today = n.bio_day(now, schedule)
    stored = state.get(today)
    sent = {k for k in stored if isinstance(k, str)} if isinstance(stored, list) else set()
    profile = n.load_json(ndir / "profile.json")
    profile = profile if isinstance(profile, dict) else {}
    targets = profile.get("targets")
    targets = targets if isinstance(targets, dict) else {}

    followups = n.load_followups(ndir)
    rolled = roll_followups(followups, now, schedule)         # прибирання, не повідомлення: працює й поза вікном
    carried = {i["id"] for old, i in zip(followups, rolled) if i is not old and isinstance(i.get("id"), int)}
    if carried:
        def carry(items: list[dict]) -> bool:
            hit = [i for i in items if _is(i, carried) and i.get("status") == "open"]
            for item in hit:
                item["status"] = "carried"
            return bool(hit)
        n.update_store(ndir / "followups.json", carry)
    entries = n.read_jsonl(ndir / "log.jsonl")
    yday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    ctx = {"fridge": n.load_fridge(ndir), "followups": rolled,
           "yesterday": n.day_summary(entries, yday) if any(e.get("date") == yday for e in entries) else None,
           "profile": profile, "entries": entries, "nudges": state.get("nudges"),
           "menu": _safe(lambda: n.load_menu(ndir), {}), "water_rows": _safe(lambda: n.load_water(ndir), []),
           "changes": _safe(lambda: n.pending_changes(ndir), []), "inbound": _inbound(Path(agent_dir), env, schedule, now),
           "root": Path(agent_dir), "weights": _safe(lambda: n.read_jsonl(ndir / "weight.jsonl"), []),
           "context": _safe(lambda: n.context_active(n._read_store(ndir / "context.json")["items"], today))}
    events = _collect(schedule, now, sent, n.day_summary(entries, today), targets, ctx)
    if not events:
        return []
    ready, wake = _waker(ready, wake)
    session = env.get("TMUX_SESSION") or env.get("AGENT_NAME") or Path(agent_dir).name
    key, text, fx = events[0]
    text += REPLY.format(chat=env.get("TELEGRAM_OWNER_ID") or "TELEGRAM_OWNER_ID з .env")
    if not ready(session):
        if f"busy:{key}" not in sent:                         # про відкладення — один рядок на подію, не кожні 5 хв
            sent.add(f"busy:{key}")
            _save_state(ndir, state, today, sent, now)
            _note(ndir, now, f"відкладено {key}: сесія зайнята")
        return []
    if not wake(session, text):
        _note(ndir, now, f"не вдалося розбудити {key}")
        return []
    _after_wake(ndir, fx, now)
    marks = {**(fx["nudges"] if isinstance(fx.get("nudges"), dict) else {}),
             **({fx["nudge"][0]: fx["nudge"][1]} if fx.get("nudge") else {})}
    if marks:                                                 # маркер «вже казали»: пишемо разом зі станом доби
        nudges = state.get("nudges") if isinstance(state.get("nudges"), dict) else {}
        state["nudges"] = {**nudges, **marks}
    if key not in DATA_DRIVEN:
        sent.add(key)
        _save_state(ndir, state, today, sent, now)
    ids = (fx.get("fired") or fx.get("reminded") or []) if key in DATA_DRIVEN else []
    _note(ndir, now, f"woke {key}" + (" " + ",".join(f"#{i}" for i in ids) if ids else ""))
    return [key]


def load_env(agent_dir: Path, environ=None) -> dict:
    """Змінні оболонки; чого в них нема — з <каталог агента>/.env. Веб-застосунок запускає `--onboarding` без .env,
    тож TMUX_SESSION / AGENT_NAME / TELEGRAM_OWNER_ID беремо звідти (оболонка має пріоритет). Нема файлу — не біда."""
    env: dict = {}
    try:
        for line in (Path(agent_dir) / ".env").read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.removeprefix("export ").partition("=")
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
                value = value[1:-1]
            if key.strip():
                env[key.strip()] = value
    except (OSError, UnicodeDecodeError):
        pass
    return {**env, **dict(os.environ if environ is None else environ)}


def run_onboarding(agent_dir: Path, env: dict, now: datetime | None = None, ready=None, wake=None) -> list[str]:
    """`tick.py --onboarding`: клієнт щойно зберіг форму параметрів у застосунку — будимо сесію одразу, щоб агент
    продовжив знайомство. Без schedule.json (онбординг ще не завершено) і без пакування `app_changes` (10/3 хв).
    Нема неперечитаних змін — тиша; сесія не готова — рядок у tick.log (далі підхопить
    звичайний app_changes чи наступне повідомлення клієнта). Після вдалого пробудження зміни позначаються баченими."""
    return _wake_now(agent_dir, env, "onboarding_params", now, ready, wake)


def run_changes(agent_dir: Path, env: dict, now: datetime | None = None, ready=None, wake=None) -> list[str]:
    """`tick.py --changes`: клієнт натиснув у застосунку щось, на що агент має відповісти (замовлю замість готую,
    контекст, вага, ціль) — застосунок запускає це за хвилину після запису.
    Усе неперечитане однією подією `app_changes`, без пакування 10/3 хв і без schedule.json (може бути ще знайомство).
    Клієнт вимкнув app_changes чи обрав інтенсивність без нього — мовчимо, як і тік. Вже позначене баченим (інший
    процес цієї ж хвилини встиг) — тиша."""
    ndir = Path(agent_dir) / "nutrition"
    raw = n.load_json(ndir / "schedule.json")
    if isinstance(raw, dict) and "app_changes" in (raw.get("off") or []):
        return []
    profile = n.load_json(ndir / "profile.json")
    allowed = _safe(lambda: n.INTENSITY_EVENTS.get(_settings({"profile": profile}).get("intensity")))
    if allowed is not None and "app_changes" not in allowed:
        return []
    return _wake_now(agent_dir, env, "app_changes", now, ready, wake)


def _wake_now(agent_dir: Path, env: dict, kind: str, now: datetime | None, ready, wake) -> list[str]:
    ndir = Path(agent_dir) / "nutrition"
    rows = sorted((c for c in _safe(lambda: n.pending_changes(ndir), []) if isinstance(c, dict)
                   and isinstance(c.get("id"), int) and not isinstance(c.get("id"), bool)), key=lambda c: c["id"])
    if not rows:
        return []
    now = now or datetime.now(n.tz(env))
    ready, wake = _waker(ready, wake)
    session = env.get("TMUX_SESSION") or env.get("AGENT_NAME") or Path(agent_dir).name
    items, _ = _list(_change_lines(rows), 380 if kind == "onboarding_params" else 560)
    text = TEXTS[kind].format(items=items)
    text += REPLY.format(chat=env.get("TELEGRAM_OWNER_ID") or "TELEGRAM_OWNER_ID з .env")
    if not ready(session):
        _note(ndir, now, f"{kind}: сесія не готова — підхопить app_changes або наступне повідомлення клієнта")
        return []
    if not wake(session, text):
        _note(ndir, now, f"не вдалося розбудити {kind}")
        return []
    _after_wake(ndir, {"ack": rows[-1]["id"]}, now)
    _note(ndir, now, f"woke {kind} " + ",".join(f"#{c['id']}" for c in rows))
    return [kind]


if __name__ == "__main__":
    now_mode = next((m for m in ("--onboarding", "--changes") if m in sys.argv[1:]), None)
    if now_mode:
        agent = n.agent_dir()
        fn, kind = (run_onboarding, "onboarding_params") if now_mode == "--onboarding" else (run_changes, "app_changes")
        try:
            woke = fn(agent, load_env(agent))
        except Exception as e:              # веб-застосунок не читає journald — слід лишається в tick.log
            _note(agent / "nutrition", datetime.now(n.tz()), f"помилка {kind}: {type(e).__name__}: {e}")
            raise
        if woke:
            _log("woke: " + ", ".join(woke))
        sys.exit(0)
    try:
        woke = run(n.agent_dir(), dict(os.environ))
    except Exception as e:                  # поломка самого таймера — не тільки в journald (агент його не читає)
        _note(n.agent_dir() / "nutrition", datetime.now(n.tz()), f"помилка таймера: {type(e).__name__}: {e}")
        raise
    if woke:
        _log("woke: " + ", ".join(woke))
