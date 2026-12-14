#!/usr/bin/env python3
"""fin_docs — primary documents for a Ukrainian sole trader: invoices and acts.

Numbering is the part that bites. The law prescribes no format; the one hard requirement is
NO DUPLICATES within a series. So a number is allocated inside a BEGIN IMMEDIATE transaction
together with the row insert — two concurrent turns cannot take the same one — and a cancelled
document keeps its number forever (status='cancelled'). Renumbering is how a client ends up
with two different PDFs carrying the same number in their inbox.

The requisites (full name, RNOKPP, address, IBAN, bank, VAT status) live in the ledger's
client_profile. A missing requisite is a hard stop with the exact `profile set` command,
never a document with a blank line where the IBAN should be.

  doc.py invoice --client '…' --items 'назва|од|к-сть|ціна;…' [--basis] [--series] [--date]
  doc.py act     --invoice-no N [--one-sided] [--series] [--date]
  doc.py list    [--year YYYY]
  doc.py cancel  --kind invoice|act --number N --year YYYY [--series]
  doc.py assets  set --signature PATH [--stamp PATH] | show | clear --signature|--stamp

Pure stdlib except the PDF renderer, which is borrowed from skills/fin_reports (reportlab).
Money is integer minor units end to end; the only Decimal is at the text boundary.
"""

import argparse
import inspect
import json
import os
import sqlite3
import sys
from datetime import date, datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

DB_ENV = "LEDGER_DB"

# Every user-facing string here is Ukrainian and JSON goes out with ensure_ascii=False. On a
# piped stdout Python picks the locale encoding, which on a Windows dev box is cp1251 — the
# first «Не вистачає реквізитів» would die with UnicodeEncodeError instead of printing. On
# a UTF-8 system this is a no-op and a fix everywhere else.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):   # pragma: no cover — replaced stream under pytest
        pass


def agent_home() -> Path:
    """$AGENT_DIR, else HOME. Mirrors ledgerlib/db.py:ledger_home() — see db_path()."""
    agent_dir = os.environ.get("AGENT_DIR")
    return Path(agent_dir) if agent_dir else Path.home()


def db_path(override: str | None = None) -> Path:
    """--db > $LEDGER_DB > $AGENT_DIR/.config/ledger > ~/.config/ledger.

    The AGENT_DIR tier is NOT optional and it is not decoration. The tenant Linux user's
    passwd HOME is /home/fin_<slug>, while the agent's HOME is /opt/<slug>; resolving through
    Path.home() alone gives TWO ledger files and no error anywhere — documents numbered in one,
    transactions written to the other. The ledger pins the same order in ledgerlib/db.py;
    test_db_path_parity.py keeps this copy honest.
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
    conn.isolation_level = None      # explicit BEGIN IMMEDIATE, no implicit transactions
    # Same pragmas as ledgerlib/db.py:connect(). This is the SAME FILE the hourly sync worker
    # writes to: without WAL a document being issued blocks the sync (and vice versa), and
    # without busy_timeout the loser gets "database is locked" mid-conversation instead of
    # waiting five seconds. foreign_keys is per-connection, so it has to be set here too.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA synchronous=NORMAL")
    _ensure_schema(conn)
    return conn


def _ensure_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS documents(
             id INTEGER PRIMARY KEY,
             kind TEXT,                      -- invoice | act
             series TEXT DEFAULT '',         -- '' | 'UA' | 'EU'
             year INTEGER,
             number INTEGER,
             issued_at TEXT,
             client_name TEXT,
             total_minor INTEGER,
             currency TEXT,
             doc_ref TEXT,                   -- act -> the invoice number it closes
             status TEXT DEFAULT 'issued',   -- issued | cancelled
             file_path TEXT,
             payload TEXT,                   -- JSON: items, basis, requisites snapshot
             created_at TEXT,
             UNIQUE(kind, series, year, number))"""
    )
    # client_profile belongs to the ledger (ledgerlib/schema.py, migration 1) — this is the
    # SAME DDL, IF NOT EXISTS, so whichever skill touches the book first wins and the other
    # is a no-op. Without it, issuing a document before `ledger.py init` dies with
    # "no such table: client_profile" — a traceback in the client's chat instead of the hard
    # stop that names the missing requisites.
    conn.execute(
        """CREATE TABLE IF NOT EXISTS client_profile (
             key TEXT PRIMARY KEY, value TEXT NOT NULL, updated_at TEXT NOT NULL
           )"""
    )


