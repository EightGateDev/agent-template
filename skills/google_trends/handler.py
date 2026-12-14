#!/usr/bin/env python3
"""Google Trends for one to five words → interest over time, peak, recent change, change vs a year ago,
related queries. For judging demand for a product before buying it in.

WHY NOT THE BROWSER

The Trends explore API answers 429 to a request WITHOUT Google's NID cookie and 200 to the same request with it
(one visit to trends.google.com sets the cookie, 182 days). Headless Chrome still gets the 429 page («Error 429
(Too Many Requests)») even with a normal UA, so this skill talks to the JSON API directly (explore → widget
tokens → multiline / relatedsearches), as pytrends does.

THE GUARD

Google rate-limits per IP, and a shared server IP is easy to exhaust: about 20 Trends requests in 45 minutes
(a few of them cookie-less or from headless Chrome) made relatedsearches answer 429. So the skill stays well
under that and never sends a burst:
  - ≥ MIN_GAP_SEC (+ jitter) between any two requests, remembered across runs in the state file;
  - a budget of HOUR_BUDGET / DAY_BUDGET requests (warm-ups included), checked BEFORE a request goes out;
  - related queries (the endpoint that hit the limit first) only for the FIRST word of a lookup;
  - the same lookup within CACHE_TTL_SEC comes from the cache — Trends data is weekly, re-asking is waste;
  - 429 → fresh cookie, one retry after RETRY_AFTER_429_SEC; a second 429 → cooldown (30 min, doubling to 6 h
    while 429s repeat, reset by the first success). During a cooldown NOTHING is sent: retrying into a 429 is
    what turns a short limit into a long block. A stale cached answer (≤ 7 days) is served instead, if any.
  - one lookup at a time per agent (flock); every request is logged with its status (requests.log), so the
    budget can be tuned from what Google actually tolerated rather than guessed again.
State, cookie, cache and log live in <agent>/.cache/google_trends (self-gitignored). If several agents share one
IP, they should share the state dir instead.

    python skills/google_trends/handler.py "обігрівач" ["теплиця" …до 5] [--geo UA|world] [--period 7d|1m|3m|12m|5y]
        [--related] [--top 10] [--json]
    python skills/google_trends/handler.py --status
"""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.cookiejar as cookiejar
import json
import os
import random
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    import fcntl
except ImportError:  # only the tests run without fcntl (Windows)
    fcntl = None

BASE = "https://trends.google.com"
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/156.0.0.0 Safari/537.36")
PERIODS = {"7d": "now 7-d", "1m": "today 1-m", "3m": "today 3-m", "12m": "today 12-m", "5y": "today 5-y"}
PERIOD_NAMES = {"7d": "останні 7 днів, по годинах", "1m": "останні 30 днів, по днях",
                "3m": "останні 3 місяці, по днях", "12m": "останні 12 місяців, по тижнях",
                "5y": "останні 5 років, по тижнях"}
BUCKET_NAMES = {"7d": "по днях", "1m": "по тижнях", "3m": "по тижнях", "12m": "по місяцях", "5y": "по роках"}
MONTHS = ["січ", "лют", "бер", "квіт", "трав", "черв", "лип", "серп", "вер", "жовт", "лист", "груд"]
MAX_KEYWORDS = 5
MIN_GAP_SEC = 5.0
RETRY_AFTER_429_SEC = 10
RETRY_AFTER_5XX_SEC = 5
HOUR_BUDGET = 15
DAY_BUDGET = 80
LOG_MAX_BYTES = 200_000
COOLDOWN_START_MIN = 30
COOLDOWN_MAX_MIN = 360
CACHE_TTL_SEC = 12 * 3600
CACHE_VERSION = 2          # 2: «рік тому» only from a full 4-week window, 5y carries the last 12 months
STALE_MAX_SEC = 7 * 86400
COOKIE_MAX_AGE_SEC = 24 * 3600
LOCK_WAIT_SEC = 120
AGENT_DIR = Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[2])
STATE_DIR = AGENT_DIR / ".cache" / "google_trends"


class TrendsError(RuntimeError):
    pass


