#!/usr/bin/env python3
"""Місячний звіт — ОДИН фіксований шаблон замість вільної імпровізації.

Чому шаблон, а не «агент напише сам»: без нього `fin_reports/report.py` ніхто не викликає,
місячних підсумків клієнт не отримує взагалі — лише щоденні тексти, які агент щоразу
компонує заново з сирої виписки банку.

Тому цей модуль:
  • збирає ВСІ числа з книги одним проходом (`collect`) — жодної арифметики в моделі;
  • рендерить їх у ЖОРСТКО заданий порядок розділів (`render_text`) — те, що клієнт
    отримає у Telegram, виглядає однаково щомісяця;
  • має розділ «ЩО ВАЖЛИВО ЗНАТИ», який ПРЯМО називає перекази між своїми рахунками,
    операції без категорії та без курсу. Мовчазне виключення переказів із витрат — це
    та сама розбіжність із банківським додатком, через яку клієнт перестає вірити числам.

Порядок розділів — не косметика. Клієнт читає з телефона й до кінця доходить не завжди,
тому підсумок і найбільша зміна стоять першими, а службові застереження — останніми.

Склад шаблону: доходи по категоріях,
витрати по категоріях, підсумки, порівняння з попереднім місяцем, ТОП-5 категорій і
діаграма. Діаграма живе в PDF: у чаті вона була б третім вкладенням поспіль, а текстові
смужки `█░░` дають ту саму картину без відкривання файлу.
"""
from __future__ import annotations

import argparse
import calendar
import json
import sys
from datetime import date

from report import (_counterparty, _ledger_data, _major, _minor, _money_ua, _signed_minor,
                    build_xlsx, deliver, ledger_json, render_pdf, reports_dir)

TOP_CATEGORIES = 5       # «ТОП-5 категорій» — так у шаблоні; повний розріз — у PDF
TOP_OPERATIONS = 5
MIN_CHANGE_MINOR = 50_00  # зміна дрібніша за 50 ₴ — це шум, а не новина

# Так книга підписує операції без категорії (queries._GROUPS). У рейтингу категорій їм не
# місце: на живих книгах 28.09 це були 95–100% витрат, і «ТОП-5» відкривався рядком
# «Без категорії — 94,7%», тобто нічого не казав. Вони стоять окремим рядком під списком.
UNCATEGORISED = "Без категорії"


# ---------------------------------------------------------------- період

def month_bounds(anchor: str) -> tuple[str, str]:
    """'2026-08' → ('2026-08-01', '2026-08-31'). Календар рахує calendar, не ми."""
    y, m = (int(x) for x in anchor.split("-")[:2])
    return f"{y:04d}-{m:02d}-01", f"{y:04d}-{m:02d}-{calendar.monthrange(y, m)[1]:02d}"


def previous_month(anchor: str) -> str:
    y, m = (int(x) for x in anchor.split("-")[:2])
    return f"{y - 1:04d}-12" if m == 1 else f"{y:04d}-{m - 1:02d}"


def last_closed_month(today: date | None = None) -> str:
    """Місяць, який ВЖЕ завершився. «Звіт за місяць» 3-го вересня — це серпень."""
    t = today or date.today()
    return previous_month(f"{t.year:04d}-{t.month:02d}")


_MONTHS_UA = ("січень", "лютий", "березень", "квітень", "травень", "червень", "липень",
              "серпень", "вересень", "жовтень", "листопад", "грудень")
_MONTHS_GEN = ("січня", "лютого", "березня", "квітня", "травня", "червня", "липня",
               "серпня", "вересня", "жовтня", "листопада", "грудня")

# Символ замість коду: «44 200 ₴» читається як гроші, «44200.00 UAH» — як вивід програми.
_CCY_SYMBOL = {"UAH": "₴", "USD": "$", "EUR": "€", "GBP": "£", "PLN": "zł"}


def month_name_ua(anchor: str, genitive: bool = False) -> str:
    y, m = (int(x) for x in anchor.split("-")[:2])
    return f"{(_MONTHS_GEN if genitive else _MONTHS_UA)[m - 1]} {y}"


def ccy_symbol(code: str) -> str:
    return _CCY_SYMBOL.get((code or "").upper(), code or "")