def issue_number(conn: sqlite3.Connection, kind: str, series: str, year: int, **fields) -> int:
    """Allocate the next number AND insert the row, atomically.

    BEGIN IMMEDIATE takes the write lock before MAX(number) is read, so a second session
    either waits or fails — it can never read the same maximum and insert a duplicate.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(number), 0) + 1 AS n FROM documents "
            "WHERE kind=? AND series=? AND year=?", (kind, series, year)).fetchone()
        number = int(row["n"])
        conn.execute(
            """INSERT INTO documents(kind, series, year, number, issued_at, client_name,
                                     total_minor, currency, doc_ref, status, file_path,
                                     payload, created_at)
               VALUES(?,?,?,?,?,?,?,?,?,'issued',?,?,?)""",
            (kind, series, year, number,
             fields.get("issued_at") or date.today().isoformat(),
             fields.get("client_name", ""), int(fields.get("total_minor", 0)),
             fields.get("currency", "UAH"), fields.get("doc_ref"),
             fields.get("file_path"),
             json.dumps(fields.get("payload") or {}, ensure_ascii=False),
             datetime.now(timezone.utc).isoformat(timespec="seconds")))
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return number


def cancel(conn: sqlite3.Connection, kind: str, series: str, year: int, number: int) -> None:
    """Mark a document cancelled. The number stays burned on purpose."""
    conn.execute("UPDATE documents SET status='cancelled' "
                 "WHERE kind=? AND series=? AND year=? AND number=?",
                 (kind, series, year, number))


def _numeric(text, what: str) -> Decimal:
    """'1 500,00' | '1500.5' | 1500 -> Decimal. ONE normaliser for prices and quantities.

    U+00A0 and U+202F are the thin spaces bank sites and PDF statements group thousands with;
    in a chat they look exactly like a plain space, so the client pastes them without knowing.
    Everything numeric goes through here — two copies of this rule is how a price parses and
    the quantity written next to it does not.
    """
    cleaned = (str(text).replace(" ", "").replace(" ", "")
               .replace(" ", "").replace(",", "."))
    try:
        return Decimal(cleaned)
    except InvalidOperation as exc:
        # The agent pastes whatever the client typed; "15 000 грн" must come back as a
        # sentence it can act on, not as decimal.InvalidOperation.
        raise ValueError(f"{what} має бути числом, отримано: {text!r}") from exc


def parse_money(text) -> int:
    """'1 500,00' | '1500.5' | 1500 -> minor units. Decimal only; float would drift."""
    return int((_numeric(text, "сума") * 100)
               .quantize(Decimal("1"), rounding=ROUND_HALF_UP))


# ── сума прописом ────────────────────────────────────────────────────────────
# Ukrainian numerals. The apostrophe here is a plain ASCII ' on purpose: these strings end up
# in printed documents and in PDFs, and the tests compare byte for byte.
_UNITS_M = ("", "один", "два", "три", "чотири", "п'ять", "шість", "сім", "вісім", "дев'ять")
_UNITS_F = ("", "одна", "дві", "три", "чотири", "п'ять", "шість", "сім", "вісім", "дев'ять")
_TEENS = ("десять", "одинадцять", "дванадцять", "тринадцять", "чотирнадцять",
          "п'ятнадцять", "шістнадцять", "сімнадцять", "вісімнадцять", "дев'ятнадцять")
_TENS = ("", "", "двадцять", "тридцять", "сорок", "п'ятдесят", "шістдесят",
         "сімдесят", "вісімдесят", "дев'яносто")
_HUNDREDS = ("", "сто", "двісті", "триста", "чотириста", "п'ятсот", "шістсот",
             "сімсот", "вісімсот", "дев'ятсот")

# scale, (one, few, many), feminine — 'тисяча' is feminine, the rest are masculine.
_SCALES = (
    (10 ** 9, ("мільярд", "мільярди", "мільярдів"), False),
    (10 ** 6, ("мільйон", "мільйони", "мільйонів"), False),
    (10 ** 3, ("тисяча", "тисячі", "тисяч"), True),
)

# major forms, feminine?, minor forms
_CURRENCIES = {
    "UAH": (("гривня", "гривні", "гривень"), True, ("копійка", "копійки", "копійок")),
    "USD": (("долар", "долари", "доларів"), False, ("цент", "центи", "центів")),
    "EUR": (("євро", "євро", "євро"), False, ("цент", "центи", "центів")),
}


def _plural(n: int, one: str, few: str, many: str) -> str:
    """Ukrainian/Slavic plural: 1 / 2-4 / 5-0, with 11-14 always taking the 'many' form."""
    tail = abs(n) % 100
    if 11 <= tail <= 14:
        return many
    tail %= 10
    if tail == 1:
        return one
    if 2 <= tail <= 4:
        return few
    return many


def _three(n: int, feminine: bool = False) -> str:
    """Words for 0..999 (empty string for 0 — the caller decides whether to say 'нуль')."""
    words = []
    hundreds, rest = divmod(n, 100)
    if hundreds:
        words.append(_HUNDREDS[hundreds])
    if 10 <= rest <= 19:
        words.append(_TEENS[rest - 10])
    else:
        tens, units = divmod(rest, 10)
        if tens:
            words.append(_TENS[tens])
        if units:
            words.append((_UNITS_F if feminine else _UNITS_M)[units])
    return " ".join(words)


def amount_to_words(minor: int, currency: str = "UAH") -> str:
    """1902.34 UAH -> "одна тисяча дев'ятсот дві гривні 34 копійки".

    Gender is the trap: гривня is feminine, so it is 'дві гривні' and 'одна тисяча', while
    долар is masculine and takes 'два долари'. The minor part stays in digits, which is how
    Ukrainian invoices are written anyway.
    """
    forms = _CURRENCIES.get(currency.upper())
    if forms is None:
        raise ValueError(f"amount_to_words: unsupported currency {currency!r} "
                         f"(have: {', '.join(sorted(_CURRENCIES))})")
    major_forms, feminine, minor_forms = forms
    major, sub = divmod(abs(int(minor)), 100)

    if major == 0:
        head = "нуль"
    else:
        parts, rest = [], major
        for scale, scale_forms, scale_feminine in _SCALES:
            count, rest = divmod(rest, scale)
            if count:
                parts.append(_three(count, scale_feminine))
                parts.append(_plural(count, *scale_forms))
        if rest:
            parts.append(_three(rest, feminine))
        head = " ".join(p for p in parts if p)

    sign = "мінус " if int(minor) < 0 else ""
    return (f"{sign}{head} {_plural(major, *major_forms)} "
            f"{sub:02d} {_plural(sub, *minor_forms)}")


# ── реквізити ────────────────────────────────────────────────────────────────
# fin_docs borrows the Cyrillic-safe PDF renderer from fin_reports instead of registering the
# font a second time. Both skills are meant to be installed together.
_REPORTS_DIR = Path(__file__).resolve().parent.parent / "fin_reports"
if str(_REPORTS_DIR) not in sys.path:
    sys.path.insert(0, str(_REPORTS_DIR))

# Requisites a Ukrainian sole trader's invoice cannot legally do without.
REQUIRED_REQUISITES = {
    "fop_full_name": "ПІБ повністю",
    "fop_rnokpp": "РНОКПП (ІПН)",
    "fop_address": "адреса реєстрації",
    "fop_iban": "IBAN (UA + 27 символів)",
    "fop_bank": "назва банку",
    "fop_vat": "статус ПДВ: «Без ПДВ» або «У т.ч. ПДВ 20%»",
}


def _renderer():
    """Bind fin_reports' Cyrillic-safe render_pdf, at call time.

    Not a module-level import: `list`, `cancel` and `assets` must keep working on a box where
    reportlab is missing, and the failure has to look like every other hard stop here rather
    than like a stack trace pasted into the client's chat.
    """
    try:
        from report import render_pdf
    except ImportError as exc:
        print(f"PDF друкується рендерером зі skills/fin_reports (reportlab), і його не "
              f"вдалося підключити: {exc}.\nОбидва скіли ставляться разом — перевір, що "
              f"skills/fin_reports/report.py на місці і що встановлено requirements-finance.txt.",
              file=sys.stderr)
        raise SystemExit(3) from exc
    return render_pdf


def profile(conn: sqlite3.Connection, key: str, default=None):
    row = conn.execute("SELECT value FROM client_profile WHERE key=?", (key,)).fetchone()
    return row["value"] if row and row["value"] else default


def require_requisites(conn: sqlite3.Connection) -> dict:
    """All-or-nothing. A blank line where the IBAN should be is worse than no document.

    Missing keys exit with the exact commands to fix them — this is the anti-fabrication rule
    in executable form.
    """
    values, missing = {}, []
    for key, human in REQUIRED_REQUISITES.items():
        value = profile(conn, key)
        if value:
            values[key] = value
        else:
            missing.append((key, human))
    if missing:
        print("Не вистачає реквізитів для документа. Запитай у клієнта і збережи:",
              file=sys.stderr)
        for key, human in missing:
            print(f'  python skills/ledger/ledger.py profile set {key} "<{human}>"',
                  file=sys.stderr)
        raise SystemExit(3)
    return values


# ── підпис і печатка (спека §7) ──────────────────────────────────────────────
# Optional, unlike REQUIRED_REQUISITES: a Ukrainian sole trader's invoice is valid without a
# stamp (FOPs are not obliged to have one at all), and many clients sign on paper. But when the
# client HAS uploaded one, printing the document without it is the worse failure — they send it
# out believing it is signed.
ASSET_KEYS = {"signature": "fop_signature_file", "stamp": "fop_stamp_file"}
ASSET_WIDTH_MM = {"signature": 45, "stamp": 32}
# Formats reportlab reads reliably. An SVG or HEIC raises INSIDE the renderer, i.e. after the
# document number has already been allocated and burned.
ASSET_SUFFIXES = {".png", ".jpg", ".jpeg"}
MAX_ASSET_BYTES = 2 * 1024 * 1024


def assets_dir() -> Path:
    """Where signature/stamp images live: <agent_home>/.config/fin_docs/assets.

    NOT /tmp and not wherever tg_file_reader dropped the upload: /tmp is cleared, and a
    signature that disappears next reboot is a document that quietly stops being signed.
    """
    out = agent_home() / ".config" / "fin_docs" / "assets"
    out.mkdir(parents=True, exist_ok=True)
    return out


def set_asset(conn: sqlite3.Connection, kind: str, src: str) -> dict:
    """Copy an uploaded image into the agent's own assets dir and record it in the profile.

    Flow: client sends the file in Telegram → `tg_file_reader --save-to /tmp/inbox` → this
    command. The copy is the point: the inbox path is temporary.
    """
    if kind not in ASSET_KEYS:
        print(f"kind мусить бути одним з: {', '.join(ASSET_KEYS)}", file=sys.stderr)
        raise SystemExit(3)
    source = Path(src).expanduser()
    if not source.is_file():
        print(f"Файлу немає: {source}", file=sys.stderr)
        raise SystemExit(3)
    if source.suffix.lower() not in ASSET_SUFFIXES:
        print(f"Формат {source.suffix or '—'} не підходить. Потрібен PNG або JPEG "
              f"(PNG із прозорим тлом виглядає найкраще). Попроси клієнта надіслати скан "
              f"або фото підпису на білому тлі.", file=sys.stderr)
        raise SystemExit(3)
    if source.stat().st_size > MAX_ASSET_BYTES:
        print(f"Файл {source.stat().st_size // 1024} КБ — завеликий (ліміт 2 МБ). "
              f"Попроси меншу картинку.", file=sys.stderr)
        raise SystemExit(3)
    dest = assets_dir() / f"{kind}{source.suffix.lower()}"
    payload = source.read_bytes()                   # read BEFORE unlinking the stale copy:
    for stale in assets_dir().glob(f"{kind}.*"):    # `assets set --signature <the stored one>`
        stale.unlink()                              # would otherwise delete its own source
    dest.write_bytes(payload)
    dest.chmod(0o600)
    conn.execute("INSERT OR REPLACE INTO client_profile(key, value, updated_at) "
                 "VALUES(?,?,?)",
                 (ASSET_KEYS[kind], str(dest),
                  datetime.now(timezone.utc).isoformat(timespec="seconds")))
    return {"kind": kind, "path": str(dest), "bytes": dest.stat().st_size}


def clear_asset(conn: sqlite3.Connection, kind: str) -> bool:
    stored = profile(conn, ASSET_KEYS[kind])
    conn.execute("DELETE FROM client_profile WHERE key=?", (ASSET_KEYS[kind],))
    if stored and Path(stored).exists():
        Path(stored).unlink()
        return True
    return bool(stored)


def show_assets(conn: sqlite3.Connection) -> dict:
    return {kind: profile(conn, key) for kind, key in ASSET_KEYS.items()}


def _document_images(conn: sqlite3.Connection) -> list[dict]:
    """Images to append to a document, or a hard stop if a configured one has gone missing."""
    images = []
    for kind, key in ASSET_KEYS.items():
        stored = profile(conn, key)
        if not stored:
            continue
        if not Path(stored).exists():
            print(f"У профілі записано {kind} ({stored}), але файлу немає. Документ БЕЗ "
                  f"підпису, який клієнт вважає підписаним, гірший за відмову. Перезавантаж:\n"
                  f'  python skills/fin_docs/doc.py assets set --{kind} <шлях>\n'
                  f'  або зніми його:  python skills/fin_docs/doc.py assets clear --{kind}',
                  file=sys.stderr)
            raise SystemExit(3)
        images.append({"path": stored, "width_mm": ASSET_WIDTH_MM[kind]})
    return images


def parse_items(spec: str) -> list[dict]:
    """'назва|од|кількість|ціна;назва|од|кількість|ціна' -> rows with integer minor units."""
    items = []
    for chunk in (spec or "").split(";"):
        chunk = chunk.strip()
        if not chunk:
            continue
        parts = [p.strip() for p in chunk.split("|")]
        if len(parts) != 4:
            raise ValueError(f"позиція має 4 поля 'назва|од|кількість|ціна', отримано: {chunk!r}")
        name, unit, qty_text, price_text = parts
        qty = _numeric(qty_text, "кількість")
        price_minor = parse_money(price_text)
        total = (qty * Decimal(price_minor)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        items.append({"name": name, "unit": unit, "qty": qty_text,
                      "price_minor": price_minor, "sum_minor": int(total)})
    if not items:
        raise ValueError("порожній список позицій")
    return items


# ── рахунок і акт ────────────────────────────────────────────────────────────

def _money(minor: int) -> str:
    return f"{Decimal(minor) / 100:,.2f}".replace(",", " ")


def _render_document(render_pdf, path: Path, *, title: str, header: list[str],
                     table: list[list[str]], tail: list[str], images: list[dict]) -> Path:
    """Print a document whose totals land UNDER the item list they sum.

    fin_reports' published `render_pdf(out_path, title, lines, table, images)` builds
    title → lines → table → images, with no slot for text after the table. Called the obvious
    way (`lines=header + tail`) an invoice therefore prints «Разом до сплати: 22 500.00» and
    the signature line ABOVE the rows being added up — which every test still passes, because
    they assert that the strings are present, not where. A client notices immediately.

    So: if the installed renderer accepts a `lines_after` block, the tail goes there. If it
    does not, we degrade to the old order rather than guess — folding the tail into `table`
    would put a long total string into the 3-character «№» column and wreck the layout.

    fin_reports already ships `lines_after`, so the fallback is only for a box running an
    older copy of that skill. Do not delete it silently: without the slot the totals go back
    above the table, which is wrong but still a readable document, and that is the right
    trade against refusing to print at all.
    """
    if "lines_after" in inspect.signature(render_pdf).parameters:
        return render_pdf(path, title=title, lines=header, table=table,
                          lines_after=tail, images=images)
    return render_pdf(path, title=title, lines=header + tail, table=table, images=images)


def _items_table(items: list[dict]) -> list[list[str]]:
    table = [["№", "Найменування", "Од.", "К-сть", "Ціна", "Сума"]]
    for idx, item in enumerate(items, start=1):
        table.append([str(idx), item["name"], item["unit"], item["qty"],
                      _money(item["price_minor"]), _money(item["sum_minor"])])
    return table


def issue_invoice(conn: sqlite3.Connection, client: str, items: list[dict],
                  currency: str = "UAH", series: str = "", issued_at: str | None = None,
                  basis: str | None = None, out_dir: str | None = None) -> dict:
    """Рахунок-фактура. NOT a primary accounting document — a request for payment."""
    # Everything that can refuse runs BEFORE the number is allocated: issue_number() spends a
    # number permanently, and a missing requisite, a missing-but-configured signature or an
    # absent renderer must all abort while nothing has been burned.
    # Requisites first and the renderer last, in that order on purpose — otherwise a box
    # without fin_reports answers "немає рендерера" to a client whose real problem is that
    # nobody ever asked them for their IBAN.
    req = require_requisites(conn)
    images = _document_images(conn)
    render_pdf = _renderer()
    issued = issued_at or date.today().isoformat()
    year = int(issued[:4])
    total = sum(item["sum_minor"] for item in items)
    # agent_home(), not Path.home(): under the tenant user HOME is /home/fin_<slug> and the
    # client's documents would land where the agent never looks.
    out_dir = Path(out_dir or agent_home() / "documents")
    out_dir.mkdir(parents=True, exist_ok=True)

    number = issue_number(conn, "invoice", series, year, issued_at=issued, client_name=client,
                          total_minor=total, currency=currency,
                          payload={"items": items, "basis": basis, "requisites": req})
    label = f"{series + '-' if series else ''}{number}"
    path = out_dir / f"invoice-{year}-{label}.pdf"

    lines = [
        f"від {datetime.fromisoformat(issued).strftime('%d.%m.%Y')}",
        "",
        f"<b>Постачальник:</b> фізична особа-підприємець {req['fop_full_name']}",
        f"РНОКПП: {req['fop_rnokpp']}",
        f"Адреса: {req['fop_address']}",
        f"IBAN: {req['fop_iban']}, {req['fop_bank']}",
        "",
        f"<b>Платник:</b> {client}",
        f"<b>Підстава:</b> {basis or 'Без договору'}",
    ]
    tail = [
        "",
        f"<b>Разом до сплати: {_money(total)} {currency}</b>",
        f"Прописом: {amount_to_words(total, currency)}",
        f"ПДВ: {req['fop_vat']}",
    ]
    # The manual line only when there is nothing to stamp with: printing both a ruled line
    # and a scanned signature looks like a document signed twice.
    tail += (["", f"Підпис: {req['fop_full_name']}"] if images
             else ["", "Підпис ______________________"])
    _render_document(render_pdf, path,
                     title=f"Рахунок-фактура № {label} від "
                           f"{datetime.fromisoformat(issued).strftime('%d.%m.%Y')}",
                     header=lines, table=_items_table(items), tail=tail, images=images)
    conn.execute("UPDATE documents SET file_path=? WHERE kind='invoice' AND series=? "
                 "AND year=? AND number=?", (str(path), series, year, number))
    return {"number": number, "series": series, "year": year, "total_minor": total,
            "currency": currency, "path": str(path)}


def issue_act(conn: sqlite3.Connection, invoice_no: int, series: str = "",
              issued_at: str | None = None, one_sided: bool = False,
              out_dir: str | None = None) -> dict:
    """Акт наданих послуг — a PRIMARY document under art. 9 of law 996-XIV.

    Mandatory props, verbatim from part 2 of art. 9: document name, date, the name of the
    entity issuing it, the content and volume of the operation with its unit of measure, the
    positions and surnames of the people responsible, and their personal signatures.

    --one-sided (law 4791-IX, in force 01.04.2026) drops the CUSTOMER's name/position/signature
    and is only legal when the written contract says so AND the operations are recorded in
    accounting in the period they happened. A sole trader keeps no accounting records, so this
    is refused unless the client explicitly confirmed it:
        ledger.py profile set act_one_sided_allowed yes
    """
    req = require_requisites(conn)
    issued = issued_at or date.today().isoformat()
    year = int(issued[:4])
    invoice = conn.execute(
        "SELECT * FROM documents WHERE kind='invoice' AND series=? AND number=? "
        "AND status='issued' ORDER BY year DESC", (series, int(invoice_no))).fetchone()
    if invoice is None:
        print(f"Рахунку № {invoice_no} немає (або він скасований). "
              f"Перевір: python skills/fin_docs/doc.py list --json", file=sys.stderr)
        raise SystemExit(3)
    if one_sided and (profile(conn, "act_one_sided_allowed") or "").lower() != "yes":
        print("Односторонній акт можливий ЛИШЕ якщо це прямо передбачено письмовим договором "
              "(Закон № 4791-IX, чинний з 01.04.2026) І операції відображені в бухобліку "
              "в періоді їх здійснення. Спитай клієнта і, якщо так, збережи:\n"
              '  python skills/ledger/ledger.py profile set act_one_sided_allowed yes',
              file=sys.stderr)
        raise SystemExit(3)

    images = _document_images(conn)          # before issue_number(): see issue_invoice
    render_pdf = _renderer()
    payload = json.loads(invoice["payload"] or "{}")
    items = payload.get("items") or []
    total = int(invoice["total_minor"])
    out_dir = Path(out_dir or agent_home() / "documents")
    out_dir.mkdir(parents=True, exist_ok=True)

    number = issue_number(conn, "act", series, year, issued_at=issued,
                          client_name=invoice["client_name"], total_minor=total,
                          currency=invoice["currency"], doc_ref=str(invoice["number"]),
                          payload=payload)
    label = f"{series + '-' if series else ''}{number}"
    path = out_dir / f"act-{year}-{label}.pdf"
    human_date = datetime.fromisoformat(issued).strftime("%d.%m.%Y")

    lines = [
        f"від {human_date}",
        "",
        f"<b>Виконавець:</b> фізична особа-підприємець {req['fop_full_name']}, "
        f"РНОКПП {req['fop_rnokpp']}, {req['fop_address']}",
        f"<b>Замовник:</b> {invoice['client_name']}",
        f"<b>Підстава:</b> {payload.get('basis') or 'Без договору'}, "
        f"рахунок № {invoice['number']} від "
        f"{datetime.fromisoformat(invoice['issued_at']).strftime('%d.%m.%Y')}",
    ]
    tail = [
        "",
        f"<b>Загальна вартість: {_money(total)} {invoice['currency']}</b>",
        f"Прописом: {amount_to_words(total, invoice['currency'])}",
        f"ПДВ: {req['fop_vat']}",
        "",
        "Послуги надано в повному обсязі та у визначені строки. "
        "Замовник претензій щодо обсягу, якості та строків не має.",
        "",
        f"Виконавець: {req['fop_full_name']}, ФОП"
        + ("" if images else "   ______________________"),
    ]
    if not one_sided:
        tail.append(f"Замовник: {invoice['client_name']}   "
                    f"посада ____________  ______________________")
    _render_document(render_pdf, path,
                     title=f"Акт наданих послуг № {label} від {human_date}",
                     header=lines, table=_items_table(items), tail=tail, images=images)
    conn.execute("UPDATE documents SET file_path=? WHERE kind='act' AND series=? "
                 "AND year=? AND number=?", (str(path), series, year, number))
    return {"number": number, "series": series, "year": year, "doc_ref": str(invoice["number"]),
            "total_minor": total, "path": str(path)}


def list_documents(conn: sqlite3.Connection, year: int | None = None) -> list[dict]:
    sql = "SELECT kind, series, year, number, issued_at, client_name, total_minor, currency, " \
          "doc_ref, status, file_path FROM documents"
    params: tuple = ()
    if year:
        sql += " WHERE year=?"
        params = (year,)
    sql += " ORDER BY year DESC, kind, number DESC"
    return [dict(row) for row in conn.execute(sql, params)]


# ── CLI ──────────────────────────────────────────────────────────────────────

def _globals_parent() -> argparse.ArgumentParser:
    """--json / --db, accepted BEFORE or AFTER the (sub)command.

    argparse hands everything after a subcommand to the subparser, so with the flags declared
    only at the root `doc.py list --year 2026 --json` exits 2 — and that is the exact line
    SKILL.md teaches. Every subparser therefore inherits this pair with
    default=argparse.SUPPRESS, so a copy that was not passed does not overwrite the root's
    value. The root declares its OWN --json/--db instead of sharing these: parents= shares
    Action OBJECTS, and anything that rewrites .default on them (set_defaults, or a root-level
    default) would silently kill SUPPRESS for every subparser at once — which is how a --db
    given after the subcommand ends up opening the real ledger instead of the one asked for.
    """
    parent = argparse.ArgumentParser(add_help=False)
    parent.add_argument("--json", action="store_true", default=argparse.SUPPRESS)
    parent.add_argument("--db", default=argparse.SUPPRESS)
    return parent


def _build_parser() -> argparse.ArgumentParser:
    globals_parent = _globals_parent()
    parser = argparse.ArgumentParser(description="Primary documents: invoices and acts")
    parser.add_argument("--json", action="store_true",
                        help="компактний JSON (без відступів)")
    parser.add_argument("--db", help="шлях до книги (типово $LEDGER_DB / <agent>/.config/ledger)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    def add(parent_sub, name, **kwargs):
        return parent_sub.add_parser(name, parents=[globals_parent], **kwargs)

    p_inv = add(sub, "invoice", help="issue an invoice (a request for payment)")
    p_inv.add_argument("--client", required=True)
    p_inv.add_argument("--items", required=True,
                       help="'назва|од|кількість|ціна;назва|од|кількість|ціна'")
    p_inv.add_argument("--currency", default="UAH")
    p_inv.add_argument("--series", default="")
    p_inv.add_argument("--date", dest="issued_at")
    p_inv.add_argument("--basis")
    p_inv.add_argument("--out-dir")

    p_act = add(sub, "act", help="issue an act closing an invoice (a primary document)")
    p_act.add_argument("--invoice-no", type=int, required=True)
    p_act.add_argument("--series", default="")
    p_act.add_argument("--date", dest="issued_at")
    p_act.add_argument("--one-sided", action="store_true")
    p_act.add_argument("--out-dir")

    p_list = add(sub, "list", help="issued documents")
    p_list.add_argument("--year", type=int)

    p_cancel = add(sub, "cancel",
                   help="mark a document cancelled (the number stays burned)")
    p_cancel.add_argument("--kind", choices=["invoice", "act"], required=True)
    p_cancel.add_argument("--number", type=int, required=True)
    p_cancel.add_argument("--series", default="")
    p_cancel.add_argument("--year", type=int, required=True)

    p_assets = add(sub, "assets", help="signature / stamp images printed on documents")
    a_sub = p_assets.add_subparsers(dest="assets_cmd", required=True)
    a_set = add(a_sub, "set")
    a_set.add_argument("--signature", help="PNG/JPEG saved by tg_file_reader --save-to")
    a_set.add_argument("--stamp")
    add(a_sub, "show")
    a_clear = add(a_sub, "clear")
    a_clear.add_argument("--signature", action="store_true")
    a_clear.add_argument("--stamp", action="store_true")
    return parser


def main() -> None:
    args = _build_parser().parse_args()
    conn = connect(args.db)
    try:
        if args.cmd == "invoice":
            result = issue_invoice(conn, args.client, parse_items(args.items), args.currency,
                                   args.series, args.issued_at, args.basis, args.out_dir)
        elif args.cmd == "act":
            result = issue_act(conn, args.invoice_no, args.series, args.issued_at,
                               args.one_sided, args.out_dir)
        elif args.cmd == "list":
            result = list_documents(conn, args.year)
        elif args.cmd == "assets":
            if args.assets_cmd == "show":
                result = show_assets(conn)
            elif args.assets_cmd == "set":
                if not (args.signature or args.stamp):
                    print("Вкажи --signature <шлях> і/або --stamp <шлях>.", file=sys.stderr)
                    raise SystemExit(2)
                result = {kind: set_asset(conn, kind, src)
                          for kind, src in (("signature", args.signature),
                                            ("stamp", args.stamp))
                          if src}
            else:
                result = {kind: clear_asset(conn, kind)
                          for kind in ("signature", "stamp") if getattr(args, kind)}
        else:
            cancel(conn, args.kind, args.series, args.year, args.number)
            result = {"cancelled": args.number, "note": "номер лишається спаленим назавжди"}
    except ValueError as exc:
        # Bad --items / bad price. The agent gets one actionable sentence; a traceback would
        # be pasted into the client's chat verbatim.
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from exc
    print(json.dumps(result, ensure_ascii=False, indent=None if args.json else 2))


if __name__ == "__main__":
    main()
