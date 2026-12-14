#!/usr/bin/env python3
"""Нутриціолог: анкета й норми, щоденник їжі, вага, розклад, холодильник і нагадування.

Дані клієнта — у <каталог агента>/nutrition/; пишуться лише цим скриптом:
  profile.json   анкета, кухня, міри й пораховані норми    log.jsonl      прийоми їжі (JSON на рядок)
  weight.jsonl   зважування                                schedule.json  години підйому, сну, прийомів, тижневі дні
  fridge.json    трекер холодильника (що псується)         followups.json нагадування, які повторює таймер
(tick.py додатково веде tick_state.json і tick.log.)

  nutrition.py profile set '<json>'      злити з наявною анкетою, порахувати норми
  nutrition.py profile show
  nutrition.py log add --meal lunch --what "…" --kcal 650 [--lo 550 --hi 750] [--protein 25] [--date YYYY-MM-DD]
                       [--kind meal|correction|leftover|skipped] [--source photo|voice|text]
  nutrition.py today [--date YYYY-MM-DD]  з'їдено й лишилось за біологічну добу
  nutrition.py week                       середні за 7 днів
  nutrition.py weight add 78.4 [--date …] | weight trend
  nutrition.py schedule set '<json>' | schedule show | schedule off <event> | schedule on <event>
  nutrition.py fridge add '<json>' | update <id> '<json>' | close <id> --how eaten|thrown|assumed
                      | show [--status S] | due [--date YYYY-MM-DD]
  nutrition.py remind add --kind K [--note "…"] (--in MIN | --at HH:MM|ISO) [--every MIN] [--until HH:MM]
  nutrition.py remind done <id> | remind done --kind K | remind list [--all]
Відповідь — JSON у stdout; помилка вводу — «ERROR: …» у stderr і код 2.

v2: menu.json, cart.json, water.jsonl, context.json, changes.jsonl, summaries.jsonl.
  nutrition.py menu set '<json>' [--replace] [--cart] | show [--date D | --week]
                    | swap --id N (--alt K | '<json страви>') | mode --id N cook|order|leftover | done --id N | remove --id N
  nutrition.py cart add '<json | через кому>' [--for "страва"] | check --id N [--undo] | remove --id N | list | text
                    | clear [--checked] | from-menu [--date D]
  nutrition.py water add [--ml N | --glasses N] | undo | show [--date D]
  nutrition.py context add --text "…" [--until D] | list [--all] | remove --id N
  nutrition.py changes pending | ack [--upto ID]        зміни із застосунку, яких агент ще не бачив
  nutrition.py summary add --week-start D --text "…" | summary list | progress
  nutrition.py forget --confirm                         дані клієнта → nutrition/.trash/<мітка>/ (7 днів)
Кожна команда, що пише (крім log, де власний --source), приймає --source app|chat|lira; `app` лишає рядок у
changes.jsonl.
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import shutil
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import nutrition_facts as _facts          # факти дня; частково розкатаний агент без файлу працює без `tip`
except ImportError:                           # pragma: no cover
    _facts = None

ACTIVITY_PAL = {"sedentary": 1.4, "light": 1.5, "active": 1.7, "very_active": 1.9}   # FAO/WHO/UNU 2001
GOALS = ("lose", "keep", "gain", "energy", "regular")
GOAL_BASE = {"lose": "lose", "keep": "keep", "gain": "gain", "energy": "keep", "regular": "keep"}   # energy/regular рахуються як keep
MEDICAL_FLAGS = ("pregnancy", "breastfeeding", "diabetes", "eating_disorder", "medication",
                 "kidney", "liver", "heart", "gi")
CONCERNS = ("afternoon_fatigue", "sweet_cravings", "evening_overeating", "chaotic_eating", "no_time",
            "dont_know_what_to_buy")
COOK_MODES = ("cook", "order", "mixed")
CAFE_FREQS = ("rarely", "weekly", "often")           # як часто кафе/заклади (крок «Як харчуєшся»)
SERVICES = ("glovo", "bolt", "silpo", "atb")
DELIVERIES = ("glovo", "bolt")                       # знайомство не завершене без однієї доставки...
SUPERMARKETS = ("silpo", "atb")                      # ...і одного супермаркету
INTENSITIES = ("daily", "important", "on_demand")
TONES = ("warm", "short")
SOURCES = ("app", "chat", "lira")                  # хто змінив дані: застосунок, чат з клієнтом, сам агент
MEALS = ("breakfast", "lunch", "dinner", "snack")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
EVENTS = ("day_plan", "meal_ping", "prep", "defrost", "weekly_plan", "spoil", "followup", "protein_evening",
          "recipe_ping", "menu_defrost", "evening_review", "water", "log_gap", "pause_offer", "app_changes",
          "goal_review", "support", "streak_save")
# Що таймер пише при кожній інтенсивності (settings.intensity). None — усе; on_demand — лише нагадування клієнта.
INTENSITY_EVENTS = {
    "daily": None,
    "important": {"day_plan", "followup", "spoil", "prep", "defrost", "menu_defrost", "weekly_plan",
                  "recipe_ping"},
    "on_demand": {"followup"},
}
# Назви подій до переходу на пінги на кожен прийом: старий schedule.json не падає, а переїжджає.
# weekly_summary зник — підсумок тижня тепер абзацом у плані дня (summary_day), окремої події нема.
# review (контрольна точка програми) зник разом із програмами: `off: ["review"]` у старому файлі мовчки зникає.
LEGACY_EVENTS = {"morning_menu": "day_plan", "meal_check": "meal_ping", "prep_reminder": "prep", "weekly_summary": None,
                 "review": None}
DEFAULT_SCHEDULE = {
    "wake": "07:30", "sleep": "23:00",
    "meals": {"breakfast": "08:00", "lunch": "13:00", "snack": "16:30", "dinner": "19:00"},
    "ping_until": None,                      # None → max(20:30, остання вечеря + 15 хв), але не пізніше за сон − 30 хв
    "weekly_day": "sun", "weekly_time": "18:00",
    "prep_days": ["sun", "wed"], "prep_time": "15:00",
    "summary_day": "mon", "off": ["protein_evening"],
}
PING_FLOOR = "20:30"                         # пінги до цієї години, поки вечеря не пізніша (RULES.md §1)
LOG_KINDS = ("meal", "correction", "leftover", "skipped")
LOG_SOURCES = ("photo", "voice", "text", "app")
KCAL_MAX = 5000
FRIDGE_STATUSES = ("active", "plan", "nonperishable", "closed")
CLOSE_HOW = ("eaten", "thrown", "assumed")
REMIND_KINDS = ("fridge_check", "freezer_confirm", "cart_pending", "delivery_labels", "custom")
FRIDGE_INPUT = ("product", "where", "left", "opened", "eat_by", "eat_by_source", "remind_at", "status", "asks")
DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
STAMP_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?")


class InputError(ValueError):
    """Bad client data: the agent asks again instead of guessing."""


def agent_dir() -> Path:
    return Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[2])


def data_dir(root: Path | None = None) -> Path:
    d = Path(root or agent_dir()) / "nutrition"
    d.mkdir(parents=True, exist_ok=True)
    return d


def tz(env: dict | None = None) -> ZoneInfo:
    name = (env if env is not None else os.environ).get("AGENT_TIMEZONE") or "Europe/Kyiv"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("Europe/Kyiv")


def now_local() -> datetime:
    return datetime.now(tz())


def load_json(path: Path) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def save_json(path: Path, data: dict) -> None:
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)          # never a half-written file for tick.py to read


def read_jsonl(path: Path) -> list[dict]:
    path = Path(path)
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue               # a torn last line must not hide the whole day
        if isinstance(row, dict):
            out.append(row)
    return out


def _append(path: Path, row: dict) -> None:
    with Path(path).open("a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _hhmm(value, field: str) -> str:
    try:
        h, m = (int(x) for x in str(value).strip().split(":"))
    except ValueError:
        raise InputError(f"{field}: час у форматі ГГ:ХХ") from None
    if not (0 <= h < 24 and 0 <= m < 60):
        raise InputError(f"{field}: час у форматі ГГ:ХХ")
    return f"{h:02d}:{m:02d}"


def _r10(x: float) -> int:
    return int(round(x / 10.0) * 10)


def _text(value, field: str, width: int, *, required: bool = False) -> str:
    """Рядок в один рядок (пробіли стиснуті): таймер вставляє його у рядок для tmux."""
    if value is not None and not isinstance(value, (str, int, float)):
        raise InputError(f"{field}: текст")
    text = " ".join(str(value if value is not None else "").split())
    if required and not text:
        raise InputError(f"{field}: обовʼязкове")
    if len(text) > width:
        raise InputError(f"{field}: до {width} символів")
    return text


def _num(value) -> int:
    """Число з рядка щоденника; зіпсоване значення — 0, а не падіння таймера чи `today`."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def _whole(value, field: str, lo: int, hi: int) -> int:
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise InputError(f"{field}: число {lo}–{hi}") from None
    if not lo <= number <= hi:
        raise InputError(f"{field}: число {lo}–{hi}")
    return number


# ── анкета і норми ────────────────────────────────────────────────────────────────────────────

def _clean_list(raw, field: str, *, limit: int = 30, width: int = 40) -> list[str]:
    if raw is None:
        return []
    if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
        raise InputError(f"{field}: список рядків")
    out = list(dict.fromkeys(_text(x, field, width) for x in raw if x.strip()))
    if len(out) > limit:
        raise InputError(f"{field}: не більше {limit} пунктів")
    return out


def _clean_conversions(raw) -> dict:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in raw.items()):
        raise InputError("conversions: {продукт: «переклад»}")
    if len(raw) > 80:
        raise InputError("conversions: не більше 80 рядків")
    return {_text(k, "conversions", 40, required=True): _text(v, "conversions", 120) for k, v in raw.items()}


def validate_profile(raw: dict) -> dict:
    p = dict(raw or {})
    if p.get("sex") not in ("male", "female"):
        raise InputError("sex: male або female")
    try:
        age, cm, kg = int(p.get("age", 0)), float(p.get("height_cm", 0)), float(p.get("weight_kg", 0))
    except (TypeError, ValueError):
        raise InputError("age, height_cm, weight_kg — числа") from None
    if age < 18:
        raise InputError("under_18")            # продукт лише для дорослих
    if not 120 <= cm <= 230:
        raise InputError("height_cm: 120–230")
    if not 35 <= kg <= 300:
        raise InputError("weight_kg: 35–300")
    if p.setdefault("activity", "light") not in ACTIVITY_PAL:
        raise InputError("activity: " + ", ".join(ACTIVITY_PAL))
    if p.setdefault("goal", "lose") not in GOALS:
        raise InputError("goal: " + ", ".join(GOALS))
    p["age"], p["height_cm"], p["weight_kg"] = age, cm, kg
    flags = [str(f).strip() for f in p.get("medical_flags") or []]
    if any(f not in MEDICAL_FLAGS for f in flags):
        raise InputError("medical_flags: лише " + ", ".join(MEDICAL_FLAGS))   # a typo must not drop a hold
    p["medical_flags"] = list(dict.fromkeys(flags))
    p["restrictions"] = list(dict.fromkeys(str(r).strip() for r in p.get("restrictions") or [] if str(r).strip()))
    for field in ("kitchen", "measures"):        # RULES.md §2–3: рецепти й порції — лише під те, що є в клієнта
        if field in p:
            p[field] = _clean_list(p[field], field)
    if "conversions" in p:
        p["conversions"] = _clean_conversions(p["conversions"])
    if "target_kcal" in p:                           # «погодження» калорій: цифра клієнта; null прибирає
        if p["target_kcal"] is None:
            p.pop("target_kcal")
        else:
            p["target_kcal"] = _whole(p["target_kcal"], "target_kcal", 800, 5000)
    _validate_v2(p)
    return p


def _enum_list(raw, field: str, allowed: tuple) -> list[str]:
    if not isinstance(raw, list) or any(not isinstance(x, str) for x in raw):
        raise InputError(f"{field}: список із " + ", ".join(allowed))
    out = list(dict.fromkeys(x.strip() for x in raw if x.strip()))
    if any(x not in allowed for x in out):
        raise InputError(f"{field}: лише " + ", ".join(allowed))
    return out


def _validate_v2(p: dict) -> None:
    """Поля анкети v2: перевіряються, лише якщо є; null прибирає необовʼязкове."""
    for field in ("goal_words", "budget", "target_weight_kg", "cook_mode", "cafe_freq", "household", "journey_start"):
        if field in p and p[field] is None:
            p.pop(field)
    if "goal_words" in p:
        p["goal_words"] = _text(p["goal_words"], "goal_words", 200)
    if "budget" in p:
        p["budget"] = _text(p["budget"], "budget", 80)
    if "target_weight_kg" in p:
        try:
            tw = float(p["target_weight_kg"])
        except (TypeError, ValueError):
            raise InputError("target_weight_kg: 35–300") from None
        if not 35 <= tw <= 300:
            raise InputError("target_weight_kg: 35–300")
        p["target_weight_kg"] = round(tw, 1)
    if "cook_mode" in p and p["cook_mode"] not in COOK_MODES:
        raise InputError("cook_mode: " + ", ".join(COOK_MODES))
    if "cafe_freq" in p and p["cafe_freq"] not in CAFE_FREQS:
        raise InputError("cafe_freq: " + ", ".join(CAFE_FREQS))
    if "household" in p:
        p["household"] = _whole(p["household"], "household", 1, 10)
    for field, allowed in (("concerns", CONCERNS), ("services", SERVICES)):
        if field in p:
            p[field] = _enum_list(p[field], field, allowed)
    if "allergens" in p:
        p["allergens"] = _clean_list(p["allergens"], "allergens")
    if "favorite_places" in p:
        p["favorite_places"] = _clean_list(p["favorite_places"], "favorite_places", limit=20, width=60)
    if "eats" in p:                              # що людина справді їсть і купує (зі слів або з історії Сільпо)
        p["eats"] = _clean_list(p["eats"], "eats", limit=EATS_MAX, width=60)
    if "dislikes" in p:                          # чого не любить — не обмеження, але в меню не ставимо
        p["dislikes"] = _clean_list(p["dislikes"], "dislikes", width=60)
    if "settings" in p:
        p["settings"] = clean_settings(p["settings"])
    if "eating_disorder" in p["medical_flags"]:                # без цифр примусово: це не вибір клієнта
        p["settings"] = {**p.get("settings", {}), "no_numbers": True}
    p.pop("program", None)                      # програми прибрано: старий ключ у збереженій анкеті мовчки зникає
    if "onboarding" in p:
        p["onboarding"] = _clean_onboarding(p["onboarding"])
    if "journey_start" in p:
        p["journey_start"] = _day_arg(p["journey_start"], "")


def _clean_onboarding(raw) -> dict:
    if not isinstance(raw, dict) or not isinstance(raw.get("done"), bool):
        raise InputError("onboarding: {done: true|false, at, source: chat|app}")
    if raw.get("source") not in (None, "chat", "app"):
        raise InputError("onboarding.source: chat або app")
    return {"done": raw["done"], "at": _text(raw.get("at"), "onboarding.at", 40) or None,
            "source": raw.get("source")}


def bmr(sex: str, kg: float, cm: float, age: int) -> float:
    """Mifflin-St Jeor 1990 (playbook §2.1)."""
    return 10 * kg + 6.25 * cm - 5 * age + (5 if sex == "male" else -161)


def _round_water(ml: float) -> int:
    return int(ml / 250 + 0.5) * 250


def _water_ml(kg: float, activity: str) -> int:
    """30 мл/кг + 0/250/500/750 за активністю, до 250."""
    return _round_water(30 * kg + {"sedentary": 0, "light": 250, "active": 500, "very_active": 750}[activity])


