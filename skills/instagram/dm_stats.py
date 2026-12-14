#!/usr/bin/env python3
"""Скільки людей написали в Instagram Direct — по днях (лічильник Direct, щоденний звіт).

    python3 skills/instagram/dm_stats.py                  # сьогодні
    python3 skills/instagram/dm_stats.py --date 2026-10-06
    python3 skills/instagram/dm_stats.py --days 7         # останні 7 днів, сьогодні включно
    python3 skills/instagram/dm_stats.py --days 7 --json

Рахує унікальних людей, які САМІ написали за місцевий день (AGENT_TIMEZONE, за
замовчуванням Europe/Kyiv). «Нові» — у їхній розмові з акаунтом немає жодного повідомлення,
старшого за цей день; «повторно» — є.

Джерело — Graph API (розмови й повідомлення акаунта), а не черга вебхуків: черга
тримає рядки обмежений час і лише з моменту підключення, а історія в Meta — повна.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import date, datetime, time, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from platforms import instagram as ig  # noqa: E402
from utils.env import get  # noqa: E402

DEFAULT_TZ = "Europe/Kyiv"
PAGE = 50
MAX_CONV_PAGES = 40   # 2000 розмов за вікно — більше не буває, а цикл без стелі небезпечний
MAX_MSG_PAGES = 20    # 1000 повідомлень однієї розмови у вікні


class NotConnected(Exception):
    pass


def _tz() -> tzinfo:
    name = os.environ.get("AGENT_TIMEZONE") or get("AGENT_TIMEZONE") or DEFAULT_TZ
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo(DEFAULT_TZ)


def _ts(raw: str | None) -> datetime | None:
    """Graph time: 2026-10-07T09:12:33+0000 (sometimes …Z or with milliseconds)."""
    s = (raw or "").strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+0000"
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S.%f%z"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    return None


def _get(token: str, path: str, params: dict) -> dict:
    data = ig._graph(token, path, "GET", params)
    if isinstance(data, dict) and "error" in data:
        err = data["error"]
        raise ig.APIError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
    return data if isinstance(data, dict) else {}


def _next_after(data: dict) -> str | None:
    paging = data.get("paging") or {}
    if not paging.get("next"):
        return None
    return (paging.get("cursors") or {}).get("after")


def _ours(token: str, user_id: str) -> tuple[set[str], set[str]]:
    """Every id and username that means "the business itself" — its own replies are not visitors."""
    ids = {str(user_id)} if user_id else set()
    names: set[str] = set()
    try:
        me = _get(token, "/me", {"fields": "user_id,username"})
        for key in ("user_id", "id"):
            if me.get(key):
                ids.add(str(me[key]))
        if me.get("username"):
            names.add(str(me["username"]).lower())
    except Exception:
        pass  # без /me лишається INSTAGRAM_USER_ID — рахунок усе одно чесний
    return ids, names


def _conversations(token: str, user_id: str, start: datetime) -> tuple[list[dict], bool]:
    """Conversations touched since `start`. Meta lists them newest first; we stop after a page in
    which every conversation is older than the window (one page of slack in case of misordering)."""
    out: list[dict] = []
    after = None
    for _ in range(MAX_CONV_PAGES):
        params = {"platform": "instagram", "fields": "id,updated_time", "limit": PAGE}
        if after:
            params["after"] = after
        data = _get(token, f"/{user_id}/conversations", params)
        rows = data.get("data") or []
        fresh = [c for c in rows if (_ts(c.get("updated_time")) or start) >= start]
        out.extend(fresh)
        after = _next_after(data)
        if not rows or not fresh or not after:
            return out, False
    return out, True


def _messages(token: str, conv_id: str, start: datetime) -> tuple[list[tuple[datetime, dict]], bool, bool]:
    """(messages since `start`, has_earlier, truncated) for one conversation.

    has_earlier = we saw a message older than the window, i.e. this is not a new conversation.
    Order-agnostic: we stop paging only when a newest-first page already reached past `start`."""
    out: list[tuple[datetime, dict]] = []
    earlier = False
    after = None
    for _ in range(MAX_MSG_PAGES):
        params = {"fields": "id,created_time,from", "limit": PAGE}
        if after:
            params["after"] = after
        data = _get(token, f"/{conv_id}/messages", params)
        rows = data.get("data") or []
        stamps = []
        for m in rows:
            t = _ts(m.get("created_time"))
            if t is None:
                continue
            stamps.append(t)
            if t < start:
                earlier = True
            else:
                out.append((t, m.get("from") or {}))
        newest_first = len(stamps) < 2 or stamps[0] >= stamps[-1]
        after = _next_after(data)
        if not rows or not after or (earlier and newest_first):
            return out, earlier, False
    return out, earlier, True


def collect(token: str, user_id: str, days: list[date], tz: tzinfo) -> dict:
    """Per local day: who wrote, of them new vs returning. Pure apart from the Graph calls."""
    start = datetime.combine(days[0], time.min, tz)
    end = datetime.combine(days[-1] + timedelta(days=1), time.min, tz)
    our_ids, our_names = _ours(token, user_id)

    def is_ours(sender: dict) -> bool:
        return (str(sender.get("id") or "") in our_ids
                or str(sender.get("username") or "").lower() in our_names)

    people: dict[date, set[str]] = {d: set() for d in days}
    new: dict[date, set[str]] = {d: set() for d in days}
    convs, truncated = _conversations(token, user_id, start)
    for conv in convs:
        msgs, earlier, cut = _messages(token, str(conv.get("id")), start)
        truncated = truncated or cut
        inbound = [(t, s) for t, s in msgs if start <= t < end and not is_ours(s)]
        if not inbound:
            continue
        # The conversation's very first message — known only when we read back to its start.
        first_day = None if (earlier or cut) else min(t for t, _ in msgs).astimezone(tz).date()
        for t, sender in inbound:
            day = t.astimezone(tz).date()
            if day not in people:
                continue
            who = str(sender.get("id") or sender.get("username") or conv.get("id"))
            people[day].add(who)
            if first_day == day:
                new[day].add(who)

    rows = [{"date": d.isoformat(), "people": len(people[d]), "new": len(new[d]),
             "returning": len(people[d]) - len(new[d])} for d in days]
    total = set().union(*people.values()) if people else set()
    return {"timezone": getattr(tz, "key", str(tz)), "days": rows, "total_unique": len(total),
            "conversations_scanned": len(convs), "truncated": truncated}


def _people(n: int) -> str:
    d10, d100 = n % 10, n % 100
    if d10 == 1 and d100 != 11:
        return f"{n} людина"
    if 2 <= d10 <= 4 and not 12 <= d100 <= 14:
        return f"{n} людини"
    return f"{n} людей"


def render(result: dict) -> str:
    lines = []
    for row in result["days"]:
        label = date.fromisoformat(row["date"]).strftime("%d.%m")
        if not row["people"]:
            lines.append(f"{label}: у Direct ніхто не писав")
        else:
            lines.append(f"{label}: написали {_people(row['people'])} "
                         f"(нових {row['new']}, повторно {row['returning']})")
    if len(result["days"]) > 1:
        lines.append(f"Разом за {len(result['days'])} дн.: {_people(result['total_unique'])} (унікальних)")
    if result.get("truncated"):
        lines.append("⚠ Розмов дуже багато — частину не дочитано, цифри можуть бути заниженими.")
    return "\n".join(lines)


def window(args: argparse.Namespace, tz: tzinfo, today: date | None = None) -> list[date]:
    today = today or datetime.now(tz).date()
    if args.date:
        return [date.fromisoformat(args.date)]
    n = max(1, min(int(args.days or 1), 31))
    return [today - timedelta(days=i) for i in range(n - 1, -1, -1)]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Скільки людей написали в Instagram Direct (по днях)")
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--date", help="один день, YYYY-MM-DD")
    g.add_argument("--days", type=int, help="останні N днів, сьогодні включно (до 31)")
    ap.add_argument("--json", action="store_true", help="машинний вивід для звіту")
    args = ap.parse_args(argv)

    token = (get("INSTAGRAM_ACCESS_TOKEN") or "").strip()
    user_id = (get("INSTAGRAM_USER_ID") or "").strip()
    if len(token) < 20 or not user_id:
        print("Instagram не підключено — спершу instagram_get_auth_url → instagram_exchange_code.")
        return 2
    tz = _tz()
    try:
        days = window(args, tz)
    except ValueError:
        print("Дата має бути у форматі YYYY-MM-DD.")
        return 2
    try:
        result = collect(token, user_id, days, tz)
    except Exception as e:  # APIError, мережа — сказати, що саме, а не впасти трейсом
        print(f"Помилка Instagram API: {e}")
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False))
    else:
        print(render(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