class RateLimited(TrendsError):
    """Google said 429 twice in a row, or an earlier cooldown is still running."""

    def __init__(self, until: float):
        super().__init__("cooldown")
        self.until = until


class BudgetExhausted(TrendsError):
    """Our own hourly/daily request budget is spent — the request was NOT sent."""

    def __init__(self, until: float, scope: str, budget: int):
        super().__init__(scope)
        self.until, self.scope, self.budget = until, scope, budget


def _zone():
    name = os.environ.get("AGENT_TIMEZONE") or "Europe/Kyiv"
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        return timezone(timedelta(hours=2))


def _tz_minutes() -> int:
    return -int(datetime.now(_zone()).utcoffset().total_seconds() // 60)


def _local(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, _zone())


def _hhmm(ts: float) -> str:
    t = _local(ts)
    return t.strftime("%H:%M") if t.date() == datetime.now(_zone()).date() else t.strftime("%d.%m %H:%M")


def limit_text(e: TrendsError) -> str:
    if isinstance(e, BudgetExhausted):
        per = "годину" if e.scope == "hour" else "добу"
        return (f"Ліміт перевірок Google Trends на {per} ({e.budget} запитів) вичерпано. Це наш запобіжник, щоб Google "
                f"не заблокував сервер. Наступна перевірка — після {_hhmm(e.until)}.")
    return (f"Google Trends тимчасово обмежив запити з нашого сервера. Наступна спроба — після {_hhmm(e.until)}; до "
            "того скіл сам нічого не надсилає. Не пробуй Trends браузером чи WebFetch: це лише подовжить паузу.")


# ── parsing ──────────────────────────────────────────────────────────────────────────────────────

def strip_xssi(text: str):
    """Trends prefixes every JSON answer with «)]}'» (and sometimes a comma) against XSSI."""
    i = (text or "").find("{")
    if i < 0:
        raise TrendsError("Google Trends answered something that is not JSON")
    return json.loads(text[i:])


def _mean(xs):
    return sum(xs) / len(xs) if xs else None


def _pct(new, old):
    if new is None or old is None or old <= 0:
        return None
    return round(100 * (new - old) / old)


def _bucket_key(ts: int, period: str, zone) -> tuple:
    d = datetime.fromtimestamp(ts, zone)
    if period == "7d":
        return (d.date(),), d.strftime("%d.%m")
    if period in ("1m", "3m"):
        monday = d.date() - timedelta(days=d.weekday())
        return (monday,), monday.strftime("%d.%m")
    if period == "12m":
        return (d.year, d.month), f"{MONTHS[d.month - 1]} {d.year}"
    return (d.year,), str(d.year)


def _buckets(vals, period, zone):
    groups: dict = {}
    for ts, v, _ in vals:
        key, label = _bucket_key(ts, period, zone)
        groups.setdefault(key, [label, []])[1].append(v)
    return [[label, round(_mean(xs))] for _, (label, xs) in sorted(groups.items())]


def _top_months(vals, zone):
    by_month: dict = {}
    for ts, v, _ in vals:
        by_month.setdefault(datetime.fromtimestamp(ts, zone).month, []).append(v)
    best = sorted(by_month, key=lambda m: -_mean(by_month[m]))[:3]
    return [MONTHS[m - 1] for m in best]


def summarize(timeline: list, keywords: list, averages=None, period: str = "12m", zone=None) -> list:
    """Per keyword: the last COMPLETE point (the current week is partial and reads low), Google's average, the peak,
    the last 4 points vs the 4 before, the same points a year earlier (±10 days), and the curve in coarser buckets."""
    zone = zone or _zone()
    complete = [p for p in timeline if not p.get("isPartial")]
    out = []
    for i, kw in enumerate(keywords):
        vals = [(int(p["time"]), p["value"][i], p.get("formattedTime", "")) for p in complete
                if i < len(p.get("value") or [])]
        has = any((p.get("hasData") or [False] * (i + 1))[i] for p in timeline if i < len(p.get("hasData") or []))
        nums = [v for _, v, _ in vals]
        if not nums or max(nums) == 0 or not has:
            out.append({"keyword": kw, "no_data": True})
            continue
        peak = max(nums)
        pi = max(j for j, v in enumerate(nums) if v == peak)
        pairs = []
        for t, v, _ in vals[-4:]:
            target = t - 364 * 86400
            best = min(vals, key=lambda x: abs(x[0] - target))
            if best[0] < t and abs(best[0] - target) <= 10 * 86400:
                pairs.append((v, best[1]))
        if len(pairs) < 3:
            # «today 12-m» reaches only ONE week a year back: one week against one week is noise (e.g.
            # +280% on 12m while 5y said −30% for the same weeks). The year-ago figure needs a full window.
            pairs = []
        rec = {"keyword": kw, "no_data": False, "now": nums[-1], "now_label": vals[-1][2],
               "avg": averages[i] if averages and i < len(averages) else round(_mean(nums)),
               "peak": peak, "peak_label": vals[pi][2],
               "change_4w": _pct(_mean(nums[-4:]), _mean(nums[-8:-4])) if len(nums) >= 8 else None,
               "vs_year_ago": _pct(_mean([a for a, _ in pairs]), _mean([b for _, b in pairs])) if pairs else None,
               "buckets": _buckets(vals, period, zone),
               "recent": [[lbl, v] for _, v, lbl in vals[-8:]]}
        if period == "5y":
            rec["top_months"] = _top_months(vals, zone)
            # one 5y call then answers everything a product check needs, the last year's curve included
            rec["last_12m"] = _buckets([x for x in vals if x[0] > vals[-1][0] - 365 * 86400], "12m", zone)
        out.append(rec)
    return out


def parse_related(payload: dict, top: int = 10) -> dict:
    """rankedList[0] = top queries (0–100), rankedList[1] = rising ones («+850%», «Стрімке зростання»)."""
    ranked = (payload.get("default") or {}).get("rankedList") or []

    def items(i):
        if i >= len(ranked):
            return []
        return [[k.get("query"), k.get("formattedValue") or str(k.get("value"))]
                for k in (ranked[i].get("rankedKeyword") or [])[:top]]

    return {"top": items(0), "rising": items(1)}


# ── transport + guard ────────────────────────────────────────────────────────────────────────────

class UrllibHttp:
    """GET with a persistent cookie jar (the NID cookie is what makes the API answer 200)."""

    def __init__(self, cookie_file: Path):
        self.cookie_file = Path(cookie_file)
        self.jar = cookiejar.MozillaCookieJar(str(self.cookie_file))
        with contextlib.suppress(Exception):
            self.jar.load(ignore_discard=True)
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def __call__(self, url: str) -> tuple:
        req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "uk-UA,uk;q=0.9,en;q=0.8"})
        try:
            with self.opener.open(req, timeout=30) as r:
                status, body = r.status, r.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            status, body = e.code, ""
        except (urllib.error.URLError, OSError) as e:
            status, body = 0, str(e)
        with contextlib.suppress(Exception):
            self.jar.save(ignore_discard=True)
            os.chmod(self.cookie_file, 0o600)
        return status, body


