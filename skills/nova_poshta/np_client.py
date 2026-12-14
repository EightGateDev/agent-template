#!/usr/bin/env python3
"""Нова пошта — офіційний API 2.0 (api.novaposhta.ua) від імені відправника-клієнта.

  np_client.py status                       ключ + профіль відправника; друкує STATE=
  np_client.py learn [--days 30]            звички відправника з його ж ТТН → profile.json
  np_client.py city <назва> [--area обл]    знайти населений пункт так, як його пише НП
  np_client.py warehouses <місто> [--number N] [--find текст] [--area обл]
  np_client.py price --city C [--size 40x50 | --dims 50x40x3 --weight 2] [--cod 870 | --cost 200]
  np_client.py create --last Прізвище --first Імʼя [--middle По-батькові] --phone 0XXXXXXXXX
                      --city C --warehouse N (--cod СУМА | --prepaid [--cost 200])
                      [--size 40x50 | --dims 50x40x3 --weight 2] [--description Товар]
                      [--payer Recipient|Sender] [--payment Cash|NonCash] [--order ID] [--confirm]
  np_client.py track <ТТН> [<ТТН> …] [--phone 380…]
  np_client.py list [--days 1] [--state created|transit|arrived|received|refused]
  np_client.py delete <ТТН> --confirm       лише поки посилку не здано на відділення
  np_client.py redirect-check <ТТН>         чи можна переадресувати і куди їде зараз
  np_client.py redirect <ТТН> --city C --warehouse N [--last … --first … --phone …] [--confirm]
  np_client.py label <ТТН> [--kind marking|document]   PDF для друку → шлях до файлу
  np_client.py intl-price --country CZ --city Praha --seat 50x60 [--seat 80x100x3:6 …]
                      [--payer Sender|Recipient] [--cost 200] [--combined] [--division ID]
                                            МІЖНАРОДНА доставка (Nova Post) — лише розрахунок
  np_client.py intl-divisions --country CZ --city Brno   відділення Nova Post за кордоном

Будь-яка команда, що СТВОРЮЄ або ЗМІНЮЄ щось в акаунті НП (create / delete / redirect), без
--confirm лише показує, що саме зробила б, і нічого не відправляє. Ключ клієнта не друкується
ніколи — навіть посилання на PDF містить його, тому label качає файл сам і віддає шлях.

Ключ: NOVA_POSHTA_API_KEY (env процесу, інакше <агент>/.env, інакше
~/.claude/channels/telegram/.env). Той самий ключ відкриває і міжнародний API Nova Post
(api.novapost.com/v.1.0): ключ → JWT на годину. Стан: <агент>/data/nova_poshta/ (profile.json, created.jsonl).
Без сторонніх пакетів — лише stdlib.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

for _s in (sys.stdout, sys.stderr):
    if "utf" not in (getattr(_s, "encoding", "") or "utf-8").lower():
        try:
            _s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

API_URL = "https://api.novaposhta.ua/v2.0/json/"
PRINT_URL = "https://my.novaposhta.ua/orders/{kind}/orders[]/{ttn}/type/pdf/apiKey/{key}"
PRINT_KINDS = {"marking": "printMarking100x100", "document": "printDocument"}
INTL_URL = "https://api.novapost.com/v.1.0"

AGENT_DIR = Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[2])
DATA_DIR = AGENT_DIR / "data" / "nova_poshta"
PROFILE = DATA_DIR / "profile.json"
CREATED = DATA_DIR / "created.jsonl"
INTL_STATE = DATA_DIR / "intl.json"
FILES_DIR = AGENT_DIR / "files" / "nova_poshta"

# StatusCode з TrackingDocument → людська група для `list --state`.
STATE_GROUPS = {
    "created": {"1"},
    "transit": {"4", "5", "6", "41", "101", "104", "112"},
    "arrived": {"7", "8"},
    "received": {"9", "10", "11"},
    "refused": {"102", "103", "108"},
    "deleted": {"2"},
}
CYR_NAME = re.compile(r"^[А-ЩЬЮЯҐЄІЇа-щьюяґєії'’ʼ\- ]{2,}$")


class NPError(Exception):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


# ── key + transport ──────────────────────────────────────────────────────────

def load_key() -> str:
    key = (os.environ.get("NOVA_POSHTA_API_KEY") or "").strip()
    if key:
        return key
    for env in (AGENT_DIR / ".env", Path.home() / ".claude/channels/telegram/.env"):
        try:
            for line in env.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("NOVA_POSHTA_API_KEY="):
                    val = line.split("=", 1)[1].strip().strip('"').strip("'")
                    if val:
                        return val
        except OSError:
            continue
    raise NPError("STATE=no_key\nКлюча НП немає (NOVA_POSHTA_API_KEY). Див. skills/nova_poshta/SETUP.md "
                  "— ключ бере власник у кабінеті НП: Налаштування → Безпека → API-ключ.", 3)


def _post(payload: dict, timeout: int = 40) -> dict:
    req = urllib.request.Request(API_URL, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def call(model: str, method: str, props: dict | None = None, key: str | None = None) -> dict:
    """One API call. Returns the raw response; raises NPError on transport or NP errors."""
    payload = {"apiKey": key or load_key(), "modelName": model, "calledMethod": method,
               "methodProperties": props or {}}
    last = None
    for attempt in range(4):
        try:
            resp = _post(payload)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = e
            time.sleep(1.5 * (attempt + 1))
            continue
        # NP throttles bursts («To many requests» — sic) with success=false. A paged `list` or
        # `learn` trips it easily; it is a wait, not a failure.
        if any("many requests" in str(e).lower() for e in (resp.get("errors") or [])):
            last = "To many requests"
            time.sleep(3 * (attempt + 1))
            continue
        break
    else:
        raise NPError(f"❌ НП не відповідає ({last}). Спробуй ще раз за хвилину.")
    errs = [str(e) for e in (resp.get("errors") or [])]
    if not resp.get("success") or errs:
        joined = "; ".join(errs) or "success=false без тексту помилки"
        if re.search(r"api ?key|apikey|ключ", joined, re.I):
            raise NPError(f"STATE=bad_key\n❌ НП відхиляє ключ: {joined}", 3)
        raise NPError(f"❌ НП: {joined}")
    return resp


def call_paged(model: str, method: str, props: dict, max_pages: int = 30) -> list[dict]:
    out: list[dict] = []
    for page in range(1, max_pages + 1):
        resp = call(model, method, {**props, "Page": str(page), "Limit": "100"})
        data = resp.get("data") or []
        out.extend(data)
        total = int((resp.get("info") or {}).get("totalCount") or 0)
        if len(data) < 100 or (total and len(out) >= total):
            break
    return out



# ── international (Nova Post API v.1.0) ──────────────────────────────────────
# Інший API, ніж внутрішній 2.0: REST + JWT. Ключ той самий — він міняється на JWT (1 год).

def _intl_http(method: str, path: str, body: dict | None = None, query: dict | None = None,
               jwt: str | None = None, timeout: int = 40) -> dict:
    url = INTL_URL + path + ("?" + urllib.parse.urlencode(query, doseq=True) if query else "")
    headers = {"Accept": "application/json", "User-Agent": "nova-poshta-agent/1.0"}
    if jwt:
        headers["Authorization"] = jwt
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers, method=method),
                                        timeout=timeout) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", "replace")
            try:
                errs = (json.loads(raw).get("errors") or {})
                text = "; ".join(str(v) for v in (errs.values() if isinstance(errs, dict) else errs)) or raw[:300]
            except (json.JSONDecodeError, AttributeError):
                text = raw[:300]
            if e.code >= 500:
                last = f"HTTP {e.code}"
                time.sleep(2 * (attempt + 1))
                continue
            raise NPError(f"❌ Nova Post ({e.code}): {text}", 3 if e.code in (401, 403) else 1) from None
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as e:
            last = type(e).__name__
            time.sleep(2 * (attempt + 1))
    raise NPError(f"❌ Nova Post не відповідає ({last}). Спробуй ще раз за хвилину.")


def intl_jwt() -> str:
    try:
        jwt = _intl_http("GET", "/clients/authorization", query={"apiKey": load_key()}).get("jwt")
    except NPError as e:
        if e.code == 3 or "apiKey" in str(e) or "api key" in str(e).lower():
            raise NPError("STATE=intl_no_access\n❌ Ключ НП не відкриває міжнародний API Nova Post. "
                          "Внутрішні команди працюють як були; для міжнародних потрібен окремий ключ — "
                          "повідом власника.", 3) from None
        raise
    if not jwt:
        raise NPError("❌ Nova Post не видала токен доступу. Спробуй ще раз за хвилину.")
    return jwt


# ── small pure helpers (unit-tested) ─────────────────────────────────────────

def normalize_phone(raw: str) -> str:
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("0") and len(digits) == 10:
        digits = "38" + digits
    elif len(digits) == 9:
        digits = "380" + digits
    if not re.fullmatch(r"380\d{9}", digits):
        raise NPError(f"❌ Телефон «{raw}» не схожий на український мобільний (потрібно 380XXXXXXXXX).", 2)
    return digits


def mask_phone(p: str | None) -> str:
    p = p or ""
    return p[:5] + "***" + p[-2:] if len(p) >= 9 else p


def check_name(part: str, label: str) -> str:
    part = (part or "").strip()
    if not CYR_NAME.match(part):
        raise NPError(f"❌ {label} «{part}» — НП приймає лише кирилицю (як у паспорті). "
                      f"Уточни в клієнта, не транслітеруй навмання.", 2)
    return part


def parse_dims(s: str) -> tuple[float, float, float]:
    m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*[xхX×*]\s*(\d+(?:[.,]\d+)?)\s*[xхX×*]\s*(\d+(?:[.,]\d+)?)\s*", s or "")
    if not m:
        raise NPError(f"❌ Габарити «{s}» — формат ШxДxВ у см, напр. 50x40x3.", 2)
    return tuple(float(v.replace(",", ".")) for v in m.groups())  # type: ignore[return-value]


def _num(v) -> str:
    f = float(v)
    return str(int(f)) if f.is_integer() else f"{f:g}"


def preset_name(w, l, h, kg, names_taken: set[str]) -> str:
    """Named after the painting: short side first. A second box of the same size gets its
    height, a third its weight — the agent picks by name, so names must stay unique."""
    a, b = sorted((int(float(w)), int(float(l))))
    for name in (f"{a}x{b}", f"{a}x{b}-h{_num(h)}", f"{a}x{b}-h{_num(h)}-{_num(kg)}kg"):
        if name not in names_taken:
            return name
    return f"{a}x{b}-h{_num(h)}-{_num(kg)}kg-{len(names_taken)}"


def seat_from(size: str | None, dims: str | None, weight: str | None, profile: dict) -> dict:
    """OptionsSeat entry: a learned preset by name, or explicit dims + weight."""
    if size:
        presets = profile.get("presets") or {}
        key = size.lower().replace("х", "x").replace("×", "x").replace(" ", "")
        if key not in presets:
            a = re.fullmatch(r"(\d+)x(\d+)", key)
            alt = f"{min(int(a[1]), int(a[2]))}x{max(int(a[1]), int(a[2]))}" if a else None
            if alt and alt in presets:
                key = alt
            else:
                raise NPError(f"❌ Розміру «{size}» немає серед звичних: {', '.join(presets) or '—'}. "
                              f"Передай --dims ШxДxВ і --weight кг.", 2)
        p = presets[key]
        # НП міряє width як меншу сторону: 100×70 з width=100 відхиляє.
        sw, sl = sorted((float(p["w"]), float(p["l"])))
        return {"volumetricWidth": _num(sw), "volumetricLength": _num(sl), "volumetricHeight": p["h"],
                "weight": p["weight"]}
    if dims and weight:
        w, l, h = parse_dims(dims)
        w, l = sorted((w, l))
        return {"volumetricWidth": _num(w), "volumetricLength": _num(l), "volumetricHeight": _num(h),
                "weight": _num(float(str(weight).replace(",", ".")))}
    raise NPError("❌ Потрібен розмір: --size (звичний пресет) або --dims ШxДxВ разом з --weight.", 2)


def money(cod: str | None, prepaid: bool, cost: str | None, profile: dict) -> tuple[str, str]:
    """→ (Cost = оголошена вартість, AfterpaymentOnGoodsCost або '')."""
    if bool(cod) == bool(prepaid):
        raise NPError("❌ Вкажи рівно одне: --cod СУМА (контроль оплати / післяплата) або --prepaid "
                      "(замовлення вже оплачене).", 2)
    if cod:
        amount = _num(float(str(cod).replace(",", ".")))
        return (_num(float(cost)) if cost else amount), amount
    declared = cost or (profile.get("defaults") or {}).get("prepaid_cost") or "200"
    return _num(float(str(declared).replace(",", "."))), ""


def build_document(profile: dict, recipient: dict, city_ref: str, warehouse_ref: str, seat: dict,
                   cost: str, afterpay: str, description: str | None, payer: str | None,
                   payment: str | None, today: date | None = None) -> dict:
    s = profile["sender"]
    d = profile.get("defaults") or {}
    doc = {
        "PayerType": payer or d.get("payer_type") or "Recipient",
        "PaymentMethod": payment or d.get("payment_method") or "Cash",
        "DateTime": (today or date.today()).strftime("%d.%m.%Y"),
        "CargoType": d.get("cargo_type") or "Parcel",
        "Weight": seat["weight"],
        "ServiceType": "WarehouseWarehouse",
        "SeatsAmount": "1",
        "Description": description or d.get("description") or "Товар",
        "Cost": cost,
        "CitySender": s["city_ref"],
        "Sender": s["counterparty_ref"],
        "SenderAddress": s["address_ref"],
        "ContactSender": s["contact_ref"],
        "SendersPhone": s["phone"],
        "CityRecipient": city_ref,
        "Recipient": recipient["counterparty_ref"],
        "RecipientAddress": warehouse_ref,
        "ContactRecipient": recipient["contact_ref"],
        "RecipientsPhone": recipient["phone"],
        "OptionsSeat": [seat],
    }
    if afterpay:
        doc["AfterpaymentOnGoodsCost"] = afterpay
    return doc


def learn_profile(docs: list[dict], sender_name: str = "", contact_name: str = "") -> dict:
    """Sender refs + defaults + size presets from the account's own recent waybills."""
    if not docs:
        raise NPError("❌ За цей період в акаунті немає жодної ТТН — нема з чого вчитись. "
                      "Збільш --days або заповни профіль разом із власником.", 2)
    addr = Counter(x.get("SenderAddress") for x in docs if x.get("SenderAddress")).most_common(1)[0][0]
    ref_doc = next(x for x in docs if x.get("SenderAddress") == addr)
    mode = lambda k: (Counter(str(x.get(k)) for x in docs if x.get(k) not in (None, "")).most_common(1) or [(None, 0)])[0][0]  # noqa: E731
    prepaid_costs = Counter(_num(x["Cost"]) for x in docs
                            if x.get("Cost") and float(x.get("AfterpaymentOnGoodsCost") or 0) == 0)
    # 60×50 and 50×60 are the same box typed two ways — count them as one.
    combos = Counter()
    for x in docs:
        o = (x.get("OptionsSeat") or [{}])[0] or {}
        if o.get("volumetricWidth") and o.get("volumetricLength") and o.get("weight"):
            w, l = sorted((float(o["volumetricWidth"]), float(o["volumetricLength"])), reverse=True)
            combos[(_num(w), _num(l), _num(o.get("volumetricHeight") or 1), _num(o["weight"]))] += 1
    presets: dict[str, dict] = {}
    for (w, l, h, kg), n in combos.most_common(15):
        if n < 2:
            continue
        name = preset_name(w, l, h, kg, set(presets))
        presets[name] = {"w": w, "l": l, "h": h, "weight": kg, "seen": n}
    cod_share = sum(1 for x in docs if float(x.get("AfterpaymentOnGoodsCost") or 0) > 0) / len(docs)
    return {
        "learned_at": datetime.now().isoformat(timespec="seconds"),
        "docs_analyzed": len(docs),
        "sender": {
            "name": sender_name or ref_doc.get("SenderDescription") or "",
            "contact_name": contact_name,
            "counterparty_ref": ref_doc.get("Sender"),
            "contact_ref": ref_doc.get("ContactSender"),
            "city_ref": ref_doc.get("CitySender"),
            "city": ref_doc.get("CitySenderDescription") or "",
            "address_ref": addr,
            "address": ref_doc.get("SenderAddressDescription") or "",
            "phone": ref_doc.get("SendersPhone"),
        },
        "defaults": {
            "payer_type": mode("PayerType") or "Recipient",
            "payment_method": mode("PaymentMethod") or "Cash",
            "cargo_type": mode("CargoType") or "Parcel",
            "description": mode("Description") or "Товар",
            "prepaid_cost": (prepaid_costs.most_common(1) or [("200", 0)])[0][0],
            "cod_share": round(cod_share, 2),
        },
        "presets": presets,
    }



