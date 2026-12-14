"""google_trends: parsing of the Trends answers (shapes as served by Google Trends) and the guard that
keeps the box's IP from being blocked — spacing, hourly/daily budget, cache, re-warm on 429, cooldown."""
import importlib.util
import json
from pathlib import Path

import pytest

# Every skill's tests import «handler»; load ours under its own name so a shared pytest run cannot hand us another
# skill's module (or hand ours to them).
_spec = importlib.util.spec_from_file_location("google_trends_handler",
                                               Path(__file__).resolve().parents[1] / "handler.py")
h = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(h)

T0 = 1762646400  # 2025-11-09 00:00 UTC, the first week of a «today 12-m» answer
WEEK = 7 * 86400


def timeline(a_values, b_values=None, partial=True):
    pts = []
    for i, v in enumerate(a_values):
        vals = [v] if b_values is None else [v, b_values[i]]
        p = {"time": str(T0 + i * WEEK), "formattedTime": "w%d" % i, "value": vals, "hasData": [True] * len(vals),
             "formattedValue": [str(x) for x in vals]}
        if partial and i == len(a_values) - 1:
            p["isPartial"] = True
        pts.append(p)
    return pts


A = [10] * 4 + [20] * 40 + [30] * 4 + [40] * 4 + [48]   # 52 complete weeks + 1 partial
B = [0] * len(A)


def explore_body(keywords):
    widgets = [{"id": "TIMESERIES", "token": "TS", "request": {"time": "2025-11-13 2026-11-13", "resolution": "WEEK"}}]
    for i, k in enumerate(keywords):
        suffix = "_%d" % i if len(keywords) > 1 else ""
        widgets.append({"id": "RELATED_QUERIES" + suffix, "token": "RQ%d" % i, "request": {
            "restriction": {"complexKeywordsRestriction": {"keyword": [{"type": "BROAD", "value": k}]}}}})
    return ")]}'\n" + json.dumps({"widgets": widgets}, ensure_ascii=False)


def multiline_body(a=A, b=None):
    avg = [20] if b is None else [20, 0]
    return ")]}',\n" + json.dumps({"default": {"timelineData": timeline(a, b), "averages": avg}})


RELATED = ")]}',\n" + json.dumps({"default": {"rankedList": [
    {"rankedKeyword": [{"query": "обігрівач газовий", "value": 100, "formattedValue": "100"},
                       {"query": "обігрівач дизельний", "value": 45, "formattedValue": "45"},
                       {"query": "купити обігрівач", "value": 45, "formattedValue": "45"}]},
    {"rankedKeyword": [{"query": "каталітичний газовий обігрівач", "value": 850, "formattedValue": "+850%"},
                       {"query": "camilla 3100", "value": 400, "formattedValue": "+400%"}]}]}}, ensure_ascii=False)


class Clock:
    def __init__(self, t=1_794_500_000.0):
        self.t = t

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.0, s)


class FakeHttp:
    """Answers by endpoint; a scripted queue first, then the default. Records (kind, time) of every call."""

    def __init__(self, clock, keywords=("обігрівач",), script=None):
        self.clock, self.calls = clock, []
        self.script = {k: list(v) for k, v in (script or {}).items()}
        self.default = {"warm": (200, "<html></html>"), "explore": (200, explore_body(list(keywords))),
                        "multiline": (200, multiline_body(A, B if len(keywords) > 1 else None)),
                        "related": (200, RELATED)}

    @staticmethod
    def kind(url):
        if "/api/explore" in url:
            return "explore"
        if "/widgetdata/multiline" in url:
            return "multiline"
        if "/widgetdata/relatedsearches" in url:
            return "related"
        return "warm"

    def __call__(self, url):
        k = self.kind(url)
        self.calls.append((k, self.clock.now()))
        q = self.script.get(k)
        return q.pop(0) if q else self.default[k]


def client(tmp_path, clock, http, **kw):
    kw.setdefault("jitter", 0)
    return h.Client(tmp_path / "state", http=http, now=clock.now, sleep=clock.sleep, **kw)


# ── parsing ──────────────────────────────────────────────────────────────────────────────────────

def test_strip_xssi_both_prefixes():
    assert h.strip_xssi(")]}'\n{\"a\": 1}") == {"a": 1}
    assert h.strip_xssi(")]}',\n{\"a\": [1]}") == {"a": [1]}


