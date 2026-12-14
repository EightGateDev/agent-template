#!/usr/bin/env python3
"""Give each piece of the per-prompt context (persona, history) once, not on every prompt.

Without this every prompt carried the whole persona and the chat window again (~20K chars per
message). A burst of several hundred forwarded messages in minutes made the hooks add millions
of chars (mostly persona and memory files, plus MemPalace hits), the fresh tail outgrew the
context window, compaction kept that tail verbatim, and the agent could not answer for hours.

A section is cut into units: the identity block, the memory index, each [memory:…] file, each
line of a chat list (the recent window, MemPalace hits), any other paragraph. A unit goes out
only if this session has not been given the same unit within TTL_S, so new chat lines always
arrive and only repeats are dropped. A compaction seen in the transcript, or a new session,
forgets everything: the next prompt carries the full section again.

Every slot of a section must carry the same text, or chunks get lost or doubled. The first slot
to take the section's lock computes the filtered text and stores it under the prompt's
fingerprint; the other slots read it back.

Nothing here may cost a turn its context. Any failure returns None, and the caller falls back to
the full section, exactly as before this module existed. Switch off with CTX_DEDUP=off.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

try:
    import fcntl
except ImportError:          # Windows dev machines run the tests
    fcntl = None

TTL_S = int(os.environ.get("CTX_DEDUP_TTL_S", "900"))
ENABLED = os.environ.get("CTX_DEDUP", "on").strip().lower() not in ("off", "0", "false", "no")
STATE_DIR = Path(os.environ.get("CTX_DEDUP_DIR") or Path(__file__).resolve().parents[1] / "logs" / "ctx_dedup")
LOCK_TIMEOUT_S = 20.0        # history waits on SQLite + two MemPalace calls (3 s timeout each)
DECISION_KEEP_S = 300        # slots of one prompt start within a second; 5 min is generous
MAX_SCAN_BYTES = 32 << 20    # transcript growth we read to look for a compaction

_PERSONA_HEAD = re.compile(r"^(?:YOUR IDENTITY|YOUR DURABLE MEMORY|Memory index \(|\[memory:)", re.M)
_CHAT_RE = re.compile(r'<channel\b[^>]*?\bchat_id=["\']?(-?[\w.@:-]+)')
_OMITTED = "[…{n} line(s) you were already given earlier in this session are omitted]"


# ── payload ──────────────────────────────────────────────────────────────────────────────────

def read_payload(raw: str) -> dict:
    """prompt / session / transcript from the UserPromptSubmit stdin JSON ('' when absent)."""
    try:
        data = json.loads(raw) if raw and raw.strip() else {}
    except ValueError:
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {
        "prompt": data.get("prompt") or data.get("message") or data.get("text") or "",
        "session": str(data.get("session_id") or ""),
        "transcript": str(data.get("transcript_path") or ""),
    }


def fingerprint(payload: dict) -> str:
    raw = f"{payload.get('session', '')}\0{payload.get('prompt', '')}".encode("utf-8", "replace")
    return hashlib.sha1(raw).hexdigest()[:20]


def chat_scope(prompt: str) -> str:
    m = _CHAT_RE.search(prompt or "")
    return m.group(1) if m else ""


# ── units ────────────────────────────────────────────────────────────────────────────────────
# A block is (head, units, kind): head travels only with at least one of its units;
# kind "list" marks chat lines, where the head says how many lines were left out.

def _key(section: str, scope: str, text: str) -> str:
    return hashlib.sha1(f"{section}\0{scope}\0{text}".encode("utf-8", "replace")).hexdigest()[:24]


def persona_blocks(text: str) -> list:
    """Identity, the memory header with its index and topic files, anything else as is."""
    starts = [m.start() for m in _PERSONA_HEAD.finditer(text)]
    if not starts or starts[0] != 0:
        starts = [0] + starts
    segments = [text[a:b].strip() for a, b in zip(starts, starts[1:] + [len(text)])]
    blocks: list = []
    memory = None
    for seg in segments:
        if not seg:
            continue
        if seg.startswith("YOUR DURABLE MEMORY"):
            memory = (seg, [], "plain")
            blocks.append(memory)
        elif memory is not None and seg.startswith(("Memory index (", "[memory:")):
            memory[1].append(seg)
        else:
            if seg.startswith("YOUR IDENTITY"):
                memory = None
            blocks.append(("", [seg], "plain"))
    return blocks


def _list_paragraph(para: str):
    """(head, items) for a paragraph of chat lines ('[12:01] who: …'), else None.

    A message that itself spans lines keeps its continuation lines with it.
    """
    lines = para.split("\n")
    first = next((i for i, line in enumerate(lines) if line.startswith("[")), None)
    if first is None:
        return None
    items: list[str] = []
    for line in lines[first:]:
        if line.startswith("[") or not items:
            items.append(line)
        else:
            items[-1] += "\n" + line
    return "\n".join(lines[:first]), items


def history_blocks(text: str) -> list:
    blocks = []
    for para in text.split("\n\n"):
        if not para.strip():
            continue
        listed = _list_paragraph(para)
        if listed:
            blocks.append((listed[0], listed[1], "list"))
        else:
            blocks.append(("", [para], "plain"))
    return blocks


def plain_blocks(text: str) -> list:
    return [("", [p], "plain") for p in text.split("\n\n") if p.strip()]


PARSERS = {"persona": persona_blocks, "history": history_blocks}


def select(section: str, text: str, emitted: dict, now: float, scope: str = "",
           ttl: float = TTL_S) -> tuple[str, list[str]]:
    """The part of `text` not given within `ttl`, and the keys of what goes out now."""
    unit_scope = "" if section == "persona" else scope
    out: list[str] = []
    fresh: list[str] = []
    for head, units, kind in PARSERS.get(section, plain_blocks)(text):
        kept = []
        for unit in units:
            key = _key(section, unit_scope, unit)
            if now - float(emitted.get(key, -1e18)) >= ttl:
                kept.append(unit)
                fresh.append(key)
        if not kept:
            continue
        if kind == "list":
            dropped = len(units) - len(kept)
            lines = ([head] if head else []) + ([_OMITTED.format(n=dropped)] if dropped else [])
            out.append("\n".join(lines + kept))
        elif head:
            out.append(head + "\n\n" + "\n\n".join(kept))
        else:
            out.extend(kept)
    return "\n\n".join(out), fresh


# ── state ────────────────────────────────────────────────────────────────────────────────────

class _Lock:
    def __init__(self, path: Path, timeout: float = LOCK_TIMEOUT_S):
        self.path, self.timeout, self.fh = path, timeout, None

    def __enter__(self):
        self.fh = open(self.path, "a+")
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                if fcntl is not None:
                    fcntl.flock(self.fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                else:
                    import msvcrt
                    self.fh.seek(0)
                    msvcrt.locking(self.fh.fileno(), msvcrt.LK_NBLCK, 1)
                return self
            except OSError:
                if time.monotonic() > deadline:
                    self.fh.close()
                    raise TimeoutError(f"lock {self.path}")
                time.sleep(0.02)

    def __exit__(self, *exc):
        try:
            if fcntl is not None:
                fcntl.flock(self.fh, fcntl.LOCK_UN)
            else:
                import msvcrt
                self.fh.seek(0)
                msvcrt.locking(self.fh.fileno(), msvcrt.LK_UNLCK, 1)
        finally:
            self.fh.close()


def _load(path: Path) -> dict:
    try:
        st = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(st, dict):
            st.setdefault("emitted", {})
            st.setdefault("decisions", {})
            return st
    except (OSError, ValueError):
        pass
    return {"session": None, "offset": 0, "emitted": {}, "decisions": {}}


def _write(path: Path, body: str) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    os.replace(tmp, path)


def transcript_reset(st: dict, session: str, transcript: str) -> str:
    """Why everything given so far must be forgotten ('' = nothing happened).

    A new session starts from an empty context, and a compaction summarises what we gave away.
    Both are visible without a single API call: the session id changes, or the transcript grows
    by a `compact_boundary`. Only the bytes appended since the last prompt are read.
    """
    path = Path(transcript) if transcript else None
    size = path.stat().st_size if path is not None and path.is_file() else 0
    if st.get("session") != session:
        st["session"], st["offset"] = session, size
        return "new session"
    offset, st["offset"] = int(st.get("offset") or 0), size
    if path is None or size == offset:
        return ""
    if size < offset:
        return "transcript rewritten"
    if size - offset > MAX_SCAN_BYTES:
        return "transcript grew too much to scan"
    with path.open("rb") as fh:
        fh.seek(offset)
        grown = fh.read(size - offset)
    return "compaction" if b'"compact_boundary"' in grown else ""


def _prune(st: dict, now: float) -> None:
    st["emitted"] = {k: t for k, t in st["emitted"].items() if now - float(t) < TTL_S}
    for fp, dec in list(st["decisions"].items()):
        if now - float(dec.get("at", 0)) >= DECISION_KEEP_S:
            st["decisions"].pop(fp, None)
            try:
                (STATE_DIR / dec.get("file", "")).unlink()
            except OSError:
                pass


def section_text(section: str, payload: dict, compute) -> str | None:
    """Text this prompt's slots carry for `section`; None = use the full section as before."""
    if not ENABLED:
        return None
    try:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        fp = fingerprint(payload)
        state_path = STATE_DIR / f"{section}.json"
        with _Lock(STATE_DIR / f"{section}.lock"):
            st = _load(state_path)
            why = transcript_reset(st, payload.get("session", ""), payload.get("transcript", ""))
            if why:
                st["emitted"] = {}
                st["last_reset"] = {"at": time.time(), "why": why}
            dec = st["decisions"].get(fp)
            if dec and (STATE_DIR / dec.get("file", "")).is_file():
                text = (STATE_DIR / dec["file"]).read_text(encoding="utf-8")
                if why:
                    _write(state_path, json.dumps(st))
                return text
            full = compute() or ""
            now = time.time()
            text, fresh = select(section, full, st["emitted"], now, chat_scope(payload.get("prompt", "")))
            for key in fresh:
                st["emitted"][key] = now
            name = f"{section}-{fp}.txt"
            _write(STATE_DIR / name, text)
            st["decisions"][fp] = {"at": now, "file": name}
            stats = st.setdefault("stats", {"prompts": 0, "full_chars": 0, "sent_chars": 0})
            stats["prompts"] += 1
            stats["full_chars"] += len(full)
            stats["sent_chars"] += len(text)
            _prune(st, now)
            _write(state_path, json.dumps(st))
            return text
    except Exception:
        return None
