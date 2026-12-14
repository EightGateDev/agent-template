#!/usr/bin/env python3
"""fin_tax — Ukrainian tax values with NOTHING hardcoded.

The store holds two fetched numbers — the minimum wage (МЗП) and the subsistence minimum for
able-bodied persons (ПМ), both as of 1 January — plus the multipliers written in the Tax Code.
Every published figure of the year follows from those, exactly, in integer arithmetic:

    864700 * 167  = 144 404 900   (1 444 049 UAH, group 1 income limit)
    864700 * 1167 = 1 009 104 900 (10 091 049 UAH, group 3 income limit)
    864700 * 22%  = 190 234       (1 902,34 UAH, ЄСВ)
    332800 * 10%  = 33 280        (332,80 UAH, group 1 ЄП ceiling)

Two inputs, seven exact matches with the published tables: that is the proof that no rate is
hardcoded here. A rate that is missing is REFUSED, never defaulted — a quietly wrong tax figure
is worse than an absent one, because the client acts on it.

Where the numbers come from, verified from the finance VPS:
  * tax.gov.ua returns HTTP 403 to ANY server-side request from the box, with or without a
    browser User-Agent. A fetcher pointed there fails 100% of the time. It stays a source for
    the AGENT, whose WebSearch runs on Anthropic's side, not from this box.
  * zakon.rada.gov.ua/laws/show/2755-17/print → 200, 9.3 MB of the full Tax Code, but ONLY
    with Accept-Encoding: gzip; without it the server returns an 8.9 KB stub that decodes as
    neither UTF-8 nor CP1251. The URL WITHOUT /print returns navigation chrome and no articles.
  * index.minfin.com.ua/ua/labour/salary/min/ → 200, an ordinary HTML table.

Percentages are stored as basis points (10% = 1000) so nothing is ever a float. Money is always
integer minor units; the single decimal point in this file is a Decimal used to render a
reminder for a human, never to compute one.

Read-only on money: the only outbound requests are GET on the two public sources above. The
writes this module makes are its own tax_rates table in the ledger and reminder tasks in
Vikunja. There is no payment, order or transfer path here — not disabled, absent.

  tax.py rates     [--year YYYY]                    # value + status + fetch date + source
  tax.py set       --year YYYY --key K --value N --source URL
  tax.py refresh   [--year YYYY]                    # fetch the machine-readable sources
  tax.py calc      --group 1|2|3 [--income-minor N] [--months N] [--vat] [--ep-override-minor N]
  tax.py limits    --group 1|2|3 [--used-minor N]   # default: turnover from the ledger
  tax.py deadlines --group 1|2|3 [--seed-vikunja] [--dry-run]

`--json` and `--db PATH` are accepted before or after the subcommand.
"""
from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sqlite3
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta
from decimal import Decimal
from html import unescape
from pathlib import Path

# Every user-facing string here is Ukrainian and JSON is emitted with ensure_ascii=False. On a
# piped stdout Python picks the locale encoding — cp1251 on a Windows dev box — and the first
# «Немає актуальних значень» dies with UnicodeEncodeError instead of printing. No-op where the locale is already utf-8.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):   # pragma: no cover — replaced stream in tests
        pass

DB_ENV = "LEDGER_DB"

MINFIN_URL = "https://index.minfin.com.ua/ua/labour/salary/min/"
PKU_URL = "https://zakon.rada.gov.ua/laws/show/2755-17/print"

# Inputs, in the order the agent should fill them. NOT values — the store has no values of
# its own; these are the keys whose contents are fetched or entered with a source URL.
BASE_KEYS = (
    "mzp_minor",             # minimum wage on 1 January, minor units
    "pm_pracezdatni_minor",  # subsistence minimum for able-bodied persons, minor units
    "limit_g1_mult", "limit_g2_mult", "limit_g3_mult",   # ПКУ 291.4 multipliers of МЗП
    "ep_g1_pct_bp",          # group 1 ЄП ceiling, basis points of ПМ (up to 10%)
    "ep_g2_pct_bp",          # group 2 ЄП ceiling, basis points of МЗП (up to 20%)
    "ep_g3_bp", "ep_g3_vat_bp",   # group 3 ЄП rate, basis points of income (5% / 3% with VAT)
    "esv_pct_bp",            # ЄСВ, basis points of МЗП
    "vz_g12_pct_bp",         # військовий збір for groups 1/2/4, basis points of МЗП
    "vz_g3_bp",              # військовий збір for group 3, basis points of income
)

# Fetched base values go stale fast (they change with the budget law); Tax Code multipliers
# change by legislation and rarely.
_SHORT_TTL_KEYS = {"mzp_minor", "pm_pracezdatni_minor"}
_SHORT_TTL_DAYS = 30
_LONG_TTL_DAYS = 180

# The one client-profile key this module reads. `ledger.py profile set ep_rate_override_minor …`
# is what SKILL.md tells the agent to write once the client names their local council's rate.
EP_OVERRIDE_KEY = "ep_rate_override_minor"


