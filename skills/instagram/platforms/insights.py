"""Instagram statistics of the connected account — what the Insights panel of the app shows.

Replaces copying reach, views, profile visits, interactions and followers from screenshots into
monthly tables. Instagram Login gives this through `instagram_business_manage_insights`; a token issued before that scope was added
to get_auth_url() does not carry it and Meta answers (#10)/(#200) — the owner logs in once more.

Meta rules this code follows (Instagram API with Instagram Login, IG User / IG Media Insights):
- account metrics with `metric_type=total_value` for a since/until window of at most 30 days;
  reach and accounts_engaged are unique accounts, so two windows can NOT be summed into one;
- `impressions`/`plays` are gone since v22 — `views` replaces them, hence the explicit version;
- one unsupported metric fails the whole request, so account metrics are asked one by one and a
  refusal of one metric is reported next to the numbers instead of losing all of them.
"""
import json
import os
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from utils.env import get, require
from utils.http import APIError

INSIGHTS_BASE = "v26"
MAX_WINDOW_DAYS = 30

# (metric, breakdown, label) — labels as in the app's Insights panel.
ACCOUNT_METRICS = [
    ("reach", "", "Охоплення (унікальні акаунти)"),
    ("views", "", "Перегляди"),
    ("profile_views", "", "Відвідування профілю"),
    ("accounts_engaged", "", "Акаунти, що взаємодіяли"),
    ("total_interactions", "", "Взаємодії загалом"),
    ("likes", "", "Вподобання"),
    ("comments", "", "Коментарі"),
    ("saves", "", "Збереження"),
    ("shares", "", "Поширення"),
    ("replies", "", "Відповіді на сторіс"),
    ("website_clicks", "", "Натискання на посилання в профілі"),
    ("profile_links_taps", "contact_button_type", "Натискання на кнопки профілю"),
    ("follows_and_unfollows", "follow_type", "Підписки / відписки"),
]

MEDIA_METRICS = ["reach", "views", "likes", "comments", "shares", "saved", "total_interactions"]

BREAKDOWN_LABELS = {
    "FOLLOWER": "підписались", "NON_FOLLOWER": "відписались",
    "DIRECTION": "адреса", "CALL": "дзвінок", "EMAIL": "пошта", "TEXT": "повідомлення",
    "BOOK_NOW": "запис", "INSTANT_EXPERIENCE": "миттєвий досвід", "UNDEFINED": "інше",
}


def _graph(token: str, path: str, data: dict) -> dict:
    # Late import: platforms.instagram imports a lot, and tests patch its requests module.
    from platforms import instagram as ig
    return ig._graph(token, path, "GET", data, base=INSIGHTS_BASE)


def _no_permission(err: dict) -> bool:
    msg = str(err.get("message", "")).lower()
    return err.get("code") in (10, 200) or "permission" in msg


RECONNECT = ("Немає дозволу на статистику: акаунт підключено без нього. Дай власнику нове посилання "
             "instagram_get_auth_url (вхід той самий, Instagram попросить ще й дозвіл на статистику) і "
             "передай код в instagram_exchange_code. Акаунт має бути професійним (бізнес або автор).")


def _error(err: dict) -> str:
    from platforms import instagram as ig
    if _no_permission(err):
        return RECONNECT + f" Meta: {err.get('code')}: {err.get('message')}"
    return ig._read_error(err)


def _tz() -> ZoneInfo:
    name = get("AGENT_TIMEZONE") or os.environ.get("TZ") or "Europe/Kyiv"
    try:
        return ZoneInfo(name)
    except Exception:
        return ZoneInfo("Europe/Kyiv")


def window(since: str = "", until: str = "", today: date | None = None) -> tuple[date, date]:
    """Inclusive local dates. Default — the last 30 full days, as «Останні 30 днів» in the app."""
    today = today or datetime.now(_tz()).date()
    end = date.fromisoformat(until) if until else today - timedelta(days=1)
    start = date.fromisoformat(since) if since else end - timedelta(days=MAX_WINDOW_DAYS - 1)
    if end >= today:
        end = today - timedelta(days=1) if start < today else today
    if start > end:
        raise ValueError(f"Початок періоду ({start}) пізніше за кінець ({end}).")
    days = (end - start).days + 1
    if days > MAX_WINDOW_DAYS:
        raise ValueError(
            f"Період {start}…{end} — {days} дн., а Instagram віддає не більше {MAX_WINDOW_DAYS} днів за раз. "
            "Для місяця з 31 днем візьми 1–30 і окремо 31-ше: перегляди, взаємодії, відвідування "
            "можна скласти, охоплення й «акаунти, що взаємодіяли» — ні (це унікальні люди), їх подавай "
            "за 30 днів і так і підпиши.")
    return start, end


def _unix(d: date) -> int:
    return int(datetime(d.year, d.month, d.day, tzinfo=_tz()).timestamp())