def test_summary_skips_partial_week_and_compares_periods():
    s = h.summarize(timeline(A, B), ["обігрівач", "теплиця"], averages=[20, 0], period="12m")
    a, b = s
    assert a["now"] == 40 and a["now_label"] == "w51"          # the partial week (48) is not «now»
    assert a["peak"] == 40 and a["peak_label"] == "w51"
    assert a["avg"] == 20
    assert a["change_4w"] == 33                                 # 40 vs 30
    # 12 months hold only ONE week a year back from the last four; one week against one week is noise (e.g.
    # +280% on 12m while 5y said −30%), so no year-ago figure here — that is what --period 5y is for.
    assert a["vs_year_ago"] is None
    assert a["buckets"][0][0] == "лист 2025" and a["buckets"][-1][0] == "лист 2026"
    assert b["no_data"] is True and a["no_data"] is False


def test_five_years_compare_four_weeks_with_the_same_four_a_year_back_and_show_last_12_months():
    start = T0 - 104 * WEEK
    vals = [10] * 57 + [20] * 48 + [40] * 4 + [5]              # 109 complete weeks + 1 partial
    pts = [{"time": str(start + i * WEEK), "formattedTime": "w%d" % i, "value": [v], "hasData": [True]}
           for i, v in enumerate(vals)]
    pts[-1]["isPartial"] = True
    (a,) = h.summarize(pts, ["обігрівач"], averages=[15], period="5y")
    assert a["now"] == 40 and a["change_4w"] == 100             # 40 vs 20
    assert a["vs_year_ago"] == 300                              # the same 4 weeks a year back: 10 each
    assert 12 <= len(a["last_12m"]) <= 14 and a["last_12m"][-1][1] == 40
    assert a["buckets"][0][0] == "2023" and len(a["top_months"]) == 3


def test_related_top_and_rising():
    r = h.parse_related(h.strip_xssi(RELATED), top=2)
    assert r["top"] == [["обігрівач газовий", "100"], ["обігрівач дизельний", "45"]]
    assert r["rising"] == [["каталітичний газовий обігрівач", "+850%"], ["camilla 3100", "+400%"]]


def test_more_than_five_keywords_is_refused(tmp_path):
    clock = Clock()
    with pytest.raises(ValueError):
        client(tmp_path, clock, FakeHttp(clock)).lookup(list("abcdef"))


# ── the guard ────────────────────────────────────────────────────────────────────────────────────

def test_first_lookup_warms_cookie_and_spaces_requests(tmp_path):
    clock = Clock()
    http = FakeHttp(clock)
    res = client(tmp_path, clock, http).lookup(["обігрівач"])
    assert [k for k, _ in http.calls] == ["warm", "explore", "multiline"]
    times = [t for _, t in http.calls]
    assert all(b - a >= 5 for a, b in zip(times, times[1:]))   # never a burst, whatever the constant says
    assert res["keywords"][0]["now"] == 40 and res["cached"] is False


def test_same_lookup_within_ttl_comes_from_cache(tmp_path):
    clock = Clock()
    http = FakeHttp(clock)
    c = client(tmp_path, clock, http)
    c.lookup(["обігрівач"])
    n = len(http.calls)
    clock.sleep(3600)
    res = c.lookup(["обігрівач"])
    assert len(http.calls) == n and res["cached"] is True
    clock.sleep(h.CACHE_TTL_SEC)
    c.lookup(["обігрівач"])
    assert [k for k, _ in http.calls[n:]] == ["explore", "multiline"]   # cookie is still fresh: no warm-up


def test_one_429_rewarms_and_retries_without_cooldown(tmp_path):
    clock = Clock()
    http = FakeHttp(clock, script={"explore": [(429, "")]})
    c = client(tmp_path, clock, http)
    res = c.lookup(["обігрівач"])
    assert [k for k, _ in http.calls] == ["warm", "explore", "warm", "explore", "multiline"]
    assert res["keywords"][0]["now"] == 40
    assert c.status()["cooldown_until"] is None


def test_second_429_sets_cooldown_and_no_request_goes_out_during_it(tmp_path):
    clock = Clock()
    http = FakeHttp(clock, script={"explore": [(429, ""), (429, "")]})
    c = client(tmp_path, clock, http)
    with pytest.raises(h.RateLimited) as e:
        c.lookup(["обігрівач"])
    assert e.value.until == pytest.approx(clock.now() + h.COOLDOWN_START_MIN * 60, abs=1)
    n = len(http.calls)
    clock.sleep(600)
    with pytest.raises(h.RateLimited):
        c.lookup(["теплиця"])
    assert len(http.calls) == n