def agent_home() -> Path:
    """$AGENT_DIR, else HOME — mirrors ledgerlib/db.py:ledger_home()."""
    agent_dir = os.environ.get("AGENT_DIR")
    return Path(agent_dir) if agent_dir else Path.home()


def db_path(override: str | None = None) -> Path:
    """--db > $LEDGER_DB > $AGENT_DIR/.config/ledger > ~/.config/ledger.

    All three tiers, in that order. Dropping the AGENT_DIR tier is the documented way to get
    "two ledgers and no error": the systemd sync worker runs as fin_<slug> (passwd HOME
    /home/fin_<slug>) while the agent's HOME is /opt/<slug>, so a Path.home()-only resolution
    puts the tax store in a file the book never opens. ledgerlib/db.py:db_path() pins the same
    order — these two must stay in lockstep.
    """
    if override:
        return Path(override).expanduser()
    env = os.environ.get(DB_ENV)
    if env:
        return Path(env).expanduser()
    return agent_home() / ".config" / "ledger" / "ledger.db"


def connect(db_path_override: str | None = None) -> sqlite3.Connection:
    path = db_path(db_path_override)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    # Same pragmas as ledgerlib/db.py:connect(). This opens the SAME file the hourly sync
    # worker writes to, so a bare connect() would (a) take a plain rollback-journal lock and
    # block the sync, and (b) get "database is locked" instead of waiting, exactly during the
    # hour tick — the one moment a client is most likely to be asking about taxes.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute(
        """CREATE TABLE IF NOT EXISTS tax_rates(
             year INTEGER,
             key TEXT,
             value INTEGER,          -- money -> minor units, % -> basis points. ALWAYS int
             source_url TEXT,
             fetched_at TEXT,
             method TEXT,            -- fetched | manual
             PRIMARY KEY(year, key))"""
    )
    conn.commit()
    return conn


def set_rate(conn: sqlite3.Connection, year: int, key: str, value: int,
             source: str, method: str = "manual", fetched_at: str | None = None) -> None:
    conn.execute(
        "INSERT INTO tax_rates(year, key, value, source_url, fetched_at, method) "
        "VALUES(?,?,?,?,?,?) ON CONFLICT(year, key) DO UPDATE SET "
        "value=excluded.value, source_url=excluded.source_url, "
        "fetched_at=excluded.fetched_at, method=excluded.method",
        (int(year), key, int(value), source, fetched_at or date.today().isoformat(), method))
    conn.commit()


def status_for(key: str, year: int, fetched_at: str | None, today: date) -> str:
    """fresh | stale | missing. Never guesses — a stale value is reported, not silently used."""
    if not fetched_at:
        return "missing"
    fetched = date.fromisoformat(str(fetched_at)[:10])
    if key in _SHORT_TTL_KEYS:
        if fetched < date(int(year), 1, 1):
            return "stale"      # taken before the budget law for that year took effect
        return "fresh" if (today - fetched).days <= _SHORT_TTL_DAYS else "stale"
    return "fresh" if (today - fetched).days <= _LONG_TTL_DAYS else "stale"


def derive(base: dict) -> dict:
    """Published figures from the two fetched numbers and the Tax Code multipliers.

    Integer arithmetic throughout: `// 10000` on basis points, never a float.
    A missing input raises — silently defaulting a tax rate is the failure mode this whole
    module exists to prevent.

    IMPORTANT for groups 1 and 2 these are CEILINGS ("up to 10% / up to 20%"); the actual rate
    is set by the local council and may be LOWER. The client's real rate lives in
    client_profile as `ep_rate_override_minor` and is asked once.
    """
    missing = [k for k in ("mzp_minor", "pm_pracezdatni_minor", "limit_g1_mult",
                           "limit_g2_mult", "limit_g3_mult", "ep_g1_pct_bp",
                           "ep_g2_pct_bp", "esv_pct_bp", "vz_g12_pct_bp") if k not in base]
    if missing:
        raise KeyError(f"derive(): missing inputs {', '.join(missing)}")
    mzp = int(base["mzp_minor"])
    pm = int(base["pm_pracezdatni_minor"])
    return {
        "limit_g1_minor": mzp * int(base["limit_g1_mult"]),
        "limit_g2_minor": mzp * int(base["limit_g2_mult"]),
        "limit_g3_minor": mzp * int(base["limit_g3_mult"]),
        "ep_g1_max_minor": pm * int(base["ep_g1_pct_bp"]) // 10000,
        "ep_g2_max_minor": mzp * int(base["ep_g2_pct_bp"]) // 10000,
        "esv_minor": mzp * int(base["esv_pct_bp"]) // 10000,
        "vz_g12_minor": mzp * int(base["vz_g12_pct_bp"]) // 10000,
    }