def plural_ua(n: int, one: str, few: str, many: str) -> str:
    """«1 операція», «3 операції», «11 операцій». Українські правила, не англійські."""
    n = abs(int(n))
    if n % 100 in range(11, 15):
        return many
    last = n % 10
    return one if last == 1 else (few if last in (2, 3, 4) else many)


def ops(n: int) -> str:
    return f"{n} {plural_ua(n, 'операція', 'операції', 'операцій')}"


# ---------------------------------------------------------------- збір даних

def _soft(args: list[str]) -> dict | None:
    """Виклик, якому дозволено не вийти. Порожня книга — це не привід не дати звіт.

    `_ledger_data` зупиняє процес на `ok:false`, і це правильно для розділу, без якого
    звіт брехливий (витрати). Але `balance` на книзі без рахунків віддає NO_ACCOUNTS, а
    `turnover` — коли немає ФОП: через це весь місячний звіт не з'явився б узагалі.
    """
    env = ledger_json(args)
    return env.get("data") if env.get("ok") and isinstance(env.get("data"), dict) else None


def _cat_map(data: dict) -> dict[str, int]:
    return {str(r.get("label") or "—"): abs(_minor(r.get("sum_base_minor")))
            for r in data.get("rows", [])}


def _has_fop(_cache={}) -> bool:
    if "v" not in _cache:
        data = _soft(["accounts", "--scope", "fop"]) or {}
        _cache["v"] = bool(data.get("accounts"))
    return _cache["v"]


