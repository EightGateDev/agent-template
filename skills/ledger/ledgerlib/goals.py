"""Financial goal and per-category budget — the two things an agent needs to be useful
between reports.

Kept in `client_profile` rather than in new tables on purpose: both are ONE small JSON
document per book, they are rewritten whole every time the client changes their mind, and
nothing joins against them. A table would buy referential integrity we do not use and cost
a migration on every new field.

WHY this exists at all. A client tells the agent «ціль — 45 000 ₴/міс», the agent
answers «Зафіксував ціль, записав» — and without this there is nowhere to write it. It lived in the conversation until the transcript scrolled past, and no
later report ever mentioned it again. A goal the client stated out loud and the agent then
forgot is worse than no goal: it teaches them the agent does not listen.

`status()` is what makes the goal act: it answers "how are we doing, right now, and does
today's spending change the answer" — which is the question behind both the monthly report
and the daily nudge.
"""
from __future__ import annotations

import json
from datetime import date

from ledgerlib import money, queries
from ledgerlib.errors import LedgerError

GOAL_KEY = "goal"
BUDGET_KEY = "budget"

# spend_cap  — «не більше N на місяць» (the common one: a client trying to spend less)
# save       — «відкладати N на місяць»
# income     — «заробляти N на місяць»
# target     — «зібрати N до дати» (a purchase, a safety cushion)
GOAL_KINDS = ("spend_cap", "save", "income", "target")

_GOAL_LABEL = {
    "spend_cap": "витрачати не більше",
    "save": "відкладати",
    "income": "заробляти",
    "target": "зібрати",
}

_PERIOD_LABEL = {"month": "на місяць", "quarter": "на квартал", "year": "на рік", "once": ""}


def _get(conn, key: str) -> dict:
    row = conn.execute("SELECT value FROM client_profile WHERE key=?", (key,)).fetchone()
    if not row:
        return {}
    try:
        val = json.loads(row[0])
    except (TypeError, ValueError):
        return {}
    return val if isinstance(val, dict) else {}


def _put(conn, key: str, value: dict) -> None:
    conn.execute(
        "INSERT INTO client_profile (key, value, updated_at)"
        " VALUES (?,?, strftime('%Y-%m-%dT%H:%M:%SZ','now'))"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, json.dumps(value, ensure_ascii=False)))


# ---------------------------------------------------------------- goal

def set_goal(conn, kind: str, amount, period: str = "month",
             note: str | None = None, deadline: str | None = None) -> dict:
    if kind not in GOAL_KINDS:
        raise LedgerError("BAD_ARGS",
                          f"kind мусить бути {', '.join(GOAL_KINDS)} (отримав «{kind}»)")
    if period not in ("month", "quarter", "year", "once"):
        raise LedgerError("BAD_ARGS", "period: month, quarter, year або once")
    if kind == "target" and not deadline:
        raise LedgerError("BAD_ARGS", "Ціль «зібрати» без дати — це не ціль. Додай --deadline.")
    base = queries.base_currency(conn)
    try:
        minor = money.to_minor(conn, amount, base)
    except ValueError as exc:
        raise LedgerError("BAD_ARGS", f"Не зрозумів суму «{amount}»: {exc}") from exc
    if minor <= 0:
        raise LedgerError("BAD_ARGS", "Сума цілі мусить бути більшою за нуль.")
    goal = {"kind": kind, "amount_minor": minor, "currency": base, "period": period,
            "note": note, "deadline": deadline, "set_on": date.today().isoformat()}
    _put(conn, GOAL_KEY, goal)
    return describe_goal(conn, goal)


def clear_goal(conn) -> dict:
    had = bool(_get(conn, GOAL_KEY))
    conn.execute("DELETE FROM client_profile WHERE key=?", (GOAL_KEY,))
    return {"cleared": had}


def describe_goal(conn, goal: dict | None = None) -> dict:
    goal = goal if goal is not None else _get(conn, GOAL_KEY)
    if not goal:
        return {"goal": None}
    scale = money.scale_of(conn, goal.get("currency") or queries.base_currency(conn))
    out = dict(goal)
    out["amount"] = money.fmt_amount(int(goal["amount_minor"]), scale)
    tail = _PERIOD_LABEL.get(goal.get("period") or "", "")
    if goal.get("kind") == "target" and goal.get("deadline"):
        tail = f"до {goal['deadline']}"
    out["label"] = " ".join(x for x in (
        _GOAL_LABEL.get(goal["kind"], goal["kind"]),
        f"{out['amount']} {goal.get('currency', '')}".strip(), tail) if x)
    return {"goal": out}


# ---------------------------------------------------------------- budget