def _breakdown(total: dict) -> dict:
    out = {}
    for b in total.get("breakdowns") or []:
        for r in b.get("results") or []:
            key = "/".join(r.get("dimension_values") or []) or "?"
            out[key] = out.get(key, 0) + (r.get("value") or 0)
    return out


def account_insights(since: str = "", until: str = "", as_json: bool = False) -> str:
    token = require("INSTAGRAM_ACCESS_TOKEN")
    uid = require("INSTAGRAM_USER_ID")
    start, end = window(since, until)

    prof = _graph(token, f"/{uid}", {"fields": "username,followers_count,follows_count,media_count"})
    if "error" in prof:
        raise APIError(_error(prof["error"]))

    rows, missing = [], []
    for metric, breakdown, label in ACCOUNT_METRICS:
        q = {"metric": metric, "period": "day", "metric_type": "total_value",
             "since": _unix(start), "until": _unix(end + timedelta(days=1))}
        if breakdown:
            q["breakdown"] = breakdown
        d = _graph(token, f"/{uid}/insights", q)
        if "error" in d:
            if _no_permission(d["error"]):
                raise APIError(_error(d["error"]))
            missing.append({"metric": metric, "label": label, "reason": d["error"].get("message", "")})
            continue
        item = (d.get("data") or [{}])[0]
        total = item.get("total_value") or {}
        rows.append({"metric": metric, "label": label, "value": total.get("value"),
                     "breakdown": _breakdown(total)})

    result = {"username": prof.get("username"), "since": start.isoformat(), "until": end.isoformat(),
              "followers_count": prof.get("followers_count"), "follows_count": prof.get("follows_count"),
              "media_count": prof.get("media_count"), "metrics": rows, "unavailable": missing}
    if as_json:
        return json.dumps(result, ensure_ascii=False)

    lines = [f"@{result['username']} · {start:%d.%m.%Y}–{end:%d.%m.%Y} (включно)",
             f"Підписники зараз: {result['followers_count']} · підписок: {result['follows_count']} · "
             f"публікацій: {result['media_count']}"]
    for r in rows:
        line = f"{r['label']}: {r['value'] if r['value'] is not None else '—'}"
        if r["breakdown"]:
            parts = ", ".join(f"{BREAKDOWN_LABELS.get(k, k.lower())} {v}" for k, v in r["breakdown"].items())
            line += f" ({parts})"
        lines.append(line)
    if missing:
        lines.append("Instagram не віддав: " + "; ".join(f"{m['label']} — {m['reason']}" for m in missing))
    return "\n".join(lines)


def _media_metrics(token: str, media_id: str) -> tuple[dict, list[str]]:
    d = _graph(token, f"/{media_id}/insights", {"metric": ",".join(MEDIA_METRICS)})
    if "error" not in d:
        return {i["name"]: (i.get("values") or [{}])[0].get("value") for i in d.get("data", [])}, []
    if _no_permission(d["error"]):
        raise APIError(_error(d["error"]))
    # One metric not valid for this media type (e.g. an old post) fails the batch — ask one by one.
    got, skipped = {}, []
    for m in MEDIA_METRICS:
        one = _graph(token, f"/{media_id}/insights", {"metric": m})
        if "error" in one:
            skipped.append(m)
            continue
        for i in one.get("data", []):
            got[i["name"]] = (i.get("values") or [{}])[0].get("value")
    return got, skipped


def media_insights(media_id: str = "", limit: int = 10, as_json: bool = False) -> str:
    token = require("INSTAGRAM_ACCESS_TOKEN")
    uid = require("INSTAGRAM_USER_ID")
    if media_id:
        posts = [{"id": media_id}]
    else:
        d = _graph(token, f"/{uid}/media", {"fields": "id,caption,media_type,media_product_type,timestamp,permalink",
                                             "limit": max(1, min(int(limit or 10), 50))})
        if "error" in d:
            raise APIError(_error(d["error"]))
        posts = d.get("data", [])
    out = []
    for p in posts:
        metrics, skipped = _media_metrics(token, p["id"])
        out.append({**p, "metrics": metrics, "unavailable": skipped})
    if as_json:
        return json.dumps(out, ensure_ascii=False)
    if not out:
        return "Немає публікацій."
    lines = []
    for p in out:
        m = p["metrics"]
        head = f"[{p['id']}] {p.get('media_product_type') or p.get('media_type') or ''} {p.get('timestamp', '')[:10]}"
        cap = (p.get("caption") or "")[:50].replace("\n", " ")
        vals = " · ".join(f"{k} {m[k]}" for k in MEDIA_METRICS if k in m)
        lines.append(f"{head} — {cap}\n  {vals or 'немає даних'}"
                     + (f"\n  не віддано: {', '.join(p['unavailable'])}" if p["unavailable"] else ""))
    return "\n".join(lines)