def rates(conn: sqlite3.Connection, year: int, today: date | None = None) -> dict:
    """Every key with its value, status, fetch date and source. Derived keys included."""
    today = today or date.today()
    stored = {row["key"]: row for row in
              conn.execute("SELECT * FROM tax_rates WHERE year=?", (int(year),))}
    out: dict[str, dict] = {}
    for key in BASE_KEYS:
        row = stored.get(key)
        out[key] = {
            "value": int(row["value"]) if row else None,
            "status": status_for(key, year, row["fetched_at"] if row else None, today),
            "fetched_at": row["fetched_at"] if row else None,
            "source_url": row["source_url"] if row else None,
            "method": row["method"] if row else None,
        }
    base = {k: v["value"] for k, v in out.items() if v["value"] is not None}
    try:
        derived = derive(base)
    except KeyError:
        return out
    statuses = {entry["status"] for entry in out.values()}
    worst = "missing" if "missing" in statuses else ("stale" if "stale" in statuses else "fresh")
    oldest = min((entry["fetched_at"] for entry in out.values() if entry["fetched_at"]),
                 default=None)
    for key, value in derived.items():
        out[key] = {"value": value, "status": worst, "method": "derived",
                    "fetched_at": oldest, "source_url": f"{PKU_URL} + {MINFIN_URL}"}
    return out


# ──────────────────────────────────────────────────────────── джерела (тільки читання)

def _maybe_gunzip(raw: bytes, content_encoding: str | None) -> bytes:
    return gzip.decompress(raw) if (content_encoding or "").lower() == "gzip" else raw


def _fetch(url: str, timeout: int = 90) -> str:
    """GET with gzip.

    zakon.rada.gov.ua REQUIRES Accept-Encoding: gzip. Without it the server answers with an
    8.9 KB stub that is not valid UTF-8 and not valid CP1251 — it looks like a broken page
    rather than a missing header, which is why this is spelled out here.
    """
    req = urllib.request.Request(url, method="GET")
    req.add_header("Accept-Encoding", "gzip")
    req.add_header("User-Agent", "Mozilla/5.0 (X11; Linux x86_64)")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = _maybe_gunzip(resp.read(), resp.headers.get("Content-Encoding"))
    except urllib.error.HTTPError as exc:
        print(f"{url} -> HTTP {exc.code}. tax.gov.ua завжди віддає 403 серверним запитам — "
              f"якщо це він, значення шукає агент через WebSearch і записує "
              f"`tax.py set --source <url>`.", file=sys.stderr)
        raise SystemExit(2)
    except urllib.error.URLError as exc:
        print(f"{url} -> немає звʼязку ({exc.reason}). Значення не вигадуємо: або повтори "
              f"пізніше, або знайди його через WebSearch і запиши "
              f"`tax.py set --source <url>`.", file=sys.stderr)
        raise SystemExit(2)
    return raw.decode("utf-8", errors="replace")


def _text(html: str) -> str:
    """Tags out, entities decoded, whitespace collapsed — in that order.

    unescape() is not cosmetic: minfin serves the literal string `&nbsp;` between «з» and the
    date, so a tags-only strip leaves `з &nbsp;01.01.2026` and every date pattern misses. Tags
    go first because unescaping first would turn `&lt;b&gt;` into a tag the stripper then eats.
    """
    return re.sub(r"\s+", " ", unescape(re.sub(r"<[^>]+>", " ", html)))


# A minimum wage outside this band is a parse accident, not a law. The band exists only to
# REFUSE — it can never turn into a value — and it catches both failure modes seen on
# minfin: gluing the next column onto the number (8647 647 -> 8 647 647 UAH) and truncating a
# space-separated one (10 000 -> 10 UAH).
_MZP_SANE_MINOR = (100_000, 100_000_000)     # 1 000 … 1 000 000 UAH per month


def _parse_mzp(html: str, year: int) -> int:
    """index.minfin.com.ua table row 'з 01.01.2026 8647 647 8.1%' -> 864700 minor units.

    Two shapes live on that page and both must hit: the current period is open
    ('з 01.01.2026 8647 …') while every closed one carries its end date
    ('з 01.01.2025 по 31.12.2025 8000 …'), which is why the range is skipped, not required.

    The capture is ONE digit run, deliberately. The row continues with the year-on-year change
    and the percentage, so the `[\\d ]*` of a looser pattern swallows the neighbouring columns
    and silently reports a minimum wage a thousand times too high.

    A year with two rows (2024 rose from 7100 to 8000 on 1 April) resolves to the FIRST match,
    which is the 01.01 one — and «на 1 січня» is exactly what ПКУ 291.4 asks for.
    """
    pattern = rf"з\s*01\.01\.{int(year)}(?:\s*по\s*\d{{2}}\.\d{{2}}\.\d{{4}})?\s+(\d+)"
    match = re.search(pattern, _text(html))
    if not match:
        raise ValueError(f"мінімальної зарплати на 01.01.{year} немає в таблиці Мінфіну")
    minor = int(match.group(1)) * 100
    low, high = _MZP_SANE_MINOR
    if not low <= minor <= high:
        raise ValueError(
            f"з таблиці Мінфіну вийшло {minor} копійок мінімалки на 01.01.{year} — це поза "
            f"межами правдоподібного, тобто розмітка змінилась. Значення НЕ зберігаю: "
            f"знайди його сам і запиши `tax.py set --key mzp_minor --source <url>`")
    return minor