def _timeline(p: dict, kg: float, tdee: float, kcal: int) -> dict | None:
    """Скільки тижнів до цільової ваги і чи темп безпечний (lose: 0,25–0,75 % ваги на тиждень; gain: 0,25 кг)."""
    goal, target = p.get("goal"), p.get("target_weight_kg")
    if target is None or goal not in ("lose", "gain"):
        return None
    delta = kg - float(target) if goal == "lose" else float(target) - kg
    if delta <= 0:
        return {"weeks": 0, "rate_kg_week": 0.0, "realistic": True,
                "note": "Вага вже на цілі або за нею — далі тримаємо."}
    note, realistic = "", True
    if goal == "lose":
        rate = round((tdee - kcal) * 7 / 7700, 2)
        lo, hi = kg * 0.0025, kg * 0.0075
        weeks = math.ceil(delta / rate) if rate >= 0.01 else None
        if weeks is None:
            realistic, note = False, "З таким калоражем вага не знижується — дивимось на склад тарілки й рух."
        elif rate > hi + 0.01:
            realistic, note = False, "Це швидше за безпечний темп (понад 0,75 % ваги на тиждень) — краще повільніше."
        elif rate < lo - 0.01:
            realistic, note = False, "Безпечний мінімум калорій робить темп дуже повільним — розтягнемо ціль або додамо рух."
    else:
        rate = 0.25
        weeks = math.ceil(delta / rate)
    if weeks is not None and weeks > 104:
        realistic, note = False, "Це понад два роки — розіб'ємо ціль на етапи."
    bmi = float(target) / (float(p["height_cm"]) / 100) ** 2
    if goal == "lose" and bmi < 18.5:
        realistic, note = False, "Цільова вага дає ІМТ нижче 18,5 — це нижче здорової норми, давай перерахуємо ціль."
    return {"weeks": weeks, "rate_kg_week": rate, "realistic": realistic, "note": note}


def macros_for(kcal, protein_g) -> tuple[int, int]:
    """(жири, вуглеводи) у грамах — так само, як у targets(): частка жиру від ккал (FAT_PCT),
    вуглеводи — решта ккал після білка й жиру, не менше нуля."""
    fat = round(kcal * FAT_PCT / 100 / 9)
    return fat, max(0, round((kcal - protein_g * 4 - fat * 9) / 4))


def targets(p: dict) -> dict:
    """Норми (playbook §1–3). Медичний прапорець — без дефіциту: лише «тримати вагу».

    «Погодження» калорій (RULES.md §0): клієнт може назвати свою цифру — `target_kcal`.
    Її й беремо (`kcal`), але не нижче безпечного мінімуму; пораховану лишаємо в `kcal_computed`. Під медичним
    прапорцем override не діє — цілі в ккал нема.

    v2: жири, вуглеводи, вода, термін до цільової ваги.
    """
    kg = float(p["weight_kg"])
    tdee = bmr(p["sex"], kg, float(p["height_cm"]), int(p["age"])) * ACTIVITY_PAL[p["activity"]]
    medical = bool(p.get("medical_flags"))
    goal = "keep" if medical else GOAL_BASE[p["goal"]]
    kcal = {"lose": tdee - kg * 0.005 * 7700 / 7, "keep": tdee, "gain": tdee + 250}[goal]
    floor = 1500 if p["sex"] == "male" else 1200
    computed = _r10(max(kcal, floor))
    out = {
        "goal": goal, "tdee": _r10(tdee), "kcal": computed, "floor_kcal": floor,
        "protein_g": round(kg * 1.8), "protein_min_g": round(kg * 1.6), "protein_max_g": round(kg * 2.2),
        "medical_hold": medical,
    }
    override = p.get("target_kcal")
    if override is not None and not medical:
        out["kcal"] = _r10(max(float(override), floor))
        out["kcal_computed"] = computed
        out["target_kcal"] = int(override)
    out["fat_g"], out["carbs_g"] = macros_for(out["kcal"], out["protein_g"])
    out["water_ml"] = _water_ml(kg, p["activity"])
    timeline = None if medical else _timeline(p, kg, tdee, out["kcal"])
    if timeline:
        out["timeline"] = timeline
    return out


# ── доба клієнта і розклад ────────────────────────────────────────────────────────────────────

def minutes(hhmm) -> int:
    h, m = (int(x) for x in str(hhmm).split(":"))
    return h * 60 + m


def _fmt(minute: int) -> str:
    minute %= 1440
    return f"{minute // 60:02d}:{minute % 60:02d}"


def on_axis(minute: int, wake: int) -> int:
    """Година доби → хвилина на осі «доби клієнта» (від підйому, ≥ wake, може бути більшою за 1440).

    Година раніше за (підйом − 2 год) — це вже після опівночі тієї самої доби (вечеря о 00:30). Година між
    (підйом − 2 год) і підйомом — не раніше підйому: таймер не будить людину до того, як вона прокинулась.
    """
    t = minute + 1440 if minute < max(0, wake - 120) else minute
    return max(t, wake)


def bio_day(now: datetime, schedule: dict | None = None) -> str:
    """Облікова (біологічна) доба, RULES.md §4: їжа після опівночі, поки людина ще не спала, — попередня доба.

    Межа — (підйом − 2 год), але не раніше 00:00. Підйом о 10:30 → 01:00 це ще вчора, 09:00 вже сьогодні.
    """
    try:
        wake = minutes(_hhmm((schedule or {}).get("wake") or DEFAULT_SCHEDULE["wake"], "wake"))
    except InputError:
        wake = minutes(DEFAULT_SCHEDULE["wake"])
    day = now.date()
    if now.hour * 60 + now.minute < max(0, wake - 120):
        day -= timedelta(days=1)
    return day.isoformat()


def _day_axis(s: dict) -> tuple[int, int]:
    """(підйом, сон) у хвилинах; сон після опівночі — більший за 1440."""
    wake, sleep = minutes(s["wake"]), minutes(s["sleep"])
    return wake, sleep + 1440 if sleep <= wake else sleep


def effective_ping_until(s: dict) -> str:
    """Година (ГГ:ХХ), після якої таймер першим нічого не пише (RULES.md §1, тихі години).

    `ping_until` з розкладу або, якщо його нема, max(20:30, остання вечеря + 15 хв); у будь-якому разі не
    пізніше за сон − 30 хв.
    """
    wake, sleep = _day_axis(s)
    if s.get("ping_until"):
        until = on_axis(minutes(s["ping_until"]), wake)
    else:
        last_meal = max((on_axis(minutes(t), wake) for t in (s.get("meals") or {}).values()), default=0)
        until = max(on_axis(minutes(PING_FLOOR), wake), last_meal + 15)
    return _fmt(min(until, sleep - 30))


def schedule_warnings(s: dict) -> list[str]:
    """Подія, запланована на час після кінця пінгів, тихо не спрацює — кажемо про це одразу, а не за тиждень."""
    wake, _ = _day_axis(s)
    end_text = effective_ping_until(s)
    end = on_axis(minutes(end_text), wake)
    off = set(s.get("off") or [])
    meals = s.get("meals") or {}
    plan = on_axis(minutes(meals["breakfast"]), wake) if meals.get("breakfast") else wake + 30
    problems = []
    if plan > end:                                           # без плану дня вікно порожнє: мовчатиме ВЕСЬ день
        problems.append(f"план дня о {_fmt(plan)} пізніше за кінець пінгів {end_text} — вікно порожнє, таймер мовчатиме "
                        "цілий день; підніми ping_until або зсунь сніданок")
    checks = []                                              # (назва, що показати, коли таймер напише)
    if "weekly_plan" not in off and s.get("weekly_day"):
        checks.append(("weekly_time", s["weekly_time"], minutes(s["weekly_time"])))
    if "prep" not in off and s.get("prep_days"):
        ping = minutes(s["prep_time"]) - 30                  # пінг заготовки — за 30 хв до prep_time
        checks.append(("prep_time", f"{s['prep_time']} (пінг о {_fmt(ping)})", ping))
    if "meal_ping" not in off:
        checks += [(f"meals.{meal}", at, minutes(at)) for meal, at in meals.items() if meal != "breakfast"]
    return problems + [f"{name} {shown} пізніше за кінець пінгів {end_text} — таймер до цього часу вже мовчить; підніми "
                       "ping_until (не пізніше сну − 30 хв) або зсунь час"
                       for name, shown, at in checks if on_axis(at % 1440, wake) > end]


def validate_schedule(raw: dict) -> dict:
    s = {**DEFAULT_SCHEDULE, **(raw or {})}
    for view_field in ("effective_ping_until", "warnings"):    # відповідь `schedule set` агент може вставити назад
        s.pop(view_field, None)
    for field in ("wake", "sleep", "weekly_time", "prep_time"):
        s[field] = _hhmm(s[field], field)
    s["ping_until"] = _hhmm(s["ping_until"], "ping_until") if s.get("ping_until") not in (None, "") else None
    meals = {}
    for meal, at in (s.get("meals") or {}).items():
        if meal not in MEALS:
            raise InputError("meals: " + ", ".join(MEALS))
        meals[meal] = _hhmm(at, f"meals.{meal}")
    s["meals"] = meals
    if s["weekly_day"] not in DAYS:
        raise InputError("weekly_day: " + ", ".join(DAYS))
    if s.get("summary_day") is not None and s["summary_day"] not in DAYS:
        raise InputError("summary_day: " + ", ".join(DAYS) + " або null (без підсумку тижня)")
    if any(d not in DAYS for d in s.get("prep_days") or []):
        raise InputError("prep_days: " + ", ".join(DAYS))
    s["prep_days"] = list(s.get("prep_days") or [])
    off = []
    for event in s.get("off") or []:
        event = LEGACY_EVENTS.get(event, event) if isinstance(event, str) else event
        if event is None:
            continue                                         # weekly_summary, review: нема що вимикати
        if event not in EVENTS:
            raise InputError("off: " + ", ".join(EVENTS))
        off.append(event)
    s["off"] = sorted(set(off))
    return s


def load_schedule(root=None) -> dict:
    """schedule.json клієнта; нема чи зіпсований — типовий. Ні облік, ні таймер від цього не падають."""
    raw = load_json(data_dir(root) / "schedule.json")
    try:
        return validate_schedule(raw or {})
    except (ValueError, AttributeError, TypeError):           # InputError — теж ValueError
        return validate_schedule({})


def _schedule_view(s: dict) -> dict:
    """Те, що бачить агент: розклад + коли насправді замовкає таймер (у файл це не пишеться)."""
    view = {**s, "effective_ping_until": effective_ping_until(s)}
    warnings = schedule_warnings(s)
    if warnings:
        view["warnings"] = warnings
    return view


# ── щоденник і вага ───────────────────────────────────────────────────────────────────────────

def log_add(root, *, meal: str, what: str, kcal: int, lo: int | None = None, hi: int | None = None,
            protein: int = 0, day: str | None = None, now: datetime | None = None,
            kind: str = "meal", source: str = "text") -> dict:
    """Рядок щоденника. kind: meal (з'їв), correction (УТОЧНЕННЯ/ВИПРАВЛЕННЯ — дельта), leftover (залишок —
    мінус), skipped (прийом ПРОПУЩЕНО, 0 ккал). Дельти можуть бути від'ємними, звичайний прийом — ні."""
    if meal not in MEALS:
        raise InputError("meal: " + ", ".join(MEALS))
    if kind not in LOG_KINDS:
        raise InputError("kind: " + ", ".join(LOG_KINDS))
    if source not in LOG_SOURCES:
        raise InputError("source: " + ", ".join(LOG_SOURCES))
    kcal, protein = int(kcal), int(protein)
    floor = -KCAL_MAX if kind in ("correction", "leftover") else 0
    if kind == "skipped":
        if kcal or protein:
            raise InputError("skipped: kcal і protein = 0")
        what = what or "прийом ПРОПУЩЕНО"
    elif not floor <= kcal <= KCAL_MAX:
        raise InputError(f"kcal: {floor}–{KCAL_MAX}")
    if not floor <= protein <= KCAL_MAX:
        raise InputError(f"protein: {floor}–{KCAL_MAX}")
    now = now or now_local()
    entry = {"ts": now.isoformat(timespec="seconds"), "date": day or bio_day(now, load_schedule(root)),
             "meal": meal, "kind": kind, "source": source,
             "what": str(what).strip()[:300], "kcal": kcal,
             "lo": int(kcal if lo is None else lo), "hi": int(kcal if hi is None else hi), "protein": protein}
    _append(data_dir(root) / "log.jsonl", entry)
    ensure_journey_start(root, bio_day(now, load_schedule(root)))      # перший запис фіксує дату початку клієнта
    return entry


def _kind(entry: dict) -> str:
    return entry.get("kind") or "meal"                # рядки до видів — звичайні прийоми


def day_summary(entries: list[dict], day: str, kcal_target: int = 0, protein_target: int = 0) -> dict:
    rows = [e for e in entries if e.get("date") == day]
    kcal = sum(_num(e.get("kcal")) for e in rows)
    protein = sum(_num(e.get("protein")) for e in rows)
    eaten = {e["meal"] for e in rows if _kind(e) == "meal" and e.get("meal")}
    skipped = {e["meal"] for e in rows if _kind(e) == "skipped" and e.get("meal")} - eaten     # з'їв пізніше — не пропущено
    return {
        "date": day, "kcal": kcal,
        "kcal_lo": sum(_num(e.get("lo", e.get("kcal"))) for e in rows),
        "kcal_hi": sum(_num(e.get("hi", e.get("kcal"))) for e in rows),
        "protein": protein, "meals": sorted(eaten), "skipped": sorted(skipped),
        "kcal_left": (kcal_target - kcal) if kcal_target else None,
        "protein_left": max(0, protein_target - protein) if protein_target else None,
    }


def week_summary(entries: list[dict], today: str) -> dict:
    end = date.fromisoformat(today)
    days = [(end - timedelta(days=i)).isoformat() for i in range(7)]
    logged = [day_summary(entries, d) for d in days if any(e.get("date") == d for e in entries)]
    n = len(logged)
    return {"days_logged": n,
            "avg_kcal": round(sum(s["kcal"] for s in logged) / n) if n else None,
            "avg_protein": round(sum(s["protein"] for s in logged) / n) if n else None}


def weight_add(root, kg: float, day: str | None = None, now: datetime | None = None) -> dict:
    if not 35 <= float(kg) <= 300:
        raise InputError("вага: 35–300 кг")
    entry = {"date": day or (now or now_local()).date().isoformat(), "kg": round(float(kg), 1)}
    _append(data_dir(root) / "weight.jsonl", entry)
    return entry


def weight_trend(entries: list[dict], today: str) -> dict:
    """7-денне середнє проти попередніх 7 днів: рішення лише за трендом (playbook §2.4)."""
    end = date.fromisoformat(today)

    def window(lo: int, hi: int) -> tuple[float | None, int]:
        vals = [float(e["kg"]) for e in entries
                if "kg" in e and lo <= (end - date.fromisoformat(e["date"])).days < hi]
        return (round(sum(vals) / len(vals), 1), len(vals)) if vals else (None, 0)

    cur, n_cur = window(0, 7)
    prev, n_prev = window(7, 14)
    delta = round(cur - prev, 1) if cur is not None and prev is not None else None
    return {"avg7": cur, "n7": n_cur, "prev7": prev, "nprev": n_prev, "delta": delta}


# ── сховища fridge.json і followups.json ──────────────────────────────────────────────────────

def _read_store(path: Path, *, set_aside: bool = False) -> dict:
    """{"next_id": N, "items": [...]}. Зіпсований файл таймер читає як порожній і не чіпає; CLI відкладає його
    вбік (`<файл>.bad`) і починає чисто — записане вручну не зникає безслідно."""
    path = Path(path)
    data = load_json(path)
    if data is None and set_aside and path.exists():
        os.replace(path, path.with_name(path.name + ".bad"))
    raw = (data or {}).get("items")
    items = [i for i in raw if isinstance(i, dict)] if isinstance(raw, list) else []
    ids = [i["id"] for i in items if isinstance(i.get("id"), int)]
    try:
        next_id = int((data or {}).get("next_id") or 1)
    except (TypeError, ValueError):
        next_id = 1
    return {"next_id": max(next_id, max(ids, default=0) + 1), "items": items}


