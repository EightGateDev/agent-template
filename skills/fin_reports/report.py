#!/usr/bin/env python3
"""fin_reports — Excel, PDF, charts and a live Google Sheet for the finance agent.

Money never becomes a float on the way through this module. The ledger stores INTEGER minor
units; presentation divides by 100 with decimal.Decimal (exact) and every sheet also carries
the raw integer in its own column, so a client can reconcile the file against the book to the
kopiyka instead of "about right".

  report.py xlsx  (--period month|quarter|year [--date 2026-03] | --from ... --to ...) [--out PATH] [--send-to CHAT]
  report.py pdf   (same period flags) [--title "..."] [--out PATH] [--send-to CHAT]
  report.py chart --kind categories|cashflow [period flags | --months N] [--out PATH] [--send-to CHAT]
  report.py sheet (--create "TITLE" | --spreadsheet-id ID) (period flags) [--range Sheet1!A1] [--dry-run]
  report.py monthly [--date 2026-08] [--send-to CHAT] [--no-pdf] [--no-xlsx]

`monthly` is the one to reach for when the client asks «підсумки місяця»: it is a fixed
template (see monthly.py) rather than a free composition, so every month
produces the same sections in the same order.

The book is read ONLY through `ledger.py --json` (never by importing ledgerlib, never by
opening the SQLite file): the ledger is the single source of every number, and this skill is
allowed to format them, not to compute them.

READ-ONLY on money. There is no code path here that writes to a bank, an exchange or a
payment API — the only writes this module performs are a local file and a Google Sheet.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

# Ukrainian goes to stdout/stderr on every path here. On a piped stdout Python picks the
# locale encoding — cp1251 on a Windows dev box — and the first «Книга порожня» dies with a
# UnicodeEncodeError instead of printing. No-op where the locale is already utf-8.
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):  # pragma: no cover — replaced stream in tests
        pass

# No LEDGER_DB / db_path() here on purpose. This skill never opens the SQLite file — it asks
# the ledger CLI, and the child process inherits $LEDGER_DB and $AGENT_DIR from us, so the
# book is resolved in exactly one place (ledgerlib/db.py). A second resolver here is how a box
# ends up with two ledgers and no error: the worker fills one, the report reads the other.
LEDGER_CLI = Path(__file__).resolve().parent.parent / "ledger" / "ledger.py"
TG_FILE_OUT = Path(__file__).resolve().parent.parent / "tg_file_out" / "handler.py"

# (header, column width). `amount_minor` is deliberately visible: it is the audit trail that
# makes the export reconcilable against the ledger.
COLUMNS = [
    ("Дата", 12), ("Рахунок", 16), ("Контрагент", 34), ("Категорія", 18),
    ("Сума", 14), ("Валюта", 9), ("amount_minor", 14), ("Коментар", 40),
]

_INT_TEXT = re.compile(r"^-?\d+$")


def _minor(value) -> int:
    """One money field -> int minor units. A float here is a bug, not a rounding question.

    The whole chain (bank API → ledger → this file) is integer kopiykas. A `190234.5` arriving
    from anywhere means somebody divided somewhere upstream, and the honest answer is to stop
    rather than to round a client's money silently.
    """
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        raise ValueError(f"булеве значення у грошовому полі: {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(
                f"дробові мінорні одиниці: {value!r}. Гроші — цілі копійки; хтось нагорі "
                f"поділив на 100 раніше часу.")
        return int(value)
    if isinstance(value, str) and _INT_TEXT.match(value.strip()):
        return int(value.strip())
    raise ValueError(f"не мінорні одиниці: {value!r}")


def _signed_minor(row) -> int:
    """Signed minor units; negative = money out. Tolerates both ledger conventions.

    Deliberately local rather than an import from ledgerlib: this skill reads the book only
    through the CLI, so it stays usable even if the ledger internals move.
    """
    amount = _minor(row.get("amount_minor"))
    if amount < 0:
        return amount
    return -amount if (row.get("direction") or "") == "out" else amount


def _as_date(value) -> date:
    text = str(value or "")
    return datetime.fromisoformat(text.replace("Z", "+00:00")).date()


def _row_date(row: dict) -> date:
    """The day the client lived through, not the day UTC happened to be on.

    `booked_on` is already the agent-timezone calendar day — the connectors compute it
    at import. Deriving the date from `booked_at` instead put every purchase made
    between midnight and 03:00 Kyiv on the previous day of the report.
    """
    day = row.get("booked_on")
    if day:
        try:
            return date.fromisoformat(str(day)[:10])
        except ValueError:
            pass
    return _as_date(row.get("booked_at"))


def _major(minor: int) -> Decimal:
    """Minor units -> a Decimal with two places. Exact; `minor / 100` is not."""
    return Decimal(_minor(minor)) / Decimal(100)


def _money_ua(minor: int) -> str:
    """Minor units -> «1 902,34», the way a Ukrainian reads it on paper.

    Space groups thousands, COMMA is the decimal mark (DSTU / ДСТУ 3582). Note the sharp edge
    this is on the right side of: the Google Sheet path must do the exact OPPOSITE and render
    a DOT, because gog treats a comma as a ROW separator — see sanitize_cell().
    """
    return f"{abs(_major(minor)):,.2f}".replace(",", " ").replace(".", ",")


def _counterparty(row) -> str:
    """Best human name for the other side of the operation.

    `counterparty` FIRST, and that ordering is the whole point: the ledger CLI merges the
    cleaned name into a field called `counterparty` and does NOT emit `counterparty_clean` at
    all (that is the SQL column name). Reading only `counterparty_clean` looks correct in a
    unit test that feeds it, then silently falls through to the raw bank string on every real
    export — the client gets a file full of "SILPO 0412 KYIV" instead of "Сільпо" and nothing
    anywhere reports an error. Verified against `ledger.py tx --json` on a seeded book.
    """
    return (row.get("counterparty") or row.get("counterparty_clean")
            or row.get("counterparty_raw") or "")


# ─────────────────────────────────────────────────────────────── xlsx

def build_xlsx(rows: list[dict], out_path) -> Path:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    out_path = Path(out_path)
    wb = Workbook()
    ws = wb.active
    ws.title = "Операції"

    for idx, (header, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=1, column=idx, value=header)
        cell.font = Font(bold=True)
        ws.column_dimensions[get_column_letter(idx)].width = width
    ws.freeze_panes = "A2"

    for offset, row in enumerate(rows):
        minor = _signed_minor(row)
        r = offset + 2
        ws.cell(row=r, column=1, value=_row_date(row)).number_format = "DD.MM.YYYY"
        ws.cell(row=r, column=2, value=row.get("account_id") or "")
        ws.cell(row=r, column=3, value=_counterparty(row))
        ws.cell(row=r, column=4, value=row.get("category") or "")
        # Decimal, not float: the cell a human reads is the ONLY place a decimal point is
        # allowed to appear, and even here the division is exact.
        ws.cell(row=r, column=5, value=_major(minor)).number_format = "#,##0.00"
        ws.cell(row=r, column=6, value=row.get("currency") or "")
        ws.cell(row=r, column=7, value=minor)
        ws.cell(row=r, column=8, value=row.get("comment") or "")

    if rows:
        total = len(rows) + 2
        ws.cell(row=total, column=4, value="Разом").font = Font(bold=True)
        money = ws.cell(row=total, column=5, value=f"=SUM(E2:E{len(rows) + 1})")
        money.number_format = "#,##0.00"
        money.font = Font(bold=True)
        ws.cell(row=total, column=7, value=f"=SUM(G2:G{len(rows) + 1})").font = Font(bold=True)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out_path)
    return out_path


# ─────────────────────────────────────────────────────── reading the book

def ledger_json(args: list[str]) -> dict:
    """Call the ledger CLI and return its ENVELOPE. The ONLY way this skill reads the book.

    The ledger CLI contract: exactly one JSON object on stdout, exit 0 when
    `ok` is true and exit **3** when it is false — with a perfectly valid envelope printed
    anyway. Treating a non-zero exit as "no output" would throw away the one thing worth
    relaying: `error.message`. Exit 2 is argparse (or `export --format xlsx`) and really has
    nothing on stdout.

    sys.executable, not the string "python": this module already runs under the interpreter
    that has its dependencies, and the ledger is pure stdlib, so it runs correctly under
    either one. Hardcoding "python" would make the result depend on PATH at call time.
    """
    proc = subprocess.run([sys.executable, str(LEDGER_CLI), *args, "--json"],
                          capture_output=True, text=True, encoding="utf-8", timeout=120)
    if proc.returncode not in (0, 3) or not proc.stdout.strip():
        print(f"ledger {' '.join(args)} → exit {proc.returncode}: "
              f"{(proc.stderr or proc.stdout).strip()[:400]}", file=sys.stderr)
        sys.exit(2)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        print(f"ledger {' '.join(args)} віддав не JSON: {proc.stdout[:200]}", file=sys.stderr)
        sys.exit(2)


def _ledger_data(args: list[str]) -> dict:
    """Envelope -> its `data` object. THE single point of contact with the ledger's JSON shape.

    An `ok:false` envelope is relayed verbatim and the process stops. Falling through to an
    empty report would hand the client a file full of zeroes that looks exactly like a real
    month with no spending — the fabrication failure mode, in file form.
    """
    env = ledger_json(args)
    if not env.get("ok"):
        err = env.get("error") or {}
        print(f"{err.get('code', 'LEDGER_ERROR')}: {err.get('message', env)}", file=sys.stderr)
        sys.exit(3)
    data = env.get("data")
    if not isinstance(data, dict):
        print(f"ledger {' '.join(args)}: у конверті немає обʼєкта `data` — {sorted(env)}. "
              f"Форма відповіді ledger змінилась; правити ТІЛЬКИ цю функцію.", file=sys.stderr)
        sys.exit(2)
    return data


def _rows_for_period(frm: str, to: str) -> list[dict]:
    """Transactions for a period. Rows live at data["txns"] (queries.q_tx)."""
    return _ledger_data(["tx", "--from", frm, "--to", to,
                         "--limit", "1000000"]).get("txns", [])


# Value key per command, because the ledger does NOT use one name for both:
#   summary  rows: {"key", "label", "count", "sum_base_minor", "sum_base", "share_pct"}
#   cashflow rows: {"period", "in_base_minor", "out_base_minor", "net_base_minor",
#                   "closing_base_minor"}
# Reading the wrong one is silent: every bar comes out 0 and every label comes out "—",
# which looks like a client with no spending rather than like a bug.
_BUCKET_FIELDS = {
    "summary":  ("label", "sum_base_minor"),
    "cashflow": ("period", "net_base_minor"),
}


def _buckets(data: dict, kind: str) -> dict[str, int]:
    """summary/cashflow `data` -> {label: minor}, order preserved (the ledger already sorted it)."""
    label_key, value_key = _BUCKET_FIELDS[kind]
    rows = data.get("rows")
    if not isinstance(rows, list):
        print(f"{kind} --json: у `data` немає списку `rows` — {sorted(data)}", file=sys.stderr)
        sys.exit(2)
    out: dict[str, int] = {}
    for row in rows:
        if label_key not in row or value_key not in row:
            print(f"{kind}: рядок без `{label_key}`/`{value_key}` — {sorted(row)}. "
                  f"Форма відповіді ledger змінилась; правити ТІЛЬКИ _BUCKET_FIELDS.", file=sys.stderr)
            sys.exit(2)
        label = str(row[label_key] or "—")
        out[label] = out.get(label, 0) + _minor(row[value_key])
    return out


def agent_home() -> Path:
    """Root under which the agent's own files live: $AGENT_DIR, else HOME.

    Mirrors ledgerlib/db.py:ledger_home(). NOT imported from there on purpose (this skill
    talks to the book only through the CLI), and there is a parity test in fin_docs that
    compares the two derivations so the copy cannot drift.

    Why it matters here: the tenant Linux user's passwd HOME is /home/fin_<slug> while the
    agent's HOME is /opt/<slug>. A report written to the wrong one is a file the client can
    never be handed.
    """
    agent_dir = os.environ.get("AGENT_DIR")
    return Path(agent_dir) if agent_dir else Path.home()


def reports_dir() -> Path:
    """Where generated reports land. NOT /tmp: systemd-tmpfiles clears /tmp, and a report the
    client asks for again an hour later should still be there to re-send."""
    out = agent_home() / "reports"
    out.mkdir(parents=True, exist_ok=True)
    return out


def deliver(path, chat_id: str | None, caption: str = "") -> None:
    """Hand the produced file to the client. No chat_id → nothing happens (terminal run).

    A subprocess rather than an import: tg_file_out is a skill with its own module-level
    TELEGRAM_BOT_TOKEN read at import time, and both skills are installed together, so the
    process boundary costs nothing and keeps the token out of this module entirely.
    """
    if not chat_id:
        return
    proc = subprocess.run([sys.executable, str(TG_FILE_OUT), str(chat_id), str(path)]
                          + (["--caption", caption] if caption else []),
                          capture_output=True, text=True, encoding="utf-8", timeout=180)
    if proc.returncode != 0:
        # Loud, and non-fatal: the file exists and its path was printed, so the agent can
        # retry the send. Silently swallowing this is how a client never gets the report and
        # the agent believes they did.
        print(f"НЕ ДОСТАВЛЕНО в Telegram: {proc.stderr.strip()}", file=sys.stderr)
    else:
        print(proc.stdout.strip())


def _period_args(p) -> None:
    """The two accepted ways to name a period, on every subcommand that has one."""
    p.add_argument("--from", dest="frm")
    p.add_argument("--to")
    p.add_argument("--period", choices=["month", "quarter", "year"],
                   help="calendar period; pin which one with --date")
    p.add_argument("--date", dest="anchor", help="2026-03 | 2026-Q1 | 2026")


def _category_summary(frm: str, to: str, direction: str | None = "out") -> dict:
    """The `--from/--to` half of the period→summary pair. See _bounds for the direction."""
    cmd = ["summary", "--from", frm, "--to", to, "--group", "category"]
    if direction:
        cmd += ["--direction", direction]
    return _ledger_data(cmd)


def _bounds(args, direction: str | None = "out") -> tuple[str, str, dict | None]:
    """(from, to, summary_data_or_None). --period is resolved BY THE LEDGER, not here.

    `ledger summary --period …` already returns data["from"]/data["to"] , so
    asking it is both a period resolver and the category breakdown the pdf/chart need — one
    call instead of two, and zero risk of this skill and the book disagreeing about where
    February ends in a leap year.

    `--direction out` is not optional decoration. The breakdown this returns is consumed by
    the "куди пішли гроші" pdf table and by the chart captioned «Структура витрат»; without
    the filter an income row is charted as a spending bar, and on a client whose salary is
    larger than any single expense the tallest bar in their "expense structure" is their own
    income. The ledger's own prompt teaches `--direction out` for exactly this question.
    """
    if getattr(args, "period", None):
        cmd = ["summary", "--period", args.period, "--group", "category"]
        if getattr(args, "anchor", None):
            cmd += ["--date", args.anchor]
        if direction:
            cmd += ["--direction", direction]
        data = _ledger_data(cmd)
        return data["from"], data["to"], data
    if args.frm and args.to:
        return args.frm, args.to, None
    print("Вкажи або --period month|quarter|year [--date …], або --from і --to разом.",
          file=sys.stderr)
    sys.exit(2)


# ────────────────────────────────────────────────────── fonts, pdf, charts

_DEJAVU_DIRS = (
    "/usr/share/fonts/truetype/dejavu/",   # Debian/Ubuntu — fonts-dejavu-core
    "/usr/share/fonts/dejavu/",            # Fedora/RHEL
    "/usr/share/fonts/TTF/",               # Arch
)


def register_cyrillic_font() -> str:
    """Register a Cyrillic-capable TTF and return its family name.

    reportlab's built-in Type1 fonts (Helvetica/Times/Courier) are Latin-1 only. They do NOT
    raise on Ukrainian text — they silently emit black boxes, so a broken report looks like a
    working one. Verified on the fin VPS: a Ukrainian heading came back out of the PDF as
    '■■■■ ■■■'. reportlab bundles only the Vera family, which is Latin-1 as well (DejaVu is
    the fork that ADDED Cyrillic), so there is no usable in-package fallback.

    NOTE: TTFont() has NO encoding parameter. The widely copied snippet
    TTFont('X', 'X.ttf', 'UTF-8') puts the string into `validate`. Do not copy it.
    """
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont

    base = bold = None
    for directory in _DEJAVU_DIRS:
        candidate = os.path.join(directory, "DejaVuSans.ttf")
        if os.path.exists(candidate):
            base = candidate
            bold = os.path.join(directory, "DejaVuSans-Bold.ttf")
            break
    if base is None:                      # matplotlib ships its own copy of DejaVuSans
        try:
            import matplotlib
            candidate = os.path.join(os.path.dirname(matplotlib.__file__),
                                     "mpl-data", "fonts", "ttf", "DejaVuSans.ttf")
            if os.path.exists(candidate):
                base = bold = candidate
        except ImportError:
            pass
    if base is None:
        raise RuntimeError(
            "No Cyrillic TTF found. Install fonts-dejavu-core. Falling back to Helvetica is "
            "NOT acceptable: it renders Ukrainian as black boxes without raising."
        )

    pdfmetrics.registerFont(TTFont("DejaVuSans", base))
    pdfmetrics.registerFont(TTFont("DejaVuSans-Bold", bold if bold and os.path.exists(bold) else base))
    # Italic maps to the REGULAR file on purpose: fonts-dejavu-core does not ship
    # DejaVuSans-Oblique.ttf (that lives in fonts-dejavu-extra, not installed) and TTFont()
    # raises TTFError on a missing path. <i> degrades to upright; the glyphs stay correct.
    pdfmetrics.registerFontFamily("DejaVuSans", normal="DejaVuSans", bold="DejaVuSans-Bold",
                                  italic="DejaVuSans", boldItalic="DejaVuSans-Bold")
    return "DejaVuSans"


def _image_flowable(spec: dict):
    """One `images=` entry -> a reportlab Image scaled to width_mm, aspect ratio intact.

    reportlab's Image(width=…, height=None) does NOT preserve the ratio: with the default
    kind="direct" it takes the given width and the image's NATURAL pixel height, so a wide
    scan comes out stretched and a round stamp comes out as an oval. The ratio has to be
    computed from the real pixel size, which is what ImageReader.getSize() is for.
    """
    from reportlab.lib.units import mm
    from reportlab.lib.utils import ImageReader
    from reportlab.platypus import Image

    src = Path(spec["path"])
    if not src.exists():
        # A document that silently loses the client's signature is worse than one that
        # refuses to build: the client would send it out believing it was signed.
        raise FileNotFoundError(f"зображення для документа не знайдено: {src}")
    width = float(spec.get("width_mm", 45)) * mm
    px_w, px_h = ImageReader(str(src)).getSize()
    height = width * (px_h / px_w) if px_w else width
    flow = Image(str(src), width=width, height=height)
    flow.hAlign = "LEFT"
    return flow


def render_pdf(out_path, title: str, lines: list[str],
               table: list[list[str]] | None = None,
               images: list[dict] | None = None,
               lines_after: list[str] | None = None) -> Path:
    """A4 report: heading, lines, optional table, optional lines_after, optional images.

    `images` is `[{"path": str, "width_mm": float, "caption": str}]` and exists for fin_docs'
    signature/stamp. It is appended last, because a signature belongs at the bottom
    of the document, under the totals.

    `lines_after` is the text that must land UNDER the table rather than above it — a primary
    document's «Разом до сплати» sums the rows, so printing it before them is wrong on paper
    even though every "is this string present" test still passes. fin_docs asks for this slot
    by name (it inspects the signature and degrades if it is missing), so removing it silently
    moves every invoice total back above its own item list.
    """
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    family = register_cyrillic_font()
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    styles = getSampleStyleSheet()
    h1 = ParagraphStyle("FinH1", parent=styles["Heading1"], fontName=f"{family}-Bold",
                        fontSize=16, leading=20)
    body = ParagraphStyle("FinBody", parent=styles["Normal"], fontName=family,
                          fontSize=10.5, leading=15)

    story = [Paragraph(title, h1), Spacer(1, 6 * mm)]
    for line in lines:
        story.append(Paragraph(line, body))
        story.append(Spacer(1, 2 * mm))
    if table:
        story.append(Spacer(1, 4 * mm))
        t = Table(table, hAlign="LEFT")
        t.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, -1), family),
            ("FONTNAME", (0, 0), (-1, 0), f"{family}-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 9.5),
            ("GRID", (0, 0), (-1, -1), 0.4, colors.grey),
            ("BACKGROUND", (0, 0), (-1, 0), colors.whitesmoke),
            ("ALIGN", (1, 1), (-1, -1), "RIGHT"),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ]))
        story.append(t)

    for line in (lines_after or []):
        story.append(Spacer(1, 3 * mm))
        story.append(Paragraph(line, body))

    for img in (images or []):
        story.append(Spacer(1, 6 * mm))
        story.append(_image_flowable(img))
        if img.get("caption"):
            story.append(Paragraph(img["caption"], body))

    SimpleDocTemplate(str(out_path), pagesize=A4,
                      leftMargin=18 * mm, rightMargin=18 * mm,
                      topMargin=16 * mm, bottomMargin=16 * mm).build(story)
    return out_path


def render_chart(kind: str, data: dict[str, int], out_path) -> Path:
    """PNG chart with Ukrainian labels.

    matplotlib is chosen for exactly one reason: its default font.sans-serif IS DejaVu Sans,
    shipped inside the package, so Ukrainian labels work with zero font configuration — and
    that same TTF is the fallback for the PDF font above. Agg because the box is headless.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    labels = list(data.keys())
    # float() only at the very end, for the pixels. The arithmetic above stayed integer.
    values = [float(_major(v)) for v in data.values()]

    fig, ax = plt.subplots(figsize=(8, 4.5), dpi=130)
    if kind == "categories":
        order = sorted(range(len(values)), key=lambda i: -abs(values[i]))
        ax.barh([labels[i] for i in order], [abs(values[i]) for i in order])
        ax.set_xlabel("Сума, грн")
        ax.invert_yaxis()
    elif kind == "cashflow":
        ax.plot(labels, values, marker="o")
        ax.axhline(0, linewidth=0.8)
        ax.set_ylabel("Чистий потік, грн")
        fig.autofmt_xdate(rotation=45)
    else:
        plt.close(fig)
        raise ValueError(f"unknown chart kind: {kind!r} (categories | cashflow)")
    ax.grid(axis="x" if kind == "categories" else "y", alpha=0.3)
    fig.tight_layout()
    fig.savefig(out_path)
    plt.close(fig)
    return out_path


