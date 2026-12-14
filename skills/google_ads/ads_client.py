#!/usr/bin/env python3
"""Google Ads — звіти з вашого рекламного кабінету (лише читання).

  ads_client.py status                      підключення, доступні кабінети; друкує STATE=
  ads_client.py accounts                    кабінети, до яких має доступ ваш Google-акаунт
  ads_client.py use <customer_id> [--via <manager_id>]   кабінет за замовчуванням
  ads_client.py spend [--days 7 | --from YYYY-MM-DD --to YYYY-MM-DD] [--by total|day|campaign] [--customer ID]
  ads_client.py campaigns [--customer ID]   кампанії: стан, денний бюджет, стратегія
  ads_client.py query "<GAQL>" [--customer ID]   довільний SELECT (для нестандартних звітів)

Як це влаштовано: доступ до кабінету дає OAuth власника — той самий Google-вхід, що й для
пошти/календаря (gog, скоуп adwords). Прямий API-режим потребує ВАШ developer token
(GOOGLE_ADS_DEVELOPER_TOKEN, Google Ads → Інструменти → Центр API; потрібен менеджерський
акаунт і схвалення Google). Без нього працюють GA4 і таблиця від скрипта Ads (див. SETUP.md).
Скіл лише читає: перегляд кабінетів і GAQL-пошук, змінити кампанію чи бюджет звідси неможливо.

Гроші в Google Ads — у мікро-одиницях валюти кабінету (cost_micros / 1e6).
Без сторонніх пакетів — лише stdlib (+ бінарник gog для OAuth).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    if "utf" not in (getattr(_s, "encoding", "") or "utf-8").lower():
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

AGENT_DIR = Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[2])
DATA_DIR = AGENT_DIR / "data" / "google_ads"
STATE_FILE = DATA_DIR / "state.json"
TOKEN_CACHE = DATA_DIR / "token.json"
TOKEN_URL = "https://oauth2.googleapis.com/token"
TOKENINFO_URL = "https://oauth2.googleapis.com/tokeninfo"
ADWORDS_SCOPE = "https://www.googleapis.com/auth/adwords"
# Newest first. Google ships a new major every ~3 months and retires each after ~a year; the
# first one that answers is remembered in state.json, so a sunset costs one extra probe.
API_VERSIONS = ("v26", "v25", "v24", "v23")


class AdsError(Exception):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


# ── env / state ──────────────────────────────────────────────────────────────

def _env(name: str) -> str:
    val = (os.environ.get(name) or "").strip()
    if val:
        return val
    for env in (AGENT_DIR / ".env", Path.home() / ".claude/channels/telegram/.env"):
        try:
            for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith(name + "="):
                    v = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if v:
                        return v
        except OSError:
            continue
    return ""


def endpoint() -> tuple[str, str]:
    """(base URL, developer-token header value). Needs the user's own developer token."""
    base = _env("GOOGLE_ADS_BASE_URL")
    direct = _env("GOOGLE_ADS_DEVELOPER_TOKEN")
    if direct:
        return (base or "https://googleads.googleapis.com").rstrip("/"), direct
    raise AdsError("STATE=no_dev_token\nУ .env немає GOOGLE_ADS_DEVELOPER_TOKEN. Google Ads API без developer "
                   "token не відповідає. Дані беремо з GA4 (`use-ga4`) або з таблиці від скрипта Ads "
                   "(`script` → `use-sheet`) — див. SETUP.md.", 2)


def _private_write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(st: dict) -> None:
    _private_write(STATE_FILE, json.dumps(st, ensure_ascii=False, indent=2))


# ── the client's OAuth token (through gog) ───────────────────────────────────