def test_cooldown_doubles_on_repeat_and_resets_after_success(tmp_path):
    clock = Clock()
    http = FakeHttp(clock, script={"explore": [(429, "")] * 4})
    c = client(tmp_path, clock, http)
    with pytest.raises(h.RateLimited):
        c.lookup(["a"])
    clock.sleep(h.COOLDOWN_START_MIN * 60 + 1)
    with pytest.raises(h.RateLimited) as e:
        c.lookup(["a"])
    assert e.value.until == pytest.approx(clock.now() + 2 * h.COOLDOWN_START_MIN * 60, abs=1)
    clock.sleep(2 * h.COOLDOWN_START_MIN * 60 + 1)
    c.lookup(["a"])
    st = c.status()
    assert st["cooldown_until"] is None and st["strikes"] == 0


def test_hourly_budget_stops_before_the_request(tmp_path):
    clock = Clock()
    http = FakeHttp(clock)
    c = client(tmp_path, clock, http, hour_budget=4)
    c.lookup(["a"])                       # warm + explore + multiline = 3
    with pytest.raises(h.BudgetExhausted) as e:
        c.lookup(["b"])                   # explore = 4th, multiline would be 5th
    assert [k for k, _ in http.calls] == ["warm", "explore", "multiline", "explore"]
    assert e.value.until == pytest.approx(http.calls[0][1] + 3600, abs=1)


def test_stale_cache_is_served_when_google_says_429(tmp_path):
    clock = Clock()
    http = FakeHttp(clock)
    c = client(tmp_path, clock, http)
    c.lookup(["обігрівач"])
    clock.sleep(h.CACHE_TTL_SEC + 60)
    http.script["explore"] = [(429, ""), (429, "")]
    res = c.lookup(["обігрівач"])
    assert res["stale"] is True and res["keywords"][0]["now"] == 40 and "429" not in res["note"]


def test_related_is_fetched_for_the_first_keyword_only(tmp_path):
    # Observed live: the 429 came on the second relatedsearches call — related queries cost the most, so one per lookup.
    clock = Clock()
    http = FakeHttp(clock, keywords=("обігрівач", "теплиця"))
    res = client(tmp_path, clock, http).lookup(["обігрівач", "теплиця"], related=True)
    assert [k for k, _ in http.calls] == ["warm", "explore", "multiline", "related"]
    assert list(res["related"]) == ["обігрівач"]
    assert res["related"]["обігрівач"]["rising"][0][0] == "каталітичний газовий обігрівач"
    assert res["keywords"][1]["no_data"] is True


def test_every_request_is_logged_with_its_status(tmp_path):
    clock = Clock()
    http = FakeHttp(clock, script={"explore": [(429, "")]})
    c = client(tmp_path, clock, http)
    c.lookup(["обігрівач"])
    log = [json.loads(ln) for ln in (tmp_path / "state" / "requests.log").read_text(encoding="utf-8").splitlines()]
    assert [(r["kind"], r["status"]) for r in log] == [
        ("warm", 200), ("explore", 429), ("warm", 200), ("explore", 200), ("multiline", 200)]
    assert c.status()["last_429_at"] == pytest.approx(log[1]["t"])


def test_default_budget_stays_under_what_google_tolerated_live():
    # Observed live: ~20 Trends requests in ~45 min, then 429. Keep well below that.
    assert h.HOUR_BUDGET <= 15 and h.DAY_BUDGET <= 80 and h.MIN_GAP_SEC >= 5


def test_server_error_is_retried_once(tmp_path):
    clock = Clock()
    http = FakeHttp(clock, script={"multiline": [(503, "")]})
    res = client(tmp_path, clock, http).lookup(["обігрівач"])
    assert [k for k, _ in http.calls] == ["warm", "explore", "multiline", "multiline"]
    assert res["keywords"][0]["now"] == 40


def test_cache_written_by_an_older_version_is_not_served(tmp_path):
    clock = Clock()
    http = FakeHttp(clock)
    c = client(tmp_path, clock, http)
    c.lookup(["обігрівач"])
    for f in (tmp_path / "state" / "cache").glob("*.json"):    # v1 entries (single-week «рік тому») had no "v"
        entry = json.loads(f.read_text(encoding="utf-8"))
        entry.pop("v", None)
        f.write_text(json.dumps(entry, ensure_ascii=False), encoding="utf-8")
    n = len(http.calls)
    c.lookup(["обігрівач"])
    assert len(http.calls) > n


def test_render_says_what_the_numbers_are(tmp_path):
    clock = Clock()
    res = client(tmp_path, clock, FakeHttp(clock, keywords=("обігрівач", "теплиця"))).lookup(
        ["обігрівач", "теплиця"], related=True)
    text = h.render(res)
    assert "обігрівач" in text and "теплиця" in text
    assert "0–100" in text and "замало пошуків" in text and "+850%" in text
