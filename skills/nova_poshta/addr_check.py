"""Звірка населеного пункту ТТН з адресою з таблиці: область і тип пункту (місто/село/селище). Без мережі.

Чому: у рядку «Харьковская область. Г. Балаклея. отделение 2» пошук НП знайшов
єдиний точний збіг назви — «с. Балаклея, Черкаська обл.», — і ТТН поїхала не в ту область; змінити
адресу НП уже не дала. `find_city` фільтрує за областю лише тоді, коли модель передала `--area`, а
`ttn_verify` область не звіряв. Тепер область і тип пункту з адреси звіряє код — і перед створенням,
і після нього.

    area_from_address("Харьковская область. Г. Балаклея") -> "Харьковская"
    area_conflict(address, "с. Балаклея, Смілянський р-н, Черкаська обл.") -> причина або None
    type_conflict(address, present) -> причина або None
"""
import re

_SKIP = set("аеиіїоуыэюяєё") | set("ьъ'ʼ’- ")
# Назви, де російська й українська розходяться не лише голосними.
_ALIAS = (("запорож", "запоріз"), ("никола", "микола"), ("ровен", "рівнен"), ("ё", "е"), ("ґ", "г"))
_AREA_RE = re.compile(r"([A-Za-zА-Яа-яІіЇїЄєҐґЁёЫыЭэЪъ'ʼ’\-]{4,})\.?\s*(?:область|обл\b\.?)", re.I)
_CAP = r"[А-ЯІЇЄҐ]"
_TYPE_RE = re.compile(rf"(?:^|[\s,.;:(])(?:((?i:г|м|с|смт|пгт|с-ще))\s*\.\s*{_CAP}|((?i:г|м|с|смт|пгт|с-ще|село|селище|місто|город))\s+{_CAP})")
_TYPES = {"г": "м", "м": "м", "місто": "м", "город": "м", "с": "с", "село": "с",
          "смт": "смт", "пгт": "смт", "селище": "смт", "с-ще": "смт"}
_NAMES = {"м": "місто", "с": "село", "смт": "селище"}


def area_key(name: str) -> str:
    """Кістяк назви області: приголосні без подвоєнь — «Харьковская» і «Харківська» дають «хркв»."""
    s = re.sub(r"\b(область|обл)\b\.?", "", (name or "").lower())
    for a, b in _ALIAS:
        s = s.replace(a, b)
    out = []
    for ch in s:
        if ch in _SKIP or not ch.isalpha():
            continue
        if out and out[-1] == ch:
            continue
        out.append(ch)
    return "".join(out)[:4]


def same_area(a: str, b: str) -> bool:
    ka, kb = area_key(a), area_key(b)
    n = min(len(ka), len(kb), 4)
    return n >= 3 and ka[:n] == kb[:n]


OBLASTS = ("Вінницька", "Волинська", "Дніпропетровська", "Донецька", "Житомирська", "Закарпатська", "Запорізька",
           "Івано-Франківська", "Київська", "Кіровоградська", "Луганська", "Львівська", "Миколаївська", "Одеська",
           "Полтавська", "Рівненська", "Сумська", "Тернопільська", "Харківська", "Херсонська", "Хмельницька",
           "Черкаська", "Чернівецька", "Чернігівська")


def canonical_area(name: str | None) -> str | None:
    """Українська назва області так, як її пише НП («Харьковская» -> «Харківська»); не впізнав — None.
    find_city порівнює --area з Present підрядком, тож російська назва там давала б нуль пунктів."""
    if not name:
        return None
    hits = [o for o in OBLASTS if same_area(name, o)]
    return hits[0] if len(hits) == 1 else None


def area_from_address(address: str) -> str | None:
    m = _AREA_RE.search(address or "")
    return m.group(1) if m else None


def present_area(present: str) -> str | None:
    """Область з Present НП: «с. Балаклея, Смілянський р-н, Черкаська обл.» -> «Черкаська»."""
    for seg in reversed((present or "").split(",")):
        if re.search(r"обл", seg, re.I):
            return re.sub(r"\s*(область|обл\.?)\s*$", "", seg.strip(), flags=re.I)
    if re.match(r"^\s*м\.?\s*Київ\b", present or ""):
        return "Київська"
    return None


def area_conflict(address: str, present: str) -> str | None:
    want, got = area_from_address(address), present_area(present)
    if want and got and not same_area(want, got):
        return f"область в адресі «{want}», а пункт ТТН — «{present}»"
    return None


def settlement_type(address: str) -> str | None:
    m = _TYPE_RE.search(address or "")
    if not m:
        return None
    return _TYPES.get((m.group(1) or m.group(2) or "").lower())


def present_type(present: str) -> str | None:
    m = re.match(r"^\s*(м|с|смт|с-ще|селище)\.?\s", present or "", re.I)
    return _TYPES.get(m.group(1).lower()) if m else None


def type_conflict(address: str, present: str) -> str | None:
    want, got = settlement_type(address), present_type(present)
    if want and got and want != got:
        return f"в адресі {_NAMES[want]}, а пункт ТТН — {_NAMES[got]} («{present}»)"
    return None


def conflicts(address: str, present: str) -> list[str]:
    return [x for x in (area_conflict(address, present), type_conflict(address, present)) if x]