def load_fridge(ndir: Path) -> list[dict]:
    """Позиції трекера для таймера. `ndir` — <каталог агента>/nutrition."""
    return _read_store(Path(ndir) / "fridge.json")["items"]


def load_followups(ndir: Path) -> list[dict]:
    return _read_store(Path(ndir) / "followups.json")["items"]


def update_store(path: Path, change) -> bool:
    """Таймер: прочитати СВІЖЕ, змінити своє (`change(items) -> True`, якщо щось змінила), записати.
    Відсутнього чи зіпсованого файлу не чіпає. Читати свіже — щоб не затерти те, що агент записав, поки таймер
    будив його."""
    path = Path(path)
    if load_json(path) is None:
        return False
    store = _read_store(path)
    if not change(store["items"]):
        return False
    save_json(path, store)
    return True


def _by_id(items: list[dict], item_id: int, what: str) -> dict:
    found = next((i for i in items if i.get("id") == item_id), None)
    if found is None:
        raise InputError(f"#{item_id}: немає такого {what}")
    return found


# ── холодильник (RULES.md §5) ─────────────────────────────────────────────────────────────────

def _stamp(value, field: str, *, date_ok: bool) -> str | None:
    """YYYY-MM-DD (якщо date_ok) або YYYY-MM-DDTHH:MM — місцевий час клієнта, без пояса."""
    if value in (None, ""):
        return None
    text = str(value).strip()
    try:
        if DATE_RE.fullmatch(text) and date_ok:
            return date.fromisoformat(text).isoformat()
        if STAMP_RE.fullmatch(text):
            return datetime.fromisoformat(text).strftime("%Y-%m-%dT%H:%M")
    except ValueError:
        pass
    raise InputError(f"{field}: " + ("YYYY-MM-DD або " if date_ok else "") + "YYYY-MM-DDTHH:MM")


def deadline(stamp: str) -> datetime:
    """Момент, до якого треба зʼїсти: дата без часу — до кінця цього дня."""
    return datetime.fromisoformat(stamp + "T23:59" if len(stamp) == 10 else stamp)


def _fridge_fields(raw: dict, base: dict) -> dict:
    unknown = set(raw) - set(FRIDGE_INPUT)
    if unknown:
        raise InputError("fridge: невідомі поля " + ", ".join(sorted(map(str, unknown)))
                         + "; можна: " + ", ".join(FRIDGE_INPUT))
    m = {**base, **raw}
    status = m.get("status") or "active"
    if status not in FRIDGE_STATUSES[:3]:
        raise InputError("status: active, plan, nonperishable (закриває лише fridge close)")
    eat_by = _stamp(m.get("eat_by"), "eat_by", date_ok=True)
    if status == "active" and not eat_by:
        raise InputError("eat_by: для active потрібен термін — YYYY-MM-DD або YYYY-MM-DDTHH:MM")
    remind_at = _stamp(m.get("remind_at"), "remind_at", date_ok=False)
    if remind_at and eat_by and datetime.fromisoformat(remind_at) > deadline(eat_by):
        raise InputError("remind_at: пізніше за eat_by — нагадування не матиме сенсу")
    return {
        "product": _text(m.get("product"), "product", 80, required=True),
        "where": _text(m.get("where") or "холодильник", "where", 80),
        "left": _text(m.get("left"), "left", 80),
        "opened": _stamp(m.get("opened"), "opened", date_ok=True),
        "eat_by": eat_by,
        "eat_by_source": _text(m.get("eat_by_source"), "eat_by_source", 80),
        "remind_at": remind_at,
        "status": status,
        "asks": _whole(m.get("asks", 0), "asks", 0, 20),
    }


def fridge_add(root, raw: dict) -> dict:
    fields = _fridge_fields(raw, {})
    path = data_dir(root) / "fridge.json"
    store = _read_store(path, set_aside=True)
    item = {"id": store["next_id"], **fields, "reminded_at": None, "closed": None}
    store["items"].append(item)
    store["next_id"] += 1
    save_json(path, store)
    return item


def fridge_update(root, item_id: int, raw: dict) -> dict:
    path = data_dir(root) / "fridge.json"
    store = _read_store(path, set_aside=True)
    item = _by_id(store["items"], item_id, "запису в холодильнику")
    if item.get("status") == "closed":
        raise InputError(f"#{item_id}: закрито — змінювати не можна, додай нову позицію")
    fields = _fridge_fields(raw, {k: item.get(k) for k in FRIDGE_INPUT})
    if fields["remind_at"] != item.get("remind_at"):
        item["reminded_at"] = None                       # нова мить нагадування — таймер може сказати знову
    item.update(fields)
    save_json(path, store)
    return item


def fridge_close(root, item_id: int, how: str, now: datetime | None = None) -> dict:
    if how not in CLOSE_HOW:
        raise InputError("how: " + ", ".join(CLOSE_HOW))
    path = data_dir(root) / "fridge.json"
    store = _read_store(path, set_aside=True)
    item = _by_id(store["items"], item_id, "запису в холодильнику")
    if item.get("status") == "closed":
        raise InputError(f"#{item_id}: уже закрито")
    item["status"] = "closed"
    item["closed"] = {"how": how, "at": (now or now_local()).isoformat(timespec="seconds")}
    save_json(path, store)
    return item


def _deadline_key(eat_by) -> str:
    text = eat_by if isinstance(eat_by, str) and DATE_RE.match(eat_by) else "9999-12-31"
    return text + "T23:59" if len(text) == 10 else text


def fridge_show(root, status: str | None = None) -> list[dict]:
    """Живе (active, plan, nonperishable); `status` — одна група, `all` — разом із закритими."""
    if status not in (None, "all", *FRIDGE_STATUSES):
        raise InputError("status: " + ", ".join(FRIDGE_STATUSES) + ", all")
    items = _read_store(data_dir(root) / "fridge.json")["items"]
    if status is None:
        items = [i for i in items if i.get("status") != "closed"]
    elif status != "all":
        items = [i for i in items if i.get("status") == status]
    order = {s: k for k, s in enumerate(FRIDGE_STATUSES)}
    return sorted(items, key=lambda i: (order.get(i.get("status"), len(order)), _deadline_key(i.get("eat_by")),
                                        str(i.get("id"))))


def fridge_due_items(items: list[dict], day: str) -> list[dict]:
    """Активні позиції зі строком не пізніше кінця наступної доби після `day`; `overdue` — строк раніший за `day`."""
    limit = (date.fromisoformat(day) + timedelta(days=1)).isoformat()
    out = [{**i, "overdue": i["eat_by"][:10] < day} for i in items
           if i.get("status") == "active" and isinstance(i.get("eat_by"), str) and DATE_RE.match(i["eat_by"])
           and i["eat_by"][:10] <= limit]
    return sorted(out, key=lambda i: (_deadline_key(i["eat_by"]), str(i.get("id"))))


def fridge_due(root, day: str) -> list[dict]:
    return fridge_due_items(_read_store(data_dir(root) / "fridge.json")["items"], day)


# ── нагадування (RULES.md §5, §6, §9) ─────────────────────────────────────────────────────────

def _moment(value, after: datetime, field: str, tzinfo=None) -> datetime:
    """ГГ:ХХ → найближча така мить строго після `after` (як будильник); ISO → як є, пояс — у місцевий час клієнта."""
    text = str(value).strip()
    if re.fullmatch(r"\d{1,2}:\d{2}", text):
        h, m = (int(x) for x in _hhmm(text, field).split(":"))
        moment = after.replace(hour=h, minute=m)
        return moment if moment > after else moment + timedelta(days=1)
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        raise InputError(f"{field}: ГГ:ХХ або YYYY-MM-DDTHH:MM") from None
    if moment.tzinfo is not None:
        moment = (moment.astimezone(tzinfo) if tzinfo else moment).replace(tzinfo=None)
    return moment.replace(second=0, microsecond=0)


def remind_add(root, *, kind: str, note: str = "", in_min=None, at=None, every=None, until=None,
               now: datetime | None = None) -> dict:
    now = now or now_local()
    if kind not in REMIND_KINDS:
        raise InputError("kind: " + ", ".join(REMIND_KINDS))
    note = _text(note, "note", 120)
    if kind == "custom" and not note:
        raise InputError("note: для custom потрібен текст нагадування")
    if (in_min is None) == (at is None):
        raise InputError("потрібне рівно одне з: --in <хвилин> або --at <ГГ:ХХ | YYYY-MM-DDTHH:MM>")
    naive_now = now.replace(second=0, microsecond=0, tzinfo=None)
    if in_min is not None:
        next_at = naive_now + timedelta(minutes=_whole(in_min, "--in", 1, 7 * 1440))
    else:
        next_at = _moment(at, naive_now, "--at", now.tzinfo)
    every_min = _whole(every, "--every", 5, 1440) if every is not None else None
    until_at = _moment(until, next_at, "--until", now.tzinfo) if until is not None else None
    if until_at is not None and until_at <= next_at:
        raise InputError("--until: раніше за перше нагадування")
    path = data_dir(root) / "followups.json"
    store = _read_store(path, set_aside=True)
    item = {"id": store["next_id"], "kind": kind, "note": note, "next_at": next_at.isoformat(timespec="minutes"),
            "every_min": every_min, "until": until_at.isoformat(timespec="minutes") if until_at else None,
            "status": "open", "fired": 0, "created": now.isoformat(timespec="seconds")}
    store["items"].append(item)
    store["next_id"] += 1
    save_json(path, store)
    return item


def remind_done(root, *, item_id: int | None = None, kind: str | None = None) -> list[dict]:
    """Закрити нагадування: за номером (відкрите чи перенесене) або всі ВІДКРИТІ певного виду."""
    if (item_id is None) == (kind is None):
        raise InputError("потрібне одне з: <id> або --kind <вид>")
    if kind is not None and kind not in REMIND_KINDS:
        raise InputError("kind: " + ", ".join(REMIND_KINDS))
    path = data_dir(root) / "followups.json"
    store = _read_store(path, set_aside=True)
    if item_id is not None:
        found = _by_id(store["items"], item_id, "нагадування")
        closing = [found] if found.get("status") in ("open", "carried") else []
    else:
        closing = [i for i in store["items"] if i.get("kind") == kind and i.get("status") == "open"]
    for item in closing:
        item["status"] = "done"
    if closing:
        save_json(path, store)
    return closing


def remind_list(root, everything: bool = False) -> list[dict]:
    items = _read_store(data_dir(root) / "followups.json")["items"]
    if not everything:
        items = [i for i in items if i.get("status") in ("open", "carried")]
    return sorted(items, key=lambda i: (str(i.get("next_at")), str(i.get("id"))))


# ── v2: налаштування ─────────────────────────

FAT_PCT = 30                                     # частка жиру в ккал
SETTINGS_DEFAULT = {"intensity": "daily", "no_numbers": False, "tone": "warm",
                    "water": {"enabled": False, "glass_ml": 250, "reminders": 2},
                    "meal_reminders": True, "cart_suggestions": True, "shop_hints": True}
WEEKDAY_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "нд")
WEEKDAY_ACC = ("в понеділок", "у вівторок", "у середу", "у четвер", "у пʼятницю", "у суботу", "у неділю")
WEEKDAY_GEN = ("понеділка", "вівторка", "середи", "четверга", "пʼятниці", "суботи", "неділі")

GOAL_WORDS = {"lose": "схуднути", "gain": "набрати масу", "keep": "тримати вагу", "energy": "більше енергії",
              "regular": "налагодити режим"}


def _bool(value, field: str) -> bool:
    if not isinstance(value, bool):
        raise InputError(f"{field}: true або false")
    return value


