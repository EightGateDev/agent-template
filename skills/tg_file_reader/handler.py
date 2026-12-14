#!/usr/bin/env python3
"""Read file content from Telegram (PDFs, DOCX, images, text files).

Usage: python handler.py <file_id> [file_name] [--save-to DIR] [--out FILE]
       python handler.py --path <local file> [--out FILE]
Env:   TELEGRAM_BOT_TOKEN (only for <file_id>)

The file is often already on disk: download_attachment returned its path (inbox/telegram/…).
Then pass --path — no second download. PDF text goes out page by page («--- стор. N ---»);
--out writes the FULL text to a file (stdout is capped), pages without a text layer are named.
"""
import argparse
import json
import os
import shutil
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TG_API = f"https://api.telegram.org/bot{BOT_TOKEN}"
AGENT_DIR = Path(__file__).resolve().parents[2]
REEXEC_FLAG = "TG_FILE_READER_REEXEC"
STDOUT_CAP = 20000
TEXT_EXT = (".txt", ".csv", ".md", ".json", ".log", ".py", ".js", ".ts", ".yaml", ".yml", ".toml")
IMAGE_EXT = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")


def venv_python(agent_dir: Path, have_pdf: bool, reexeced: bool):
    """pypdf lives in the agent's .venv, not in the system python3 the agent usually calls.
    A bare `python3 handler.py` would answer «PDF reading requires pypdf» on a PDF with a
    perfectly good text layer. Switch once; the flag stops a loop."""
    if have_pdf or reexeced:
        return None
    for name in (".venv/bin/python3", ".venv/bin/python", "venv/bin/python3"):
        cand = agent_dir / name
        if cand.exists():
            return cand
    return None


def _have_pdf_lib() -> bool:
    for mod in ("pypdf", "fitz"):
        try:
            __import__(mod)
            return True
        except ImportError:
            continue
    return False


def _tg_get_file_path(file_id: str) -> str:
    url = f"{TG_API}/getFile?file_id={urllib.parse.quote(file_id)}"
    with urllib.request.urlopen(url, timeout=10) as r:
        data = json.loads(r.read())
    if not data.get("ok"):
        raise RuntimeError(f"getFile failed: {data}")
    return data["result"]["file_path"]


def _download(file_path: str, dest: str) -> None:
    url = f"https://api.telegram.org/file/bot{BOT_TOKEN}/{file_path}"
    urllib.request.urlretrieve(url, dest)


def pdf_pages(path: str) -> list[str]:
    try:
        import pypdf
        reader = pypdf.PdfReader(path)
        return [p.extract_text() or "" for p in reader.pages]
    except ImportError:
        pass
    try:
        import fitz  # PyMuPDF
        return [p.get_text() for p in fitz.open(path)]
    except ImportError:
        raise RuntimeError("PDF reading requires pypdf in the agent venv: .venv/bin/pip install pypdf")


def render_pdf(pages: list[str]) -> str:
    parts = [f"--- стор. {i} ---\n{t.strip()}" for i, t in enumerate(pages, 1)]
    empty = [str(i) for i, t in enumerate(pages, 1) if len(t.strip()) < 20]
    head = f"[PDF: {len(pages)} стор.]"
    if empty:
        head += (f" [без текстового шару (лише картинка): стор. {', '.join(empty)} — "
                 "їх зміст не прочитано; попроси скріни саме цих сторінок, якщо вони важливі]")
    return head + "\n\n" + "\n\n".join(parts)


def _read_docx(path: str) -> str:
    try:
        from docx import Document
        doc = Document(path)
        return "\n".join(p.text for p in doc.paragraphs if p.text.strip())
    except ImportError:
        return "[DOCX reading requires python-docx. Run: .venv/bin/pip install python-docx]"


def _read_text(path: str) -> str:
    for enc in ("utf-8", "cp1251", "latin-1"):
        try:
            with open(path, encoding=enc) as f:
                return f.read()
        except UnicodeDecodeError:
            continue
    return "[Could not decode text file]"


def read_local(path: str, label: str = "") -> str:
    ext = os.path.splitext(path)[1].lower() or os.path.splitext(label)[1].lower()
    if ext == ".pdf":
        return render_pdf(pdf_pages(path))
    if ext == ".docx":
        return _read_docx(path)
    if ext in TEXT_EXT:
        return _read_text(path)
    size = os.path.getsize(path)
    if ext in IMAGE_EXT:
        return f"[Image file: {label or path}, {size} bytes. Use vision capabilities to analyze.]"
    return f"[Binary file: {label or path}, {size} bytes, type: {ext or 'unknown'}]"


def read_file(file_id: str, filename: str = "", save_to: str = "") -> tuple[str, str]:
    """Download by file_id and read. Returns (content, kept path or "")."""
    if not BOT_TOKEN:
        raise RuntimeError("TELEGRAM_BOT_TOKEN not set.")
    tg_path = _tg_get_file_path(file_id)
    ext = os.path.splitext(tg_path)[1].lower() or os.path.splitext(filename)[1].lower()
    with tempfile.NamedTemporaryFile(suffix=ext or ".bin", delete=False) as tmp:
        tmp_path = tmp.name
    try:
        _download(tg_path, tmp_path)
        content = read_local(tmp_path, filename or tg_path)
        kept = ""
        if save_to:
            os.makedirs(save_to, exist_ok=True)
            kept = os.path.join(save_to, os.path.basename(filename) or os.path.basename(tg_path))
            shutil.copyfile(tmp_path, kept)
        return content, kept
    finally:
        if os.path.exists(tmp_path):
            os.unlink(tmp_path)


def main(argv=None) -> int:
    if argv is None and not _have_pdf_lib():
        target = venv_python(AGENT_DIR, False, bool(os.environ.get(REEXEC_FLAG)))
        if target is not None:
            os.environ[REEXEC_FLAG] = "1"
            os.execv(str(target), [str(target), str(Path(__file__).resolve()), *sys.argv[1:]])
    ap = argparse.ArgumentParser(description="Read a PDF/DOCX/text file from Telegram or from disk.")
    ap.add_argument("file_id", nargs="?", help="attachment_file_id from the <channel> tag")
    ap.add_argument("filename", nargs="?", default="", help="original file name (for the extension)")
    ap.add_argument("--path", help="file already on disk (download_attachment result) — no download")
    ap.add_argument("--save-to", default="", help="keep the downloaded file in this directory")
    ap.add_argument("--out", default="", help="write the FULL extracted text here (stdout is capped)")
    args = ap.parse_args(argv)
    if not args.path and not args.file_id:
        ap.error("need <file_id> or --path")
    try:
        if args.path:
            content, kept = read_local(args.path), ""
        else:
            content, kept = read_file(args.file_id, args.filename, args.save_to)
    except Exception as e:
        print(f"File read error: {e}")
        return 1
    if kept:
        print(f"[saved: {kept}]")
    if args.out:
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        Path(args.out).write_text(content, encoding="utf-8")
        print(f"[full text: {args.out}, {len(content)} chars]")
    if len(content) > STDOUT_CAP:
        tail = f"--out {args.out}" if args.out else "rerun with --out <file> and Read it"
        print(content[:STDOUT_CAP] + f"\n\n[… обрізано на {STDOUT_CAP} з {len(content)} знаків — {tail}]")
    else:
        print(content)
    return 0


if __name__ == "__main__":
    sys.exit(main())