def _parse_pku_limits(text: str) -> dict:
    """ПКУ 291.4 -> {'limit_gN_mult': int}. Anchored per group, not by order of appearance."""
    flat = _text(text)
    out = {}
    for idx, anchor in enumerate(("перша група", "друга група", "третя група"), start=1):
        position = flat.find(anchor)
        if position < 0:
            raise ValueError(f"у тексті ПКУ немає фрагмента «{anchor}»")
        match = re.search(r"не перевищує (\d+) розмір", flat[position:position + 1200])
        if not match:
            raise ValueError(f"множник для «{anchor}» не знайдено")
        out[f"limit_g{idx}_mult"] = int(match.group(1))
    return out


def refresh(conn: sqlite3.Connection, year: int) -> dict:
    """Fetch what is machine-readable; report what the AGENT still has to look up.

    Percentage rates are deliberately NOT scraped: they sit inside prose that changes shape
    between revisions, and a wrong tax rate is worse than an absent one. The agent finds them
    with WebSearch and writes them back with an explicit --source.
    """
    fetched: dict[str, int] = {}
    fetched["mzp_minor"] = _parse_mzp(_fetch(MINFIN_URL), year)
    set_rate(conn, year, "mzp_minor", fetched["mzp_minor"], MINFIN_URL, method="fetched")
    for key, value in _parse_pku_limits(_fetch(PKU_URL)).items():
        fetched[key] = value
        set_rate(conn, year, key, value, PKU_URL, method="fetched")

    report = rates(conn, year)
    still_missing = [k for k in BASE_KEYS if report[k]["status"] == "missing"]
    return {"fetched": fetched, "missing": still_missing,
            "next_commands": [
                f'python skills/fin_tax/tax.py set --year {year} --key {k} '
                f'--value <значення> --source "<url>"' for k in still_missing]}


# ──────────────────────────────────────────────────────────── розрахунок і ліміти

def calc(base: dict, group: int, income_minor: int = 0, months: int = 3,
         vat: bool = False, ep_override_minor: int | None = None) -> dict:
    """ЄП + ВЗ + ЄСВ for one period. Integer arithmetic, no rounding surprises.

    Groups 1/2 pay a flat monthly amount capped by law ("up to 10% / up to 20%"), so what the
    derivation gives is a CEILING; the real rate is set by the local council and is passed in
    as ep_override_minor once the client has told us theirs.
    Group 3 pays a percentage of income: 5%, or 3% for a VAT payer.
    """
    derived = derive(base)
    esv_minor = derived["esv_minor"] * int(months)
    if group in (1, 2):
        ceiling = derived["ep_g1_max_minor"] if group == 1 else derived["ep_g2_max_minor"]
        monthly = ceiling if ep_override_minor is None else int(ep_override_minor)
        return {
            "group": group, "months": months,
            "ep_minor": monthly * int(months),
            "ep_is_ceiling": ep_override_minor is None,
            "vz_minor": derived["vz_g12_minor"] * int(months),
            "esv_minor": esv_minor,
            "total_minor": monthly * int(months) + derived["vz_g12_minor"] * int(months) + esv_minor,
        }
    if group != 3:
        raise ValueError(f"calc(): непідтримувана група {group!r} (1, 2 або 3)")
    ep_bp = int(base["ep_g3_vat_bp"]) if vat else int(base["ep_g3_bp"])
    ep_minor = int(income_minor) * ep_bp // 10000
    vz_minor = int(income_minor) * int(base["vz_g3_bp"]) // 10000
    return {"group": 3, "months": months, "income_minor": int(income_minor), "vat": vat,
            "ep_minor": ep_minor, "ep_is_ceiling": False, "vz_minor": vz_minor,
            "esv_minor": esv_minor, "total_minor": ep_minor + vz_minor + esv_minor}


_LEDGER_CLI = Path(__file__).resolve().parent.parent / "ledger" / "ledger.py"


