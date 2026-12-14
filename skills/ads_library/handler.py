#!/usr/bin/env python3
"""Meta Ad Library (facebook.com/ads/library) → who advertises a product, how long, how many.

WHY A SKILL AND NOT WebFetch

The Ad Library is a JS app: a plain fetch gets the shell page with the title «Ad Library» and no
ads. A real browser renders it fine — anonymously, no login, no key. This handler opens the
search in headless Chrome (skills/agent_browser), reads the rendered text and turns it into numbers
the agent can reason about: total results, ads per advertiser, how long each ad has been running,
how many were launched in the last week, which ones have several versions.

WHAT IT CANNOT DO

  - Only the FIRST batch (~30 ads, top by relevance) is readable: from a datacenter IP Facebook
    stops serving «See more» pages. The total («~120 results») is Facebook's own count and is real;
    the breakdown is over the batch, and the output says so.
  - Reach/impressions/spend are not shown for commercial ads outside the EU — don't promise them.
  - It is not the advertiser's own Ads Manager (that is the meta_ads skill).

    python skills/ads_library/handler.py search "теплиці" [--country UA] [--status active|all]
        [--media all|video|image] [--top 10] [--json]
    python skills/ads_library/handler.py url "<link to an Ad Library search>" [--top 10] [--json]
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

HERE = Path(__file__).resolve().parent
BROWSER = HERE.parent / "agent_browser" / "handler.py"
LIB_BASE = "https://www.facebook.com/ads/library/"
RENDER_WAIT_SEC = 8

# Lines the rendered page uses as chrome around each ad card (English UI — Chrome runs with an en-US locale).
NOISE = {
    "Platforms", "Open Dropdown", "See ad details", "See summary details", "Sponsored",
    "This ad has multiple versions", "Active", "Inactive", "Learn more", "Learn More", "Shop now",
    "Shop Now", "Sign up", "Sign Up", "Send message", "Send Message", "Order now", "Order Now",
    "Book now", "Contact us", "Apply now", "Download", "Get offer", "Subscribe", "Watch more",
    "See details", "Visit Instagram profile", "Like Page", "Call now", "Get quote", "Send WhatsApp message",
}
ID_RE = re.compile(r"^Library ID:\s*(\d+)")
START_RE = re.compile(r"^Started running on ([A-Z][a-z]{2} \d{1,2}, \d{4})(?:\s*-\s*([A-Z][a-z]{2} \d{1,2}, \d{4}))?")
TOTAL_RE = re.compile(r"^~?\s*([\d.,]+)\s*(K|M)?\s+results?$", re.I)
VERSIONS_RE = re.compile(r"^(\d+) ads? use this creative and text", re.I)
DOMAIN_RE = re.compile(r"^(?:HTTPS?://)?([A-Z0-9][A-Z0-9-]*(?:\.[A-Z0-9-]+)+)(?:/\S*)?$")
MEDIA_RE = re.compile(r"^\d+:\d{2} / \d+:\d{2}$")


def _browser():
    spec = importlib.util.spec_from_file_location("agent_browser_handler", BROWSER)
    if spec is None or not BROWSER.exists():
        raise SystemExit("skills/agent_browser is not installed — tell the owner")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def build_url(q: str, country: str, status: str, media: str) -> str:
    return LIB_BASE + "?" + urlencode({
        "active_status": status, "ad_type": "all", "country": country.upper(),
        "media_type": media, "q": q, "search_type": "keyword_unordered",
    })


def normalize_url(url: str) -> str:
    """ru-ru./uk-ua./m.facebook.com → www: the parser reads the English UI."""
    u = urlparse(url)
    if "facebook.com" not in u.netloc or not u.path.startswith("/ads/library"):
        raise SystemExit(f"not an Ad Library link: {url}")
    return LIB_BASE + ("?" + u.query if u.query else "")


def fetch_text(url: str, wait: int) -> str:
    ab = _browser()
    rc, out = ab.run(["open", url, "--json"])
    try:
        if rc != 0:
            raise SystemExit(f"browser could not open the page: {out.strip()[:300]}")
        time.sleep(wait)
        expr = "(() => JSON.stringify({t: document.body ? document.body.innerText : ''}))()"
        rc, out = ab.run(["eval", expr, "--json"])
        if rc != 0:
            raise SystemExit(f"browser could not read the page: {out.strip()[:300]}")
        # agent-browser JSON-encodes the eval return: two loads, never unicode_escape (Cyrillic).
        return json.loads(json.loads(out).get("data", {}).get("result", "{}")).get("t", "")
    finally:
        ab.run(["close"], timeout=60)


def _date(s: str | None) -> date | None:
    if not s:
        return None
    try:
        return datetime.strptime(s, "%b %d, %Y").date()
    except ValueError:
        return None


def parse(text: str, today: date | None = None) -> dict:
    today = today or date.today()
    lines = [ln.strip().replace("​", "") for ln in text.splitlines()]
    lines = [ln for ln in lines if ln]
    total = None
    for ln in lines:
        m = TOTAL_RE.match(ln)
        if m:
            n = float(m.group(1).replace(",", ""))
            n *= {"K": 1000, "M": 1_000_000}.get((m.group(2) or "").upper(), 1)
            total = int(n)
            break
    starts = [i for i, ln in enumerate(lines) if ID_RE.match(ln)]
    ads = []
    for k, i in enumerate(starts):
        end = starts[k + 1] - 1 if k + 1 < len(starts) else len(lines)
        block = lines[i:end]
        ad = {"library_id": ID_RE.match(block[0]).group(1),
              "active": i > 0 and lines[i - 1] != "Inactive",
              "started": None, "ended": None, "days": None, "multiple_versions": False,
              "versions": None, "advertiser": None, "domain": None, "text": ""}
        sponsored = None
        for j, ln in enumerate(block[1:], 1):
            m = START_RE.match(ln)
            if m and ad["started"] is None:
                st, en = _date(m.group(1)), _date(m.group(2))
                ad["started"] = st.isoformat() if st else None
                ad["ended"] = en.isoformat() if en else None
                if st:
                    ad["days"] = ((en or today) - st).days
            elif ln == "This ad has multiple versions":
                ad["multiple_versions"] = True
            elif VERSIONS_RE.match(ln):
                ad["versions"] = int(VERSIONS_RE.match(ln).group(1))
            elif ln == "Sponsored" and sponsored is None:
                sponsored = j
                ad["advertiser"] = block[j - 1] if block[j - 1] not in NOISE else None
        if sponsored is not None:
            body = []
            for ln in block[sponsored + 1:]:
                if MEDIA_RE.match(ln):
                    continue
                d = DOMAIN_RE.match(ln)
                if d and ln.upper() == ln:
                    ad["domain"] = ad["domain"] or d.group(1).lower()
                    continue
                if ln in NOISE or ln == "See more" or ln.startswith("System status"):
                    continue
                body.append(ln)
            ad["text"] = " ".join(body)[:300]
        ads.append(ad)
    return {"total": total, "ads": ads}


def summarize(res: dict, top: int) -> dict:
    ads = res["ads"]
    by_adv: dict[str, list] = defaultdict(list)
    for a in ads:
        by_adv[a["advertiser"] or "?"].append(a)
    advertisers = sorted(
        ({"advertiser": k, "ads": len(v), "longest_days": max((a["days"] or 0) for a in v),
          "newest_days": min((a["days"] if a["days"] is not None else 10**6) for a in v),
          "domains": sorted({a["domain"] for a in v if a["domain"]})} for k, v in by_adv.items()),
        key=lambda r: (-r["ads"], -r["longest_days"]))
    buckets = Counter()
    for a in ads:
        d = a["days"]
        buckets["?" if d is None else "<7" if d < 7 else "7-29" if d < 30 else "30-89" if d < 90 else "90+"] += 1
    return {"total_results": res["total"], "read": len(ads), "advertisers": advertisers,
            "age_days": dict(buckets), "multiple_versions": sum(a["multiple_versions"] for a in ads),
            "ads": sorted(ads, key=lambda a: -(a["days"] or 0))[:top]}


def render(s: dict, url: str) -> str:
    out = [f"Бібліотека реклами Meta — {url}",
           f"Всього за пошуком: {s['total_results'] if s['total_results'] is not None else 'невідомо'} "
           f"реклам (оцінка Facebook). Прочитано: {s['read']} — перша сторінка, топ за релевантністю; "
           "далі Facebook цьому серверу не віддає.", ""]
    if not s["read"]:
        out.append("Реклам на сторінці немає: або за запитом нічого не крутиться, або сторінка не "
                   "відрендерилась — спробуй ще раз один раз, потім інше слово (укр/рос, синонім).")
        return "\n".join(out)
    a = s["age_days"]
    out.append("Скільки крутяться (днів): " + ", ".join(f"{k}: {a[k]}" for k in ("90+", "30-89", "7-29", "<7", "?") if a.get(k)))
    out.append(f"З кількома версіями креативу: {s['multiple_versions']}")
    out.append("")
    out.append("Рекламодавці (реклам у вибірці · найдовша, днів · найновіша, днів · сайт):")
    for r in s["advertisers"][:15]:
        newest = r["newest_days"] if r["newest_days"] < 10**6 else "?"
        out.append(f"- {r['advertiser']}: {r['ads']} · {r['longest_days']} · {newest} · {', '.join(r['domains']) or '—'}")
    out.append("")
    out.append("Найдовші реклами:")
    for ad in s["ads"]:
        out.append(f"- {ad['advertiser'] or '?'} · з {ad['started'] or '?'} ({ad['days'] if ad['days'] is not None else '?'} дн.)"
                   f"{' · кілька версій' if ad['multiple_versions'] else ''} · {ad['domain'] or '—'}\n"
                   f"  {ad['text'][:160]}\n  https://www.facebook.com/ads/library/?id={ad['library_id']}")
    return "\n".join(out)


def main() -> int:
    ap = argparse.ArgumentParser(description="Meta Ad Library search → advertisers, ad age, counts")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("search")
    s.add_argument("q")
    s.add_argument("--country", default="UA")
    s.add_argument("--status", default="active", choices=["active", "all", "inactive"])
    s.add_argument("--media", default="all", choices=["all", "video", "image", "meme", "none"])
    u = sub.add_parser("url")
    u.add_argument("url")
    for p in (s, u):
        p.add_argument("--top", type=int, default=10)
        p.add_argument("--wait", type=int, default=RENDER_WAIT_SEC)
        p.add_argument("--json", action="store_true")
    args = ap.parse_args()
    url = build_url(args.q, args.country, args.status, args.media) if args.cmd == "search" else normalize_url(args.url)
    q = parse_qs(urlparse(url).query)
    text = fetch_text(url, args.wait)
    summary = summarize(parse(text), args.top)
    summary["query"] = {k: v[0] for k, v in q.items()}
    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=1))
    else:
        print(render(summary, url))
    return 0


if __name__ == "__main__":
    sys.exit(main())
