"""Building blocks every profile shares.

Header matching folds Cyrillic/Latin homoglyphs through the ledger's own norm_text, so
"Дата i час операції" with a LATIN i (which is what monobank actually exports) matches
the Cyrillic spelling. The same folding feeds the dedup key, so header logic and dedup
can never disagree about what two strings mean.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from ledgerlib.dedup import norm_text
from ledgerlib.errors import LedgerError

_DATE_RE = re.compile(
    r"^\s*(?:(\d{4})-(\d{1,2})-(\d{1,2})|(\d{1,2})[./](\d{1,2})[./](\d{4}))"
    r"(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?\s*$")


@dataclass
class ParseResult:
    rows: list[dict] = field(default_factory=list)
    detected: dict = field(default_factory=dict)
    period: dict = field(default_factory=dict)
    checksum: dict = field(default_factory=dict)
    account_hint: dict = field(default_factory=dict)
    errors: list[str] = field(default_factory=list)


class Profile:
    """A statement format. `sniff` scores 0..100; `parse` produces ledger-shaped rows."""

    name = "base"
    source = "generic_table"
    source_family = "import"
    engines: tuple[str, ...] = ()

    def sniff(self, p) -> int:                      # pragma: no cover - interface
        raise NotImplementedError

    def parse(self, p, tz: str = "UTC") -> ParseResult:   # pragma: no cover - interface
        raise NotImplementedError


def norm_header(cell) -> str:
    return norm_text(str(cell or ""))


def header_score(cells: list, tokens: dict[str, list[str]]) -> tuple[int, dict[str, int]]:
    """How many expected fields this row's cells cover, plus the column map."""
    normed = [norm_header(c) for c in cells]
    cols: dict[str, int] = {}
    for field_name, variants in tokens.items():
        taken = set(cols.values())
        for i, cell in enumerate(normed):
            if not cell or i in taken:
                continue
            if any(norm_text(v) and norm_text(v) in cell for v in variants):
                cols[field_name] = i
                break
    return len(cols), cols


def find_header_row(rows: list[list], tokens: dict[str, list[str]],
                    max_scan: int = 30) -> tuple[int, dict[str, int]]:
    """Index of the best header row and its column map, or (-1, {}).

    Bank exports put an account/period/title block above the table, so row 0 is almost
    never the header — scanning is not an optimisation, it is the normal case.
    """
    best_idx, best_n, best_cols = -1, 0, {}
    for i, row in enumerate(rows[:max_scan]):
        n, cols = header_score(row, tokens)
        if n > best_n:
            best_idx, best_n, best_cols = i, n, cols
    # Demand at least half the expected fields — one accidental word is not a header.
    if best_n * 2 < len(tokens):
        return -1, {}
    return best_idx, best_cols


def iso_date(raw) -> str | None:
    """'01.03.2026 14:05' → '2026-03-01'. Anything that is not a date → None."""
    m = _DATE_RE.match(str(raw or ""))
    if not m:
        return None
    if m.group(1):
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    else:
        d, mo, y = int(m.group(4)), int(m.group(5)), int(m.group(6))
    try:
        return datetime(y, mo, d).date().isoformat()
    except ValueError:
        return None


def time_of(raw) -> str | None:
    m = _DATE_RE.match(str(raw or ""))
    if not m or not m.group(7):
        return None
    return f"{int(m.group(7)):02d}:{m.group(8)}:{m.group(9) or '00'}"


def _zone(tz: str):
    """The agent's timezone, or a loud refusal.

    A missing tzdata must NOT degrade to UTC in silence: every Kyiv transaction between
    00:00 and 02:00 would then book on the previous day and the month total would be
    quietly wrong — the exact class of error nobody ever finds by reading a report.
    UTC is answered without zoneinfo at all, so an explicit --tz UTC always works even
    on a box with no tz database.
    """
    if not tz or str(tz).upper() == "UTC":
        return timezone.utc
    try:
        return ZoneInfo(str(tz))
    except Exception as e:                    # noqa: BLE001 — ZoneInfoNotFoundError et al
        raise LedgerError(
            "BAD_ARGS",
            f"Не знаю часового поясу «{tz}» — без нього дати операцій зсунуться на добу. "
            f"Постав правильний AGENT_TIMEZONE (напр. Europe/Kyiv) або запусти з --tz UTC.",
            timezone=str(tz)) from e


def booked_fields(day: str, time_str: str | None, tz: str) -> tuple[str, str]:
    """(booked_at UTC, booked_on local) for one statement row.

    booked_on is computed in the agent's timezone because a 01:30 Kyiv transaction
    stored as UTC lands on the previous day — and then the March total is wrong in a
    way that looks entirely plausible. SQLite has no tz database, so this cannot be
    fixed later in SQL.
    """
    zone = _zone(tz)
    hh, mm, ss = (12, 0, 0)                 # date-only rows: midday, never a boundary
    if time_str:
        parts = str(time_str).split(":")
        hh, mm = int(parts[0]), int(parts[1])
        ss = int(parts[2]) if len(parts) > 2 else 0
    y, mo, d = (int(x) for x in day.split("-"))
    local = datetime(y, mo, d, hh, mm, ss, tzinfo=zone)
    return local.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), day


def checksum(rows: list[dict], stated_total_minor: int | None) -> dict:
    """Compare the sum of parsed amounts with the total printed on the statement.

    This catches every parse bug that matters — a swallowed continuation line, a
    flipped debit/credit flag, a thousands separator eaten as a decimal point — BEFORE
    the numbers reach a client's tax calculation. It also gives the agent something
    true to say: "не імпортую, бо мої 143 рядки дають 741 230,00, а у виписці 745 100,00".
    """
    parsed = sum(int(r["amount_minor"]) for r in rows)
    if stated_total_minor is None:
        return {"stated_total_minor": None, "parsed_total_minor": parsed, "match": None}
    return {"stated_total_minor": int(stated_total_minor), "parsed_total_minor": parsed,
            "match": int(stated_total_minor) == parsed}


def balance_walk_ok(rows: list[dict], opening_minor: int | None) -> bool:
    """Walk the running-balance column and confirm each delta equals the row amount.

    When a bank's debit/credit flag is inverted relative to what the profile assumes,
    every sign in the file is wrong and the totals still look sane — the balance walk
    is the only cheap way to notice.
    """
    have = [r for r in rows if r.get("balance_after_minor") is not None]
    if len(have) < 2:
        return True                          # nothing to check against
    if opening_minor is not None:
        expected = opening_minor + int(have[0]["amount_minor"])
        if expected != int(have[0]["balance_after_minor"]):
            return False
    for prev, cur in zip(have, have[1:]):
        if int(prev["balance_after_minor"]) + int(cur["amount_minor"]) != \
                int(cur["balance_after_minor"]):
            return False
    return True


def period_of(rows: list[dict]) -> dict:
    days = sorted(r["booked_on"] for r in rows if r.get("booked_on"))
    return {"from": days[0], "to": days[-1]} if days else {"from": None, "to": None}