# ──────────────────────────────────────────────── live Google Sheet via gog

def sanitize_cell(value) -> str:
    """Make one cell safe for gog's value syntax.

    `gog sheets update --help` says verbatim: "Values (comma-separated rows, pipe-separated
    cells)". So a comma inside a cell splits the ROW and a pipe splits the CELL. Ukrainian
    money formatting (1 902,34) and counterparty names (ТОВ "Ромашка", м. Київ) both contain
    commas, so both are replaced with a semicolon and money is always rendered with a DOT.
    """
    if isinstance(value, Decimal):
        text = f"{value:.2f}"
    elif isinstance(value, (date, datetime)):
        text = value.strftime("%d.%m.%Y")
    else:
        text = str(value if value is not None else "")
    text = text.replace(",", ";").replace("|", ";")
    return " ".join(text.split())


def matrix_to_gog_values(matrix: list[list]) -> str:
    """[[a, b], [c, d]] -> 'a|b,c|d' — gog's own encoding, cells first."""
    return ",".join("|".join(sanitize_cell(cell) for cell in row) for row in matrix)


def rows_to_matrix(rows: list[dict]) -> list[list[str]]:
    """Ledger rows -> a header plus one row each, same columns as the xlsx export."""
    matrix = [[header for header, _ in COLUMNS]]
    for row in rows:
        minor = _signed_minor(row)
        matrix.append([
            sanitize_cell(_row_date(row)),
            sanitize_cell(row.get("account_id")),
            sanitize_cell(_counterparty(row)),
            sanitize_cell(row.get("category")),
            sanitize_cell(_major(minor)),
            sanitize_cell(row.get("currency")),
            sanitize_cell(minor),
            sanitize_cell(row.get("comment")),
        ])
    return matrix


