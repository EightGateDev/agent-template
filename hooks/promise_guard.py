#!/usr/bin/env python3
"""
Stop hook — promise_guard.

Failure mode it catches: агент відповів користувачу
«Прийняв — сьогодні. Роблю.» — і турн на цьому закінчився. Наступна
активність у транскрипті — через години, коли його розбудило нагадування. Весь цей час
він не робив нічого, бо МІЖ ТУРНАМИ його не існує: жодного фонового воркера
немає, процес чекає наступного вхідного або запланованого будильника.

Так згорає дедлайн за дедлайном по одній задачі.

Агент міг сам записати це в MISTAKES.md і все одно повторив — бо там правило
поведінкове («не давай ETA, якщо не працюєш над цим зараз»), а проблема
структурна: пообіцяний час ні до чого не привʼязаний. Обіцянка тримається лише
двома способами:
  (а) робота робиться ДО кінця цього ж турну, або
  (б) на обіцяний час стоїть будильник, який поверне агента.

Хук блокує Stop рівно тоді, коли в надісланому клієнту тексті є обіцянка з часом,
а жодного будильника в цьому турні не створено. Нудж некоерцитивний і один на
турн: якщо нагадування вже стоїть із попереднього разу — агент завершує.

Дивиться ТІЛЬКИ на текст, реально відправлений тулом `reply`. Термінальні
роздуми клієнтка не читає, обіцянкою вони не є.

FAIL-OPEN: будь-який неочікуваний вхід, виняток чи брак даних → allow.

Wire (settings.json):
  "Stop": [{"hooks": [{"type":"command","command":"python3 /opt/<slug>/hooks/promise_guard.py"}]}]
"""
import json
import os
import re
import sys
from datetime import datetime, timezone

_CHANNEL_RE = re.compile(r'<channel\b[^>]*?chat_id=["\']?(-?\d+)', re.IGNORECASE)

# Дієслово майбутньої доставки. Без нього «сьогодні» — це просто слово
# («були сьогодні готівкові витрати?»), а не обіцянка.
_FUTURE_RE = re.compile(
    r"\b(?:надішл[юе]|скину|скидаю|пришлю|зроблю|підготую|доведу|доробл[юя]\w*|закрию|"
    r"порахую|поверну(?:сь|ся)?|вернусь|дам|покажу|принесу|буде\s+готов\w*|підготовл\w*|"
    r"оформл\w*|занесу|внесу|перевірю|звірю|нагадаю|робл[юя]\w*|готую)\b",
    re.IGNORECASE,
)

# Час, на який дана обіцянка. Годину пишемо ТІЛЬКИ через двокрапку: «до 31.07»
# у їхніх текстах — це межа періоду даних, а не дедлайн (крапка тут = дата).
_WHEN_RE = re.compile(
    r"(?:\bдо\s*\d{1,2}:\d{2}\b"                          # до 16:00
    r"|\bо\s*\d{1,2}:\d{2}\b"                             # о 21:30
    r"|\bза\s*~?\s*\d+\s*(?:хв|хвилин|год|годин)\w*"      # за 30 хв
    r"|\bчерез\s*~?\s*\d+\s*(?:хв|хвилин|год|годин)\w*"   # через годину
    r"|\bчерез\s+годину\b"
    r"|\bсьогодні\b|\bзавтра\b|\bввечері\b|\bвранці\b"
    r"|\bдо\s+вечора\b|\bдо\s+ранку\b|\bдо\s+кінця\s+дня\b|\bпротягом\s+дня\b)",
    re.IGNORECASE,
)

# Створення/перенесення будильника: Vikunja-задача або її оновлення.
_WAKE_TOOL_RE = re.compile(r"vikunja.*tasks?[_-](?:create|update)$", re.IGNORECASE)
_WAKE_BASH_RE = re.compile(r"skills/vikunja|reminder_worker|vikunja_cli", re.IGNORECASE)


def _tail_lines(path, nbytes=200000):
    try:
        sz = os.path.getsize(path)
        with open(path, "rb") as f:
            f.seek(max(0, sz - nbytes))
            return f.read().decode("utf-8", "ignore").splitlines()
    except Exception:
        return []


def _allow():
    print(json.dumps({}))


# Обіцянка — це ОДНА фраза («надішлю за 15 хв», «до 16:00 максимум»), тому
# дієслово і час мають стояти поруч. Без цієї умови гард ловив щоденні звіти, де
# «сьогодні» в одному місці, а «перевірю» — за пів тисячі символів: на живому
# трафіку це давало забагато хибних спрацювань.
_NEAR = 70


def promises_a_time(text):
    """Чи є в надісланому тексті обіцянка з прив'язкою до часу."""
    if not text:
        return False
    whens = [m.start() for m in _WHEN_RE.finditer(text)]
    if not whens:
        return False
    for f in _FUTURE_RE.finditer(text):
        for w in whens:
            lo, hi = sorted((w, f.start()))
            if hi - lo > _NEAR:
                continue
            # Знак питання між ними означає, що це дві різні фрази:
            # «…пачку, яку доробляю. І готівкові витрати сьогодні були?»
            if "?" in text[lo:hi] or "\n\n" in text[lo:hi]:
                continue
            return True
    return False