def collect(anchor: str) -> dict:
    """Усі числа звіту. Кожне — з `ledger.py --json`, жодного порахованого тут.

    Один прохід замість «спитаю, коли знадобиться»: годинний синк може приземлитись між
    двома викликами, і тоді два розділи одного звіту розійдуться між собою.
    """
    frm, to = month_bounds(anchor)
    prev = previous_month(anchor)
    p_frm, p_to = month_bounds(prev)

    out_now = _ledger_data(["summary", "--from", frm, "--to", to,
                            "--group", "category", "--direction", "out"])
    in_now = _ledger_data(["summary", "--from", frm, "--to", to,
                           "--group", "category", "--direction", "in"])
    out_prev = _ledger_data(["summary", "--from", p_frm, "--to", p_to,
                             "--group", "category", "--direction", "out"])
    in_prev = _ledger_data(["summary", "--from", p_frm, "--to", p_to,
                            "--group", "category", "--direction", "in"])
    merch = _ledger_data(["summary", "--from", frm, "--to", to,
                          "--group", "counterparty", "--direction", "out", "--top", "10"])
    rows = _ledger_data(["tx", "--from", frm, "--to", to, "--limit", "1000000"]).get("txns", [])
    cash = _ledger_data(["cashflow", "--months", "13"])
    bal = _soft(["balance"]) or {}
    book_from = ((_soft(["status"]) or {}).get("period") or {}).get("from")
    budget = _soft(["budget", "status", "--from", frm, "--to", to]) or {}

    # Внутрішні перекази рахуємо ОКРЕМО і показуємо явно: вони не витрата й не дохід,
    # але клієнт бачить їх у банківському додатку і має розуміти, куди вони поділись.
    internal = [r for r in rows if r.get("is_internal")]
    external = [r for r in rows if not r.get("is_internal")]
    uncategorised = [r for r in external
                     if not r.get("category") and _signed_minor(r) < 0]
    unconverted = [r for r in external if r.get("amount_base_minor") in (None, "")]
    client_rate = [r for r in external if r.get("fx_source") == "client"]
    nbu_rate = [r for r in external if r.get("fx_source") == "nbu"]
    overrides = (_soft(["fx", "override", "list"]) or {}).get("overrides", [])

    spends = sorted((r for r in external if _signed_minor(r) < 0),
                    key=lambda r: _signed_minor(r))[:TOP_OPERATIONS]
    incomes = sorted((r for r in external if _signed_minor(r) > 0),
                     key=lambda r: -_signed_minor(r))[:3]

    data = {
        "anchor": anchor, "month": month_name_ua(anchor), "from": frm, "to": to,
        "prev_anchor": prev, "prev_month": month_name_ua(prev),
        "prev_month_gen": month_name_ua(prev, genitive=True),
        "currency": out_now.get("base_currency") or "UAH",
        "generated_on": date.today().isoformat(),
        "out_by_category": _cat_map(out_now), "in_by_category": _cat_map(in_now),
        "prev_out_by_category": _cat_map(out_prev), "prev_in_by_category": _cat_map(in_prev),
        "total_out_minor": sum(_cat_map(out_now).values()),
        "total_in_minor": sum(_cat_map(in_now).values()),
        "prev_out_minor": sum(_cat_map(out_prev).values()),
        "prev_in_minor": sum(_cat_map(in_prev).values()),
        "top_merchants": [{"name": r.get("label"), "minor": abs(_minor(r.get("sum_base_minor"))),
                           "count": int(r.get("count") or 0)}
                          for r in merch.get("rows", [])][:TOP_OPERATIONS],
        "top_spends": [{"day": r.get("booked_on"), "name": _counterparty(r),
                        "minor": abs(_signed_minor(r)), "category": r.get("category")}
                       for r in spends],
        "top_incomes": [{"day": r.get("booked_on"), "name": _counterparty(r),
                         "minor": _signed_minor(r)} for r in incomes],
        "internal_count": sum(1 for r in internal if _signed_minor(r) < 0),
        "internal_rows": len(internal),
        "internal_minor": sum(abs(_signed_minor(r)) for r in internal if _signed_minor(r) < 0),
        "uncategorised_count": len(uncategorised),
        "uncategorised_minor": sum(abs(_signed_minor(r)) for r in uncategorised),
        "unconverted_count": len(unconverted),
        "unconverted_currencies": sorted({str(r.get("currency")) for r in unconverted}),
        "client_rate_count": len(client_rate),
        "client_rates": [{"currency": o["currency"], "rate": o["rate"]}
                         for o in overrides if o.get("tx_id") is None
                         and o["currency"] in {str(r.get("currency")) for r in client_rate}],
        "nbu_rate_count": len(nbu_rate),
        "tx_count": len(rows),
        "balances": bal.get("accounts", []), "balance_total": bal.get("total_base_minor"),  # noqa: E501
        "cashflow": cash.get("rows", []),
        "budget": budget.get("budget", []), "goal": budget.get("goal"),
        "alerts": budget.get("alerts", []),
        "turnover": None,
        # Порівняння має сенс, лише коли попередній місяць є в книзі ЦІЛИМ. Якщо
        # книга почалась 03.08, звіт за серпень без цієї перевірки сказав би «витрати ↑ на
        # 1 097 047 ₴ проти липня» — проти місяця, якого книга просто не бачила.
        "book_from": book_from,
        "prev_complete": bool(book_from) and book_from <= p_frm,
        "month_complete": bool(book_from) and book_from <= frm,
    }
    if _has_fop():
        data["turnover"] = _soft(
            ["turnover", "--year", anchor[:4], "--scope", "fop", "--as-of", to])
    return data


# ---------------------------------------------------------------- рендер

_GOAL_VERB = {"spend_cap": "витрачати не більше", "save": "відкладати",
              "income": "заробляти", "target": "зібрати"}


def _goal_label(g: dict, ccy: str) -> str:
    """Той самий текст, що й у книзі, але грошима у форматі звіту."""
    tail = f"до {g['deadline']}" if g.get("deadline") else "на місяць"
    return (f"{_GOAL_VERB.get(g['kind'], g['kind'])} "
            f"{_money_ua(_minor(g['target_minor']))} {ccy} {tail}")


def _pct(now: int, before: int) -> str | None:
    """Округлення до цілого відсотка перетворює реальні 3 753 ₴ різниці на «-0%», що
    читається як помилка. Дрібна зміна отримує один знак після коми."""
    if not before:
        return None
    v = (now - before) * 100.0 / before
    return f"{v:+.1f}%" if abs(v) < 1 else f"{v:+.0f}%"


def _delta_line(now: int, before: int, ccy: str) -> str:
    d = now - before
    if abs(d) < MIN_CHANGE_MINOR:
        return "без змін"
    p = _pct(now, before)
    arrow = "↑" if d > 0 else "↓"
    return f"{arrow} {_money_ua(abs(d))} {ccy}" + (f" ({p})" if p else "")