def _gog(cmd: list[str]) -> dict:
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=120)
    if proc.returncode != 0:
        print((proc.stderr or "").strip() or "gog failed", file=sys.stderr)
        sys.exit(2)
    try:
        return json.loads(proc.stdout or "{}")
    except json.JSONDecodeError:
        return {"raw": (proc.stdout or "").strip()}


def push_sheet(matrix: list[list], spreadsheet_id: str | None = None, title: str | None = None,
               rng: str = "Sheet1!A1", dry_run: bool = False) -> dict:
    """Create (optional) and fill a Google Sheet through the already-installed gog CLI.

    Reuse-first: gog is on every box, already authorised per skills/google_calendar/SETUP.md
    (needs GOG_KEYRING_PASSWORD). No new connector.
    """
    if spreadsheet_id is None:
        if not title:
            raise ValueError("push_sheet needs spreadsheet_id or title")
        # --dry-run has to cover the CREATE too, not just the update. Without this the
        # documented "rehearse it first" run (`sheet --create … --dry-run`) still creates a
        # real spreadsheet in the client's Drive every time it is repeated — verified against
        # gog v0.12.0, which happily made one and left it there.
        create = ["gog", "sheets", "create", title, "-j"]
        if dry_run:
            create.append("--dry-run")
        created = _gog(create)
        spreadsheet_id = created.get("spreadsheetId") or created.get("id") or ""
        if not spreadsheet_id:
            if not dry_run:
                print(f"gog sheets create returned no spreadsheetId: {created}", file=sys.stderr)
                sys.exit(2)
            spreadsheet_id = "DRY-RUN"   # nothing was created, so there is no id to report
    cmd = ["gog", "sheets", "update", spreadsheet_id, rng, matrix_to_gog_values(matrix), "-j"]
    if dry_run:
        cmd.append("--dry-run")
    result = _gog(cmd)
    return {"spreadsheetId": spreadsheet_id, "result": result}