def _gog(*args: str, timeout: int = 40) -> str:
    try:
        r = subprocess.run(["gog", *args], capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        raise AdsError("STATE=no_google\nНемає gog — Google не підключено на цьому агенті.", 2) from None
    if r.returncode != 0:
        raise AdsError(f"gog {' '.join(args[:3])}: {(r.stderr or r.stdout).strip()[:300]}")
    return r.stdout


def google_account(explicit: str | None = None) -> str:
    if explicit:
        return explicit
    st = load_state()
    if st.get("account"):
        return st["account"]
    emails = re.findall(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", _gog("auth", "list", "--plain"))
    emails = list(dict.fromkeys(emails))
    if not emails:
        raise AdsError("STATE=no_google\nGoogle-акаунт ще не підключено. Підключення — той самий "
                       "крок, що для пошти й календаря (у ньому вже є Google Ads).", 2)
    if len(emails) > 1:
        raise AdsError("❓ Підключено кілька Google-акаунтів: " + ", ".join(emails)
                       + ". Спитай власника, на якому реклама, і передай --account.", 2)
    return emails[0]


def _find_key(obj, key):
    if isinstance(obj, dict):
        if obj.get(key):
            return obj[key]
        for v in obj.values():
            hit = _find_key(v, key)
            if hit:
                return hit
    return None


def _oauth_client() -> tuple[str, str]:
    for p in (Path.home() / ".config/gogcli/credentials.json",
              Path.home() / ".config/agent-mvp/google-client.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        cid, sec = _find_key(d, "client_id"), _find_key(d, "client_secret")
        if cid and sec:
            return cid, sec
    raise AdsError("❌ Немає OAuth-клієнта Google (gogcli/credentials.json) — підключіть gog за skills/google_calendar/SETUP.md.")


def _post_form(url: str, data: dict) -> dict:
    req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(),
                                 headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode(errors="replace")
        if "invalid_grant" in body:
            raise AdsError("STATE=reconnect\nGoogle відкликав доступ (invalid_grant) — треба підключити "
                           "Google ще раз (той самий крок, що для пошти).", 2) from None
        raise AdsError(f"❌ Google OAuth {e.code}: {body[:300]}") from None


def access_token(account: str) -> str:
    try:
        c = json.loads(TOKEN_CACHE.read_text(encoding="utf-8"))
        if c.get("account") == account and c.get("exp", 0) > time.time() + 120:
            return c["access_token"]
    except (OSError, json.JSONDecodeError):
        pass
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tok-", dir=DATA_DIR)
    os.close(fd)
    try:
        _gog("auth", "tokens", "export", account, "--out", tmp, "--overwrite")
        refresh = _find_key(json.loads(Path(tmp).read_text(encoding="utf-8")), "refresh_token")
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass
    if not refresh:
        raise AdsError("STATE=reconnect\nУ збереженому вході Google немає refresh-токена — підключити Google "
                       "ще раз.", 2)
    cid, sec = _oauth_client()
    tok = _post_form(TOKEN_URL, {"client_id": cid, "client_secret": sec, "refresh_token": refresh,
                                 "grant_type": "refresh_token"})
    at = tok.get("access_token")
    if not at:
        raise AdsError("❌ Google не видав access token.")
    _private_write(TOKEN_CACHE, json.dumps({"account": account, "access_token": at,
                                            "exp": time.time() + int(tok.get("expires_in") or 3000)}))
    return at


def token_has_adwords(at: str) -> bool | None:
    try:
        with urllib.request.urlopen(f"{TOKENINFO_URL}?access_token={urllib.parse.quote(at)}", timeout=20) as r:
            return ADWORDS_SCOPE in str(json.loads(r.read()).get("scope", "")).split()
    except Exception:  # noqa: BLE001
        return None


# ── Google Ads REST ──────────────────────────────────────────────────────────

def _explain(status: int, body: str) -> AdsError:
    b = body or ""
    if "SERVICE_DISABLED" in b or "has not been used in project" in b:
        return AdsError("STATE=api_disabled\nGoogle Ads API вимкнено у вашому GCP-проєкті — увімкніть його в Cloud Console (APIs & Services).", 3)
    if "DEVELOPER_TOKEN" in b:
        m = re.search(r'"(DEVELOPER_TOKEN_[A-Z_]+)"', b)
        return AdsError(f"STATE=dev_token\nGoogle відхиляє developer token ({m.group(1) if m else 'DEVELOPER_TOKEN'}) "
                        "— перевірте його статус у Центрі API Google Ads.", 3)
    if "USER_PERMISSION_DENIED" in b or "CUSTOMER_NOT_ENABLED" in b:
        return AdsError("STATE=no_access\nУ цього Google-акаунта немає доступу до кабінету (або доступ через "
                        "менеджерський акаунт — передай --via <id менеджера>).", 2)
    if status == 401 or "ACCESS_TOKEN_SCOPE_INSUFFICIENT" in b or "insufficient authentication scopes" in b.lower():
        return AdsError("STATE=no_ads_scope\nGoogle підключено без доступу до Google Ads — треба пройти "
                        "підключення Google ще раз (у ньому вже є Ads).", 2)
    if status == 429 or "RESOURCE_EXHAUSTED" in b:
        return AdsError("❌ Ліміт запитів Google Ads на сьогодні вичерпано — спробуй пізніше.", 1)
    m = re.search(r'"message":\s*"([^"]{0,300})', b)
    return AdsError(f"❌ Google Ads {status}: {m.group(1) if m else b[:300]}")


def _call(method: str, path: str, at: str, body: dict | None = None, login_customer: str | None = None):
    base, dev = endpoint()
    headers = {"Authorization": f"Bearer {at}", "developer-token": dev, "Content-Type": "application/json"}
    if login_customer:
        headers["login-customer-id"] = re.sub(r"\D", "", login_customer)
    req = urllib.request.Request(f"{base}/{path}", method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="replace")


def api_version(at: str) -> str:
    st = load_state()
    order = ([st["api_version"]] if st.get("api_version") else []) + [v for v in API_VERSIONS if v != st.get("api_version")]
    last = None
    for v in order:
        status, data = _call("GET", f"{v}/customers:listAccessibleCustomers", at)
        if status == 200:
            if st.get("api_version") != v:
                st["api_version"] = v
                save_state(st)
            return v
        last = (status, data if isinstance(data, str) else json.dumps(data))
        if status != 404:
            raise _explain(*last)
    raise _explain(*last) if last else AdsError("❌ Google Ads не відповідає.")


def list_customers(at: str, ver: str) -> list[str]:
    status, data = _call("GET", f"{ver}/customers:listAccessibleCustomers", at)
    if status != 200:
        raise _explain(status, data if isinstance(data, str) else json.dumps(data))
    return [r.split("/")[-1] for r in data.get("resourceNames", [])]


def search(at: str, ver: str, customer: str, query: str, login_customer: str | None = None) -> list[dict]:
    rows: list[dict] = []
    token = None
    cid = re.sub(r"\D", "", customer)
    for _ in range(50):
        body = {"query": query, **({"pageToken": token} if token else {})}
        status, data = _call("POST", f"{ver}/customers/{cid}/googleAds:search", at, body, login_customer)
        if status != 200:
            raise _explain(status, data if isinstance(data, str) else json.dumps(data))
        rows.extend(data.get("results", []))
        token = data.get("nextPageToken")
        if not token:
            break
    return rows


def _money(micros) -> float:
    return round(int(micros or 0) / 1_000_000, 2)


def _period(a) -> tuple[str, str]:
    if a.frm or a.to:
        frm = a.frm or a.to
        to = a.to or date.today().isoformat()
        for d in (frm, to):
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", d):
                raise AdsError(f"❌ Дата «{d}» — формат YYYY-MM-DD.", 2)
        return frm, to
    to = date.today()
    return (to - timedelta(days=max(1, a.days) - 1)).isoformat(), to.isoformat()


def _session(a) -> tuple[str, str, str, str | None]:
    account = google_account(getattr(a, "account", None))
    at = access_token(account)
    ver = api_version(at)
    st = load_state()
    customer = getattr(a, "customer", None) or st.get("customer")
    via = getattr(a, "via", None) or (st.get("login_customer") if not getattr(a, "customer", None) else None)
    if not customer:
        ids = list_customers(at, ver)
        if len(ids) == 1:
            customer = ids[0]
        else:
            raise AdsError("❓ Кабінетів кілька: " + ", ".join(ids) + ". `accounts` покаже назви; "
                           "обраний із власником — `use <id>`.", 2)
    return at, ver, customer, via


def _customer_info(at, ver, cid, via=None) -> dict:
    try:
        r = search(at, ver, cid, "SELECT customer.id, customer.descriptive_name, customer.currency_code, "
                                 "customer.time_zone, customer.manager, customer.test_account FROM customer", via)
        return (r[0] if r else {}).get("customer", {})
    except AdsError as e:
        return {"id": cid, "error": str(e).splitlines()[-1]}


# ── sources that need NO developer token ──
# The Google Ads API refuses every request without a developer token, whatever the OAuth scope.
# Two sources need nothing but the your own Google sign-in (gog):
#   ga4   — the Google Ads cost GA4 imports once the Ads account is linked to the GA4 property
#           (`gog analytics report`, scope analytics.readonly in the same consent);
#   sheet — a Google Ads script in your Ads account (ads_to_sheet.js) writes campaign×day
#           stats into a Google Sheet; the agent reads it with the sheets scope it already has.
SHEET_TAB = "ads_daily"
SCRIPT_FILE = Path(__file__).resolve().parent / "ads_to_sheet.js"


def _gog_json(*args: str):
    out = _gog(*args, "--json")
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        raise AdsError(f"❌ gog повернув не JSON: {out[:200]}") from None


def _table(data) -> list[dict]:
    """GA4 runReport ({dimensionHeaders, metricHeaders, rows}) or a list of dicts → list of dicts."""
    if isinstance(data, dict) and "rows" in data and ("metricHeaders" in data or "dimensionHeaders" in data):
        names = [h.get("name") for h in data.get("dimensionHeaders", [])] + \
                [h.get("name") for h in data.get("metricHeaders", [])]
        out = []
        for r in data.get("rows") or []:
            vals = [v.get("value") for v in r.get("dimensionValues", [])] + [v.get("value") for v in r.get("metricValues", [])]
            out.append(dict(zip(names, vals)))
        return out
    if isinstance(data, dict):
        for k in ("rows", "data", "results"):
            if isinstance(data.get(k), list):
                return [x for x in data[k] if isinstance(x, dict)]
    return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []


def _sheet_values(data) -> list[list]:
    if isinstance(data, dict):
        for k in ("values", "rows", "data"):
            if isinstance(data.get(k), list):
                return data[k]
    return data if isinstance(data, list) else []


def ga4_properties() -> list[tuple[str, str]]:
    props = []
    data = _gog_json("analytics", "accounts", "--max", "200")
    # gog v0.31 prints `account_summaries`; the raw Admin API says `accountSummaries`
    accs = (data.get("account_summaries") or data.get("accountSummaries")) if isinstance(data, dict) else data
    for acc in accs or []:
        for p in (acc.get("propertySummaries") or []) if isinstance(acc, dict) else []:
            props.append((str(p.get("property", "")).split("/")[-1], f"{acc.get('displayName')} / {p.get('displayName')}"))
    return props


def ga4_rows(prop: str, frm: str, to: str, by: str) -> list[dict]:
    # GA4 rejects advertiserAd* with `date` alone (400 "add sessionCampaignName"), so the report is
    # always campaign×day and _print_spend folds it into days/total. gog returns 100 rows by default —
    # 30 days × 4 campaigns already exceeds that, hence --max.
    raw = _gog_json("analytics", "report", prop, "--from", frm, "--to", to,
                    "--dimensions", "date,sessionGoogleAdsCampaignName",
                    "--metrics", "advertiserAdCost,advertiserAdImpressions,advertiserAdClicks", "--max", "100000")
    rows = []
    for r in _table(raw):
        d = str(r.get("date") or "")
        rows.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 else d,
                     "campaign": r.get("sessionGoogleAdsCampaignName") or "",
                     "cost": float(r.get("advertiserAdCost") or 0), "impr": int(float(r.get("advertiserAdImpressions") or 0)),
                     "clicks": int(float(r.get("advertiserAdClicks") or 0)), "conv": 0.0})
    return rows


def sheet_rows(sheet_id: str, frm: str, to: str) -> tuple[list[dict], str]:
    vals = _sheet_values(_gog_json("sheets", "get", sheet_id, f"{SHEET_TAB}!A:I"))
    if not vals:
        raise AdsError(f"STATE=sheet_empty\nУ таблиці немає аркуша «{SHEET_TAB}» або він порожній — скрипт у "
                       f"кабінеті Google Ads ще не запускався.", 2)
    head = [str(h).strip() for h in vals[0]]
    rows, cur = [], ""
    for v in vals[1:]:
        r = dict(zip(head, v))
        d = str(r.get("date") or "")
        if not (frm <= d <= to):
            continue
        cur = cur or str(r.get("currency") or "")
        rows.append({"date": d, "campaign": r.get("campaign") or "", "cost": float(r.get("cost") or 0),
                     "impr": int(float(r.get("impressions") or 0)), "clicks": int(float(r.get("clicks") or 0)),
                     "conv": float(r.get("conversions") or 0)})
    return rows, cur


def _print_spend(rows: list[dict], by: str, title: str, cur: str) -> None:
    agg: dict[str, dict] = {}
    for r in rows:
        k = (r["campaign"] or "—") if by == "campaign" else (r["date"] if by == "day" else "total")
        a = agg.setdefault(k, {"cost": 0.0, "impr": 0, "clicks": 0, "conv": 0.0})
        for f in a:
            a[f] += r[f]
    t = {f: sum(a[f] for a in agg.values()) for f in ("cost", "impr", "clicks", "conv")}
    c = f" {cur}" if cur else ""
    print(f"{title}: витрачено {t['cost']:,.2f}{c} · покази {t['impr']:,} · кліки {t['clicks']:,}"
          + (f" · CTR {100 * t['clicks'] / t['impr']:.2f}%" if t["impr"] else "")
          + (f" · CPC {t['cost'] / t['clicks']:,.2f}{c}" if t["clicks"] else "")
          + (f" · конверсії {t['conv']:g}" if t["conv"] else ""))
    if by == "total":
        return
    items = sorted(agg.items(), key=lambda kv: -kv[1]["cost"]) if by == "campaign" else sorted(agg.items())
    for k, a in items:
        print(f"• {k}: {a['cost']:,.2f}{c} · покази {a['impr']:,} · кліки {a['clicks']:,}"
              + (f" · CPC {a['cost'] / a['clicks']:,.2f}" if a["clicks"] else "") + (f" · конверсії {a['conv']:g}" if a["conv"] else ""))


def cmd_use_ga4(a) -> int:
    props = ga4_properties()
    if not props:
        raise AdsError("STATE=no_ga4\nУ цього Google-акаунта немає ресурсів GA4 (або Google підключено без "
                       "analytics). Тоді шлях — скрипт у кабінеті Ads (`script`).", 2)
    pid = re.sub(r"\D", "", a.property or "") or (props[0][0] if len(props) == 1 else "")
    if not pid:
        raise AdsError("❓ Ресурсів GA4 кілька — передай id:\n" + "\n".join(f"  • {p} — {n}" for p, n in props), 2)
    to = date.today().isoformat()
    rows = ga4_rows(pid, (date.today() - timedelta(days=29)).isoformat(), to, "day")
    st = load_state()
    st.update({"source": "ga4", "ga4_property": pid})
    save_state(st)
    spent = sum(r["cost"] for r in rows)
    print(f"✅ Джерело: GA4 {pid}. За 30 днів витрати Google Ads у GA4: {spent:,.2f}"
          + ("" if spent else " — НУЛЬ: схоже, Google Ads не звʼязаний з цим ресурсом GA4 (або реклама не "
                              "крутилась). Перевір звʼязок у GA4 → Адміністрування → Звʼязки з Google Ads, "
                              "інакше — скрипт (`script`)."))
    return 0


def cmd_use_sheet(a) -> int:
    m = re.search(r"/d/([a-zA-Z0-9_-]{20,})", a.sheet) or re.fullmatch(r"([a-zA-Z0-9_-]{20,})", a.sheet.strip())
    if not m:
        raise AdsError("❌ Потрібне посилання на Google-таблицю (…/spreadsheets/d/<id>/…).", 2)
    st = load_state()
    st.update({"source": "sheet", "sheet_id": m.group(1)})
    save_state(st)
    print(f"✅ Джерело: таблиця {m.group(1)} (аркуш «{SHEET_TAB}», його пише скрипт у кабінеті Ads).")
    return 0


def cmd_script(a) -> int:
    url = a.sheet or "ВСТАВ_ПОСИЛАННЯ_НА_ТАБЛИЦЮ"
    print(SCRIPT_FILE.read_text(encoding="utf-8").replace("{{SHEET_URL}}", url))
    return 0


# ── commands ─────────────────────────────────────────────────────────────────

def _no_token_source() -> str | None:
    """The source to use when there is no developer token behind the API route."""
    src = load_state().get("source")
    return src if src in ("ga4", "sheet") else None


def _auto_ga4() -> str | None:
    """No source chosen yet: the only GA4 property that already holds Google Ads cost becomes the source."""
    try:
        props = ga4_properties()
        if len(props) != 1:
            return None
        to = date.today()
        rows = ga4_rows(props[0][0], (to - timedelta(days=29)).isoformat(), to.isoformat(), "day")
    except AdsError:
        return None
    if not sum(r["cost"] for r in rows):
        return None
    st = load_state()
    st.update({"source": "ga4", "ga4_property": props[0][0]})
    save_state(st)
    return "ga4"


def cmd_status(a) -> int:
    src = _no_token_source() or _auto_ga4()
    if src:
        st = load_state()
        to = date.today().isoformat()
        frm = (date.today() - timedelta(days=6)).isoformat()
        rows = (ga4_rows(st["ga4_property"], frm, to, "day") if src == "ga4"
                else sheet_rows(st["sheet_id"], frm, to)[0])
        print("STATE=ok")
        print(f"Джерело: {'GA4 ' + st['ga4_property'] if src == 'ga4' else 'таблиця від скрипта Ads'} · за 7 днів "
              f"рядків {len(rows)}, витрачено {sum(r['cost'] for r in rows):,.2f}")
        return 0
    account = google_account(a.account)
    at = access_token(account)
    if token_has_adwords(at) is False:
        raise AdsError("STATE=no_ads_scope\nGoogle-акаунт підключено без доступу до Google Ads — треба "
                       "пройти підключення Google ще раз (у ньому вже є Ads).", 2)
    ver = api_version(at)
    ids = list_customers(at, ver)
    if not ids:
        print("STATE=no_accounts")
        print(f"Google-акаунт {account} не має доступу до жодного кабінету Google Ads. Спитай власника, "
              f"з якого акаунта він заходить у рекламу.")
        return 2
    st = load_state()
    print("STATE=ok")
    print(f"Google-акаунт: {account} · API {ver} · кабінетів: {len(ids)}"
          + (f" · за замовчуванням {st['customer']}" if st.get("customer") else ""))
    return 0


def cmd_accounts(a) -> int:
    account = google_account(a.account)
    at = access_token(account)
    ver = api_version(at)
    for cid in list_customers(at, ver):
        c = _customer_info(at, ver, cid)
        if c.get("error"):
            print(f"• {cid}: {c['error']}")
            continue
        kind = "менеджерський (MCC)" if c.get("manager") else "рекламний"
        print(f"• {cid} — {c.get('descriptiveName') or 'без назви'} · {kind} · {c.get('currencyCode')} · "
              f"{c.get('timeZone')}" + (" · ТЕСТОВИЙ" if c.get("testAccount") else ""))
        if c.get("manager"):
            for r in search(at, ver, cid, "SELECT customer_client.id, customer_client.descriptive_name, "
                                          "customer_client.currency_code, customer_client.manager "
                                          "FROM customer_client WHERE customer_client.level = 1"):
                cc = r.get("customerClient", {})
                print(f"    ↳ {cc.get('id')} — {cc.get('descriptiveName')} · {cc.get('currencyCode')}"
                      f" (use {cc.get('id')} --via {cid})")
    return 0


def cmd_use(a) -> int:
    st = load_state()
    st["customer"] = re.sub(r"\D", "", a.customer_id)
    if a.via:
        st["login_customer"] = re.sub(r"\D", "", a.via)
    else:
        st.pop("login_customer", None)
    if a.account:
        st["account"] = a.account
    save_state(st)
    print(f"✅ Кабінет за замовчуванням: {st['customer']}" + (f" (через {st['login_customer']})" if a.via else ""))
    return 0


def cmd_spend(a) -> int:
    src = _no_token_source()
    if src:
        frm, to = _period(a)
        st = load_state()
        if src == "ga4":
            rows, cur, title = ga4_rows(st["ga4_property"], frm, to, a.by), "", f"Google Ads (з GA4 {st['ga4_property']})"
        else:
            rows, cur = sheet_rows(st["sheet_id"], frm, to)
            title = "Google Ads (таблиця зі скрипта)"
        if a.json:
            print(json.dumps(rows, ensure_ascii=False, indent=1))
            return 0
        _print_spend(rows, a.by, f"{title}, {frm} — {to}", cur)
        return 0
    at, ver, cid, via = _session(a)
    frm, to = _period(a)
    info = _customer_info(at, ver, cid, via)
    cur = info.get("currencyCode") or ""
    where = f"segments.date BETWEEN '{frm}' AND '{to}'"
    m = ("metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions, "
         "metrics.conversions_value")
    if a.by == "campaign":
        q = f"SELECT campaign.id, campaign.name, campaign.status, {m} FROM campaign WHERE {where} AND metrics.impressions > 0"
    elif a.by == "day":
        q = f"SELECT segments.date, {m} FROM customer WHERE {where}"
    else:
        q = f"SELECT {m} FROM customer WHERE {where}"
    rows = search(at, ver, cid, q, via)
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    tot = {"cost": 0.0, "impr": 0, "clicks": 0, "conv": 0.0}
    lines = []
    for r in rows:
        mt = r.get("metrics", {})
        cost, impr, clicks = _money(mt.get("costMicros")), int(mt.get("impressions") or 0), int(mt.get("clicks") or 0)
        conv = float(mt.get("conversions") or 0)
        tot["cost"] += cost; tot["impr"] += impr; tot["clicks"] += clicks; tot["conv"] += conv
        label = (r.get("campaign", {}).get("name") if a.by == "campaign"
                 else r.get("segments", {}).get("date") if a.by == "day" else None)
        if label:
            lines.append((cost, f"• {label}: {cost:,.2f} {cur} · покази {impr:,} · кліки {clicks:,}"
                                + (f" · CPC {cost / clicks:,.2f}" if clicks else "") + (f" · конверсії {conv:g}" if conv else "")))
    name = info.get("descriptiveName") or cid
    print(f"Google Ads «{name}» ({cid}), {frm} — {to}: витрачено {tot['cost']:,.2f} {cur} · покази {tot['impr']:,} · "
          f"кліки {tot['clicks']:,}" + (f" · CTR {100 * tot['clicks'] / tot['impr']:.2f}%" if tot['impr'] else "")
          + (f" · CPC {tot['cost'] / tot['clicks']:,.2f} {cur}" if tot['clicks'] else "")
          + (f" · конверсії {tot['conv']:g}" if tot['conv'] else ""))
    for _, ln in (sorted(lines, key=lambda x: -x[0]) if a.by == "campaign" else lines):
        print(ln)
    return 0


def cmd_campaigns(a) -> int:
    at, ver, cid, via = _session(a)
    rows = search(at, ver, cid, "SELECT campaign.id, campaign.name, campaign.status, "
                                "campaign.advertising_channel_type, campaign.bidding_strategy_type, "
                                "campaign_budget.amount_micros FROM campaign "
                                "WHERE campaign.status != 'REMOVED' ORDER BY campaign.status", via)
    cur = _customer_info(at, ver, cid, via).get("currencyCode") or ""
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    if not rows:
        print("Кампаній немає.")
        return 0
    for r in rows:
        c, b = r.get("campaign", {}), r.get("campaignBudget", {})
        st = {"ENABLED": "активна", "PAUSED": "на паузі"}.get(c.get("status"), c.get("status"))
        print(f"• {c.get('name')} — {st} · {c.get('advertisingChannelType')} · бюджет "
              f"{_money(b.get('amountMicros')):,.2f} {cur}/день · {c.get('biddingStrategyType')}")
    return 0


def cmd_query(a) -> int:
    if not re.match(r"\s*select\b", a.gaql, re.I):
        raise AdsError("❌ Лише SELECT-запити (скіл тільки читає).", 2)
    at, ver, cid, via = _session(a)
    print(json.dumps(search(at, ver, cid, a.gaql, via), ensure_ascii=False, indent=1))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ads_client.py", description="Google Ads — звіти (лише читання)")
    p.add_argument("--account", help="email Google-акаунта, якщо підключено кілька")
    p.add_argument("--json", action="store_true")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    sub.add_parser("accounts")
    s = sub.add_parser("use"); s.add_argument("customer_id"); s.add_argument("--via")
    s = sub.add_parser("use-ga4"); s.add_argument("--property")
    s = sub.add_parser("use-sheet"); s.add_argument("sheet")
    s = sub.add_parser("script"); s.add_argument("--sheet")
    for name in ("spend", "campaigns", "query"):
        s = sub.add_parser(name)
        s.add_argument("--customer"); s.add_argument("--via")
        if name == "spend":
            s.add_argument("--days", type=int, default=7)
            s.add_argument("--from", dest="frm"); s.add_argument("--to")
            s.add_argument("--by", choices=["total", "day", "campaign"], default="campaign")
        if name == "query":
            s.add_argument("gaql")
    a = p.parse_args(argv)
    handler = {"status": cmd_status, "accounts": cmd_accounts, "use": cmd_use, "spend": cmd_spend,
               "campaigns": cmd_campaigns, "query": cmd_query, "use-ga4": cmd_use_ga4,
               "use-sheet": cmd_use_sheet, "script": cmd_script}[a.cmd]
    try:
        return handler(a)
    except AdsError as e:
        print(str(e))
        return e.code


if __name__ == "__main__":
    sys.exit(main())