def _bar(share: float, width: int = 10) -> str:
    """Дрібна річ, яка робить структуру витрат читабельною з телефона."""
    filled = max(0, min(width, round(share / 100 * width)))
    return "█" * filled + "░" * (width - filled)


def _category_block(title: str, now: dict[str, int], before: dict[str, int] | None,
                    total: int, ccy: str) -> list[str]:
    """ТОП-5 категорій одного боку з часткою і — якщо є з чим — зміною проти минулого місяця.

    Частки рахуються від УСЬОГО боку, нерозібране теж у знаменнику: інакше «Продукти 60%»
    при 90% нерозібраного звучало б як факт про витрати, а не про розмітку.
    """
    if not now:
        return []
    out = [f"*{title}*"]
    total = total or 1
    uncat = now.get(UNCATEGORISED, 0)
    items = sorted(((k, v) for k, v in now.items() if k != UNCATEGORISED), key=lambda kv: -kv[1])
    for name, minor in items[:TOP_CATEGORIES]:
        share = minor * 100.0 / total
        tail = ""
        if before is not None:
            delta = _delta_line(minor, before.get(name, 0), ccy)
            tail = "" if delta == "без змін" else f" · {delta}"
        out.append(f"`{_bar(share)}` {share:4.1f}%  {name} — *{_money_ua(minor)}*{tail}")
    rest = items[TOP_CATEGORIES:]
    if rest:
        rest_minor = sum(m for _, m in rest)
        n = len(rest)
        word = plural_ua(n, "категорія", "категорії", "категорій")
        out.append(f"`{_bar(rest_minor * 100.0 / total)}` {rest_minor * 100.0 / total:4.1f}%  "
                   f"Решта ({n} {word}) — {_money_ua(rest_minor)}")
    if uncat:
        out.append(f"`{_bar(uncat * 100.0 / total)}` {uncat * 100.0 / total:4.1f}%  "
                   f"Ще не розібрано по категоріях — {_money_ua(uncat)}")
    out.append("")
    return out