def intl_seat(spec: str, profile: dict) -> dict:
    """--seat: звичний пресет («50x60») або «ДxШxВ:кг» у см/кг («80x100x3:6») → см + кг."""
    spec = (spec or "").strip()
    if ":" in spec:
        dims, kg = spec.rsplit(":", 1)
        a, b, c = parse_dims(dims)
        try:
            weight = float(kg.replace(",", "."))
        except ValueError:
            raise NPError(f"❌ Вага в «{spec}» — число в кг після двокрапки, напр. 80x100x3:6.", 2) from None
    else:
        try:
            p = seat_from(spec, None, None, profile)
        except NPError:
            raise NPError(f"❌ Розміру «{spec}» немає серед звичних "
                          f"({', '.join(profile.get('presets') or {}) or '—'}). Нестандарт — "
                          f"«ДxШxВ:кг» у см і кг, напр. --seat 80x100x3:6.", 2) from None
        a, b, c = (float(p["volumetricLength"]), float(p["volumetricWidth"]), float(p["volumetricHeight"]))
        weight = float(p["weight"])
    if min(a, b, c) <= 0 or weight <= 0:
        raise NPError(f"❌ «{spec}»: розміри й вага мають бути більші за нуль.", 2)
    l, w, h = sorted((a, b, c), reverse=True)
    return {"label": f"{_num(l)}×{_num(w)}×{_num(h)} см, {_num(weight)} кг", "l": l, "w": w, "h": h, "kg": weight}