def limits(limit_minor: int, used_minor: int, months_elapsed: int) -> dict:
    """How close the client is to the group's annual income limit, and when they hit it.

    Thresholds: ok < 70%, watch 70-79.99%, warn >= 80%, critical >= 95%.
    A run rate that projects a breach before December escalates to `warn` on its own — telling
    a client in December is useless. It does NOT escalate to `critical`: only money actually
    booked does that, otherwise one busy quarter would cry wolf all year.

    The projection month is an integer ceiling (`-(-a // b)`), not `math.ceil(a / b)`: the
    inputs are kopiykas and a float division of two nine-digit sums is exactly the place a
    boundary month would silently move.
    """
    used_pct = round(used_minor * 100 / limit_minor, 2) if limit_minor else 0.0
    monthly = used_minor // months_elapsed if months_elapsed else 0
    run_rate = used_minor * 12 // months_elapsed if months_elapsed else 0
    breach_month = -(-int(limit_minor) // monthly) if monthly else None
    if breach_month is not None and breach_month > 12:
        breach_month = None

    if used_pct >= 95:
        status = "critical"
    elif used_pct >= 80 or breach_month is not None:
        status = "warn"
    elif used_pct >= 70:
        status = "watch"
    else:
        status = "ok"
    return {"limit_minor": limit_minor, "used_minor": used_minor, "used_pct": used_pct,
            "months_elapsed": months_elapsed, "run_rate_annual_minor": run_rate,
            "projected_breach_month": breach_month, "status": status}


def _turnover_from_ledger(year: int, scope: str = "fop") -> int:
    """FOP turnover for the year, in minor units. ONLY place that touches the ledger's JSON shape.

    The exclusions live in the book, not here: q_turnover() already drops internal transfers
    and refunds. A client with two accounts would otherwise show a doubled turnover and a fake
    limit alarm.

    Envelope contract (ledgerlib/render.py): one JSON object, exit 0 on ok and exit **3** on
    an error — with a valid envelope still printed. Reading only exit 0 would throw away
    error.message, which is the one thing worth relaying to the client.
    """
    proc = subprocess.run(
        [sys.executable, str(_LEDGER_CLI), "turnover", "--year", str(year),
         "--scope", scope, "--json"], capture_output=True, text=True,
        encoding="utf-8", timeout=120)
    if proc.returncode not in (0, 3) or not proc.stdout.strip():
        print(f"ledger turnover → exit {proc.returncode}: "
              f"{(proc.stderr or proc.stdout).strip()[:400]}", file=sys.stderr)
        raise SystemExit(2)
    env = json.loads(proc.stdout)
    if not env.get("ok"):
        err = env.get("error") or {}
        print(f"{err.get('code', 'LEDGER_ERROR')}: {err.get('message', env)}", file=sys.stderr)
        raise SystemExit(3)
    data = env.get("data") or {}
    if not isinstance(data.get("gross_in_minor"), int):
        print(f"turnover: у `data` немає цілого `gross_in_minor` — {sorted(data)}. "
              f"Онови _turnover_from_ledger() — це єдина точка контакту зі схемою ledger.",
              file=sys.stderr)
        raise SystemExit(2)
    return data["gross_in_minor"]


def _profile_int(conn: sqlite3.Connection, key: str) -> int | None:
    """One client_profile value as an int, or None.

    SKILL.md tells the agent to store the local council's real ЄП rate with
    `ledger.py profile set ep_rate_override_minor …`; without this read that instruction would
    be a dead letter and every group 1/2 answer would quote the legal ceiling instead of what
    the client actually pays. The table belongs to the book, so a store that has never been
    init'ed simply has no answer — that is not an error here.
    """
    try:
        row = conn.execute("SELECT value FROM client_profile WHERE key=?", (key,)).fetchone()
    except sqlite3.OperationalError:
        return None            # book not initialised yet — no profile to read
    if not row or row["value"] in (None, ""):
        return None
    try:
        return int(str(row["value"]).strip())
    except ValueError:
        print(f"client_profile.{key} = {row['value']!r} — не ціле число копійок, ігнорую",
              file=sys.stderr)
        return None


# ──────────────────────────────────────────────────────────── строки й нагадування

_QUARTER_END = {1: (3, 31), 2: (6, 30), 3: (9, 30), 4: (12, 31)}
_ROMAN = {1: "I", 2: "II", 3: "III", 4: "IV"}
SEED_PREFIX = "[ПОДАТКИ"
REMIND_BUSINESS_DAYS = 3


def _shift_to_business(day: date) -> date:
    """Weekend -> the next weekday. No holiday calendar on purpose.

    Public-holiday shifting in this domain is genuinely contested (57.1 ПКУ moves a PAYMENT to
    the operating day AFTER the weekend, ЄСВ has its own rule, and practitioners often advise
    paying BEFORE it). The module does not adjudicate: it reminds three business days early
    and prints the statutory date, the rule and the source.
    """
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return day


def _minus_business_days(day: date, count: int) -> date:
    while count > 0:
        day -= timedelta(days=1)
        if day.weekday() < 5:
            count -= 1
    return day


def _deadline_row(kind: str, group: int, period: str, title: str, rule: str,
                  statutory: date) -> dict:
    business = _shift_to_business(statutory)
    return {
        "kind": kind, "group": group, "period": period, "title": title, "rule": rule,
        "statutory": statutory.isoformat(), "business": business.isoformat(),
        "remind_at": _minus_business_days(business, REMIND_BUSINESS_DAYS).isoformat(),
        "recurrence": None,
    }


def deadlines(year: int, group: int) -> list[dict]:
    """Every tax obligation of the year for one group, with a reminder date for each."""
    rows: list[dict] = []
    for quarter, (month, day) in _QUARTER_END.items():
        quarter_end = date(year, month, day)
        period = f"{year}-Q{quarter}"
        esv_month, esv_year = (quarter_end.month + 1, year)
        if esv_month > 12:
            esv_month, esv_year = 1, year + 1
        rows.append(_deadline_row(
            "esv", group, period,
            f"ЄСВ за {_ROMAN[quarter]} квартал {year}",
            "до 20-го числа місяця, наступного за кварталом",
            date(esv_year, esv_month, 20)))
        if group == 3:
            declaration = quarter_end + timedelta(days=40)
            rows.append(_deadline_row(
                "declaration_ep", group, period,
                f"Декларація ЄП за {_ROMAN[quarter]} квартал {year}",
                "40 календарних днів після кінця кварталу", declaration))
            rows.append(_deadline_row(
                "payment_ep_vz", group, period,
                f"Сплата ЄП + ВЗ за {_ROMAN[quarter]} квартал {year}",
                "10 календарних днів після граничного строку декларації "
                "(= 50 к.д. після кварталу)", declaration + timedelta(days=10)))
    if group in (1, 2):
        rows.append({
            "kind": "ep_vz_monthly", "group": group, "period": f"{year}-monthly",
            "title": f"ЄП + ВЗ щомісяця авансом, до 20-го ({year})",
            "rule": "щомісяця, до 20-го числа поточного місяця (авансом)",
            "statutory": None, "business": None, "remind_at": None,
            "recurrence": "rep:day-17",
        })
        rows.append(_deadline_row(
            "declaration_ep_annual", group, str(year - 1),
            f"Річна декларація ЄП за {year - 1}",
            "60 календарних днів після закінчення року",
            date(year - 1, 12, 31) + timedelta(days=60)))
    return rows


def seed_title(row: dict) -> str:
    """Deterministic title. The prefix is what makes reseeding idempotent."""
    return f"{SEED_PREFIX} {row['period']}] {row['title']}"


def _already_seeded(existing_titles, title: str) -> bool:
    return title in set(existing_titles or ())


def _uah(amount_minor: int) -> str:
    """Minor units -> '5 707.02'. Decimal, not `/ 100`.

    The rule is not cosmetic: `amount_minor / 100` turns money into a binary float on the way
    to the client's eyes, and the one place this module shows a figure a client will pay is
    exactly where a lost kopiyka is expensive.
    """
    return f"{Decimal(int(amount_minor)).scaleb(-2):,.2f}".replace(",", " ")


def seed_description(row: dict, amount_minor: int | None, report: dict) -> str:
    """Everything needed to audit the reminder: amount, rule, statutory date, source, fetch date.

    A reminder that just says "pay ЄСВ" is worth nothing when the client asks "how much, and
    says who?". Sources and the fetch date go into the task body so the answer survives a
    context compaction.
    """
    lines = []
    if amount_minor is not None:
        lines.append(f"Сума: {_uah(amount_minor)} грн")
    lines.append(f"Правило: {row['rule']}")
    if row["statutory"]:
        lines.append(f"Юридична дата: {row['statutory']}")
        if row["business"] != row["statutory"]:
            lines.append(f"Перший робочий день: {row['business']}")
    fetched = report.get("mzp_minor", {}).get("fetched_at")
    if fetched:
        lines.append(f"Значення актуальні на: {fetched}")
    sources = sorted({entry.get("source_url") for entry in report.values()
                      if entry.get("source_url")})
    lines.extend(f"Джерело: {url}" for url in sources)
    lines.append("Перевір актуальність перед сплатою: "
                 "python skills/fin_tax/tax.py rates --year " + str(date.today().year))
    return "\n".join(lines)


def reminder_amount(base: dict, row: dict, group: int,
                    ep_override_minor: int | None = None) -> int | None:
    """The sum a reminder is allowed to state — or None when it is not knowable yet.

    Only amounts that do NOT depend on the period's income qualify. A group-3 ЄП figure needs
    turnover that does not exist when the calendar is seeded, and a zero printed there would be
    a fabricated number in a task the client acts on.

    ЄСВ is quarterly and has its own task, so the monthly ЄП+ВЗ reminder states ЄП + ВЗ only:
    folding a third of the quarterly ЄСВ into it would hand the client a figure ~634 UAH too
    high every month.
    """
    if row["kind"] == "esv":
        return calc(base, group, months=3)["esv_minor"]
    if row["kind"] == "ep_vz_monthly":
        month = calc(base, group, months=1, ep_override_minor=ep_override_minor)
        return month["ep_minor"] + month["vz_minor"]
    return None


def vikunja_payload(row: dict) -> dict:
    """Task body for PUT /api/v1/projects/{id}/tasks.

    Discrete for quarterly/annual (repeat_after 0) because reminder_worker.parse_rep_label has
    no quarterly pattern and the legacy +repeat_after path drifts 90/91/92 days. Monthly gets
    repeat_after > 0 only so the worker treats the task as recurring — the `rep:day-17` LABEL
    is what actually advances it.
    """
    due = row["remind_at"] or date.today().isoformat()
    payload = {"title": seed_title(row), "due_date": f"{due}T09:00:00Z",
               "repeat_after": 0, "repeat_mode": 0}
    if row["recurrence"]:
        payload["repeat_after"] = 2592000      # 30 days; the label drives the real cadence
    return payload


def _vikunja_env() -> dict:
    """Same .env convention as skills/vikunja/reminder_worker.load_env()."""
    env = dict(os.environ)
    agent_dir = Path(os.environ.get("AGENT_DIR", Path.home()))
    env_file = agent_dir / ".env"
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if "=" in line and not line.startswith("#"):
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip().strip("\"'")
    return env


def _vikunja(env: dict, method: str, path: str, body=None, soft: bool = False):
    """One Vikunja call. `soft` returns None on failure instead of stopping the seed.

    Hard by default: a 401 on the task list must not be mistaken for "the project is empty",
    which is how a reseed would end up duplicating every reminder. Soft is for the label
    attach only — the task is already created by then, and losing the `rep:` label degrades
    the reminder to a one-off instead of losing it.
    """
    base = env.get("VIKUNJA_URL", "").rstrip("/")
    token = env.get("VIKUNJA_API_TOKEN") or env.get("VIKUNJA_TOKEN", "")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"{base}/api/v1{path}", data=data, method=method,
                                 headers={"Authorization": f"Bearer {token}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read() or "null")
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError) as exc:
        detail = getattr(exc, "code", None) or getattr(exc, "reason", exc)
        print(f"Vikunja {method} {path} → {detail}", file=sys.stderr)
        if soft:
            return None
        raise SystemExit(2)


def _existing_titles(env: dict, project_id: str) -> list[str]:
    """Every task title in the project, ALL pages.

    Vikunja paginates at 50 by default. A single unpaged GET makes idempotency a lie the
    moment the client's project holds more than 50 tasks — reseeding would then create a
    second copy of every tax reminder, which is the one failure this whole design forbids.
    """
    titles: list[str] = []
    for page in range(1, 41):          # 40 pages * 50 = 2000 tasks; enough, and bounded
        batch = _vikunja(env, "GET", f"/projects/{project_id}/tasks?page={page}") or []
        if not batch:
            break
        titles.extend(task.get("title") for task in batch)
    return titles


def _label_id(env: dict, title: str) -> int | None:
    """Existing `rep:` label, else a new one. Vikunja happily creates duplicate titles.

    Seeding a new year would otherwise leave the client with one more identical `rep:day-17`
    label every January — harmless to the worker, ugly in their label list.
    """
    for label in _vikunja(env, "GET", f"/labels?s={urllib.parse.quote(title)}",
                          soft=True) or []:
        if (label.get("title") or "") == title and label.get("id"):
            return label["id"]
    created = _vikunja(env, "PUT", "/labels", {"title": title}, soft=True) or {}
    return created.get("id")


def seed_vikunja(env: dict, rows: list[dict], descriptions: dict[str, str],
                 dry_run: bool = True) -> dict:
    """Create the missing tax tasks. Idempotent: existing titles are skipped, never duplicated."""
    project_id = env.get("VIKUNJA_PROJECT_ID")
    if not project_id:
        print("VIKUNJA_PROJECT_ID немає в .env — Vikunja не налаштована для цього агента",
              file=sys.stderr)
        raise SystemExit(2)
    if not (env.get("VIKUNJA_API_TOKEN") or env.get("VIKUNJA_TOKEN")):
        print("VIKUNJA_API_TOKEN немає в .env — без токена посів мовчки отримав би 401",
              file=sys.stderr)
        raise SystemExit(2)
    existing = _existing_titles(env, project_id)
    created, skipped, warnings = [], [], []
    for row in rows:
        payload = vikunja_payload(row)
        if _already_seeded(existing, payload["title"]):
            skipped.append(payload["title"])
            continue
        payload["description"] = descriptions.get(payload["title"], "")
        if dry_run:
            created.append(payload["title"])
            continue
        task = _vikunja(env, "PUT", f"/projects/{project_id}/tasks", payload) or {}
        if row["recurrence"] and task.get("id"):
            label_id = _label_id(env, row["recurrence"])
            attached = None
            if label_id:
                attached = _vikunja(env, "PUT", f"/tasks/{task['id']}/labels",
                                    {"label_id": label_id}, soft=True)
            if attached is None:
                warnings.append(f"{payload['title']}: мітку {row['recurrence']} не почепив — "
                                f"задача разова, повтори доведеться ставити вручну")
        created.append(payload["title"])
    return {"created": created, "skipped": skipped, "dry_run": dry_run,
            "warnings": warnings}


# ──────────────────────────────────────────────────────────── CLI

def _globals_parent() -> argparse.ArgumentParser:
    """--json / --db, accepted AFTER the subcommand too.

    argparse gives a subparser everything that follows the command name, so a root-only
    `--json` makes `tax.py rates --year 2026 --json` exit 2 — and that is the order SKILL.md
    and the usage examples use. SUPPRESS is what keeps the root value when the
    flag is not repeated: a real default here would overwrite `tax.py --db X rates` with None.
    """
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="одним рядком, без відступів")
    parent.add_argument("--db", default=argparse.SUPPRESS,
                        help="шлях до книги (типово $LEDGER_DB)")
    return parent


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Ukrainian tax values — nothing hardcoded")
    # Declared on the root separately, with REAL defaults. Sharing the SUPPRESS parent's
    # Action objects with the root would let a root-level default rewrite them in place and
    # silently disable --db everywhere (the ledger CLI hit exactly this).
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--db")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add(name: str, **kwargs) -> argparse.ArgumentParser:
        return sub.add_parser(name, parents=[_globals_parent()], **kwargs)

    p_rates = add("rates", help="every value with status / date / source")
    p_rates.add_argument("--year", type=int, default=date.today().year)

    p_set = add("set", help="store a value the agent found itself")
    p_set.add_argument("--year", type=int, required=True)
    p_set.add_argument("--key", required=True, choices=list(BASE_KEYS))
    p_set.add_argument("--value", type=int, required=True)
    p_set.add_argument("--source", required=True)

    p_refresh = add("refresh", help="fetch the machine-readable sources")
    p_refresh.add_argument("--year", type=int, default=date.today().year)

    p_calc = add("calc", help="ЄП + ВЗ + ЄСВ for a period")
    p_calc.add_argument("--year", type=int, default=date.today().year)
    p_calc.add_argument("--group", type=int, required=True, choices=[1, 2, 3])
    p_calc.add_argument("--income-minor", type=int, default=0)
    p_calc.add_argument("--months", type=int, default=3)
    p_calc.add_argument("--vat", action="store_true")
    p_calc.add_argument("--ep-override-minor", type=int)

    p_limits = add("limits", help="distance to the group's annual income limit")
    p_limits.add_argument("--year", type=int, default=date.today().year)
    p_limits.add_argument("--group", type=int, required=True, choices=[1, 2, 3])
    p_limits.add_argument("--used-minor", type=int, help="default: ledger turnover")

    p_dl = add("deadlines", help="tax calendar for the year, optionally seeded")
    p_dl.add_argument("--year", type=int, default=date.today().year)
    p_dl.add_argument("--group", type=int, required=True, choices=[1, 2, 3])
    p_dl.add_argument("--seed-vikunja", action="store_true")
    p_dl.add_argument("--dry-run", action="store_true", default=False)
    return parser