def render_text(d: dict) -> str:
    """Той самий порядок розділів щомісяця. Це і є «шаблон»."""
    ccy = ccy_symbol(d["currency"])
    L: list[str] = []
    L.append(f"📊 *Фінансовий звіт за {d['month']}*")
    L.append(f"_{d['from']} — {d['to']} · {ops(d['tx_count'])}_")
    L.append("")

    # ── підсумок
    compare = d.get("prev_complete", True)
    L.append("*Підсумок*")
    if compare:
        L.append(f"Надійшло: *{_money_ua(d['total_in_minor'])} {ccy}* "
                 f"· {_delta_line(d['total_in_minor'], d['prev_in_minor'], ccy)}")
        L.append(f"Витрачено: *{_money_ua(d['total_out_minor'])} {ccy}* "
                 f"· {_delta_line(d['total_out_minor'], d['prev_out_minor'], ccy)}")
    else:
        L.append(f"Надійшло: *{_money_ua(d['total_in_minor'])} {ccy}*")
        L.append(f"Витрачено: *{_money_ua(d['total_out_minor'])} {ccy}*")
    net = d["total_in_minor"] - d["total_out_minor"]
    L.append(f"Чистий потік: *{'+' if net >= 0 else '−'}{_money_ua(net)} {ccy}*")
    if d["internal_count"]:
        # Рядок балансу, а не примітка в кінці: переказ собі — це ПЕРЕМІЩЕННЯ, і клієнт має
        # бачити його поруч із витратами, щоб не шукати, куди поділась різниця з банком.
        L.append(f"Між своїми рахунками: {_money_ua(d['internal_minor'])} {ccy} "
                 f"— переміщення, не витрата й не дохід")
    if d.get("balance_total") is not None:
        L.append(f"На рахунках зараз: {_money_ua(_minor(d['balance_total']))} {ccy}")
    L.append("")

    # ── куди пішли гроші / звідки прийшли — ТОП-5 кожного боку, решта одним рядком
    L += _category_block("Куди пішли гроші", d["out_by_category"],
                         d["prev_out_by_category"] if compare else None,
                         d["total_out_minor"], ccy)
    L += _category_block("Звідки прийшли гроші", d["in_by_category"],
                         d["prev_in_by_category"] if compare else None,
                         d["total_in_minor"], ccy)

    # ── що змінилось
    changes = []
    for name in (set(d["out_by_category"]) | set(d["prev_out_by_category"])) if compare else ():
        if name == UNCATEGORISED:
            continue        # «нерозібраного стало більше» — це не зміна у витратах
        now = d["out_by_category"].get(name, 0)
        before = d["prev_out_by_category"].get(name, 0)
        if abs(now - before) >= MIN_CHANGE_MINOR:
            changes.append((now - before, name, now, before))
    if changes:
        changes.sort(key=lambda c: -abs(c[0]))
        L.append(f"*Що змінилось проти {d['prev_month_gen']}*")
        for diff, name, now, before in changes[:4]:
            if before == 0:
                L.append(f"• {name}: нова стаття — {_money_ua(now)} {ccy}")
            elif now == 0:
                L.append(f"• {name}: зникла (було {_money_ua(before)} {ccy})")
            else:
                L.append(f"• {name}: {'↑' if diff > 0 else '↓'} на {_money_ua(abs(diff))} "
                         f"{ccy} ({_pct(now, before)}) — було {_money_ua(before)}, "
                         f"стало {_money_ua(now)}")
        L.append("")

    # ── найбільші операції
    if d["top_spends"]:
        L.append("*Найбільші витрати*")
        for s in d["top_spends"]:
            cat = f" · {s['category']}" if s.get("category") else ""
            L.append(f"• {s['day'][8:10]}.{s['day'][5:7]} {s['name']} — "
                     f"*{_money_ua(s['minor'])} {ccy}*{cat}")
        L.append("")
    if d["top_incomes"]:
        L.append("*Найбільші надходження*")
        for s in d["top_incomes"]:
            L.append(f"• {s['day'][8:10]}.{s['day'][5:7]} {s['name']} — "
                     f"*{_money_ua(s['minor'])} {ccy}*")
        L.append("")

    # ── ціль
    g = d.get("goal")
    if g:
        L.append("*Фінансова ціль*")
        L.append(f"Ціль: {_goal_label(g, ccy)}")
        mark = "✅" if g["on_track"] else "⚠️"
        word = "перевищення" if g["kind"] == "spend_cap" else "недобір"
        L.append(f"{mark} Факт: *{_money_ua(_minor(g['actual_minor']))} {ccy}* проти "
                 f"{_money_ua(_minor(g['target_minor']))} {ccy}"
                 + ("" if g["on_track"] else
                    f" — {word} {_money_ua(abs(_minor(g['diff_minor'])))} {ccy}"))
        if g.get("note"):
            L.append(f"_{g['note']}_")
        L.append("")

    # ── бюджет
    if d.get("budget"):
        L.append("*Бюджет по категоріях*")
        for b in d["budget"]:
            icon = {"over": "🔴", "ahead": "🟡", "ok": "🟢"}[b["state"]]
            L.append(f"{icon} {b['category']}: {_money_ua(_minor(b['used_minor']))} / "
                     f"{_money_ua(_minor(b['limit_minor']))} {ccy} ({b['share_pct']:.0f}%)")
        L.append("")

    # ── податки
    t = d.get("turnover")
    if t:
        L.append("*ФОП: обіг з початку року*")
        L.append(f"{_money_ua(_minor(t.get('gross_in_minor')))} {ccy} "
                 f"(станом на {t.get('as_of')})")
        L.append("_Ліміт групи звіряю на tax.gov.ua на момент питання._")
        L.append("")

    # ── службове
    notes = []
    if not compare and d.get("book_from"):
        bf = d["book_from"]
        notes.append(f"Порівняння з {d['prev_month_gen']} немає: книга веде облік з "
                     f"{bf[8:10]}.{bf[5:7]}.{bf[:4]}, попередній місяць у ній неповний.")
    if d.get("book_from") and not d.get("month_complete", True):
        bf = d["book_from"]
        notes.append(f"Цей місяць у книзі теж неповний — операції з {bf[8:10]}.{bf[5:7]}.")
    if d["internal_count"]:
        notes.append(f"Перекази між твоїми ж рахунками: {ops(d['internal_count'])} "
                     f"на {_money_ua(d['internal_minor'])} {ccy} — у витрати НЕ враховані "
                     f"(тому сума менша, ніж «списано» в банку).")
    if d["uncategorised_count"]:
        notes.append(f"Без категорії: {ops(d['uncategorised_count'])} на "
                     f"{_money_ua(d['uncategorised_minor'])} {ccy} — у підсумок входять, "
                     f"але в розрізі категорій сидять у «Без категорії».")
    if d["unconverted_count"]:
        ccys = ", ".join(d.get("unconverted_currencies") or [])
        notes.append(f"Без курсу на дату: {ops(d['unconverted_count'])}"
                     + (f" ({ccys})" if ccys else "")
                     + " — вони НЕ входять у підсумок. Назви свій курс — і я перерахую.")
    if d.get("client_rate_count"):
        rates = ", ".join(f"{r['currency']} {r['rate']}" for r in d.get("client_rates") or [])
        notes.append(f"За твоїм курсом, а не НБУ: {ops(d['client_rate_count'])}"
                     + (f" ({rates})" if rates else "") + ".")
        notes.append("Решту валютних операцій переведено за курсом НБУ на дату кожної операції.")
    else:
        notes.append("Валютні операції переведено за курсом НБУ на дату кожної операції.")
    L.append("*Що важливо знати*")
    L += [f"• {n}" for n in notes]
    return "\n".join(L)


