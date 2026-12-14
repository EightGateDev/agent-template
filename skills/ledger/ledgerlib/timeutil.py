"""Одна точка правди про те, в якому часі клієнт бачить операцію.

Розділення навмисне: у книзі `booked_at` зберігається в UTC із «Z» — це єдина
однозначна форма, і вона не залежить від того, де сидить клієнт. Але ПОКАЗУВАТИ
її сирою не можна: клієнт побачить час своїх покупок на кілька годин раніше, ніж
вони сталися, якщо запит віддасть рядок зі сховища як є.

`booked_on` (локальна календарна дата) конектори рахують правильно ще на вході —
для дати завжди бери його, а не date(booked_at): о 01:00 за Києвом UTC-дата вже
вчорашня, і звіт покаже операцію не тим днем.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone


def agent_tz():
    """Таймзона агента з `AGENT_TIMEZONE` (IANA). Без неї — UTC, чесно й видимо."""
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(os.environ.get("AGENT_TIMEZONE") or "UTC")
    except Exception:
        return ZoneInfo("UTC")


def to_local_iso(stored: str | None) -> str | None:
    """UTC-рядок зі сховища → ISO з локальним зсувом («2026-07-23T18:45:00+03:00»).

    Зсув лишається в рядку навмисно: так значення саме себе пояснює, і навіть якщо
    його надрукують без обробки — воно вже правильне, а не «схоже на правильне».
    Нерозпізнане значення повертається як є: краще показати сире, ніж вигадати час.
    """
    if not stored:
        return stored
    try:
        dt = datetime.fromisoformat(str(stored).replace("Z", "+00:00"))
    except ValueError:
        return stored
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(agent_tz()).isoformat()


def local_day(stored: str | None) -> str | None:
    """Локальна календарна дата з UTC-мітки. Запасний шлях, коли `booked_on` нема."""
    local = to_local_iso(stored)
    return local[:10] if local else local
