"""The response envelope — the mechanical anti-fabrication hook.

Every command emits exactly one object, success or failure:

  {"ok": true,  "command": "balance", "generated_at": "...", "base_currency": "UAH",
   "data": {...}, "warnings": [...]}
  {"ok": false, "command": "sync", "generated_at": "...",
   "error": {"code": "MONOBANK_RATE_LIMIT", "message": "...", "retry_after_sec": 187}}

That shape gives the agent's prompt a rule with no interpretation room: if `ok` is
false, relay `error.message` and stop; never produce a figure that did not come out
of `data`.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from ledgerlib.errors import LedgerError

EXIT_OK = 0
EXIT_ERROR = 3          # distinct from argparse's 2, so a caller can tell them apart


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def envelope_ok(command: str, data: dict, base_currency: str = "UAH",
                warnings: list[str] | None = None) -> dict:
    return {"ok": True, "command": command, "generated_at": _now(),
            "base_currency": base_currency, "data": data, "warnings": list(warnings or [])}


def envelope_err(command: str, err: LedgerError) -> dict:
    return {"ok": False, "command": command, "generated_at": _now(), "error": err.to_dict()}


def _row(cells: list[str], widths: list[int]) -> str:
    return "  ".join(c.ljust(w) if i == 0 else c.rjust(w)
                     for i, (c, w) in enumerate(zip(cells, widths)))


def _table(headers: list[str], rows: list[list[str]]) -> str:
    widths = [max([len(headers[i])] + [len(r[i]) for r in rows]) for i in range(len(headers))]
    out = [_row(headers, widths), _row(["-" * w for w in widths], widths)]
    out += [_row(r, widths) for r in rows]
    return "\n".join(out)


def _t_balance(d: dict) -> str:
    rows = [[a["title"], a["currency"], a["balance"],
             ("застаріле" if a.get("stale") else a.get("source", ""))]
            for a in d.get("accounts", [])]
    head = f"Баланси станом на {d.get('as_of', '')}" + (" (живий запит)" if d.get("live") else "")
    tail = "\nРазом у базовій валюті: " + str(d.get("total_base_minor", 0))
    if d.get("unconverted_accounts"):
        tail += f"\n⚠ Без курсу: {d['unconverted_accounts']} рахунк(ів)"
    return head + "\n" + _table(["Рахунок", "Валюта", "Баланс", "Джерело"], rows) + tail


def _t_tx(d: dict) -> str:
    rows = [[t["booked_on"], t["account_title"], t["amount"], t["currency"],
             (t.get("category") or "—"),
             (t.get("counterparty") or t.get("counterparty_raw") or "")[:34]]
            for t in d.get("txns", [])]
    head = f"Операції {d.get('from')} — {d.get('to')}  ({d.get('count', 0)})"
    if d.get("truncated"):
        head += "  [обрізано --limit]"
    tail = (f"\nНадходження: {d.get('sum_in_minor', 0)}  Витрати: {d.get('sum_out_minor', 0)}"
            f"  Разом: {d.get('net_minor', 0)}")
    return head + "\n" + _table(["Дата", "Рахунок", "Сума", "Вал", "Категорія", "Контрагент"],
                                rows) + tail


def _t_summary(d: dict) -> str:
    rows = [[r["label"], str(r["count"]), r["sum_base"], f"{r['share_pct']:.1f}%"]
            for r in d.get("rows", [])]
    head = f"Підсумок {d.get('from')} — {d.get('to')} за «{d.get('group')}»"
    tail = f"\nРазом: {d.get('total_base_minor', 0)}"
    if d.get("unconverted_count"):
        tail += f"\n⚠ Без курсу: {d['unconverted_count']} операц."
    if d.get("uncategorised_count"):
        tail += f"\n⚠ Без категорії: {d['uncategorised_count']} операц."
    return head + "\n" + _table(["Ключ", "К-ть", "Сума", "Частка"], rows) + tail


def _t_cashflow(d: dict) -> str:
    rows = [[r["period"], str(r["in_base_minor"]), str(r["out_base_minor"]),
             str(r["net_base_minor"]), str(r["closing_base_minor"])]
            for r in d.get("rows", [])]
    return _table(["Період", "Надходження", "Витрати", "Чисто", "Накопичено"], rows)


def _t_turnover(d: dict) -> str:
    lines = [f"Обіг {d.get('year')} ({d.get('scope')}), станом на {d.get('as_of')}",
             f"Валові надходження: {d.get('gross_in')} {d.get('currency')}"]
    for q in d.get("by_quarter", []):
        lines.append(f"  Q{q['q']}: {q['gross_in_minor']}")
    exc = d.get("excluded", {})
    lines.append(f"Виключено внутрішніх переказів: {exc.get('internal_transfers_minor', 0)}"
                 f" ({exc.get('internal_transfers_count', 0)} шт.)")
    if d.get("note"):
        lines.append(d["note"])
    return "\n".join(lines)


def _t_import(d: dict) -> str:
    p = d.get("period", {})
    cs = d.get("checksum", {})
    lines = [f"Батч {d.get('batch_id')} · профіль {d.get('profile')} · {d.get('engine')}",
             f"Період: {p.get('from')} — {p.get('to')}",
             f"Розібрано: {d.get('parsed')}, нових: {d.get('new')}, дублів: {d.get('duplicates')}"]
    if cs:
        lines.append("Контрольна сума: " + ("збігається" if cs.get("match") else
                     f"РОЗБІЖНІСТЬ (у виписці {cs.get('stated_total_minor')}, "
                     f"я нарахував {cs.get('parsed_total_minor')})"))
    for m in d.get("by_month", []):
        lines.append(f"  {m['month']}: {m['count']} оп., +{m['in_minor']} / {m['out_minor']}")
    return "\n".join(lines)


def _t_status(d: dict) -> str:
    """`status` is the command a human runs when something looks wrong, so it is the
    one command whose plain output must not be a JSON dump — the fallback would make
    `ledger.py status` unreadable exactly when it is being read by eye."""
    p = d.get("period") or {}
    lines = [f"Книга: {d.get('tx_count', 0)} операцій, {d.get('accounts', 0)} рахунк(ів), "
             f"базова валюта {d.get('base_currency', '—')}",
             f"Період: {p.get('from') or '—'} — {p.get('to') or '—'}",
             f"Без категорії: {d.get('uncategorised', 0)} · без курсу: {d.get('unconverted', 0)}"]
    cursors = d.get("cursors") or []
    if cursors:
        lines.append("Курсори синку:")
        for c in cursors:
            lines.append(f"  {c.get('source')} {c.get('account_id')}: до {c.get('synced_to')}"
                         f" (назад до {c.get('backfilled_to')}, помилок {c.get('fail_count', 0)})")
    elif d.get("last_synced_at"):
        lines.append(f"Останній синк банків: {d['last_synced_at']}")
    else:
        lines.append("Курсорів синку немає — жоден банк ще не синхронізувався.")
    for s in (d.get("recent_syncs") or [])[:5]:
        lines.append(f"  {s.get('started_at')} {s.get('source')}: {s.get('status')}"
                     f" (+{s.get('inserted', 0)})")
    return "\n".join(lines)


_TABLES = {"balance": _t_balance, "tx": _t_tx, "summary": _t_summary,
           "cashflow": _t_cashflow, "turnover": _t_turnover, "import": _t_import,
           "status": _t_status}


def render_table(command: str, data: dict) -> str:
    """Human view. Anything without a hand-written table falls back to JSON — an
    unformatted dump beats a table that quietly omits a column."""
    fn = _TABLES.get(command)
    if fn is None:
        return json.dumps(data, ensure_ascii=False, indent=2)
    return fn(data)


def emit(command: str, payload: dict, as_json: bool) -> int:
    """Print the envelope (JSON) or the human view. Returns the process exit code."""
    if as_json:
        print(json.dumps(payload, ensure_ascii=False))
        return EXIT_OK if payload.get("ok") else EXIT_ERROR
    if not payload.get("ok"):
        print(payload["error"]["message"])
        return EXIT_ERROR
    print(render_table(command, payload["data"]))
    for w in payload.get("warnings", []):
        print("⚠ " + w)
    return EXIT_OK