def pdf_payload(d: dict) -> tuple[list[str], list[list[str]]]:
    """Текст без Telegram-розмітки + таблиця категорій для PDF."""
    ccy = ccy_symbol(d["currency"])
    lines = [
        f"Період: {d['from']} — {d['to']} · {ops(d['tx_count'])}",
        f"Надійшло: {_money_ua(d['total_in_minor'])} {ccy}",
        f"Витрачено: {_money_ua(d['total_out_minor'])} {ccy}",
        f"Чистий потік: {_money_ua(d['total_in_minor'] - d['total_out_minor'])} {ccy}",
    ]
    if d["internal_count"]:
        lines.append(f"Між своїми рахунками (переміщення, не витрата й не дохід): "
                     f"{ops(d['internal_count'])} на {_money_ua(d['internal_minor'])} {ccy}")
    if d["in_by_category"]:
        lines.append("Надходження за категоріями:")
        for name, minor in sorted(d["in_by_category"].items(), key=lambda kv: -kv[1]):
            was = d["prev_in_by_category"].get(name, 0)
            lines.append(f"• {name} — {_money_ua(minor)} {ccy} "
                         f"(було {_money_ua(was)} {ccy} у {d['prev_anchor']})")
    lines.append("Витрати за категоріями:")
    total = d["total_out_minor"] or 1
    table = [["Категорія", f"Сума, {ccy}", "Частка", f"Було ({d['prev_anchor']})"]]
    for name, minor in sorted(d["out_by_category"].items(), key=lambda kv: -kv[1]):
        table.append([name, _money_ua(minor), f"{minor * 100.0 / total:.1f}%",
                      _money_ua(d["prev_out_by_category"].get(name, 0))])
    return lines, table


# ---------------------------------------------------------------- діаграма

CHART_CATEGORIES = 8     # на картинці вміщається більше, ніж у тексті, — і це корисно