class Client:
    def __init__(self, state_dir=STATE_DIR, http=None, now=time.time, sleep=time.sleep, jitter=1.0,
                 hour_budget=HOUR_BUDGET, day_budget=DAY_BUDGET, hl="uk", tz_minutes=None):
        self.dir = Path(state_dir)
        (self.dir / "cache").mkdir(parents=True, exist_ok=True)
        ignore = self.dir / ".gitignore"
        if not ignore.exists():
            ignore.write_text("*\n")
        self.http = http or UrllibHttp(self.dir / "cookies.txt")
        self.now, self.sleep, self.jitter = now, sleep, jitter
        self.hour_budget, self.day_budget = hour_budget, day_budget
        self.hl = hl
        self.tz = _tz_minutes() if tz_minutes is None else tz_minutes
        self.state_path = self.dir / "state.json"
        self.state = self._load()

    # state
    def _load(self) -> dict:
        try:
            s = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            s = {}
        for k, v in (("requests", []), ("strikes", 0), ("cooldown_until", None), ("warm_at", None),
                     ("last_request_at", None)):
            s.setdefault(k, v)
        return s

    def _save(self):
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state), encoding="utf-8")
        os.replace(tmp, self.state_path)

    @contextlib.contextmanager
    def _lock(self):
        if fcntl is None:
            yield
            return
        with open(self.dir / "lock", "w") as f:
            deadline = time.monotonic() + LOCK_WAIT_SEC
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > deadline:
                        raise TrendsError("інша перевірка Google Trends ще триває — повтори за хвилину")
                    time.sleep(1)
            yield

    # guard
    def _gate(self):
        now = self.now()
        cd = self.state.get("cooldown_until")
        if cd and now < cd:
            raise RateLimited(cd)
        day = [t for t in self.state["requests"] if now - t < 86400]
        self.state["requests"] = day
        hour = [t for t in day if now - t < 3600]
        if len(hour) >= self.hour_budget:
            raise BudgetExhausted(min(hour) + 3600, "hour", self.hour_budget)
        if len(day) >= self.day_budget:
            raise BudgetExhausted(min(day) + 86400, "day", self.day_budget)

    def _send(self, url: str, kind: str) -> tuple:
        self._gate()
        last = self.state.get("last_request_at")
        if last is not None:
            wait = MIN_GAP_SEC + (random.uniform(0, self.jitter) if self.jitter else 0) - (self.now() - last)
            if wait > 0:
                self.sleep(wait)
        t = self.now()
        self.state["requests"].append(t)
        self.state["last_request_at"] = t
        self._save()
        status, body = self.http(url)
        if status == 429:
            self.state["last_429_at"] = t
            self._save()
        self._log(t, kind, status)
        return status, body

    def _log(self, t: float, kind: str, status: int):
        path = self.dir / "requests.log"
        with contextlib.suppress(Exception):
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps({"t": round(t, 1), "kind": kind, "status": status}) + "\n")
            if path.stat().st_size > LOG_MAX_BYTES:
                keep = path.read_text(encoding="utf-8").splitlines()[-1000:]
                path.write_text("\n".join(keep) + "\n", encoding="utf-8")

    def _strike(self) -> RateLimited:
        n = int(self.state.get("strikes") or 0) + 1
        until = self.now() + min(COOLDOWN_START_MIN * 2 ** (n - 1), COOLDOWN_MAX_MIN) * 60
        self.state.update(strikes=n, cooldown_until=until)
        self._save()
        return RateLimited(until)

    def _warm(self, geo: str, force: bool = False):
        warm_at = self.state.get("warm_at")
        if not force and warm_at and self.now() - warm_at < COOKIE_MAX_AGE_SEC:
            return
        status, _ = self._send(f"{BASE}/?geo={urllib.parse.quote(geo or 'UA')}", "warm")
        if status == 429:
            raise self._strike()
        if status != 200:
            raise TrendsError(f"Google Trends не відкрився (HTTP {status})")
        self.state["warm_at"] = self.now()
        self._save()

    def _get(self, url: str, geo: str, kind: str) -> str:
        status, body = self._send(url, kind)
        if status == 429:
            self._warm(geo, force=True)
            self.sleep(RETRY_AFTER_429_SEC)
            status, body = self._send(url, kind)
            if status == 429:
                raise self._strike()
        elif status == 0 or status >= 500:
            self.sleep(RETRY_AFTER_5XX_SEC)
            status, body = self._send(url, kind)
        if status != 200:
            raise TrendsError(f"Google Trends відповів HTTP {status}")
        return body

    # API
    def status(self) -> dict:
        self.state = self._load()
        now = self.now()
        day = [t for t in self.state["requests"] if now - t < 86400]
        cd = self.state.get("cooldown_until")
        return {"requests_last_hour": sum(1 for t in day if now - t < 3600), "hour_budget": self.hour_budget,
                "requests_last_day": len(day), "day_budget": self.day_budget,
                "cooldown_until": cd if cd and cd > now else None, "strikes": self.state.get("strikes") or 0,
                "last_429_at": self.state.get("last_429_at"),
                "cookie_age_h": round((now - self.state["warm_at"]) / 3600, 1) if self.state.get("warm_at") else None}

    def _fetch(self, keywords, geo, period, related, top) -> dict:
        self._warm(geo)
        q = {"hl": self.hl, "tz": str(self.tz)}
        req = {"comparisonItem": [{"keyword": k, "geo": geo, "time": PERIODS[period]} for k in keywords],
               "category": 0, "property": ""}
        explore = strip_xssi(self._get(f"{BASE}/trends/api/explore?" + urllib.parse.urlencode(
            {**q, "req": json.dumps(req, ensure_ascii=False)}), geo, "explore"))
        widgets = explore.get("widgets") or []
        ts = next((w for w in widgets if w.get("id") == "TIMESERIES"), None)
        if not ts:
            raise TrendsError("Google Trends не віддав графік інтересу")
        line = strip_xssi(self._get(f"{BASE}/trends/api/widgetdata/multiline?" + urllib.parse.urlencode(
            {**q, "req": json.dumps(ts["request"], ensure_ascii=False), "token": ts["token"]}), geo, "multiline"))
        d = line.get("default") or {}
        res = {"geo": geo, "period": period, "resolution": (ts.get("request") or {}).get("resolution"),
               "keywords": summarize(d.get("timelineData") or [], keywords, d.get("averages"), period)}
        if related:
            res["related"] = {}
            for w in widgets:
                if not str(w.get("id", "")).startswith("RELATED_QUERIES"):
                    continue
                try:
                    kw = w["request"]["restriction"]["complexKeywordsRestriction"]["keyword"][0]["value"]
                except (KeyError, IndexError, TypeError):
                    continue
                if kw != keywords[0]:      # the costliest endpoint: the main word only (see the guard above)
                    continue
                body = self._get(f"{BASE}/trends/api/widgetdata/relatedsearches?" + urllib.parse.urlencode(
                    {**q, "req": json.dumps(w["request"], ensure_ascii=False), "token": w["token"]}), geo, "related")
                res["related"][kw] = parse_related(strip_xssi(body), top)
                break
        return res

    def lookup(self, keywords, geo: str = "UA", period: str = "12m", related: bool = False, top: int = 10) -> dict:
        keywords = [k.strip() for k in keywords if k and k.strip()]
        if not keywords or len(keywords) > MAX_KEYWORDS:
            raise ValueError(f"потрібно від 1 до {MAX_KEYWORDS} слів (Google порівнює не більше п'яти)")
        if period not in PERIODS:
            raise ValueError(f"--period: {', '.join(PERIODS)}")
        key = hashlib.sha1(json.dumps([keywords, geo, period, bool(related), top], ensure_ascii=False)
                           .encode("utf-8")).hexdigest()[:16]
        cache = self.dir / "cache" / f"{key}.json"
        with self._lock():
            self.state = self._load()
            hit = None
            with contextlib.suppress(Exception):
                hit = json.loads(cache.read_text(encoding="utf-8"))
            if hit and hit.get("v") != CACHE_VERSION:
                hit = None
            if hit and self.now() - hit["at"] < CACHE_TTL_SEC:
                return {**hit["data"], "cached": True, "stale": False, "fetched_at": hit["at"]}
            try:
                data = self._fetch(keywords, geo, period, related, top)
            except (RateLimited, BudgetExhausted) as e:
                if hit and self.now() - hit["at"] < STALE_MAX_SEC:
                    note = (f"Свіжі дані зараз недоступні (наступна спроба після {_hhmm(e.until)}) — показую "
                            f"збережені від {_hhmm(hit['at'])}.")
                    return {**hit["data"], "cached": True, "stale": True, "fetched_at": hit["at"], "note": note}
                raise
            self.state.update(strikes=0, cooldown_until=None)
            self._save()
            at = self.now()
            tmp = cache.with_suffix(".tmp")
            tmp.write_text(json.dumps({"v": CACHE_VERSION, "at": at, "data": data}, ensure_ascii=False),
                           encoding="utf-8")
            os.replace(tmp, cache)
            return {**data, "cached": False, "stale": False, "fetched_at": at}