def intl_combined(seats: list[dict]) -> dict:
    """Усі місця в одну коробку: найбільша площа, товщини й ваги складаються. Оцінка, не пакування."""
    l = max(s["l"] for s in seats)
    w = max(s["w"] for s in seats)
    h = sum(s["h"] for s in seats)
    kg = sum(s["kg"] for s in seats)
    l, w, h = sorted((l, w, h), reverse=True)
    return {"label": f"одна коробка ≈{_num(l)}×{_num(w)}×{_num(h)} см, {_num(kg)} кг", "l": l, "w": w, "h": h, "kg": kg}


def intl_parcel(seat: dict, insurance: float, row: int = 1) -> dict:
    """Місце для /shipments/calculations: мм і грами; вагу НП приймає з кроком 10 г (вниз)."""
    l, w, h = (int(round(seat[k] * 10)) for k in ("l", "w", "h"))
    return {"cargoCategory": "parcel", "insuranceCost": round(float(insurance), 2), "rowNumber": row,
            "length": l, "width": w, "height": h,
            "actualWeight": max(10, int(round(seat["kg"] * 1000)) // 10 * 10),
            "volumetricWeight": l * w * h // 4000}


def intl_fits(division: dict, seat: dict) -> bool:
    lim = [division.get(k) for k in ("maxLengthPlaceRecipient", "maxWidthPlaceRecipient", "maxHeightPlaceRecipient")]
    if all(lim):
        if any(s * 10 > m for s, m in zip((seat["l"], seat["w"], seat["h"]), sorted(lim, reverse=True))):
            return False
    wmax = division.get("maxWeightPlaceRecipient")
    return not (wmax and seat["kg"] * 1000 > wmax)


def intl_pick_division(items: list[dict], seats: list[dict]) -> dict | None:
    working = [d for d in items if str(d.get("status") or "Working") == "Working"]
    return next((d for d in working if all(intl_fits(d, s) for s in seats)), None)


def intl_quote(resp: dict) -> dict:
    """Відповідь калькулятора → {total, currency, tariff, date, customs, lines}. Нульові рядки
    (страхування з cost 0 тощо) лишаються в lines лише як пояснення."""
    lines, total, cur, tariff = [], 0.0, "", ""
    for sv in resp.get("services") or []:
        cost = float(sv.get("cost") or 0)
        cur = cur or sv.get("currencyCode") or ""
        tariff = tariff or sv.get("deliveryTypeName") or ""
        if cost:
            total += cost
            lines.append(f"{sv.get('serviceName') or sv.get('deliveryTypeName') or 'доставка'}: {_num(cost)} "
                         f"{sv.get('currencyCode') or ''}".strip())
    customs = sum(float(sv.get(k) or 0) for sv in resp.get("services") or []
                  for k in ("recipientPayerFeesCustomsCost", "senderPayerFeesCustomsCost"))
    raw_date = str(resp.get("scheduledDeliveryDate") or "")[:10]
    when = ""
    if raw_date:
        try:
            when = datetime.strptime(raw_date, "%Y-%m-%d").strftime("%d.%m.%Y")
        except ValueError:
            when = raw_date
    return {"total": total, "currency": cur, "tariff": tariff, "date": when, "customs": customs,
            "customs_note": resp.get("messageForFeesCustomsCost") or "", "lines": lines}


# ── state ────────────────────────────────────────────────────────────────────

def load_profile(required: bool = True) -> dict:
    try:
        return json.loads(PROFILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        if required:
            raise NPError("STATE=no_profile\nПрофілю відправника ще нема — спершу "
                          "`python skills/nova_poshta/np_client.py learn`.", 2)
        return {}


def _write_private(path: Path, text: str, append: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a" if append else "w", encoding="utf-8") as f:
        f.write(text)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def journal(event: dict) -> None:
    _write_private(CREATED, json.dumps({"ts": datetime.now().isoformat(timespec="seconds"), **event},
                                       ensure_ascii=False) + "\n", append=True)


def journal_rows() -> list[dict]:
    rows = []
    try:
        for line in CREATED.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    except OSError:
        pass
    return rows


def ttn_for_order(order: str) -> str | None:
    live: dict[str, str] = {}
    for r in journal_rows():
        if r.get("event") == "created" and r.get("order") == order:
            live[r["ttn"]] = order
        elif r.get("event") == "deleted":
            live.pop(r.get("ttn"), None)
    return next(iter(live), None)


# ── lookups ──────────────────────────────────────────────────────────────────

def find_city(name: str, area: str | None = None) -> dict:
    resp = call("Address", "searchSettlements", {"CityName": name.strip(), "Limit": "25", "Page": "1"})
    found = ((resp.get("data") or [{}])[0] or {}).get("Addresses") or []
    found = [a for a in found if a.get("DeliveryCity") and str(a.get("Warehouses") or "0") != "0"]
    if area:
        found = [a for a in found if area.lower().rstrip(".") in (a.get("Present") or "").lower()]
    exact = [a for a in found if (a.get("MainDescription") or "").lower() == name.strip().lower()]
    pick = exact if exact else found
    if len(pick) == 1:
        return pick[0]
    if not pick:
        raise NPError(f"❌ НП не знає населеного пункту «{name}» з відділеннями. Перевір назву "
                      f"(`city {name}`).", 2)
    opts = "\n".join(f"  • {a.get('Present')}" for a in pick[:10])
    raise NPError(f"❓ «{name}» — кілька варіантів, уточни область (--area):\n{opts}", 2)


def find_warehouse(city_ref: str, number: str) -> dict:
    resp = call("Address", "getWarehouses", {"CityRef": city_ref, "WarehouseId": str(number), "Limit": "5"})
    hits = [w for w in resp.get("data") or [] if str(w.get("Number")) == str(number)]
    if not hits:
        raise NPError(f"❌ У цьому місті нема відділення/поштомата №{number}. Список: "
                      f"`warehouses <місто> --find <вулиця>`.", 2)
    w = hits[0]
    if str(w.get("WarehouseStatus") or "Working") not in ("Working", ""):
        raise NPError(f"❌ №{number} зараз не працює ({w.get('WarehouseStatus')}). Обери інше.", 2)
    return w


def track_docs(numbers: list[str], phone: str | None) -> list[dict]:
    docs = [{"DocumentNumber": n.strip(), "Phone": phone or ""} for n in numbers]
    return call("TrackingDocument", "getStatusDocuments", {"Documents": docs}).get("data") or []


# ── commands ─────────────────────────────────────────────────────────────────

def cmd_status(a) -> int:
    key = load_key()
    resp = call("Counterparty", "getCounterparties", {"CounterpartyProperty": "Sender", "Page": "1"}, key)
    senders = resp.get("data") or []
    print("STATE=ok")
    for s in senders[:3]:
        print(f"Відправник: {s.get('Description')} ({s.get('OwnershipFormDescription') or s.get('CounterpartyType')})")
    prof = load_profile(required=False)
    if not prof:
        print("Профіль: ще не вивчено → `learn` (візьме відділення відправки, звичні розміри й оплату з останніх ТТН).")
        return 0
    s, d = prof["sender"], prof.get("defaults") or {}
    print(f"Відправляємо з: {s.get('city')}, {s.get('address')} · тел. {mask_phone(s.get('phone'))}")
    print(f"Звично: платить {'отримувач' if d.get('payer_type') == 'Recipient' else 'відправник'}, "
          f"{'готівка' if d.get('payment_method') == 'Cash' else 'безготівка'}, «{d.get('description')}», "
          f"передоплачені оголошуємо на {d.get('prepaid_cost')} грн, контроль оплати в {int(100 * (d.get('cod_share') or 0))}% ТТН")
    if prof.get("presets"):
        print("Розміри: " + ", ".join(f"{k} ({v['w']}×{v['l']}×{v['h']} см, {v['weight']} кг)"
                                      for k, v in prof["presets"].items()))
    print(f"(вивчено {prof.get('learned_at')}, {prof.get('docs_analyzed')} ТТН)")
    return 0


def cmd_learn(a) -> int:
    to = date.today()
    frm = to - timedelta(days=a.days)
    docs = call_paged("InternetDocument", "getDocumentList",
                      {"DateTimeFrom": frm.strftime("%d.%m.%Y"), "DateTimeTo": to.strftime("%d.%m.%Y")})
    docs = [x for x in docs if str(x.get("DeletionMark") or "0") in ("0", "False", "false", "")]
    sender = (call("Counterparty", "getCounterparties", {"CounterpartyProperty": "Sender", "Page": "1"})
              .get("data") or [{}])[0]
    contacts = call("Counterparty", "getCounterpartyContactPersons",
                    {"Ref": sender.get("Ref"), "Page": "1"}).get("data") or [] if sender.get("Ref") else []
    prof = learn_profile(docs, sender.get("Description") or "", (contacts[0].get("Description") if contacts else ""))
    _write_private(PROFILE, json.dumps(prof, ensure_ascii=False, indent=2) + "\n")
    print(f"✅ Профіль вивчено з {prof['docs_analyzed']} ТТН за {a.days} дн. → {PROFILE}")
    return cmd_status(a)


def cmd_city(a) -> int:
    resp = call("Address", "searchSettlements", {"CityName": a.name, "Limit": "15", "Page": "1"})
    found = ((resp.get("data") or [{}])[0] or {}).get("Addresses") or []
    if a.area:
        found = [x for x in found if a.area.lower() in (x.get("Present") or "").lower()]
    if a.json:
        print(json.dumps(found, ensure_ascii=False, indent=1))
        return 0
    if not found:
        print(f"Нічого не знайдено за «{a.name}».")
        return 2
    for x in found:
        print(f"• {x.get('Present')} — відділень/поштоматів: {x.get('Warehouses')}")
    return 0


def cmd_warehouses(a) -> int:
    city = find_city(a.city, a.area)
    props = {"CityRef": city["DeliveryCity"], "Limit": "50", "Page": "1"}
    if a.number:
        props["WarehouseId"] = str(a.number)
    if a.find:
        props["FindByString"] = a.find
    rows = call("Address", "getWarehouses", props).get("data") or []
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    print(f"{city.get('Present')}: {len(rows)} знайдено")
    for w in rows[:50]:
        lim = w.get("PlaceMaxWeightAllowed")
        print(f"• №{w.get('Number')} {w.get('Description')}" + (f" (до {lim} кг/місце)" if lim and lim != "0" else ""))
    return 0 if rows else 2


def cmd_price(a) -> int:
    prof = load_profile()
    city = find_city(a.city, a.area)
    seat = seat_from(a.size, a.dims, a.weight, prof)
    cost, afterpay = money(a.cod, not a.cod, a.cost, prof)
    # Sender is optional for a plain quote but REQUIRED once контроль оплати is in it
    # («Sender not selected») — the fee depends on the sender's contract.
    props = {"Sender": prof["sender"]["counterparty_ref"],
             "CitySender": prof["sender"]["city_ref"], "CityRecipient": city["DeliveryCity"],
             "Weight": seat["weight"], "ServiceType": "WarehouseWarehouse", "Cost": cost,
             "CargoType": (prof.get("defaults") or {}).get("cargo_type") or "Parcel",
             "SeatsAmount": "1", "OptionsSeat": [seat]}
    if afterpay:
        props["AfterpaymentOnGoodsCost"] = afterpay
    p = (call("InternetDocument", "getDocumentPrice", props).get("data") or [{}])[0]
    when = _delivery_date(prof["sender"]["city_ref"], city["DeliveryCity"])
    print(f"Доставка {prof['sender'].get('city')} → {city.get('Present')}: {p.get('Cost')} грн"
          + (f" + комісія контролю оплати {p.get('CostAfterpaymentOnGoodsCost')} грн"
             if p.get("CostAfterpaymentOnGoodsCost") else "")
          + f" (оголошена вартість {cost} грн, {seat['weight']} кг)"
          + (f"; орієнтовно прибуде {when}" if when else ""))
    return 0


def _delivery_date(city_from: str, city_to: str) -> str:
    try:
        d = (call("InternetDocument", "getDocumentDeliveryDate",
                  {"DateTime": date.today().strftime("%d.%m.%Y"), "ServiceType": "WarehouseWarehouse",
                   "CitySender": city_from, "CityRecipient": city_to}).get("data") or [{}])[0]
        raw = (d.get("DeliveryDate") or {}).get("date") or ""
        return raw[:10]
    except NPError:
        return ""


def cmd_create(a) -> int:
    prof = load_profile()
    if a.order:
        existing = ttn_for_order(a.order)
        if existing and not a.force:
            raise NPError(f"⛔ Для замовлення {a.order} ТТН уже є: {existing}. Другу не створюю "
                          f"(якщо справді треба — --force після згоди власника).", 2)
    last = check_name(a.last, "Прізвище")
    first = check_name(a.first, "Імʼя")
    middle = check_name(a.middle, "По батькові") if a.middle else ""
    phone = normalize_phone(a.phone)
    seat = seat_from(a.size, a.dims, a.weight, prof)
    cost, afterpay = money(a.cod, a.prepaid, a.cost, prof)
    city = find_city(a.city, a.area)
    wh = find_warehouse(city["DeliveryCity"], a.warehouse)
    lim = float(wh.get("PlaceMaxWeightAllowed") or 0)
    if lim and float(seat["weight"]) > lim:
        raise NPError(f"❌ №{a.warehouse} приймає до {_num(lim)} кг на місце, а посилка {seat['weight']} кг. "
                      f"Обери інше відділення.", 2)
    summary = (f"{last} {first}{(' ' + middle) if middle else ''}, {mask_phone(phone)} → {city.get('Present')}, "
               f"{wh.get('Description')}\n"
               f"  {seat['volumetricWidth']}×{seat['volumetricLength']}×{seat['volumetricHeight']} см, "
               f"{seat['weight']} кг · «{a.description or (prof.get('defaults') or {}).get('description')}» · "
               f"оголошена {cost} грн · "
               + (f"контроль оплати {afterpay} грн" if afterpay else "передоплата, без контролю оплати")
               + f" · доставку платить {'отримувач' if (a.payer or (prof.get('defaults') or {}).get('payer_type')) == 'Recipient' else 'відправник'}")
    if not a.confirm:
        print("DRY-RUN — нічого не створено. Буде ТТН:\n  " + summary)
        print("Якщо все вірно і власник погодив (або діє його правило автостворення) — повтори з --confirm.")
        return 0
    rec = (call("Counterparty", "save", {"FirstName": first, "MiddleName": middle, "LastName": last,
                                          "Phone": phone, "Email": "", "CounterpartyType": "PrivatePerson",
                                          "CounterpartyProperty": "Recipient"}).get("data") or [{}])[0]
    contact = ((rec.get("ContactPerson") or {}).get("data") or [{}])[0]
    if not rec.get("Ref") or not contact.get("Ref"):
        raise NPError("❌ НП не повернула отримувача (Counterparty.save без Ref) — ТТН не створено.")
    doc = build_document(prof, {"counterparty_ref": rec["Ref"], "contact_ref": contact["Ref"], "phone": phone},
                         city["DeliveryCity"], wh["Ref"], seat, cost, afterpay, a.description, a.payer, a.payment)
    res = (call("InternetDocument", "save", doc).get("data") or [{}])[0]
    ttn = res.get("IntDocNumber")
    if not ttn:
        raise NPError("❌ НП не повернула номер ТТН — перевір `list --days 1`, перш ніж створювати ще раз.")
    journal({"event": "created", "ttn": ttn, "ref": res.get("Ref"), "order": a.order or "",
             "recipient": f"{last} {first}", "phone": phone, "city": city.get("Present"),
             "warehouse": wh.get("Description"), "cost": cost, "afterpay": afterpay,
             "delivery_cost": res.get("CostOnSite"), "eta": res.get("EstimatedDeliveryDate")})
    print(f"✅ ТТН {ttn}\n  {summary}\n  доставка ≈ {res.get('CostOnSite')} грн · орієнтовно прибуде "
          f"{(res.get('EstimatedDeliveryDate') or '')[:10]}")
    return 0


def _fmt_track(t: dict) -> str:
    lines = [f"ТТН {t.get('Number')}: {t.get('Status')}"]
    if t.get("CitySender") or t.get("CityRecipient"):
        lines.append(f"  {t.get('CitySender') or '?'} → {t.get('CityRecipient') or '?'}"
                     + (f", {t.get('WarehouseRecipient')}" if t.get("WarehouseRecipient") else ""))
    if t.get("ScheduledDeliveryDate") and str(t.get("StatusCode")) not in STATE_GROUPS["received"]:
        lines.append(f"  планова дата: {t.get('ScheduledDeliveryDate')}")
    if t.get("RecipientDateTime"):
        lines.append(f"  отримано: {t.get('RecipientDateTime')}")
    if float(t.get("AfterpaymentOnGoodsCost") or 0) > 0:
        lines.append(f"  контроль оплати: {t.get('AfterpaymentOnGoodsCost')} грн")
    if t.get("AmountToPay") not in (None, "", "0", 0):
        lines.append(f"  до сплати при отриманні: {t.get('AmountToPay')} грн")
    if t.get("DaysStorageCargo"):
        lines.append(f"  зберігання: {t.get('DaysStorageCargo')} дн.")
    lines.append(f"  переадресація: {'можлива' if t.get('PossibilityCreateRedirecting') else 'недоступна'}")
    return "\n".join(lines)


def cmd_track(a) -> int:
    prof = load_profile(required=False)
    phone = normalize_phone(a.phone) if a.phone else (prof.get("sender") or {}).get("phone")
    rows = track_docs(a.ttn, phone)
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=1))
        return 0
    for t in rows:
        print(_fmt_track(t))
    return 0


def cmd_list(a) -> int:
    to = date.today()
    frm = to - timedelta(days=max(0, a.days - 1))
    docs = call_paged("InternetDocument", "getDocumentList",
                      {"DateTimeFrom": frm.strftime("%d.%m.%Y"), "DateTimeTo": to.strftime("%d.%m.%Y")})
    if a.state:
        codes = STATE_GROUPS[a.state]
        docs = [x for x in docs if str(x.get("StateId")) in codes]
    if a.json:
        print(json.dumps(docs, ensure_ascii=False, indent=1))
        return 0
    by = Counter(x.get("StateName") for x in docs)
    print(f"ТТН за {a.days} дн.: {len(docs)}" + (f" (фільтр: {a.state})" if a.state else ""))
    for name, n in by.most_common():
        print(f"  {n} — {name}")
    for x in docs[:a.limit]:
        ap = float(x.get("AfterpaymentOnGoodsCost") or 0)
        print(f"• {x.get('IntDocNumber')} {str(x.get('DateTime'))[:16]} → {x.get('CityRecipientDescription')}, "
              f"{str(x.get('RecipientAddressDescription') or '')[:40]} · {_num(x.get('Cost') or 0)} грн"
              + (f" · КО {_num(ap)}" if ap else "") + f" · {x.get('StateName')}")
    if len(docs) > a.limit:
        print(f"… ще {len(docs) - a.limit} (--limit або --json)")
    return 0


def _document_ref(ttn: str) -> str | None:
    """InternetDocument.delete wants the DOCUMENT Ref. Tracking's RefEW is all zeros for a waybill
    that was never handed over (observed live), so use our own journal first, then
    the account's document list."""
    for r in reversed(journal_rows()):
        if r.get("event") == "created" and r.get("ttn") == ttn and r.get("ref"):
            return r["ref"]
    to = date.today()
    docs = call_paged("InternetDocument", "getDocumentList",
                      {"DateTimeFrom": (to - timedelta(days=30)).strftime("%d.%m.%Y"), "DateTimeTo": to.strftime("%d.%m.%Y")})
    return next((d.get("Ref") for d in docs if str(d.get("IntDocNumber")) == str(ttn)), None)


def cmd_delete(a) -> int:
    prof = load_profile(required=False)
    t = (track_docs([a.ttn], (prof.get("sender") or {}).get("phone")) or [{}])[0]
    if str(t.get("StatusCode")) != "1":
        raise NPError(f"⛔ ТТН {a.ttn} уже в русі («{t.get('Status')}») — видалити не можна. "
                      f"Варіанти: переадресація (`redirect-check`) або відмова/повернення через менеджера.", 2)
    if not a.confirm:
        print(f"DRY-RUN — ТТН {a.ttn} ще не здана на відділення, її можна видалити. Повтори з --confirm.")
        return 0
    ref = _document_ref(a.ttn)
    if not ref:
        raise NPError(f"❌ Не знайшов ТТН {a.ttn} серед документів акаунта за 30 днів — видаляти нічого.", 2)
    call("InternetDocument", "delete", {"DocumentRefs": ref})
    journal({"event": "deleted", "ttn": a.ttn})
    print(f"✅ ТТН {a.ttn} видалено.")
    return 0


def cmd_redirect_check(a) -> int:
    prof = load_profile(required=False)
    t = (track_docs([a.ttn], (prof.get("sender") or {}).get("phone")) or [{}])[0]
    print(_fmt_track(t))
    try:
        data = call("AdditionalService", "checkPossibilityForRedirecting", {"Number": a.ttn}).get("data") or []
    except NPError as e:
        print(f"Переадресація: НП відповіла — {e}")
        return 2
    for d in data:
        print(f"Можна переадресувати. Зараз: {d.get('CityRecipientDescription') or d.get('SettlementRecipientDescription')}, "
              f"{d.get('WarehouseDescription') or d.get('AddressDescription')} · отримувач {d.get('RecipientName')} "
              f"{mask_phone(d.get('PhoneRecipient'))} · платить {d.get('PayerType')}/{d.get('PaymentMethod')}")
    return 0 if data else 2


def cmd_redirect(a) -> int:
    prof = load_profile()
    t = (track_docs([a.ttn], prof["sender"].get("phone")) or [{}])[0]
    if not t.get("PossibilityCreateRedirecting"):
        raise NPError(f"⛔ НП не дозволяє переадресацію для {a.ttn} у статусі «{t.get('Status')}».", 2)
    city = find_city(a.city, a.area)
    wh = find_warehouse(city["DeliveryCity"], a.warehouse)
    chk = (call("AdditionalService", "checkPossibilityForRedirecting", {"Number": a.ttn}).get("data") or [{}])[0]
    name = f"{check_name(a.last, 'Прізвище')} {check_name(a.first, 'Імʼя')}" if a.last and a.first \
        else (chk.get("RecipientName") or "")
    phone = normalize_phone(a.phone) if a.phone else (chk.get("PhoneRecipient") or "")
    order = {"OrderType": "orderRedirecting", "IntDocNumber": a.ttn, "Customer": "Sender",
             "ServiceType": "WarehouseWarehouse", "RecipientWarehouse": wh["Ref"],
             "Recipient": chk.get("CounterpartyRecipientRef") or "", "RecipientContactName": name,
             "RecipientPhone": phone, "PayerType": a.payer or "Recipient", "PaymentMethod": "Cash",
             "Note": a.note or ""}
    summary = f"{a.ttn} → {city.get('Present')}, {wh.get('Description')} · {name}, {mask_phone(phone)}"
    if not a.confirm:
        print("DRY-RUN — переадресацію НЕ замовлено (це платна послуга НП). Буде:\n  " + summary)
        print("Після згоди власника — повтори з --confirm.")
        return 0
    res = (call("AdditionalService", "save", order).get("data") or [{}])[0]
    journal({"event": "redirected", "ttn": a.ttn, "to": summary, "order_ref": res.get("Ref"),
             "order_number": res.get("Number")})
    print(f"✅ Заявку на переадресацію створено ({res.get('Number') or res.get('Ref')}): {summary}")
    return 0


def cmd_label(a) -> int:
    key = load_key()
    url = PRINT_URL.format(kind=PRINT_KINDS[a.kind], ttn=re.sub(r"\D", "", a.ttn), key=key)
    try:
        with urllib.request.urlopen(urllib.request.Request(url), timeout=60) as r:
            body = r.read()
    except urllib.error.URLError as e:
        raise NPError(f"❌ Не вдалось отримати PDF ({type(e).__name__}).") from None
    if not body.startswith(b"%PDF"):
        raise NPError("❌ НП повернула не PDF (ТТН не знайдена або не належить цьому акаунту).")
    out = Path(a.out) if a.out else FILES_DIR / f"{a.kind}_{re.sub(r'[^0-9]', '', a.ttn)}.pdf"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(body)
    print(out)
    return 0



CURRENCY_UA = {"UAH": "грн"}


def _intl_divisions(jwt: str, country: str, text: str, limit: int = 50) -> list[dict]:
    resp = _intl_http("GET", "/divisions", jwt=jwt,
                      query={"countryCodes[]": country, "textSearch": text, "limit": limit})
    return resp.get("items") or []


def intl_sender_division(jwt: str, prof: dict) -> dict:
    """Відділення відправки з профілю (внутрішній API) → його id в Nova Post. Кешується."""
    s = prof["sender"]
    try:
        cached = json.loads(INTL_STATE.read_text(encoding="utf-8")).get("sender_division") or {}
    except (OSError, json.JSONDecodeError):
        cached = {}
    if cached.get("for_address") == s.get("address_ref") and cached.get("id"):
        return cached
    addr = s.get("address") or ""
    num = re.search(r"№\s*(\d+)", addr)
    street = addr.split(":", 1)[-1].strip()
    street = re.sub(r"^(вул|просп|пров|пл|бульв|б-р|шосе)\.?\s+", "", street, flags=re.I)
    hits: list[dict] = []
    for text in (street, s.get("city") or ""):
        if not text:
            continue
        items = _intl_divisions(jwt, "UA", text, 100)
        hits = [d for d in items if num and re.search(rf"№\s*{num[1]}\b", d.get("name") or "")]
        if street and text == street and len(hits) > 1:
            hits = hits[:1]
        if hits:
            break
    if not hits:
        raise NPError(f"❌ Не знайшов у Nova Post відділення відправки «{addr}». Вкажи його явно: "
                      f"--from-division ID (`intl-divisions --country UA --city {s.get('city')}`).", 2)
    d = hits[0]
    out = {"id": d["id"], "number": d.get("number"), "name": d.get("name"), "for_address": s.get("address_ref")}
    _write_private(INTL_STATE, json.dumps({"sender_division": out}, ensure_ascii=False, indent=1) + "\n")
    return out


def cmd_intl_divisions(a) -> int:
    jwt = intl_jwt()
    items = _intl_divisions(jwt, a.country.upper(), a.city, 30)
    if a.json:
        print(json.dumps(items, ensure_ascii=False, indent=1))
        return 0
    if not items:
        print(f"Nova Post не знайшла відділень «{a.city}» у {a.country.upper()}. Назву міста пиши мовою "
              f"країни латиницею (Praha, Brno, Warszawa).")
        return 2
    for d in items[:30]:
        lim = [d.get(k) for k in ("maxLengthPlaceRecipient", "maxWidthPlaceRecipient", "maxHeightPlaceRecipient")]
        size = f" · місце до {'×'.join(str(int(x) // 10) for x in lim)} см" if all(lim) else ""
        kg = f", {int(d['maxWeightPlaceRecipient']) // 1000} кг" if d.get("maxWeightPlaceRecipient") else ""
        print(f"• id {d.get('id')} · {d.get('name')} — {d.get('address')}{size}{kg}"
              + ("" if str(d.get("status") or "Working") == "Working" else f" ({d.get('status')})"))
    return 0


def cmd_intl_price(a) -> int:
    country = a.country.strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", country) or country == "UA":
        raise NPError("❌ --country — дволітерний код країни отримувача (CZ, PL, DE…). По Україні — `price`.", 2)
    if not a.city and not a.division:
        raise NPError("❌ Потрібне місто отримувача (--city Praha) або id відділення (--division).", 2)
    prof = load_profile()
    seats = [intl_seat(x, prof) for x in a.seat]
    insurance = float(str(a.cost or (prof.get("defaults") or {}).get("prepaid_cost") or 200).replace(",", "."))
    jwt = intl_jwt()
    if a.from_division:
        snd = {"id": int(a.from_division), "name": f"id {a.from_division}"}
    else:
        snd = intl_sender_division(jwt, prof)
    variants = [("seat", s) for s in seats]
    if a.combined and len(seats) > 1:
        variants.append(("combined", intl_combined(seats)))
    if a.division:
        rcp = {"id": int(a.division), "name": f"id {a.division}", "address": ""}
    else:
        items = _intl_divisions(jwt, country, a.city)
        rcp = intl_pick_division(items, [s for _, s in variants]) or intl_pick_division(items, seats)
        if not rcp:
            raise NPError(f"❌ У {country} «{a.city}» Nova Post не знайшла відділення, що прийме такі місця. "
                          f"Список: `intl-divisions --country {country} --city {a.city}`; назву міста — "
                          f"латиницею мовою країни (Praha, Brno).", 2)
    raw, results = [], []
    for kind, seat in variants:
        body = {"payerType": a.payer, "parcels": [intl_parcel(seat, insurance)],
                "sender": {"countryCode": "UA", "divisionId": int(snd["id"])},
                "recipient": {"countryCode": country, "divisionId": int(rcp["id"])}}
        if a.types:
            body["deliveryTypes"] = [t.strip() for t in a.types.split(",") if t.strip()]
        try:
            resp = _intl_http("POST", "/shipments/calculations", body, jwt=jwt)
        except NPError as e:
            results.append((kind, seat, None, str(e)))
            continue
        raw.append(resp)
        results.append((kind, seat, intl_quote(resp), ""))
        time.sleep(0.3)
    if a.json:
        print(json.dumps(raw, ensure_ascii=False, indent=1))
        return 0
    who = "відправник" if a.payer == "Sender" else "отримувач"
    print(f"Міжнародна доставка Nova Post: {prof['sender'].get('city')}, {snd.get('name')} → {country}, "
          f"{rcp.get('name')}" + (f" ({rcp.get('address')})" if rcp.get("address") else "")
          + f" · платить {who} · оголошена вартість {_num(insurance)} грн за місце")
    totals: dict[str, float] = {}
    when, failed = "", 0
    for kind, seat, q, err in results:
        if kind == "combined":
            continue
        if not q:
            failed += 1
            print(f"• {seat['label']} — не пораховано: {err}")
            continue
        cur = CURRENCY_UA.get(q["currency"], q["currency"])
        totals[cur] = totals.get(cur, 0) + q["total"]
        when = when or q["date"]
        print(f"• {seat['label']} — {_num(q['total'])} {cur}" + (f" (тариф {q['tariff']})" if q["tariff"] else ""))
    if len(seats) > 1 and totals:
        print(f"Разом за {len(seats) - failed} окремих посилок: "
              + " + ".join(f"{_num(round(v, 2))} {k}" for k, v in totals.items()))
    for kind, seat, q, err in results:
        if kind == "combined":
            print(f"Для порівняння, {seat['label']}: "
                  + (f"{_num(q['total'])} {CURRENCY_UA.get(q['currency'], q['currency'])}" if q else f"не пораховано: {err}"))
    if when:
        print(f"Орієнтовно прибуде: {when}")
    if any(q and q["customs"] for _, _, q, _ in results):
        print("Митні платежі за розрахунком НП: "
              + "; ".join(f"{_num(q['customs'])} {q['currency']}" for _, _, q, _ in results if q and q["customs"]))
    print("З України калькулятор Nova Post рахує ОДНЕ місце на відправлення, тому кожна коробка — окрема "
          "посилка. Мито й ПДВ у країні отримувача сюди не входять (їх платить отримувач при отриманні, "
          "якщо не домовились інакше). Це розрахунок, нічого не створено.")
    return 0 if not failed else 2


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="np_client.py", description="Нова пошта — API 2.0")
    p.add_argument("--json", action="store_true", help="сирі дані НП")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status")
    s = sub.add_parser("learn"); s.add_argument("--days", type=int, default=30)
    s = sub.add_parser("city"); s.add_argument("name"); s.add_argument("--area")
    s = sub.add_parser("warehouses"); s.add_argument("city"); s.add_argument("--number")
    s.add_argument("--find"); s.add_argument("--area")
    s = sub.add_parser("price"); s.add_argument("--city", required=True); s.add_argument("--area")
    s.add_argument("--size"); s.add_argument("--dims"); s.add_argument("--weight")
    s.add_argument("--cod"); s.add_argument("--cost")
    s.add_argument("--prepaid", action="store_true", help="(за замовчуванням, коли нема --cod)")
    s = sub.add_parser("create")
    for f in ("--last", "--first", "--phone", "--city", "--warehouse"):
        s.add_argument(f, required=True)
    s.add_argument("--middle"); s.add_argument("--area")
    s.add_argument("--size"); s.add_argument("--dims"); s.add_argument("--weight")
    s.add_argument("--cod"); s.add_argument("--prepaid", action="store_true"); s.add_argument("--cost")
    s.add_argument("--description"); s.add_argument("--payer", choices=["Recipient", "Sender"])
    s.add_argument("--payment", choices=["Cash", "NonCash"]); s.add_argument("--order")
    s.add_argument("--force", action="store_true"); s.add_argument("--confirm", action="store_true")
    s = sub.add_parser("track"); s.add_argument("ttn", nargs="+"); s.add_argument("--phone")
    s = sub.add_parser("list"); s.add_argument("--days", type=int, default=1)
    s.add_argument("--state", choices=sorted(STATE_GROUPS)); s.add_argument("--limit", type=int, default=40)
    s = sub.add_parser("delete"); s.add_argument("ttn"); s.add_argument("--confirm", action="store_true")
    s = sub.add_parser("redirect-check"); s.add_argument("ttn")
    s = sub.add_parser("redirect"); s.add_argument("ttn")
    s.add_argument("--city", required=True); s.add_argument("--warehouse", required=True); s.add_argument("--area")
    s.add_argument("--last"); s.add_argument("--first"); s.add_argument("--phone")
    s.add_argument("--payer", choices=["Recipient", "Sender"]); s.add_argument("--note")
    s.add_argument("--confirm", action="store_true")
    s = sub.add_parser("label"); s.add_argument("ttn")
    s.add_argument("--kind", choices=sorted(PRINT_KINDS), default="marking"); s.add_argument("--out")
    s = sub.add_parser("intl-price"); s.add_argument("--country", required=True); s.add_argument("--city")
    s.add_argument("--seat", action="append", required=True, help="пресет (50x60) або ДxШxВ:кг (80x100x3:6)")
    s.add_argument("--payer", choices=["Sender", "Recipient"], default="Sender")
    s.add_argument("--cost", help="оголошена вартість одного місця, грн")
    s.add_argument("--combined", action="store_true", help="ще й варіант «усе в одну коробку»")
    s.add_argument("--division", help="id відділення отримувача (intl-divisions)")
    s.add_argument("--from-division", help="id відділення відправки в Nova Post")
    s.add_argument("--types", help="standard,economy,express — не для всіх країн")
    s = sub.add_parser("intl-divisions"); s.add_argument("--country", required=True); s.add_argument("--city", required=True)
    a = p.parse_args(argv)
    handler = {"status": cmd_status, "learn": cmd_learn, "city": cmd_city, "warehouses": cmd_warehouses,
               "price": cmd_price, "create": cmd_create, "track": cmd_track, "list": cmd_list,
               "delete": cmd_delete, "redirect-check": cmd_redirect_check, "redirect": cmd_redirect,
               "label": cmd_label, "intl-price": cmd_intl_price, "intl-divisions": cmd_intl_divisions}[a.cmd]
    try:
        return handler(a)
    except NPError as e:
        print(str(e), file=sys.stderr if e.code == 1 else sys.stdout)
        return e.code


if __name__ == "__main__":
    sys.exit(main())