def render_month_chart(d: dict, out_path) -> "Path | None":
    """Витрати за категоріями: цей місяць проти попереднього, горизонтальні смуги.

    Два ряди поруч відповідають на питання, заради якого клієнт відкриває звіт, — «де
    я витратив більше, ніж зазвичай» — одним поглядом. Менше двох категорій — діаграма
    нічого не додає до тексту, і її немає. Будь-яка помилка малювання (matplotlib
    відсутній, шрифт) повертає None: звіт без картинки кращий, ніж звіт, що не вийшов.
    """
    items = sorted(((k, v) for k, v in d["out_by_category"].items() if k != UNCATEGORISED),
                   key=lambda kv: -kv[1])[:CHART_CATEGORIES]
    if len(items) < 2:
        return None
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except Exception:
        return None
    from pathlib import Path
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    names = [n for n, _ in items][::-1]
    # float — лише для пікселів; усі числа звіту лишились цілими копійками.
    now = [float(_major(m)) for _, m in items][::-1]
    before = [float(_major(d["prev_out_by_category"].get(n, 0))) for n, _ in items][::-1]
    compare = d.get("prev_complete", True)
    try:
        fig, ax = plt.subplots(figsize=(8, 0.55 * len(items) + 1.4), dpi=130)
        ys = range(len(names))
        if compare:
            ax.barh([y + 0.2 for y in ys], before, height=0.38, color="#b8c4d6",
                    label=d["prev_month"])
            ax.barh([y - 0.2 for y in ys], now, height=0.38, color="#2f6db5",
                    label=d["month"])
            ax.legend(loc="lower right", frameon=False)
            ax.set_title(f"Куди пішли гроші: {d['month']} проти {d['prev_month_gen']}")
        else:
            # Минулого місяця в книзі немає цілим — сірі смуги «було» показали б нуль там,
            # де насправді просто не було даних.
            ax.barh(list(ys), now, height=0.6, color="#2f6db5")
            ax.set_title(f"Куди пішли гроші: {d['month']}")
        ax.set_yticks(list(ys))
        ax.set_yticklabels(names)
        ax.set_xlabel(f"Витрати, {ccy_symbol(d['currency'])}")
        ax.grid(axis="x", alpha=0.3)
        fig.tight_layout()
        fig.savefig(out_path)
        plt.close(fig)
    except Exception:
        return None
    return out_path


# ---------------------------------------------------------------- CLI

def build(anchor: str, send_to: str | None = None, want_pdf: bool = True,
          want_xlsx: bool = True, as_json: bool = False) -> dict:
    d = collect(anchor)
    text = render_text(d)
    made: dict = {"anchor": anchor, "text": text, "files": []}

    if want_pdf:
        lines, table = pdf_payload(d)
        chart = render_month_chart(d, reports_dir() / f"monthly-{anchor}.png")
        if chart:
            made["chart"] = str(chart)
        pdf = render_pdf(reports_dir() / f"monthly-{anchor}.pdf",
                         title=f"Фінансовий звіт — {d['month']}",
                         lines=lines, table=table,
                         images=[{"path": str(chart), "width_mm": 170}] if chart else None)
        made["files"].append(str(pdf))
        deliver(pdf, send_to, f"Фінансовий звіт за {d['month']}")
    if want_xlsx:
        rows = _ledger_data(["tx", "--from", d["from"], "--to", d["to"],
                             "--limit", "1000000"]).get("txns", [])
        xlsx = build_xlsx(rows, reports_dir() / f"operations-{anchor}.xlsx")
        made["files"].append(str(xlsx))
        deliver(xlsx, send_to, f"Операції за {d['month']}")

    if as_json:
        print(json.dumps({**made, "data": d}, ensure_ascii=False))
    else:
        print(text)
        for f in made["files"]:
            print(f)
    return made


def main() -> None:
    p = argparse.ArgumentParser(
        description="Місячний фінансовий звіт за єдиним шаблоном")
    p.add_argument("--date", dest="anchor", help="YYYY-MM (default: минулий закритий місяць)")
    p.add_argument("--send-to", dest="send_to", metavar="CHAT_ID",
                   help="надіслати PDF і Excel у цей Telegram-чат")
    p.add_argument("--no-pdf", action="store_true")
    p.add_argument("--no-xlsx", action="store_true")
    p.add_argument("--json", action="store_true", help="машинний вивід разом з даними")
    args = p.parse_args()
    anchor = args.anchor or last_closed_month()
    if len(anchor) != 7 or anchor[4] != "-":
        print(f"--date чекає YYYY-MM (напр. 2026-08), а не «{anchor}»", file=sys.stderr)
        sys.exit(2)
    build(anchor, send_to=args.send_to, want_pdf=not args.no_pdf,
          want_xlsx=not args.no_xlsx, as_json=args.json)


if __name__ == "__main__":
    main()