def _require_rates(conn: sqlite3.Connection, year: int) -> dict:
    """The report, or exit 3 with the exact commands that fix it.

    §6.3 in executable form: refuse rather than quietly default a tax rate. Nothing is printed
    to stdout on this path — a number the client could copy must never come out of a store
    that does not have one.
    """
    report = rates(conn, year)
    missing = [k for k in BASE_KEYS if report[k]["status"] == "missing"]
    if missing:
        print("Немає актуальних значень: " + ", ".join(missing), file=sys.stderr)
        print(f"  python skills/fin_tax/tax.py refresh --year {year}", file=sys.stderr)
        for key in missing:
            print(f'  python skills/fin_tax/tax.py set --year {year} --key {key} '
                  f'--value <значення> --source "<url>"', file=sys.stderr)
        raise SystemExit(3)
    return report


def main() -> None:
    args = _build_parser().parse_args()
    conn = connect(args.db)

    if args.cmd == "rates":
        result = rates(conn, args.year)
    elif args.cmd == "set":
        set_rate(conn, args.year, args.key, args.value, args.source)
        result = {"set": args.key, "value": args.value, "source": args.source}
    elif args.cmd in ("calc", "limits"):
        report = _require_rates(conn, args.year)
        base = {k: report[k]["value"] for k in BASE_KEYS}
        if args.cmd == "calc":
            override = args.ep_override_minor
            from_profile = False
            if override is None and args.group in (1, 2):
                override = _profile_int(conn, EP_OVERRIDE_KEY)
                from_profile = override is not None
            result = calc(base, args.group, args.income_minor, args.months,
                          args.vat, override)
            if from_profile:
                result["ep_override_from_profile"] = True
        else:
            used = args.used_minor if args.used_minor is not None else _turnover_from_ledger(args.year)
            months_elapsed = 12 if args.year != date.today().year else date.today().month
            limit_key = f"limit_g{args.group}_minor"
            result = limits(report[limit_key]["value"], used, months_elapsed)
            result["group"] = args.group
        result["fetched_at"] = report["mzp_minor"]["fetched_at"]
        result["sources"] = sorted({report[k]["source_url"] for k in BASE_KEYS
                                    if report[k]["source_url"]})
    elif args.cmd == "deadlines":
        rows = deadlines(args.year, args.group)
        report = rates(conn, args.year)
        have_rates = all(report[k]["status"] != "missing" for k in BASE_KEYS)
        base = {k: report[k]["value"] for k in BASE_KEYS} if have_rates else None
        override = _profile_int(conn, EP_OVERRIDE_KEY) if have_rates else None
        descriptions = {}
        for row in rows:
            amount = reminder_amount(base, row, args.group, override) if have_rates else None
            descriptions[seed_title(row)] = seed_description(row, amount, report)
        result = {"deadlines": rows}
        if args.seed_vikunja:
            result["seed"] = seed_vikunja(_vikunja_env(), rows, descriptions, args.dry_run)
    else:
        result = refresh(conn, args.year)

    print(json.dumps(result, ensure_ascii=False, default=str,
                     indent=None if args.json else 2))


if __name__ == "__main__":
    main()