def scan_turn(entries):
    """(тексти, реально надіслані клієнту; чи ставився будильник) за цей турн."""
    sent, scheduled = [], False
    results = {}
    for o, _ in entries:
        content = (o.get("message") or {}).get("content")
        for b in content if isinstance(content, list) else []:
            if isinstance(b, dict) and b.get("type") == "tool_result":
                results[str(b.get("tool_use_id") or "")] = b
    for o, _raw in entries:
        m = o.get("message", {})
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        c = m.get("content")
        if not isinstance(c, list):
            continue
        for b in c:
            if not isinstance(b, dict) or b.get("type") != "tool_use":
                continue
            name = (b.get("name") or "")
            inp = b.get("input") if isinstance(b.get("input"), dict) else {}
            result = results.get(str(b.get("id") or ""))
            success = result is not None and not result.get("is_error")
            if _WAKE_TOOL_RE.search(name):
                scheduled |= success and (_future_schedule(inp) or _future_schedule(result.get("content")))
            elif name.lower() == "bash" and _WAKE_BASH_RE.search(str(inp.get("command") or "")):
                command = str(inp.get("command") or "")
                mutation = re.search(r"\b(?:add|create|update)\b", command)
                scheduled |= bool(success and mutation and _future_schedule(result.get("content")))
            elif "telegram" in name.lower() and "reply" in name.lower():
                txt = inp.get("text") or inp.get("message") or ""
                if isinstance(txt, str):
                    sent.append(txt)
    return sent, scheduled


def _future_schedule(value):
    """Require an actual future due/reminder field, never a tool name or arbitrary date text."""
    if isinstance(value, str):
        try:
            return _future_schedule(json.loads(value))
        except (ValueError, TypeError):
            return False
    if isinstance(value, list):
        return any(_future_schedule(v) for v in value)
    if not isinstance(value, dict) or value.get("done") is True:
        return False
    for key, item in value.items():
        if key in ("due_date", "dueDate", "reminder_date"):
            try:
                due = datetime.fromisoformat(str(item).replace("Z", "+00:00"))
                if due.tzinfo and due > datetime.now(timezone.utc):
                    return True
            except ValueError:
                pass
        elif isinstance(item, (dict, list)) or key == "text":
            if _future_schedule(item):
                return True
    return False


def main():
    try:
        data = json.loads(sys.stdin.read() or "{}")
    except Exception:
        return _allow()

    if data.get("stop_hook_active"):
        return _allow()                       # уже нуджили цей турн — не зациклюємось

    tpath = data.get("transcript_path", "")
    if not tpath or not os.path.exists(tpath):
        return _allow()

    entries = []
    for ln in _tail_lines(tpath):
        try:
            entries.append((json.loads(ln), ln))
        except Exception:
            pass
    if not entries:
        return _allow()

    last_in_idx, chat_id = -1, None
    for i, (o, _raw) in enumerate(entries):
        m = o.get("message", {})
        if not isinstance(m, dict) or m.get("role") != "user":
            continue
        c = m.get("content")
        if isinstance(c, list):
            c = " ".join(b.get("text", "") for b in c
                         if isinstance(b, dict) and b.get("type") == "text")
        if not isinstance(c, str) or "<channel" not in c:
            continue
        mm = _CHANNEL_RE.search(c)
        if mm:
            last_in_idx, chat_id = i, mm.group(1)
    if last_in_idx < 0:
        return _allow()

    sent, scheduled = scan_turn(entries[last_in_idx + 1:])
    if scheduled:
        return _allow()                       # будильник поставлено — обіцянка тримається

    promised = [t for t in sent if promises_a_time(t)]
    if not promised:
        return _allow()

    reason = (
        "STOP-GUARD (обіцяний час): ти щойно назвав клієнту час — "
        f"«{promised[-1][:120].strip()}…» — і завершуєш турн, не поставивши будильник. "
        "Між турнами ти НЕ працюєш: після Stop процес чекає наступного вхідного або "
        "запланованого пробудження, тож обіцянка сама себе не виконає (так губляться "
        "години і дедлайни один за одним). Зроби одне з двох ПРЯМО ЗАРАЗ: "
        "(1) доведи роботу до кінця в цьому ж турні і надішли результат, або "
        "(2) створи Vikunja-задачу на названий час, щоб повернутись і доробити. "
        "Якщо жодне не вийде — напиши клієнту чесно, БЕЗ часу («роблю, надішлю коли буде»), "
        "і завершуй. Якщо будильник на цей час уже стоїть з попереднього разу — можеш завершувати."
    )
    print(json.dumps({"decision": "block", "reason": reason}))


if __name__ == "__main__":
    main()