# ───────────────────────────────────────────────────────────────────────── CLI

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Finance reports: xlsx / pdf / chart / sheet")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_xlsx = sub.add_parser("xlsx", help="transactions export, reconcilable to the kopiyka")
    _period_args(p_xlsx)
    p_xlsx.add_argument("--out")

    p_pdf = sub.add_parser("pdf", help="period summary as an A4 PDF")
    _period_args(p_pdf)
    p_pdf.add_argument("--title", default="Фінансовий звіт")
    p_pdf.add_argument("--out")

    p_chart = sub.add_parser("chart", help="expense structure or cash flow as PNG")
    p_chart.add_argument("--kind", choices=["categories", "cashflow"], required=True)
    _period_args(p_chart)
    p_chart.add_argument("--months", type=int, default=12)
    p_chart.add_argument("--out")

    p_monthly = sub.add_parser(
        "monthly", help="the monthly report, one fixed template (text + pdf + xlsx)")
    p_monthly.add_argument("--date", dest="anchor",
                           help="YYYY-MM (default: минулий закритий місяць)")
    p_monthly.add_argument("--no-pdf", action="store_true")
    p_monthly.add_argument("--no-xlsx", action="store_true")
    p_monthly.add_argument("--json", dest="as_json", action="store_true")

    p_sheet = sub.add_parser("sheet", help="push the period into a live Google Sheet")
    p_sheet.add_argument("--create", metavar="TITLE", help="create a new spreadsheet first")
    p_sheet.add_argument("--spreadsheet-id")
    _period_args(p_sheet)
    p_sheet.add_argument("--range", dest="rng", default="Sheet1!A1")
    p_sheet.add_argument("--dry-run", action="store_true")

    for p in (p_xlsx, p_pdf, p_chart, p_monthly):
        p.add_argument("--send-to", dest="send_to", metavar="CHAT_ID",
                       help="надіслати готовий файл у цей Telegram-чат")
    return parser