def clean_settings(raw) -> dict:
    """Лише задані ключі, перевірені. Зливає й доповнює дефолтами `settings_of`."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise InputError("settings: обʼєкт {intensity, no_numbers, tone, water, meal_reminders, cart_suggestions, shop_hints}")
    unknown = set(raw) - set(SETTINGS_DEFAULT)
    if unknown:
        raise InputError("settings: невідомі поля " + ", ".join(sorted(map(str, unknown)))
                         + "; можна: " + ", ".join(SETTINGS_DEFAULT))
    out: dict = {}
    for key, value in raw.items():
        if key == "intensity" and value not in INTENSITIES:
            raise InputError("settings.intensity: " + ", ".join(INTENSITIES))
        if key == "tone" and value not in TONES:
            raise InputError("settings.tone: " + ", ".join(TONES))
        if key in ("no_numbers", "meal_reminders", "cart_suggestions", "shop_hints"):
            value = _bool(value, f"settings.{key}")
        if key == "water":
            value = _clean_water_settings(value)
        out[key] = value
    return out


def _clean_water_settings(raw) -> dict:
    if not isinstance(raw, dict) or set(raw) - set(SETTINGS_DEFAULT["water"]):
        raise InputError("settings.water: {enabled, glass_ml, reminders}")
    out: dict = {}
    if "enabled" in raw:
        out["enabled"] = _bool(raw["enabled"], "settings.water.enabled")
    if "glass_ml" in raw:
        out["glass_ml"] = _whole(raw["glass_ml"], "settings.water.glass_ml", 100, 1000)
    if "reminders" in raw:
        out["reminders"] = _whole(raw["reminders"], "settings.water.reminders", 0, 3)
    return out


def _merge_settings(base: dict, extra: dict) -> dict:
    """Глибоке злиття: `water` зливається за ключами, решта — заміна."""
    out = {**base, **extra}
    if isinstance(base.get("water"), dict) and isinstance(extra.get("water"), dict):
        out["water"] = {**base["water"], **extra["water"]}
    return out


def settings_of(profile: dict) -> dict:
    """settings із дефолтами. Зіпсований чи вручну змінений файл не валить таймер: погане значення → дефолт."""
    raw = (profile or {}).get("settings")
    try:
        given = clean_settings(raw)
    except InputError:
        given = {}
    s = _merge_settings({**SETTINGS_DEFAULT, "water": dict(SETTINGS_DEFAULT["water"])}, given)
    if "eating_disorder" in ((profile or {}).get("medical_flags") or []):
        s["no_numbers"] = True
    return s


# ── що клієнт не їсть ───────────────────────────────────────────────────────────────────────

# Слова з анкети (restrictions + allergens) → групи продуктів; за групами підбираються факти дня (`needs`) і так само
# перевіряється меню. Не рекомендувати суперечне анкеті (алерген, веган, «не їм рибу»).
AVOID_TRIGGERS = {
    "fish": ("риб", "морепродукт", "лосос", "тунц", "креветк", "fish", "seafood", "shrimp", "salmon"),
    "meat": ("м'яс", "мяс", "meat"),
    "poultry": ("курк", "курят", "птиц", "індичк", "індик", "chicken", "turkey", "poultry"),
    "dairy": ("молоч", "молок", "лактоз", "сир", "йогурт", "кефір", "вершк", "dairy", "lactose", "milk", "cheese"),
    "eggs": ("яйц", "яєчн", "eggs", "egg allergy"),
    "gluten": ("глютен", "целіак", "пшениц", "gluten", "celiac", "coeliac"),
    "nuts": ("горіх", "арахіс", "мигдал", "фундук", "nuts", "peanut", "almond"),
}
VEGAN_WORDS = ("веган", "vegan")
EATS_MAX = 60
# Дієта, якої людина не просила (напр. ціль «більше енергії» не привід обирати «рослинну програму»).
DIET_WORDS = ("веган", "vegan", "рослинн", "plant-based", "plant based", "вегетаріан", "vegetarian", "пісн", "кето",
              "keto", "палео", "детокс", "detox", "сироїд", "безглютен", "без глютен", "безлактоз", "без лактоз")
VEGETARIAN_WORDS = ("вегет", "vegetarian", "рослин", "plant")
AVOID_WORDS = {"fish": "риба", "meat": "мʼясо", "poultry": "птиця", "dairy": "молочне", "eggs": "яйця",
               "gluten": "глютен", "nuts": "горіхи"}


def _plain(text) -> str:
    return str(text).lower().translate(str.maketrans({"ʼ": "'", "’": "'", "`": "'"}))


def profile_avoids(profile: dict) -> set[str]:
    """Групи продуктів, яких клієнт не їсть: з `restrictions` і `allergens`. Веган → усе тваринне, вегетаріанець і
    «рослинна» → мʼясо, птиця, риба."""
    profile = profile or {}
    words = [_plain(w) for key in ("restrictions", "allergens") for w in profile.get(key) or []]
    out = {g for g, stems in AVOID_TRIGGERS.items() if any(s in w for w in words for s in stems)}
    if any(s in w for w in words for s in VEGAN_WORDS):
        out |= {"fish", "meat", "poultry", "dairy", "eggs"}
    if any(s in w for w in words for s in VEGETARIAN_WORDS):
        out |= {"fish", "meat", "poultry"}
    if "meat" in out and any(s in w for w in words for s in ("м'яс", "мяс", "meat")):
        out.add("poultry")                              # «не їм мʼясо» — і птицю теж
    return out


def ensure_journey_start(root, today: str) -> bool:
    """Перший `profile set`/`log add` фіксує дату початку клієнта (`journey_start`): від неї рахують goal_review,
    розрив у щоденнику й контекст. Анкети ще нема — нічого не пишемо (її створить profile set)."""
    path = data_dir(root) / "profile.json"
    profile = load_json(path)
    if not profile or profile.get("journey_start"):
        return False
    save_json(path, {**profile, "journey_start": today})
    return True


# ── кошик (cart.json) ─────────────────────────────────────────────────────────────────────────

DEPTS = ("Овочі й фрукти", "М'ясо й риба", "Молочне й яйця", "Бакалія", "Хліб", "Заморожене", "Напої", "Інше")
DEPT_EMOJI = {"Овочі й фрукти": "🥬", "М'ясо й риба": "🥩", "Молочне й яйця": "🥛", "Бакалія": "🌾", "Хліб": "🍞",
              "Заморожене": "🧊", "Напої": "🥤", "Інше": "🛒"}
# Порядок важливий: перший збіг виграє. Основа слова, що закінчується на «=», — лише ціле слово.
DEPT_KEYWORDS = (
    ("Заморожене", ("заморож", "морозив", "пельмен", "вареник", "сорбет", "фрі=")),
    ("Хліб", ("хліб", "лаваш", "батон", "булк", "булоч", "багет", "тост", "піта=", "піту=", "чіабат", "лепіш")),
    ("Напої", ("вода=", "воду=", "води=", "водою=", "мінералк", "сік=", "соки=", "сока=", "кава=", "каву=", "кави=",
               "чай=", "чаю=", "лимонад", "компот", "кола=", "напій", "напої", "смузі", "пиво", "вино=", "енергетик",
               "какао=")),
    ("Бакалія", ("консерв", "паста=", "пасту=", "пасти=", "соус", "кетчуп", "майонез", "сироп", "оцет", "олія=",
                 "олії=", "олію=", "оливк", "соняшников", "спеці", "приправ")),
    ("М'ясо й риба", ("м'яс", "мяс", "куряч", "курк", "курин", "курят", "філе", "індичк", "свинин", "яловичин",
                      "телятин", "баранин", "качк", "фарш", "ковбас", "сосиск", "бекон", "шинк", "печінк", "риб",
                      "лосос", "сьомг", "тунец", "тунц", "форел", "оселед", "скумбр", "креветк", "кальмар", "тріск",
                      "мінтай", "краб", "морепродукт")),
    ("Молочне й яйця", ("молок", "молоч", "сир", "кефір", "йогурт", "ряжанк", "сметан", "вершк", "масл", "яйц", "яєц",
                        "яйко", "творог", "моцарел", "бринз", "фета=", "пармезан", "риккот", "маскарпоне", "кисломолоч")),
    ("Овочі й фрукти", ("овоч", "фрукт", "морк", "картопл", "цибул", "часник", "огір", "помідор", "томат", "капуст",
                        "броколі", "кабач", "цукін", "баклажан", "буряк", "гарбуз", "редиск", "селер", "імбир",
                        "гриб", "печериц", "шпинат", "салат", "рукол", "зелен", "петрушк", "кріп=", "кропу=",
                        "базилік", "кінза", "кінзи", "м'ят", "болгарськ", "авокадо", "яблук", "груш", "банан",
                        "апельсин", "мандарин", "лимон", "ківі", "виноград", "ягод", "полуниц", "лохин", "малин",
                        "чорниц", "персик", "абрикос", "слив", "динь", "дині", "кавун", "ананас", "манго", "гранат",
                        "порічк", "вишн", "черешн", "хурм", "грейпфрут", "спаржа", "горошок=", "перець=")),
    ("Бакалія", ("круп", "гречк", "рис=", "рису=", "вівсян", "вівс=", "пластівц", "мюслі", "гранол", "макарон",
                 "спагеті", "локшин", "вермішел", "борошн", "цукор", "цукру", "сіль=", "солі=", "мед=", "меду=",
                 "перець", "квасол", "сочевиц", "нут=", "нуту=", "горіх", "мигдал", "насіння", "кіноа", "булгур",
                 "кускус", "пшон", "ячн", "манк", "хумус", "тофу", "родзинк", "курага", "чорнослив", "сухофрукт",
                 "шоколад", "печиво", "батончик", "олі")),
)
_APOS = str.maketrans({"ʼ": "'", "’": "'", "`": "'"})


def dept_of(name: str) -> str:
    """Відділ магазину за словником ключових слів (українська); не впізнали — «Інше»."""
    words = re.findall(r"[\w']+", str(name).lower().translate(_APOS))
    for dept, stems in DEPT_KEYWORDS:
        for word in words:
            for stem in stems:
                if word == stem[:-1] if stem.endswith("=") else word.startswith(stem):
                    return dept
    return "Інше"


def _cart_path(root) -> Path:
    return data_dir(root) / "cart.json"


def _clean_cart_entry(raw, default_for: str = "") -> dict:
    if isinstance(raw, str):
        raw = {"name": raw}
    if not isinstance(raw, dict):
        raise InputError("cart: позиція — рядок або {name, qty, dept, for_dish, promo}")
    name = _text(raw.get("name"), "name", 80, required=True)
    dept = raw.get("dept") or dept_of(name)
    if dept not in DEPTS:
        raise InputError("dept: " + ", ".join(DEPTS))
    return {"name": name, "qty": _text(raw.get("qty"), "qty", 40), "dept": dept,
            "for_dish": _text(raw.get("for_dish") or default_for, "for_dish", 140),
            "promo": _text(raw.get("promo"), "promo", 80)}


def parse_cart_input(text, default_for: str = "") -> list[dict]:
    """JSON-список (рядків чи обʼєктів), один обʼєкт або рядок через кому/перенос."""
    if text is None or not str(text).strip():
        raise InputError("cart add '<json список | рядок через кому>'")
    text = str(text).strip()
    if text[0] in "[{":
        raw = json.loads(text)
        raw = raw if isinstance(raw, list) else [raw]
    else:
        raw = [x for x in re.split(r"[,\n]", text) if x.strip()]
    if not raw:
        raise InputError("cart add: порожній список")
    return [_clean_cart_entry(x, default_for) for x in raw]


def _allergen_hits(profile: dict, name: str) -> list[str]:
    low = str(name).lower()
    return [a for a in (str(x).strip().lower() for x in profile.get("allergens") or []) if a and a in low]


def allergen_warnings(profile: dict, labelled: list[tuple[str, str]]) -> list[str]:
    """(назва, де зустрілась) → попередження про алерген з анкети; підрядок без урахування регістру."""
    out = []
    for name, where in labelled:
        for hit in _allergen_hits(profile, name):
            out.append(f"Увага, алерген «{hit}» в анкеті: {where}")
    return list(dict.fromkeys(out))


def _cart_insert(store: dict, entries: list[dict], source: str, now: datetime) -> list[dict]:
    """Додати позиції; та сама нікуплена позиція для тієї ж страви вдруге не дублюється."""
    added = []
    for e in entries:
        if any((source == "menu" or not i.get("checked")) and str(i.get("name", "")).lower() == e["name"].lower()
               and i.get("for_dish") == e["for_dish"] for i in store["items"]):
            continue
        item = {"id": store["next_id"], **e, "source": source, "checked": False,
                "added_at": now.isoformat(timespec="seconds"), "checked_at": None}
        store["items"].append(item)
        store["next_id"] += 1
        added.append(item)
    return added


def _cart_drop(store: dict, tag: str) -> int:
    """Прибрати позиції страви, які додало меню й які ще не куплені."""
    keep = [i for i in store["items"] if not (i.get("source") == "menu" and not i.get("checked")
                                              and i.get("for_dish") == tag)]
    removed = len(store["items"]) - len(keep)
    store["items"][:] = keep
    return removed


def cart_add(root, entries: list[dict], *, source: str = "chat", now: datetime | None = None) -> dict:
    now = now or now_local()
    path = _cart_path(root)
    store = _read_store(path, set_aside=True)
    added = _cart_insert(store, entries, source, now)
    if added:
        save_json(path, store)
    warnings = allergen_warnings(_profile(data_dir(root)), [(e["name"], f"«{e['name']}» у кошику") for e in entries])
    return {"added": added, "warnings": warnings}


def cart_check(root, item_id: int, undo: bool = False, now: datetime | None = None) -> dict:
    path = _cart_path(root)
    store = _read_store(path, set_aside=True)
    item = _by_id(store["items"], item_id, "позиції в кошику")
    item["checked"] = not undo
    item["checked_at"] = None if undo else (now or now_local()).isoformat(timespec="seconds")
    save_json(path, store)
    return item


def cart_remove(root, item_id: int) -> dict:
    path = _cart_path(root)
    store = _read_store(path, set_aside=True)
    item = _by_id(store["items"], item_id, "позиції в кошику")
    store["items"].remove(item)
    save_json(path, store)
    return item


def cart_list(root) -> dict:
    items = _read_store(_cart_path(root))["items"]
    return {"items": items, "count": len(items), "unchecked": sum(1 for i in items if not i.get("checked"))}


def cart_text(root) -> dict:
    """Список для чату: за відділами, ☐ перед кожною позицією (куплене не показуємо)."""
    items = [i for i in _read_store(_cart_path(root))["items"] if not i.get("checked")]
    if not items:
        return {"text": "Кошик порожній."}
    lines = ["🛒 Список покупок"]
    for dept in DEPTS:
        rows = [i for i in items if (i.get("dept") if i.get("dept") in DEPTS else "Інше") == dept]
        if rows:
            lines += ["", f"{DEPT_EMOJI[dept]} {dept}"]
            lines += [f"☐ {i['name']}" + (f" — {i['qty']}" if i.get("qty") else "") for i in rows]
    return {"text": "\n".join(lines)}


def cart_clear(root, checked_only: bool = False) -> dict:
    """Прибрати куплене (або все). Куплена бакалія й напої стають запасами: `fridge add` зі статусом nonperishable
    у «шафі»; свіже (молоко, мʼясо, овочі) агент заводить у холодильник сам — зі строком."""
    path = _cart_path(root)
    store = _read_store(path, set_aside=True)
    bought = [i for i in store["items"] if i.get("checked")]
    left = [i for i in store["items"] if not i.get("checked")]
    removed = len(store["items"]) - len(left) if checked_only else len(store["items"])
    store["items"][:] = left if checked_only else []
    if not checked_only and _menu_path(root).exists():          # клієнт очистив кошик — заміни страв його не наповнюють
        menu = _menu_store(root)
        if menu.get("cart") is not False:
            menu["cart"] = False
            _save_menu(root, menu, now_local())
    stocked = []
    have = {str(i.get("product", "")).lower() for i in _read_store(data_dir(root) / "fridge.json")["items"]
            if i.get("status") == "nonperishable"}
    for item in bought:
        if item.get("dept") in ("Бакалія", "Напої") and item["name"].lower() not in have:
            fridge_add(root, {"product": item["name"], "where": "шафа", "status": "nonperishable"})
            have.add(item["name"].lower())
            stocked.append(item["name"])
    save_json(path, store)
    return {"cleared": removed, "to_stock": stocked}


# ── меню (menu.json) ──────────────────────────────────────────────────────────────────────────

MENU_MODES = ("cook", "order", "leftover")
MENU_STATUSES = ("planned", "done", "skipped")
ALTS_MAX = 3


def load_menu(ndir) -> dict:
    """menu.json для таймера й застосунку; нема чи зіпсований — порожнє `{"days": {}}`."""
    data = load_json(Path(ndir) / "menu.json")
    if not data or not isinstance(data.get("days"), dict):
        return {"days": {}}
    data["days"] = {k: [x for x in v if isinstance(x, dict)] for k, v in data["days"].items()
                    if DATE_RE.fullmatch(str(k)) and isinstance(v, list)}
    return data


def menu_day(menu: dict, day: str) -> list[dict]:
    return list((menu.get("days") or {}).get(day) or [])


def _clean_ingredients(raw) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 40:
        raise InputError("ingredients: список до 40 позицій")
    out = []
    for x in raw:
        x = {"name": x} if isinstance(x, str) else x
        if not isinstance(x, dict):
            raise InputError("ingredients: рядок або {name, qty, have}")
        have = _bool(x["have"], "ingredients.have") if "have" in x else True
        out.append({"name": _text(x.get("name"), "ingredients.name", 80, required=True),
                    "qty": _text(x.get("qty"), "ingredients.qty", 40), "have": have})
    return out


def _clean_dish(raw, *, default_meal: str | None = None, alt: bool = False) -> dict:
    if not isinstance(raw, dict):
        raise InputError("страва: обʼєкт {dish, meal, kcal, …}")
    mode = raw.get("mode") or "cook"
    if mode not in MENU_MODES:
        raise InputError("mode: " + ", ".join(MENU_MODES))
    steps = raw.get("steps") or []
    if not isinstance(steps, list) or len(steps) > 20:
        raise InputError("steps: список до 20 кроків")
    dish = {"dish": _text(raw.get("dish"), "dish", 120, required=True),
            "kcal": _whole(raw.get("kcal", 0), "kcal", 0, KCAL_MAX),
            "protein": _whole(raw.get("protein", 0), "protein", 0, 500),
            "cook_min": _whole(raw.get("cook_min", 0), "cook_min", 0, 600),
            "mode": mode, "ingredients": _clean_ingredients(raw.get("ingredients")),
            "steps": [_text(s, "steps", 300) for s in steps if str(s).strip()]}
    if alt:
        return dish
    meal = raw.get("meal") or default_meal
    if meal not in MEALS:
        raise InputError("meal: " + ", ".join(MEALS))
    status = raw.get("status") or "planned"
    if status not in MENU_STATUSES:
        raise InputError("status: " + ", ".join(MENU_STATUSES))
    alts = raw.get("alts") or []
    if not isinstance(alts, list) or len(alts) > ALTS_MAX:
        raise InputError(f"alts: до {ALTS_MAX} варіантів")
    dish.update({"meal": meal, "note": _text(raw.get("note"), "note", 200),
                 "defrost": _bool(raw["defrost"], "defrost") if "defrost" in raw else False,
                 "alts": [_clean_dish(a, alt=True) for a in alts], "status": status,
                 "from_app": _bool(raw["from_app"], "from_app") if "from_app" in raw else False})
    return dish


def _dish_tag(dish: str, day: str) -> str:
    return f"{dish} ({WEEKDAY_SHORT[date.fromisoformat(day).weekday()]})"


def _menu_cart_entries(dish: dict, day: str) -> list[dict]:
    """Що докупити для страви: лише якщо її готують, і лише інгредієнти з have=false."""
    if dish.get("mode") != "cook":
        return []
    tag = _dish_tag(dish["dish"], day)
    return [{"name": i["name"], "qty": i["qty"], "dept": dept_of(i["name"]), "for_dish": tag, "promo": ""}
            for i in dish.get("ingredients") or [] if i.get("have") is False]


def _cart_sync(root, drop: list[tuple[dict, str]], add: list[tuple[dict, str]], now: datetime) -> int:
    """Одним записом: прибрати позиції старих страв, додати позиції нових (source=menu)."""
    if not drop and not add:
        return 0
    path = _cart_path(root)
    store = _read_store(path, set_aside=True)
    for dish, day in drop:
        _cart_drop(store, _dish_tag(dish["dish"], day))
    added = _cart_insert(store, [e for dish, day in add for e in _menu_cart_entries(dish, day)], "menu", now)
    save_json(path, store)
    return len(added)


def _menu_path(root) -> Path:
    return data_dir(root) / "menu.json"


def _menu_store(root) -> dict:
    m = load_menu(data_dir(root))
    ids = [x["id"] for v in m["days"].values() for x in v if isinstance(x.get("id"), int)]
    try:
        nid = int(m.get("next_id") or 1)
    except (TypeError, ValueError):
        nid = 1
    m["next_id"] = max(nid, max(ids, default=0) + 1)
    return m


def _cart_linked(menu: dict) -> bool:
    """Кошик іде за меню (заміна страви оновлює його). Старе меню без позначки — як було раніше: іде."""
    return menu.get("cart") is not False


def cart_from_menu(root, since: str, now: datetime | None = None) -> dict:
    """Клієнт погодився на кошик під меню: інгредієнти з have=false страв «готую» від `since` — у кошик, і далі
    кошик іде за меню (заміна страви його оновлює)."""
    now = now or now_local()
    menu = _menu_store(root)
    menu["cart"] = True
    _save_menu(root, menu, now)
    path = _cart_path(root)
    store = _read_store(path, set_aside=True)
    added = _cart_insert(store, [e for day, dishes in sorted(menu["days"].items()) if day >= since
                                 for dish in dishes for e in _menu_cart_entries(dish, day)], "menu", now)
    save_json(path, store)
    return {"added": added, "count": len(added), "since": since}


def _save_menu(root, menu: dict, now: datetime) -> None:
    menu["updated_at"] = now.isoformat(timespec="seconds")
    save_json(_menu_path(root), menu)


def _monday(day: str) -> str:
    d = date.fromisoformat(day)
    return (d - timedelta(days=d.weekday())).isoformat()


def _find_dish(menu: dict, dish_id: int) -> tuple[str, int, dict]:
    for day, dishes in menu["days"].items():
        for idx, dish in enumerate(dishes):
            if dish.get("id") == dish_id:
                return day, idx, dish
    raise InputError(f"#{dish_id}: немає такої страви в меню")


def _menu_warnings(profile: dict, day: str, dish: dict) -> list[str]:
    pairs = [(dish["dish"], f"страва «{dish['dish']}» ({day})")]
    pairs += [(i["name"], f"інгредієнт «{i['name']}» у страві «{dish['dish']}» ({day})") for i in dish["ingredients"]]
    for a in dish.get("alts") or []:
        pairs.append((a["dish"], f"варіант «{a['dish']}» до страви «{dish['dish']}» ({day})"))
        pairs += [(i["name"], f"інгредієнт «{i['name']}» у варіанті «{a['dish']}» ({day})") for i in a["ingredients"]]
    return allergen_warnings(profile, pairs)


def _words(text) -> list[str]:
    return re.findall(r"[a-zа-яіїєґ']{3,}", _plain(text))


def _stem(word: str) -> str:
    return word[:max(4, len(word) - 2)]


def _mentions(phrase: str, text: str) -> bool:
    """Усі значущі слова фрази (основою) є в тексті: «буряк» ловить «буряковий салат», «гречка» — «гречана каша»."""
    stems = [_stem(w) for w in _words(phrase) if len(w) >= 4]
    low = _plain(text)
    return bool(stems) and all(st in low for st in stems)


def _dish_text(dish: dict) -> str:
    return " ".join([dish["dish"], *(i["name"] for i in dish.get("ingredients") or [])])


ANIMAL_PROTEIN_GROUPS = ("meat", "poultry", "fish")


def _has_animal_protein(text: str) -> bool:
    low = _plain(text)
    if any(st in low for g in ANIMAL_PROTEIN_GROUPS for st in AVOID_TRIGGERS[g]):
        return True
    return any(dept_of(w) == "М'ясо й риба" for w in _words(text) if len(w) >= 4)


def _menu_sanity(profile: dict, new_days: dict, all_days: dict) -> list[str]:
    """Перевірка адекватності меню проти анкети. Лише попередження: агент виправляє або пояснює людині."""
    out, profile = [], profile or {}
    avoids = profile_avoids(profile)
    said = " ".join(_plain(w) for k in ("restrictions", "allergens", "goal_words") for w in
                    ([profile.get(k)] if isinstance(profile.get(k), str) else profile.get(k) or []))
    live = [(day, x) for day, rows in sorted(new_days.items()) for x in rows if x.get("status") != "skipped"]
    t = profile.get("targets") or {}
    numbers_ok = not (profile.get("settings") or {}).get("no_numbers") and t.get("kcal")
    for day, rows in sorted(new_days.items()):
        day_rows = [x for x in rows if x.get("status") != "skipped"]
        if not numbers_ok or len(day_rows) < 3:
            continue
        kcal, prot = sum(x["kcal"] for x in day_rows), sum(x["protein"] for x in day_rows)
        if kcal and abs(kcal - t["kcal"]) > 0.15 * t["kcal"]:
            out.append(f"{day}: {kcal} ккал за день, а норма {t['kcal']} — розбіжність більша за 15 %, перерахуй порції")
        if t.get("protein_g") and kcal and prot < 0.8 * t["protein_g"]:
            out.append(f"{day}: білка {prot} г, а норма {t['protein_g']} г — додай білок у прийоми")
    for day, x in live:                                   # обмеження з анкети: не лише алергени
        text = _plain(_dish_text(x))
        for g in sorted(avoids):
            if g == "dairy" and ("безлактоз" in text or "без лактоз" in text):
                continue
            if any(st in text for st in AVOID_TRIGGERS[g]):
                out.append(f"{day}: «{x['dish']}» — {AVOID_WORDS[g]}, а людина цього не їсть (анкета)")
                break
        for word in profile.get("dislikes") or []:
            if _mentions(word, text):
                out.append(f"{day}: «{x['dish']}» — людина не любить «{word}» (dislikes)")
    for day, x in live:
        hit = next((w for w in DIET_WORDS if w in _plain(x["dish"]) and w not in said), None)
        if hit:
            out.append(f"{day}: «{x['dish']}» — «{hit}»: такої дієти людина не просила. Не вигадуй обмежень, "
                       f"спитай або прибери")
    main_meals = [x for _, x in live if x.get("meal") in ("lunch", "dinner")]
    if len(main_meals) >= 4 and not avoids & set(ANIMAL_PROTEIN_GROUPS) \
            and not any(_has_animal_protein(_dish_text(x)) for _, x in live):
        out.append("У меню жодної страви з мʼясом, птицею чи рибою, а в анкеті такого обмеження немає — це вигадана "
                   "дієта. Додай звичний людині білок або спитай, чи вона справді так їсть")
    eats = profile.get("eats") or []
    if len(eats) >= 5 and len(live) >= 3:
        menu_text = " ".join(_dish_text(x) for _, x in live)
        if not any(_mentions(e.split(",")[0], menu_text) for e in eats):
            out.append("Меню не спирається на те, що людина їсть (eats): жодного збігу. Склади з її продуктів")
    count = {}
    for day in sorted(all_days)[-7:]:
        for x in all_days[day]:
            if x.get("status") != "skipped":
                key = _plain(x["dish"]).strip()
                count[key] = count.get(key, 0) + 1
    out += [f"«{k}» стоїть {n} рази за тиждень — забагато повторів" for k, n in count.items() if n > 2]
    return out


THINK = (
    "Ціль людини її словами (goal_words) — що вона насправді хоче? «Більше енергії» — це режим, сніданок із білком, "
    "сон і вода, а не дієта.",
    "Обмеження — лише ті, що людина назвала (restrictions, allergens, medical). Жодних вигаданих: веган, рослинна, "
    "кето, детокс, без мʼяса — тільки якщо вона сама так сказала.",
    "Продукти, які людина їсть і купує (eats, recent_meals, fridge) — основа меню. Нове — не більше 1–2 страв на "
    "тиждень, і поясни чому.",
    "Як людина готує (cook_mode, kitchen, schedule) і скільки людей (household): реально приготувати в її ранок і вечір?",
    "Числа: калорії дня в межах норми ±15 %, білок не нижче норми; порції — побутовими мірами (measures).",
    "Чого людина не любить і що вже відкинула (dislikes, lessons) — не ставити.",
    "Перечитай меню очима людини: чи впізнає вона свою їжу? Якщо ні — переробляй до запису.",
)


def menu_brief(root, today: str) -> dict:
    """Усе, що відомо про людину, одним JSON — читати ПЕРЕД складанням меню (меню не складають «від балди»)."""
    d = data_dir(root)
    p = _profile(d)
    since = (date.fromisoformat(today) - timedelta(days=7)).isoformat()
    meals = [r for r in read_jsonl(d / "log.jsonl") if r.get("kind", "meal") == "meal" and str(r.get("date")) >= since]
    lessons = d / "lessons.md"
    lessons_text = lessons.read_text(encoding="utf-8")[-1500:] if lessons.exists() else ""
    silpo = (Path(root or agent_dir()) / ".config" / "silpo" / "tokens.json").exists()
    fridge = [{k: i.get(k) for k in ("name", "qty", "eat_by", "status")} for i in fridge_show(root)]
    keys = ("goal", "goal_words", "restrictions", "allergens", "medical_flags", "eats", "dislikes", "kitchen",
            "measures", "cook_mode", "household", "budget", "services", "favorite_places", "cafe_freq")
    out = {"today": today, **{k: p.get(k) for k in keys if p.get(k) not in (None, [], "")},
           "targets": {k: (p.get("targets") or {}).get(k) for k in ("kcal", "protein_g", "medical_hold")
                       if (p.get("targets") or {}).get(k) is not None},
           "avoids": sorted(AVOID_WORDS[g] for g in profile_avoids(p)),
           "fridge": fridge, "context": [i["text"] for i in context_list(root, today)],
           "recent_meals": [f"{r.get('date')} {r.get('meal')}: {r.get('what')}" for r in meals][-30:],
           "lessons_tail": lessons_text, "schedule": load_schedule(root), "silpo_connected": silpo}
    gaps = []
    if not p.get("targets"):
        gaps.append("немає анкети з нормою — спершу profile set")
    if not p.get("eats") and not meals and not fridge:
        gaps.append("невідомо, що людина їсть: спитай 3–5 звичних страв і продуктів" +
                    (" або прочитай її покупки: skills/silpo/handler.py history" if silpo else
                     " або запропонуй підключити Сільпо й прочитати її покупки"))
    elif silpo and not p.get("eats"):
        gaps.append("Сільпо підключено, а eats порожній — прочитай покупки: skills/silpo/handler.py history")
    if not p.get("cook_mode") and not p.get("kitchen"):
        gaps.append("невідомо, чи і як людина готує")
    out["gaps"], out["think"] = gaps, list(THINK)
    return out


def _menu_days_input(raw: dict) -> tuple[dict, str | None]:
    days = raw.get("days") if isinstance(raw.get("days"), dict) else {k: v for k, v in raw.items() if k != "week_start"}
    if not days:
        raise InputError("menu set: потрібні дні {\"days\": {\"YYYY-MM-DD\": [страви]}}")
    for key, dishes in days.items():
        _day_arg(key, "")
        if not isinstance(dishes, list):
            raise InputError(f"{key}: список страв")
    return days, (_day_arg(raw["week_start"], "") if raw.get("week_start") else None)


def menu_set(root, raw: dict, *, replace: bool = False, to_cart: bool = False, now: datetime | None = None) -> dict:
    """Записати дні меню (зливаються за датою; `replace` — лише ці дні). id видає скрипт. Кошик — лише з `to_cart` або
    коли його вже зібрали з меню (`cart from-menu`): тоді відсутні вдома інгредієнти страв, які готують, ідуть у кошик.
    До згоди клієнта кошик порожній (агент не наповнює кошик сам, без згоди клієнта)."""
    now = now or now_local()
    days_in, week_start = _menu_days_input(raw)
    menu = _menu_store(root)
    kept = {k: v for k, v in menu["days"].items() if k not in days_in} if not replace else {}
    dropped = [(x, k) for k, v in menu["days"].items() if replace or k in days_in for x in v]
    used = {x["id"] for v in kept.values() for x in v}
    old_ids = {(k, x.get("id")) for k, v in menu["days"].items() for x in v}
    new_days, added, warnings = {}, [], []
    profile = _profile(data_dir(root))
    for day in sorted(days_in):
        rows = []
        for raw_dish in days_in[day]:
            dish = _clean_dish(raw_dish)
            keep_id = raw_dish.get("id") if isinstance(raw_dish, dict) else None
            if (day, keep_id) in old_ids and keep_id not in used:
                dish_id = keep_id
            else:
                dish_id = menu["next_id"]
                menu["next_id"] += 1
            used.add(dish_id)
            dish = {"id": dish_id, **dish}
            rows.append(dish)
            added.append((dish, day))
            warnings += _menu_warnings(profile, day, dish)
        if rows:
            new_days[day] = rows
    menu["days"] = dict(sorted({**kept, **new_days}.items()))
    warnings += _menu_sanity(profile, new_days, menu["days"])
    menu["week_start"] = week_start or _monday(min(menu["days"] or days_in))
    menu["cart"] = bool(to_cart) or menu.get("cart") is True
    _save_menu(root, menu, now)
    cart_added = _cart_sync(root, dropped, added if menu["cart"] else [], now)
    return {"week_start": menu["week_start"], "updated_at": menu["updated_at"],
            "days": {d: [{"id": x["id"], "meal": x["meal"], "dish": x["dish"]} for x in v]
                     for d, v in new_days.items()},
            "cart_added": cart_added, "warnings": list(dict.fromkeys(warnings))}


def _brief(dish: dict) -> dict:
    return {k: dish.get(k) for k in ("dish", "kcal", "protein", "cook_min", "mode", "ingredients", "steps")}


def menu_swap(root, dish_id: int, *, alt: int | None = None, new: dict | None = None, source: str = "chat",
              now: datetime | None = None) -> dict:
    """Заміна страви з тим самим id: вибраний варіант (0-based `alt`) або нова страва. Стара йде у варіанти
    (на місце вибраного, чи в кінець, якщо є місце); кошик: стара страва знімається, нова додається."""
    if (alt is None) == (new is None):
        raise InputError("menu swap --id N: рівно одне з --alt K (0-based) або '<json страви>'")
    now = now or now_local()
    menu = _menu_store(root)
    day, idx, old = _find_dish(menu, dish_id)
    alts = list(old.get("alts") or [])
    if alt is not None:
        if not 0 <= alt < len(alts):
            raise InputError(f"--alt: 0–{len(alts) - 1}" if alts else "--alt: у страви немає варіантів")
        chosen = _clean_dish(alts[alt], alt=True)
        alts = alts[:alt] + [_brief(old)] + alts[alt + 1:]
        fresh = {**chosen, "note": "", "defrost": False, "alts": alts}
    else:
        chosen = _clean_dish({"meal": old["meal"], **(new or {})})
        alts = chosen["alts"] or alts
        if len(alts) < ALTS_MAX:
            alts = alts + [_brief(old)]
        fresh = {**chosen, "alts": alts}
    fresh = {**fresh, "id": old["id"], "meal": old["meal"], "status": "planned", "from_app": source == "app"}
    menu["days"][day][idx] = fresh
    _save_menu(root, menu, now)
    cart_added = _cart_sync(root, [(old, day)], [(fresh, day)] if _cart_linked(menu) else [], now)
    warnings = _menu_warnings(_profile(data_dir(root)), day, fresh)
    detail = f"{_lower(old['dish'])} {WEEKDAY_ACC[date.fromisoformat(day).weekday()]} → {_lower(fresh['dish'])}"
    record_change(root, source, "menu_swap", detail, now)
    return {"date": day, "dish": fresh, "cart_added": cart_added, "warnings": warnings}


def _lower(text: str) -> str:
    return text[:1].lower() + text[1:]


def menu_mode(root, dish_id: int, mode: str, *, source: str = "chat", now: datetime | None = None) -> dict:
    if mode not in MENU_MODES:
        raise InputError("mode: " + ", ".join(MENU_MODES))
    now = now or now_local()
    menu = _menu_store(root)
    day, _, dish = _find_dish(menu, dish_id)
    before = dict(dish)
    dish["mode"] = mode
    _save_menu(root, menu, now)
    _cart_sync(root, [(before, day)], [(dish, day)] if _cart_linked(menu) else [], now)
    word = {"cook": "готувати вдома", "order": "замовити", "leftover": "доїсти залишки"}[mode]
    record_change(root, source, "menu_mode",
                  f"{_lower(dish['dish'])} {WEEKDAY_ACC[date.fromisoformat(day).weekday()]}: {word}", now)
    return {"date": day, "dish": dish}


def menu_done(root, dish_id: int, *, source: str = "chat", now: datetime | None = None) -> dict:
    now = now or now_local()
    menu = _menu_store(root)
    day, _, dish = _find_dish(menu, dish_id)
    dish["status"] = "done"
    _save_menu(root, menu, now)
    record_change(root, source, "menu_done",
                  f"{_lower(dish['dish'])} {WEEKDAY_ACC[date.fromisoformat(day).weekday()]} — позначено як зʼїдене", now)
    return {"date": day, "dish": dish}


def menu_remove(root, dish_id: int, *, source: str = "chat", now: datetime | None = None) -> dict:
    now = now or now_local()
    menu = _menu_store(root)
    day, idx, dish = _find_dish(menu, dish_id)
    del menu["days"][day][idx]
    if not menu["days"][day]:
        del menu["days"][day]
    _save_menu(root, menu, now)
    _cart_sync(root, [(dish, day)], [], now)
    record_change(root, source, "menu_remove",
                  f"прибрано «{dish['dish']}» з меню {WEEKDAY_GEN[date.fromisoformat(day).weekday()]}", now)
    return {"removed": dish, "date": day}


# ── зміни із застосунку (changes.jsonl) ───────────────────────────────────────────────────────

def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    os.replace(tmp, path)


def record_change(root, source: str, what: str, detail: str, now: datetime | None = None) -> dict | None:
    """Рядок у changes.jsonl — лише для змін із застосунку (`--source app`): так агент дізнається, що клієнт
    щось поміняв сам, і коротко це коментує. Чат і сам агент змін не лишають."""
    if source != "app":
        return None
    path = data_dir(root) / "changes.jsonl"
    rows = read_jsonl(path)
    ids = [r["id"] for r in rows if isinstance(r.get("id"), int)]
    row = {"id": max(ids, default=0) + 1, "at": (now or now_local()).isoformat(timespec="seconds"),
           "what": _text(what, "what", 40), "detail": _text(detail, "detail", 300), "seen": False}
    _append(path, row)
    return row


def pending_changes(ndir) -> list[dict]:
    """Неперечитані зміни із застосунку (для таймера й `changes pending`)."""
    return [r for r in read_jsonl(Path(ndir) / "changes.jsonl") if not r.get("seen")]


def ack_changes(ndir, upto: int) -> int:
    """Позначити прочитаними всі зміни з id ≤ upto; повертає, скільки закрито."""
    path = Path(ndir) / "changes.jsonl"
    rows = read_jsonl(path)
    n = 0
    for r in rows:
        if not r.get("seen") and isinstance(r.get("id"), int) and r["id"] <= upto:
            r["seen"] = True
            n += 1
    if n:
        _write_jsonl(path, rows)
    return n


# ── вода (water.jsonl) ────────────────────────────────────────────────────────────────────────

WATER_ADD_MAX = 3000


def water_norm_ml(profile: dict) -> int:
    """Норма води: з пораховано в анкеті, а без неї — з ваги й активності; нема й цього — 2000."""
    profile = profile or {}
    norm = (profile.get("targets") or {}).get("water_ml")
    if isinstance(norm, int) and norm > 0:
        return norm
    try:
        return _water_ml(float(profile["weight_kg"]), profile.get("activity") or "light")
    except (KeyError, TypeError, ValueError):
        return 2000


def load_water(ndir) -> list[dict]:
    return read_jsonl(Path(ndir) / "water.jsonl")


def water_day_ml(rows: list[dict], day: str) -> int:
    """Випито за біодобу: сума рядків, скасування (від'ємні) віднімаються; нижче нуля не буває."""
    return max(0, sum(_num(r.get("ml")) for r in rows if r.get("date") == day))


def water_show(root, day: str) -> dict:
    d = data_dir(root)
    profile = _profile(d)
    glass = settings_of(profile)["water"]["glass_ml"]
    ml, norm = water_day_ml(load_water(d), day), water_norm_ml(profile)
    return {"date": day, "ml": ml, "norm_ml": norm, "glasses": ml // glass, "norm_glasses": math.ceil(norm / glass),
            "glass_ml": glass}


def water_add(root, *, ml: int | None = None, glasses: int | None = None, now: datetime | None = None,
              day: str | None = None) -> dict:
    now = now or now_local()
    if ml is not None and glasses is not None:
        raise InputError("water add: або --ml, або --glasses")
    glass = settings_of(_profile(data_dir(root)))["water"]["glass_ml"]
    if glasses is not None:
        ml = _whole(glasses, "--glasses", 1, 20) * glass
    elif ml is None:
        ml = glass                                         # без аргументів — одна склянка
    ml = _whole(ml, "--ml", 1, WATER_ADD_MAX)
    day = day or bio_day(now, load_schedule(root))
    _append(data_dir(root) / "water.jsonl", {"date": day, "at": now.isoformat(timespec="seconds"), "ml": ml})
    return water_show(root, day)


def water_undo(root, *, now: datetime | None = None) -> dict:
    """Скасувати останній ще не скасований запис за сьогодні: від'ємний рядок на ту саму кількість."""
    now = now or now_local()
    day = bio_day(now, load_schedule(root))
    stack: list[int] = []
    for r in load_water(data_dir(root)):
        if r.get("date") != day:
            continue
        v = _num(r.get("ml"))
        if v > 0:
            stack.append(v)
        elif v < 0 and stack:
            stack.pop()
    if not stack:
        raise InputError("water undo: сьогодні нічого скасовувати")
    _append(data_dir(root) / "water.jsonl", {"date": day, "at": now.isoformat(timespec="seconds"), "ml": -stack[-1]})
    return {**water_show(root, day), "undone_ml": stack[-1]}


# ── контекст клієнта (context.json) ────────────────────────────────────────────────────

CONTEXT_MAX = 60


def _context_path(root) -> Path:
    return data_dir(root) / "context.json"


def context_active(items: list[dict], today: str) -> list[dict]:
    """Постійні й ті тимчасові, чий строк ще не вийшов (до `until` включно)."""
    return [i for i in items if not i.get("until") or str(i["until"]) >= today]


def context_add(root, text: str, *, until: str | None = None, source: str = "chat",
                now: datetime | None = None) -> dict:
    now = now or now_local()
    text = _text(text, "--text", 300, required=True)
    today = bio_day(now, load_schedule(root))
    if until is not None:
        until = _day_arg(until, "")
        if until < today:
            raise InputError("--until: дата вже минула")
    path = _context_path(root)
    store = _read_store(path, set_aside=True)
    if len(store["items"]) >= CONTEXT_MAX:
        raise InputError(f"context: не більше {CONTEXT_MAX} записів — прибери зайві (context remove)")
    item = {"id": store["next_id"], "text": text, "kind": "temporary" if until else "permanent", "until": until,
            "created": now.isoformat(timespec="seconds"), "source": "app" if source == "app" else "chat"}
    store["items"].append(item)
    store["next_id"] += 1
    save_json(path, store)
    return item


def context_list(root, today: str, everything: bool = False) -> list[dict]:
    items = _read_store(_context_path(root))["items"]
    return items if everything else context_active(items, today)


def context_remove(root, item_id: int) -> dict:
    path = _context_path(root)
    store = _read_store(path, set_aside=True)
    item = _by_id(store["items"], item_id, "запису контексту")
    store["items"].remove(item)
    save_json(path, store)
    return item


# ── підсумки тижня й прогрес ──────────────────────────────────────────────────────────────────

SUMMARY_MAX = 2000


def summary_add(root, week_start: str, text: str, now: datetime | None = None) -> dict:
    """Підсумок тижня (`summaries.jsonl`); повторний для того самого тижня замінює попередній."""
    week_start = _day_arg(week_start, "")
    if not week_start:
        raise InputError("summary add --week-start YYYY-MM-DD --text \"…\"")
    text = str(text or "").strip()
    if not text:
        raise InputError("--text: обовʼязкове")
    if len(text) > SUMMARY_MAX:
        raise InputError(f"--text: до {SUMMARY_MAX} символів")
    path = data_dir(root) / "summaries.jsonl"
    row = {"week_start": week_start, "text": text, "at": (now or now_local()).isoformat(timespec="seconds")}
    _write_jsonl(path, [r for r in read_jsonl(path) if r.get("week_start") != week_start] + [row])
    return row


def summary_list(root) -> list[dict]:
    rows = read_jsonl(data_dir(root) / "summaries.jsonl")
    return sorted((r for r in rows if r.get("week_start")), key=lambda r: str(r["week_start"]))


def _streak(dates: set[str], today: str) -> int:
    """Днів поспіль із записом. Сьогодні ще без запису — рахуємо від учора (доба не скінчилась)."""
    day = date.fromisoformat(today)
    if today not in dates:
        day -= timedelta(days=1)
    n = 0
    while day.isoformat() in dates and n < 3650:
        n += 1
        day -= timedelta(days=1)
    return n


STREAK_MILESTONES = (3, 7, 14, 30, 60, 100, 200, 365)


def streak_info(dates, today: str) -> dict:
    """Серія як у Duolingo: біодоба без жодного запису обнуляє її. `current` — поточна (сьогодні ще без
    запису — від учора, бо доба не скінчилась), `best` — найдовша за весь час, `today` — сьогодні вже є запис,
    `milestone` — сьогоднішній запис щойно досяг рубежу (3, 7, 14, 30…), `broken` — довжина серії, що обірвалась
    учора (позавчора був запис, учора — ні; інакше 0)."""
    days = sorted({d for d in (str(x) for x in dates) if DATE_RE.fullmatch(d)})
    best = run = 0
    prev = None
    for d in days:
        cur = date.fromisoformat(d)
        run = run + 1 if prev is not None and (cur - prev).days == 1 else 1
        best, prev = max(best, run), cur
    current, logged = _streak(set(days), today), today in days
    yday = date.fromisoformat(today) - timedelta(days=1)
    broken = 0 if yday.isoformat() in days else _streak(set(days), yday.isoformat())
    return {"current": current, "best": max(best, current), "today": logged,
            "milestone": current if logged and current in STREAK_MILESTONES else None, "broken": broken}


def fill_macros(t: dict, profile: dict) -> dict:
    """Старі анкети (до v2) зберегли лише ккал і білок: жири й вуглеводи виводимо так само, як targets()."""
    if not t.get("kcal") or not t.get("protein_g") or (t.get("fat_g") is not None and t.get("carbs_g") is not None):
        return t
    fat, carbs = macros_for(t["kcal"], t["protein_g"])
    return {**t, "fat_g": t["fat_g"] if t.get("fat_g") is not None else fat,
            "carbs_g": t["carbs_g"] if t.get("carbs_g") is not None else carbs}


def progress(root, today: str) -> dict:
    d = data_dir(root)
    profile = _profile(d)
    t = fill_macros(profile.get("targets") or {}, profile)
    log = read_jsonl(d / "log.jsonl")
    end = date.fromisoformat(today)
    days = [(end - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    water = load_water(d)
    points = sorted(({"date": r["date"], "kg": float(r["kg"])} for r in read_jsonl(d / "weight.jsonl")
                     if DATE_RE.fullmatch(str(r.get("date"))) and isinstance(r.get("kg"), (int, float))),
                    key=lambda r: r["date"])[-90:]
    streak = streak_info((e.get("date") for e in log), today)
    return {
        "days": [{"date": x, "kcal": s["kcal"], "protein": s["protein"]}
                 for x in days for s in [day_summary(log, x)]],
        "norm": {k: t.get(k) for k in ("kcal", "protein_g", "fat_g", "carbs_g", "water_ml")} if t else None,
        "streak": streak["current"], "streak_best": streak["best"], "streak_today": streak["today"],
        "weight_points": points,
        "summaries": summary_list(root)[-4:],
        "water_days": [{"date": x, "ml": water_day_ml(water, x)} for x in days],
    }


# ── видалення даних клієнта ───────────────────────────────────────────────────────────────────

TRASH = ".trash"


def forget(root, now: datetime | None = None) -> dict:
    """Увесь `nutrition/` (крім `.trash`) переїжджає в `.trash/<мітка>/`; таймер стирає корзину старшу за 7 днів."""
    now = now or now_local()
    d = data_dir(root)
    items = [p for p in d.iterdir() if p.name != TRASH]
    dest = d / TRASH / now.strftime("%Y%m%d-%H%M%S")
    n = 0
    while dest.exists():
        n += 1
        dest = d / TRASH / (now.strftime("%Y%m%d-%H%M%S") + f"-{n}")
    dest.mkdir(parents=True)
    files = 0
    for p in items:
        files += sum(1 for _ in p.rglob("*") if _.is_file()) if p.is_dir() else 1
        shutil.move(str(p), str(dest / p.name))
    return {"deleted": True, "files": files, "trash": str(dest.relative_to(d))}


def purge_trash(ndir, now: datetime | None = None, days: int = 7) -> int:
    """Стерти з корзини теки старші за `days` діб (за міткою в імені, інакше за mtime); повертає скільки стерто."""
    now = now or now_local()
    trash = Path(ndir) / TRASH
    if not trash.is_dir():
        return 0
    removed = 0
    for p in trash.iterdir():
        try:
            when = datetime.strptime(p.name[:15], "%Y%m%d-%H%M%S").replace(tzinfo=now.tzinfo)
        except ValueError:
            when = datetime.fromtimestamp(p.stat().st_mtime, tz=now.tzinfo)
        if now - when > timedelta(days=days):
            shutil.rmtree(p, ignore_errors=True) if p.is_dir() else p.unlink(missing_ok=True)
            removed += 1
    return removed


# ── Один знімок для застосунку ──────────────────────────────────

DASH_PROFILE = ("goal_words", "concerns", "target_weight_kg", "cook_mode", "cafe_freq", "allergens", "favorite_places", "household",
                "settings", "services", "budget", "weight_kg", "height_cm", "age", "activity")
KCAL_KEYS = ("kcal", "kcal_computed", "target_kcal", "tdee", "fat_g", "carbs_g", "timeline")
PROTEIN_KEYS = ("protein_g", "protein_min_g", "protein_max_g")


def _orders(d: Path) -> list[dict]:
    """Останні 5 замовлень з orders.json (список або {orders|items: […]}), якщо файл є."""
    try:
        data = json.loads((d / "orders.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data if isinstance(data, list) else (data.get("orders") or data.get("items") or []) if isinstance(data, dict) else []
    return [r for r in rows if isinstance(r, dict)][-5:]


def _strip_numbers(view: dict, kcal: bool, protein: bool) -> dict:
    """Під `no_numbers`/`medical_hold` клієнт цифр не бачить: ключ лишається, значення — null."""
    out = dict(view)
    for key in (("kcal", "kcal_lo", "kcal_hi", "kcal_left", "avg_kcal") if kcal else ()) + \
               (("protein", "protein_left", "avg_protein", "protein_g") if protein else ()):
        if key in out:
            out[key] = None
    return out


# ── «Факт дня», тарілка дня й підказки для застосунку ────────────────────────────────────────────

FACTS_SEEN = "facts_seen.json"


def fact_of_day(root, today: str, profile: dict | None = None) -> dict | None:
    """{"id", "text"}: один факт на біодобу, без повторів, доки не вичерпано коло.

    Стан — nutrition/facts_seen.json ({"seen": [id…], "today": {"date", "id"}}): сьогоднішній факт стабільний, хто б
    не питав першим (застосунок чи tick.py). Під `no_numbers`/`medical_hold` факти про ккал і вагу пропускаються, а
    факти про продукти, яких клієнт не їсть, — завжди. Анкети нема — null."""
    if _facts is None:
        return None
    d = data_dir(root)
    profile = profile if profile is not None else _profile(d)
    if not profile:
        return None
    no_numbers = settings_of(profile)["no_numbers"] or bool((profile.get("targets") or {}).get("medical_hold"))
    avoids = profile_avoids(profile)
    state = load_json(d / FACTS_SEEN) or {}
    cur = state.get("today") if isinstance(state.get("today"), dict) else {}
    fact = _facts.BY_ID.get(cur.get("id")) if cur.get("date") == today else None
    if fact and _facts.allowed(fact, no_numbers=no_numbers, avoids=avoids):
        return {"id": fact["id"], "text": fact["text"]}
    seen = [i for i in state.get("seen") or [] if isinstance(i, str)]
    fact, seen = _facts.pick(today, seen, no_numbers=no_numbers, avoids=avoids)
    if fact is None:
        return None
    try:
        save_json(d / FACTS_SEEN, {"seen": seen[-200:], "today": {"date": today, "id": fact["id"]}})
    except OSError:
        pass                                          # лише читання чи нема каталогу: факт усе одно віддаємо
    return {"id": fact["id"], "text": fact["text"]}


PLATE_DAYS = 7


def plate_color(kcal: int, protein: int, kcal_target: int, protein_target: int, frac: float = 1.0) -> str | None:
    """Колір дня за ккал і білком проти норми (`frac` — яку частку норми вже варто було з'їсти).
    green: ккал ±15 % і білок ≥ 80 %; yellow: ккал ±30 % або білок ≥ 60 %; інакше red. Норми нема — null."""
    if not kcal_target or frac <= 0:
        return None
    k = round(abs(kcal / (kcal_target * frac) - 1), 6)    # межа рівно 15 % не повинна падати на float
    p = round(protein / (protein_target * frac), 6) if protein_target else 1.0
    if k <= 0.15 and p >= 0.8:
        return "green"
    if k <= 0.30 or p >= 0.6:
        return "yellow"
    return "red"


def plate(log: list[dict], t: dict, schedule: dict, today: str) -> dict:
    """Тарілка дня: колір за останні 7 біодоб (включно з сьогодні). Це кольори, не цифри — тож віддаємо завжди,
    і під `no_numbers`. День без жодного прийому — null. Сьогодні ще не скінчилось: поки записано менше двох
    прийомів — null, далі норма береться пропорційно (прийомів записано / основних прийомів у розкладі, не більше 1)."""
    kcal_t, protein_t = int(t.get("kcal") or 0), int(t.get("protein_g") or 0)
    main = max(1, sum(1 for m in (schedule.get("meals") or DEFAULT_SCHEDULE["meals"]) if m != "snack"))
    end = date.fromisoformat(today)
    days = []
    for i in range(PLATE_DAYS - 1, -1, -1):
        day = (end - timedelta(days=i)).isoformat()
        s = day_summary(log, day)
        color = None
        if s["meals"] and s["kcal"] > 0:
            if day != today:
                color = plate_color(s["kcal"], s["protein"], kcal_t, protein_t)
            elif len(s["meals"]) >= 2:
                color = plate_color(s["kcal"], s["protein"], kcal_t, protein_t, min(1.0, len(s["meals"]) / main))
        days.append({"date": day, "color": color})
    return {"today": days[-1]["color"], "days": days}


def _days_word(n: int) -> str:
    return "день" if n % 10 == 1 and n % 100 != 11 else "дні" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "днів"


TONE_RANK = {"attention": 0, "good": 1, "neutral": 2}
INSIGHTS_MAX = 3


def insights(root, profile: dict, t: dict, log: list[dict], today: str, *, kcal_off: bool, no_numbers: bool) -> list[dict]:
    """До трьох детермінованих підказок за останні 14 днів: білок проти норми, серія записів, напрямок ваги, вода.
    Сьогодні (неповна доба) у середніх не рахується. Під `no_numbers` — без оцінки харчування взагалі (лише серія
    й вода), під `medical_hold` — без ккал і ваги; цифр ккал/ваги в текстах під обмеженням нема ніколи."""
    d = data_dir(root)
    end = date.fromisoformat(today)
    past = [(end - timedelta(days=i)).isoformat() for i in range(1, 15)]
    out: list[tuple[str, str]] = []
    sums = [day_summary(log, x) for x in past]
    logged = [s for s in sums if s["meals"] and s["kcal"] > 0]
    protein_t = int(t.get("protein_g") or 0)
    if not no_numbers and protein_t and len(logged) >= 3:
        avg = round(sum(s["protein"] for s in logged) / len(logged))
        share = avg / protein_t
        if share >= 0.9:
            out.append(("good", f"Білка в середньому {avg} г на день при нормі {protein_t} г — так тримати."))
        elif share >= 0.7:
            out.append(("neutral", f"Білка в середньому {avg} г на день при нормі {protein_t} г — трохи не дотягує, "
                                   "допоможе білок у сніданку."))
        else:
            out.append(("attention", f"Білка в середньому {avg} г на день при нормі {protein_t} г — спробуй додати "
                                     "порцію білка в один із прийомів."))
    streak = _streak({str(e.get("date")) for e in log}, today)
    if streak >= 3:
        out.append(("good", f"Щоденник — {streak} {_days_word(streak)} поспіль: це вже звичка."))
    if not kcal_off:
        trend = weight_trend(read_jsonl(d / "weight.jsonl"), today)
        delta, goal = trend["delta"], t.get("goal") or "keep"
        if delta is not None:
            amount = f"{abs(delta):.1f}".replace(".", ",")
            if goal == "lose" and delta <= -0.3:
                out.append(("good", f"Вага за тиждень пішла вниз на {amount} кг — рух у потрібний бік."))
            elif goal == "gain" and delta >= 0.3:
                out.append(("good", f"Вага за тиждень пішла вгору на {amount} кг — рух у потрібний бік."))
            elif goal in ("lose", "gain") and abs(delta) >= 0.3:
                out.append(("neutral", "Вага цього тижня рухається не в той бік, але це часто вода й сіль — "
                                       "дивимось на тренд за кілька тижнів."))
            elif abs(delta) < 0.3:
                out.append(("good" if goal == "keep" else "neutral", "Вага тримається стабільно."))
    water = load_water(d)
    week = past[:7]
    if sum(1 for x in week if water_day_ml(water, x) > 0) >= 2:
        norm = water_norm_ml(profile)
        full = sum(1 for x in week if water_day_ml(water, x) >= 0.8 * norm)
        if full >= 5:
            out.append(("good", f"Норму води виконано {full} з 7 днів."))
        elif full >= 3:
            out.append(("neutral", f"Норму води виконано {full} з 7 днів — ще трохи, і вийде щодня."))
        else:
            out.append(("attention", "Води за тиждень було небагато — склянка поруч із чаєм чи кавою допоможе."))
    out.sort(key=lambda r: TONE_RANK[r[0]])
    return [{"text": text, "tone": tone} for tone, text in out[:INSIGHTS_MAX]]


def dashboard(root, now: datetime | None = None) -> dict:
    """Усе, що показує застосунок клієнта, одним читанням: норма, сьогодні, тиждень, вага, холодильник, розклад, текст
    меню (`week_plan.md`) і v2 — меню, кошик, вода, контекст, прогрес. Лише читання.

    Під `settings.no_numbers` (завжди при eating_disorder) ккал і білок у відповіді — null; під `medical_hold`
    (будь-який медичний прапорець) — null ккал, білок лишається."""
    now = now or now_local()
    d = data_dir(root)
    schedule = load_schedule(root)
    today = bio_day(now, schedule)
    profile = _profile(d)
    t = fill_macros(profile.get("targets") or {}, profile)       # старі анкети без fat_g/carbs_g — виводимо
    settings = settings_of(profile)
    no_numbers = settings["no_numbers"]
    kcal_off = no_numbers or bool(t.get("medical_hold"))
    protein_off = no_numbers

    def strip(view: dict) -> dict:
        return _strip_numbers(view, kcal_off, protein_off)

    log = read_jsonl(d / "log.jsonl")
    fridge_items = _read_store(d / "fridge.json")["items"]
    plan_path = d / "week_plan.md"
    plan_md = plan_path.read_text(encoding="utf-8")[:8000] if plan_path.exists() else ""
    norm_keys = ("kcal", "kcal_computed", "target_kcal", "protein_g", "protein_min_g", "protein_max_g",
                 "goal", "medical_hold", "tdee", "fat_g", "carbs_g", "water_ml", "timeline")
    norm = {k: t[k] for k in norm_keys if k in t} or None
    if norm:
        norm = {k: (None if (k in KCAL_KEYS and kcal_off) or (k in PROTEIN_KEYS and protein_off) else v)
                for k, v in norm.items()}
    menu = load_menu(d)
    week_days = [(date.fromisoformat(today) + timedelta(days=i)).isoformat() for i in range(7)]

    def dish_view(dish: dict) -> dict:
        return strip({**dish, "alts": [strip(a) for a in dish.get("alts") or []]})

    prog_view = progress(root, today)
    prog_view = {**prog_view, "days": [strip(x) for x in prog_view["days"]],
                 "norm": ({k: (None if (k in KCAL_KEYS and kcal_off) or (k in PROTEIN_KEYS and protein_off) else v)
                           for k, v in prog_view["norm"].items()} if prog_view["norm"] else None)}
    cart = cart_list(root)
    return {
        "date": today,
        "generated_at": now.isoformat(timespec="seconds"),
        "has_profile": bool(t),
        "norm": norm,
        "profile": ({"sex": profile.get("sex"), "goal": profile.get("goal"),
                     "restrictions": profile.get("restrictions") or [],
                     "medical_flags": profile.get("medical_flags") or [],
                     "kitchen": profile.get("kitchen") or [], "measures": profile.get("measures") or [],
                     **{k: profile.get(k) for k in DASH_PROFILE}, "settings": settings,
                     "concerns": profile.get("concerns") or [], "allergens": profile.get("allergens") or [],
                     "favorite_places": profile.get("favorite_places") or [], "services": profile.get("services") or []}
                    if profile else {}),
        "today": strip(day_summary(log, today, int(t.get("kcal") or 0), int(t.get("protein_g") or 0))),
        "week": strip(week_summary(log, today)),
        "weight": weight_trend(read_jsonl(d / "weight.jsonl"), now.date().isoformat()),
        "schedule": {"wake": schedule.get("wake"), "sleep": schedule.get("sleep"),
                     "meals": schedule.get("meals") or {}, "ping_until": effective_ping_until(schedule)},
        "fridge": {"due": fridge_due_items(fridge_items, today),
                   "active": sum(1 for i in fridge_items if i.get("status") == "active")},
        "plan_md": plan_md,
        "menu": {"week_start": menu.get("week_start"),
                 "days": {day: [dish_view(x) for x in menu_day(menu, day)] for day in week_days
                          if menu_day(menu, day)}},
        "meals_today": [dish_view(x) for x in menu_day(menu, today)],
        "cart": cart,
        "water": water_show(root, today),
        "context": context_list(root, today),
        "progress": prog_view,
        "onboarding": profile.get("onboarding"),
        "orders": _orders(d),
        "tip": fact_of_day(root, today, profile),
        "plate": plate(log, t, schedule, today),
        "insights": insights(root, profile, t, log, today, kcal_off=kcal_off, no_numbers=no_numbers),
    }


# ── CLI ───────────────────────────────────────────────────────────────────────────────────────

def _print(data) -> int:
    print(json.dumps(data, ensure_ascii=False))
    return 0


def shops_missing(profile: dict) -> list[str]:
    """Чого бракує для завершення знайомства: `delivery` (Glovo чи Bolt Food), `supermarket` (Сільпо чи АТБ)."""
    got = set(profile.get("services") or []) if isinstance(profile, dict) else set()
    return [k for k, pool in (("delivery", DELIVERIES), ("supermarket", SUPERMARKETS)) if not got & set(pool)]


def _profile(d: Path) -> dict:
    profile = load_json(d / "profile.json") or {}
    if isinstance(profile, dict):
        profile.pop("program", None)             # програми прибрано: збережений ключ мовчки ігнорується
    return profile


def _object(text, usage: str) -> dict:
    if text is None:
        raise InputError(usage)
    data = json.loads(text)
    if not isinstance(data, dict):
        raise InputError("потрібен JSON-обʼєкт {…}")
    return data


def _number(value, field: str) -> int:
    try:
        return int(str(value).strip().lstrip("#"))
    except (TypeError, ValueError):
        raise InputError(f"{field}: число") from None


def _day_arg(value, default: str) -> str:
    if value is None:
        return default
    if not DATE_RE.fullmatch(str(value)):
        raise InputError("дата у форматі YYYY-MM-DD")
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        raise InputError("дата у форматі YYYY-MM-DD") from None


def profile_set(root, new: dict, *, today: str) -> dict:
    """`profile set`: зливає з наявною анкетою й рахує норми. Списки обмежень, прапорців, алергенів і `dislikes` лише
    доповнюються, `eats` — свіже спереду, до EATS_MAX (`replace_lists` — замінити); `settings` зливається вглиб; старий ключ `program` мовчки
    відкидається. Перший виклик фіксує дату початку клієнта (`journey_start`)."""
    d = data_dir(root)
    current, new = _profile(d), dict(new)
    if not new.pop("replace_lists", False):             # an allergy is never lost by naming another one
        for key in ("restrictions", "medical_flags", "allergens", "dislikes"):
            if key in new and key in current:
                new[key] = [*(current.get(key) or []), *(new.get(key) or [])]
        if isinstance(new.get("eats"), list) and current.get("eats"):     # свіже — першим, найстаріше відпадає
            new["eats"] = list(dict.fromkeys([*new["eats"], *current["eats"]]))[:EATS_MAX]
    if isinstance(new.get("conversions"), dict):        # таблиця зливається за ключем, null прибирає рядок
        table = {**(current.get("conversions") or {}), **new["conversions"]}
        new["conversions"] = {k: v for k, v in table.items() if v is not None}
    if new.get("settings") is not None:                  # settings — вглиб: `{"water": {"enabled": true}}` не стирає решту
        new["settings"] = _merge_settings(current.get("settings") or {}, clean_settings(new["settings"]))
    merged = validate_profile({**current, **new})
    merged.setdefault("journey_start", today)
    merged.pop("targets", None)
    merged["targets"] = targets(merged)
    save_json(d / "profile.json", merged)
    return merged


def _changed(a, root, now: datetime, what: str, detail: str) -> None:
    record_change(root, getattr(a, "source", None) or "chat", what, detail, now)


def _id_arg(a) -> int:
    if a.id is None:
        raise InputError("потрібен --id N")
    return _number(a.id, "--id")


def _build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="nutrition.py")
    sub = ap.add_subparsers(dest="cmd", required=True)
    src = argparse.ArgumentParser(add_help=False)
    src.add_argument("--source", choices=SOURCES, default="chat")      # хто змінив: app лишає рядок у changes.jsonl
    pr = sub.add_parser("profile", parents=[src])
    pr.add_argument("action", choices=["set", "show"])
    pr.add_argument("json", nargs="?")
    lg = sub.add_parser("log")
    lg.add_argument("action", choices=["add"])
    lg.add_argument("--meal", required=True)
    lg.add_argument("--what")
    lg.add_argument("--kcal", type=int)
    lg.add_argument("--lo", type=int)
    lg.add_argument("--hi", type=int)
    lg.add_argument("--protein", type=int, default=0)
    lg.add_argument("--date")
    lg.add_argument("--kind", default="meal")
    lg.add_argument("--source", default="text")           # photo|voice|text|app; chat/lira — як text
    td = sub.add_parser("today")
    td.add_argument("--date")
    sub.add_parser("week")
    sub.add_parser("dashboard")
    wt = sub.add_parser("weight", parents=[src])
    wt.add_argument("action", choices=["add", "trend"])
    wt.add_argument("kg", nargs="?", type=float)
    wt.add_argument("--date")
    sc = sub.add_parser("schedule", parents=[src])
    sc.add_argument("action", choices=["set", "show", "off", "on"])
    sc.add_argument("value", nargs="?")
    fr = sub.add_parser("fridge", parents=[src])
    fr.add_argument("action", choices=["add", "update", "close", "show", "due"])
    fr.add_argument("args", nargs="*")
    fr.add_argument("--how")
    fr.add_argument("--status")
    fr.add_argument("--date")
    rm = sub.add_parser("remind", parents=[src])
    rm.add_argument("action", choices=["add", "done", "list"])
    rm.add_argument("id", nargs="?")
    rm.add_argument("--kind")
    rm.add_argument("--note", default="")
    rm.add_argument("--in", dest="in_min")
    rm.add_argument("--at")
    rm.add_argument("--every")
    rm.add_argument("--until")
    rm.add_argument("--all", action="store_true")
    mn = sub.add_parser("menu", parents=[src])
    mn.add_argument("action", choices=["brief", "set", "show", "swap", "mode", "done", "remove"])
    mn.add_argument("value", nargs="?")
    mn.add_argument("--id")
    mn.add_argument("--alt")
    mn.add_argument("--date")
    mn.add_argument("--week", action="store_true")
    mn.add_argument("--replace", action="store_true")
    mn.add_argument("--cart", action="store_true")
    mn.add_argument("--no-cart", action="store_true")        # так і є за замовчуванням; лишається для старих викликів
    ct = sub.add_parser("cart", parents=[src])
    ct.add_argument("action", choices=["add", "check", "remove", "list", "text", "clear", "from-menu"])
    ct.add_argument("--date")
    ct.add_argument("value", nargs="?")
    ct.add_argument("--id")
    ct.add_argument("--undo", action="store_true")
    ct.add_argument("--for", dest="for_dish", default="")
    ct.add_argument("--checked", action="store_true")
    wa = sub.add_parser("water", parents=[src])
    wa.add_argument("action", choices=["add", "undo", "show"])
    wa.add_argument("--ml")
    wa.add_argument("--glasses")
    wa.add_argument("--date")
    cx = sub.add_parser("context", parents=[src])
    cx.add_argument("action", choices=["add", "list", "remove"])
    cx.add_argument("--text")
    cx.add_argument("--until")
    cx.add_argument("--id")
    cx.add_argument("--all", action="store_true")
    ch = sub.add_parser("changes")
    ch.add_argument("action", choices=["pending", "ack"])
    ch.add_argument("--upto")
    sm = sub.add_parser("summary", parents=[src])
    sm.add_argument("action", choices=["add", "list"])
    sm.add_argument("--week-start", dest="week_start")
    sm.add_argument("--text")
    sub.add_parser("progress")
    fg = sub.add_parser("forget", parents=[src])
    fg.add_argument("--confirm", action="store_true")
    return ap


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    a, extra = parser.parse_known_args(argv)
    if extra:
        # `menu swap --id 3 '<json>'`: позиційне значення після опцій argparse лишає «зайвим» — підбираємо його
        if len(extra) == 1 and getattr(a, "value", "x") is None and not extra[0].startswith("--"):
            a.value = extra[0]
        else:
            parser.error("unrecognized arguments: " + " ".join(extra))
    d = data_dir()
    now = now_local()
    try:
        today = bio_day(now, load_schedule())            # одна «сьогодні» для щоденника: біологічна доба
        if a.cmd == "profile":
            if a.action == "show":
                profile = _profile(d)
                return _print({**profile, "shops_missing": shops_missing(profile)} if isinstance(profile, dict) else profile)
            new = _object(a.json or "{}", "profile set '<json>'")
            merged = profile_set(d.parent, new, today=today)
            keys = sorted(k for k in new if k != "replace_lists")
            _changed(a, d.parent, now, "settings_set" if keys == ["settings"] else "profile_set",
                     "змінено в анкеті: " + (", ".join(keys) or "—"))
            return _print(merged["targets"])
        if a.cmd == "log":
            if a.kind != "skipped" and (a.kcal is None or not a.what):
                raise InputError("log add: потрібні --what і --kcal (крім --kind skipped)")
            origin = "app" if a.source == "app" else None
            source = "text" if a.source in ("chat", "lira") else a.source
            entry = log_add(d.parent, meal=a.meal, what=a.what or "", kcal=a.kcal or 0, lo=a.lo, hi=a.hi,
                            protein=a.protein, day=a.date, now=now, kind=a.kind, source=source)
            record_change(d.parent, origin or "", "log_add", f"запис у щоденнику: {entry['what']}, {entry['kcal']} ккал", now)
            return _print(entry)
        if a.cmd == "today":
            t = _profile(d).get("targets") or {}
            return _print(day_summary(read_jsonl(d / "log.jsonl"), a.date or today,
                                      int(t.get("kcal") or 0), int(t.get("protein_g") or 0)))
        if a.cmd == "week":
            return _print(week_summary(read_jsonl(d / "log.jsonl"), today))
        if a.cmd == "dashboard":
            return _print(dashboard(d.parent, now))
        if a.cmd == "weight":
            if a.action == "trend":
                return _print(weight_trend(read_jsonl(d / "weight.jsonl"), now.date().isoformat()))
            if a.kg is None:
                raise InputError("weight add <кг>")
            entry = weight_add(d.parent, a.kg, day=a.date, now=now)
            _changed(a, d.parent, now, "weight_add", f"вага {entry['kg']} кг")
            return _print(entry)
        if a.cmd == "schedule":
            current = load_json(d / "schedule.json") or {}
            if a.action == "show":
                try:
                    return _print(_schedule_view(validate_schedule(current)) if current else current)
                except InputError:
                    return _print(current)
            if a.action == "set":
                new = validate_schedule({**current, **json.loads(a.value or "{}")})
            else:
                event = LEGACY_EVENTS[a.value] if a.value in LEGACY_EVENTS else a.value
                if a.value == "weekly_summary":
                    raise InputError("weekly_summary прибрано: підсумок тижня тепер у плані дня; "
                                     "вимкнути — schedule set '{\"summary_day\": null}'")
                if event not in EVENTS:
                    raise InputError("подія: " + ", ".join(EVENTS))
                off = set(current.get("off") if "off" in current else DEFAULT_SCHEDULE["off"])
                off = off | {event} if a.action == "off" else off - {event}
                new = validate_schedule({**current, "off": sorted(off)})
            save_json(d / "schedule.json", new)
            _changed(a, d.parent, now, "schedule_set", "змінено розклад")
            return _print(_schedule_view(new))
        if a.cmd == "fridge":
            rc = _fridge_cli(a, d.parent, now, today)
            if a.action in ("add", "update", "close"):
                _changed(a, d.parent, now, f"fridge_{a.action}", "холодильник")
            return rc
        if a.cmd == "remind":
            rc = _remind_cli(a, d.parent, now)
            if a.action in ("add", "done"):
                _changed(a, d.parent, now, f"remind_{a.action}", "нагадування")
            return rc
        return _v2_cli(a, d.parent, now, today)
    except InputError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except json.JSONDecodeError as e:
        print(f"ERROR: JSON: {e}", file=sys.stderr)
        return 2
    return 1


def _v2_cli(a, root: Path, now: datetime, today: str) -> int:
    d = data_dir(root)
    if a.cmd == "menu":
        return _menu_cli(a, root, now, today)
    if a.cmd == "cart":
        return _cart_cli(a, root, now)
    if a.cmd == "water":
        if a.action == "show":
            return _print(water_show(root, _day_arg(a.date, today)))
        if a.action == "undo":
            out = water_undo(root, now=now)
            _changed(a, root, now, "water_undo", f"скасовано {out['undone_ml']} мл води")
            return _print(out)
        ml = _whole(a.ml, "--ml", 1, WATER_ADD_MAX) if a.ml is not None else None
        glasses = _whole(a.glasses, "--glasses", 1, 20) if a.glasses is not None else None
        out = water_add(root, ml=ml, glasses=glasses, now=now)
        _changed(a, root, now, "water_add", f"води за день: {out['ml']} мл із {out['norm_ml']}")
        return _print(out)
    if a.cmd == "context":
        if a.action == "list":
            return _print({"items": context_list(root, today, a.all)})
        if a.action == "remove":
            item = context_remove(root, _id_arg(a))
            _changed(a, root, now, "context_remove", f"прибрано з контексту: {item['text']}")
            return _print({"removed": item})
        item = context_add(root, a.text, until=a.until, source=a.source, now=now)
        _changed(a, root, now, "context_add", f"додано в контекст: {item['text']}")
        return _print(item)
    if a.cmd == "changes":
        if a.action == "pending":
            rows = pending_changes(d)
            return _print({"changes": rows, "count": len(rows)})
        rows = pending_changes(d)
        upto = _number(a.upto, "--upto") if a.upto is not None else max((r["id"] for r in rows), default=0)
        return _print({"acked": ack_changes(d, upto), "upto": upto})
    if a.cmd == "summary":
        if a.action == "list":
            return _print({"summaries": summary_list(root)})
        row = summary_add(root, a.week_start, a.text, now)
        _changed(a, root, now, "summary_add", f"підсумок тижня з {row['week_start']}")
        return _print(row)
    if a.cmd == "progress":
        return _print(progress(root, today))
    if a.cmd == "forget":
        if not a.confirm:
            raise InputError("forget: це переносить усі дані клієнта в корзину на 7 днів — потрібен --confirm")
        return _print(forget(root, now))
    return 1


def _menu_cli(a, root: Path, now: datetime, today: str) -> int:
    if a.action == "brief":
        return _print(menu_brief(root, today))
    if a.action == "show":
        menu = load_menu(data_dir(root))
        if a.week:
            return _print({"week_start": menu.get("week_start"), "updated_at": menu.get("updated_at"),
                           "days": menu["days"]})
        day = _day_arg(a.date, today)
        rows = menu_day(menu, day)
        live = [x for x in rows if x.get("status") != "skipped"]
        return _print({"date": day, "dishes": rows, "kcal": sum(_num(x.get("kcal")) for x in live),
                       "protein": sum(_num(x.get("protein")) for x in live)})
    if a.action == "set":
        out = menu_set(root, _object(a.value, "menu set '<json>' [--replace] [--cart]"), replace=a.replace,
                       to_cart=a.cart and not a.no_cart, now=now)
        _changed(a, root, now, "menu_set", "меню оновлено")
        return _print(out)
    dish_id = _id_arg(a)
    if a.action == "swap":
        if (a.alt is None) == (a.value is None):
            raise InputError("menu swap --id N: рівно одне з --alt K або '<json страви>'")
        alt = _whole(a.alt, "--alt", 0, ALTS_MAX) if a.alt is not None else None
        new = _object(a.value, "menu swap --id N '<json страви>'") if a.value is not None else None
        return _print(menu_swap(root, dish_id, alt=alt, new=new, source=a.source, now=now))
    if a.action == "mode":
        return _print(menu_mode(root, dish_id, a.value or "", source=a.source, now=now))
    if a.action == "done":
        return _print(menu_done(root, dish_id, source=a.source, now=now))
    return _print(menu_remove(root, dish_id, source=a.source, now=now))


def _cart_cli(a, root: Path, now: datetime) -> int:
    if a.action == "list":
        return _print(cart_list(root))
    if a.action == "text":
        return _print(cart_text(root))
    if a.action == "clear":
        out = cart_clear(root, checked_only=a.checked)
        _changed(a, root, now, "cart_clear", f"кошик очищено: {out['cleared']}")
        return _print(out)
    if a.action == "from-menu":
        out = cart_from_menu(root, _day_arg(a.date, bio_day(now, load_schedule(root))), now=now)
        if out["added"]:
            _changed(a, root, now, "cart_add", "додано в кошик з меню: " + ", ".join(i["name"] for i in out["added"]))
        return _print(out)
    if a.action == "add":
        entries = parse_cart_input(a.value, a.for_dish)
        out = cart_add(root, entries, source=a.source, now=now)
        if out["added"]:
            _changed(a, root, now, "cart_add", "додано в кошик: " + ", ".join(i["name"] for i in out["added"]))
        return _print(out)
    item_id = _id_arg(a)
    if a.action == "check":
        item = cart_check(root, item_id, undo=a.undo, now=now)
        _changed(a, root, now, "cart_check", ("повернуто в кошик: " if a.undo else "куплено: ") + item["name"])
        return _print(item)
    item = cart_remove(root, item_id)
    _changed(a, root, now, "cart_remove", f"прибрано з кошика: {item['name']}")
    return _print(item)


def _fridge_cli(a, root: Path, now: datetime, today: str) -> int:
    args = a.args
    if a.action == "add":
        return _print(fridge_add(root, _object(args[0] if args else None, "fridge add '<json>'")))
    if a.action == "update":
        if len(args) < 2:
            raise InputError("fridge update <id> '<json>'")
        return _print(fridge_update(root, _number(args[0], "id"), _object(args[1], "fridge update <id> '<json>'")))
    if a.action == "close":
        if not args:
            raise InputError("fridge close <id> --how " + "|".join(CLOSE_HOW))
        return _print(fridge_close(root, _number(args[0], "id"), a.how or "", now=now))
    if a.action == "show":
        return _print({"items": fridge_show(root, a.status)})
    day = _day_arg(a.date, today)
    return _print({"date": day, "items": fridge_due(root, day)})


def _remind_cli(a, root: Path, now: datetime) -> int:
    if a.action == "add":
        in_min = _whole(a.in_min, "--in", 1, 7 * 1440) if a.in_min is not None else None
        every = _whole(a.every, "--every", 5, 1440) if a.every is not None else None
        return _print(remind_add(root, kind=a.kind or "", note=a.note, in_min=in_min, at=a.at, every=every,
                                 until=a.until, now=now))
    if a.action == "done":
        item_id = _number(a.id, "id") if a.id is not None else None
        return _print({"closed": remind_done(root, item_id=item_id, kind=a.kind)})
    return _print({"items": remind_list(root, everything=a.all)})


if __name__ == "__main__":
    sys.exit(main())