# ── output ───────────────────────────────────────────────────────────────────────────────────────

def render(res: dict) -> str:
    geo = {"UA": "Україна", "": "увесь світ"}.get(res.get("geo", ""), res.get("geo"))
    period = res.get("period", "12m")
    out = [f"Google Trends · {geo} · {PERIOD_NAMES.get(period, period)} · 0–100 = інтерес відносно найвищої точки "
           "в цьому запиті (не кількість пошуків; слова в одному запиті порівнюються між собою)"]
    if res.get("stale"):
        out.append("⚠ " + res.get("note", ""))
    elif res.get("cached"):
        out.append(f"(збережена відповідь від {_hhmm(res['fetched_at'])}; дані Trends оновлюються раз на тиждень)")
    for k in res.get("keywords", []):
        if k.get("no_data"):
            out.append(f"- {k['keyword']}: замало пошуків — Google не показує даних. Спробуй іншу назву, мову "
                       "(укр/рос) або ширший регіон.")
            continue
        parts = [f"зараз {k['now']} ({k['now_label']})", f"середнє {k['avg']}", f"пік {k['peak']} ({k['peak_label']})"]
        if k.get("change_4w") is not None:
            parts.append(f"останні 4 точки до попередніх 4: {k['change_4w']:+d}%")
        if k.get("vs_year_ago") is not None:
            parts.append(f"до того ж часу рік тому: {k['vs_year_ago']:+d}%")
        out.append(f"- {k['keyword']}: " + " · ".join(parts))
        out.append(f"  {BUCKET_NAMES.get(period, '')}: " + " · ".join(f"{lbl} {v}" for lbl, v in k.get("buckets", [])))
        if k.get("last_12m"):
            out.append("  останні 12 міс. по місяцях: " + " · ".join(f"{lbl} {v}" for lbl, v in k["last_12m"]))
        if k.get("top_months"):
            out.append("  найвищі місяці (сезонність): " + ", ".join(k["top_months"]))
    for kw, r in (res.get("related") or {}).items():
        if r.get("top"):
            out.append(f"Схожі запити «{kw}» — найчастіші: " + ", ".join(f"{q} {v}" for q, v in r["top"]))
        if r.get("rising"):
            out.append(f"  ростуть: " + ", ".join(f"{q} {v}" for q, v in r["rising"]))
        if not r.get("top") and not r.get("rising"):
            out.append(f"Схожі запити «{kw}»: Google їх не показує (замало пошуків).")
    return "\n".join(out)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Google Trends: interest over time + related queries, rate-guarded")
    ap.add_argument("keywords", nargs="*")
    ap.add_argument("--geo", default="UA", help="ISO country (UA), регіон (UA-30) або world")
    ap.add_argument("--period", default="12m", choices=list(PERIODS))
    ap.add_argument("--related", action="store_true", help="+ схожі запити для ПЕРШОГО слова (ще один запит)")
    ap.add_argument("--top", type=int, default=10)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--status", action="store_true", help="ліміти, пауза після 429, вік cookie")
    args = ap.parse_args(argv)
    client = Client()
    if args.status:
        st = client.status()
        for k in ("cooldown_until", "last_429_at"):
            if st[k]:
                st[k] = _hhmm(st[k])
        print(json.dumps(st, ensure_ascii=False, indent=1))
        return 0
    if not args.keywords:
        ap.print_usage(sys.stderr)
        return 2
    geo = "" if args.geo.lower() in ("world", "all", "") else args.geo.upper()
    try:
        res = client.lookup(args.keywords, geo, args.period, args.related, args.top)
    except ValueError as e:
        print(str(e), file=sys.stderr)
        return 2
    except (RateLimited, BudgetExhausted) as e:
        print(limit_text(e))
        return 3
    except TrendsError as e:
        print(f"Google Trends: {e}")
        return 1
    print(json.dumps(res, ensure_ascii=False, indent=1) if args.json else render(res))
    return 0


if __name__ == "__main__":
    sys.exit(main())