def _run(args) -> None:
    if args.cmd == "xlsx":
        frm, to, _summary = _bounds(args)
        rows = _rows_for_period(frm, to)
        out = args.out or reports_dir() / f"operations-{frm}-{to}.xlsx"
        made = build_xlsx(rows, out)
        print(made)
        deliver(made, args.send_to, f"Операції {frm} — {to}")
    elif args.cmd == "pdf":
        frm, to, summary = _bounds(args)
        # _bounds already asked for the category summary when --period was used; asking a
        # second time would double the work AND risk two different answers if the hourly sync
        # lands between the calls.
        if summary is None:
            summary = _category_summary(frm, to)
        table = [["Категорія витрат", "Сума, грн"]]
        for name, minor in _buckets(summary, "summary").items():
            table.append([str(name), _money_ua(minor)])
        out = args.out or reports_dir() / f"report-{frm}-{to}.pdf"
        made = render_pdf(out, title=f"{args.title} — {frm} … {to}",
                          lines=[f"Період: {frm} — {to}", "Витрати за категоріями:"],
                          table=table)
        print(made)
        deliver(made, args.send_to, f"{args.title}: {frm} — {to}")
    elif args.cmd == "chart":
        if args.kind == "categories":
            frm, to, summary = _bounds(args)
            if summary is None:
                summary = _category_summary(frm, to)
            data = _buckets(summary, "summary")
            name = f"chart-categories-{frm}-{to}.png"
        else:
            # cashflow has its own window flag; --period/--from/--to do not apply to it.
            data = _buckets(_ledger_data(["cashflow", "--months", str(args.months)]), "cashflow")
            name = f"chart-cashflow-{args.months}m.png"
        out = args.out or reports_dir() / name
        made = render_chart(args.kind, data, out)
        print(made)
        deliver(made, args.send_to,
                "Структура витрат" if args.kind == "categories" else "Динаміка грошового потоку")
    elif args.cmd == "monthly":
        # Imported here, not at module scope: monthly imports THIS module for its helpers,
        # so a top-level import would be a cycle.
        import monthly as monthly_mod
        anchor = args.anchor or monthly_mod.last_closed_month()
        monthly_mod.build(anchor, send_to=args.send_to, want_pdf=not args.no_pdf,
                          want_xlsx=not args.no_xlsx, as_json=args.as_json)
    elif args.cmd == "sheet":
        frm, to, _summary = _bounds(args)
        matrix = rows_to_matrix(_rows_for_period(frm, to))
        print(json.dumps(push_sheet(matrix, args.spreadsheet_id, args.create,
                                    args.rng, args.dry_run), ensure_ascii=False))


def main() -> None:
    args = _build_parser().parse_args()
    try:
        _run(args)
    except ValueError as exc:
        # Money that is not an integer number of kopiykas, or an unknown chart kind. Both
        # mean "I refuse to guess", and both deserve a sentence rather than a traceback.
        print(str(exc), file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