def set_budget(conn, category: str, amount) -> dict:
    """One category limit. Amount 0 removes it — «більше не стежимо за цим»."""
    ok = conn.execute("SELECT 1 FROM categories WHERE name=?", (category,)).fetchone()
    if not ok:
        names = [r[0] for r in conn.execute(
            "SELECT name FROM categories WHERE kind='expense' ORDER BY sort").fetchall()]
        raise LedgerError("BAD_ARGS",
                          f"Категорії «{category}» немає. Витратні: {', '.join(names)}")
    base = queries.base_currency(conn)
    try:
        minor = money.to_minor(conn, amount, base)
    except ValueError as exc:
        raise LedgerError("BAD_ARGS", f"Не зрозумів суму «{amount}»: {exc}") from exc
    budget = _get(conn, BUDGET_KEY)
    if minor <= 0:
        budget.pop(category, None)
    else:
        budget[category] = minor
    _put(conn, BUDGET_KEY, budget)
    return {"category": category, "limit_minor": minor,
            "limit": money.fmt_amount(minor, money.scale_of(conn, base)),
            "removed": minor <= 0}


def get_budget(conn) -> dict:
    return _get(conn, BUDGET_KEY)


def list_budget(conn) -> dict:
    base = queries.base_currency(conn)
    scale = money.scale_of(conn, base)
    b = _get(conn, BUDGET_KEY)
    return {"currency": base,
            "rows": [{"category": k, "limit_minor": int(v),
                      "limit": money.fmt_amount(int(v), scale)}
                     for k, v in sorted(b.items(), key=lambda kv: -int(kv[1]))]}


# ---------------------------------------------------------------- status

def _spent_by_category(conn, frm: str, to: str) -> dict[str, int]:
    """Expenses per category for the window, internal transfers already excluded by q_summary."""
    data = queries.q_summary(conn, frm, to, group="category", direction="out")
    return {r["label"]: abs(int(r["sum_base_minor"])) for r in data["rows"]}


def status(conn, frm: str, to: str, day: str | None = None) -> dict:
    """Goal + budget against a window. The one call behind both the report and the nudge.

    `pace` is what makes a mid-month answer honest: 60% of a limit spent is fine on the 20th
    and alarming on the 5th, and a client who is told "60% spent" without that context learns
    nothing. It is None for a window that has already ended.
    """
    day = day or date.today().isoformat()
    base = queries.base_currency(conn)
    scale = money.scale_of(conn, base)
    d_from, d_to, d_now = (date.fromisoformat(x) for x in (frm, to, day))
    span = (d_to - d_from).days + 1
    gone = min(max((d_now - d_from).days + 1, 0), span)
    pace = round(gone / span, 3) if (span > 0 and d_now < d_to) else None

    spent = _spent_by_category(conn, frm, to)
    total_out = sum(spent.values())
    totals = queries.q_summary(conn, frm, to, group="category", direction="in")
    total_in = sum(int(r["sum_base_minor"]) for r in totals["rows"])

    rows = []
    for cat, limit in sorted(get_budget(conn).items(), key=lambda kv: -int(kv[1])):
        limit = int(limit)
        used = spent.get(cat, 0)
        share = round(used * 100.0 / limit, 1) if limit else 0.0
        # "Ahead of pace" is the actionable signal, not "over budget" — by the time it is
        # over, the month is spent and nothing can be done about it.
        state = "over" if used > limit else (
            "ahead" if (pace is not None and used > limit * pace * 1.15) else "ok")
        rows.append({"category": cat, "limit_minor": limit, "used_minor": used,
                     "left_minor": limit - used, "share_pct": share, "state": state,
                     "limit": money.fmt_amount(limit, scale),
                     "used": money.fmt_amount(used, scale),
                     "left": money.fmt_amount(limit - used, scale)})

    g = describe_goal(conn)["goal"]
    goal_state = None
    if g:
        kind = g["kind"]
        target = int(g["amount_minor"])
        actual = {"spend_cap": total_out, "income": total_in,
                  "save": total_in - total_out, "target": total_in - total_out}[kind]
        good = actual <= target if kind == "spend_cap" else actual >= target
        projected = int(actual / pace) if (pace and pace > 0) else actual
        goal_state = {
            "kind": kind, "label": g["label"], "target_minor": target, "actual_minor": actual,
            "target": money.fmt_amount(target, scale),
            "actual": money.fmt_amount(actual, scale),
            "diff_minor": actual - target,
            "diff": money.fmt_amount(abs(actual - target), scale),
            "on_track": bool(good) if pace is None else bool(
                projected <= target if kind == "spend_cap" else projected >= target),
            "projected_minor": projected,
            "projected": money.fmt_amount(projected, scale),
            "deadline": g.get("deadline"), "note": g.get("note"),
        }
    return {"from": frm, "to": to, "as_of": day, "currency": base,
            "days_gone": gone, "days_total": span, "pace": pace,
            "total_out_minor": total_out, "total_in_minor": total_in,
            "total_out": money.fmt_amount(total_out, scale),
            "total_in": money.fmt_amount(total_in, scale),
            "goal": goal_state, "budget": rows,
            "alerts": [r for r in rows if r["state"] in ("over", "ahead")]}
