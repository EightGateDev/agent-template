#!/usr/bin/env python3
"""Shared plumbing for the split UserPromptSubmit hooks (ctx_core / ctx_memory / ctx_history).

Why the split exists: Claude Code caps each hook's additionalContext at 10 000 chars (docs:
code.claude.com/docs/en/hooks) and silently swaps anything larger for a ~2 KB preview stub
plus a file path the model never reads. The cap is PER HOOK though, and UserPromptSubmit takes
a list — verified empirically (Claude Code 2.1.x): three hooks of ~7.8 KB each all
arrived whole, 24 305 chars in one turn, zero truncation. So blocks get their own envelopes
instead of competing for one.

Why everything here is defensive: context_injector.py may differ between installations (a
customised fork, an older version with no search nudge and no budget helpers). These wrappers
therefore prefer the injector's own API when it exists and fall back when it does not, so
adopting the split is "drop in the files + register them", with no surgery on the injector.
"""
import json
import sys

def read_input(ci) -> str:
    """Prompt text from the hook payload — via the injector's parser when it has one."""
    if hasattr(ci, "read_input"):
        return ci.read_input()
    try:
        # Decode stdin as UTF-8 explicitly, not the locale codec: these hooks match Cyrillic
        # (search-intent regex, СИСТЕМА-* sentinels) and a non-UTF-8 locale mangles the bytes.
        raw = sys.stdin.buffer.read().decode("utf-8", "replace")
        d = json.loads(raw) if raw.strip() else {}
        return d.get("prompt") or d.get("message") or d.get("text") or ""
    except Exception:
        return ""


BUDGET_CHARS = 9000  # the 10 000 cap, minus room for the JSON envelope


def fit(ci, blocks: list) -> str:
    """blocks = [(priority, text)] — join them, dropping the lowest priority until they fit.

    Deliberately NOT delegated to the injector's own fit_to_budget: older injectors do not
    have one, and those are exactly the installations whose blocks are oversized. A
    wrapper that only enforced the budget where a budget already existed would enforce it
    nowhere it matters. Dropping beats truncating — a half-cut memory block is worse than a
    missing one, because the agent acts on the half it got.
    """
    kept = [(p, t) for p, t in blocks if t]
    while kept:
        joined = "\n\n".join(t for _, t in kept)
        if len(joined) <= BUDGET_CHARS:
            return joined
        worst = max(range(len(kept)), key=lambda i: kept[i][0])
        if kept[worst][0] == 0:
            # Everything left is critical. Hand it over oversized and let Claude Code decide —
            # emitting nothing would be strictly worse.
            return joined
        kept.pop(worst)
    return ""


# persona_memory_block returns identity and durable memory glued into ONE string, and on a
# well-fed agent that string alone exceeds the per-hook cap: 10 088 chars were measured,
# i.e. the memory hook was about to be truncated on its own. Since a single block
# cannot be budgeted (dropping it loses everything), it is cut along its own headings and the
# halves travel in separate hooks.
PERSONA_SPLIT_MARKERS = ("Memory index", "YOUR DURABLE MEMORY")


def split_persona(block: str):
    """Return (identity_part, memory_part). Either may be '' if the block lacks that section."""
    if not block:
        return "", ""
    cut = min((block.find(m) for m in PERSONA_SPLIT_MARKERS if block.find(m) > 0), default=-1)
    if cut <= 0:
        # No recognisable memory heading — treat the whole thing as identity rather than
        # guessing a byte offset and cutting a sentence in half.
        return block, ""
    return block[:cut].rstrip(), block[cut:]


OVERFLOW_WARNING = (
    "\n\n⚠ CONTEXT OVERFLOW: {n} more chunk(s) of this section did not fit into the available "
    "hook slots and were NOT delivered to you. Treat what you have as incomplete: before acting "
    "on memory or history, re-read the source (persona/ files, `read_messages --search`). "
    "Operator: add more ctx_slot.py hooks (and raise the slot count) in .claude/settings.json."
)


def chunk_text(text: str, budget: int = BUDGET_CHARS) -> list:
    """Split text into chunks of at most `budget` chars, cutting on natural boundaries.

    Three levels, each used only when the previous one leaves something too big: paragraphs
    (blank-line separated), then lines, then — as a last resort — a hard character cut. The
    hard cut exists so a single 20 KB line still gets delivered rather than silently dropped,
    but everything above it is chosen so real content (a persona heading, a chat message) is
    never severed mid-sentence.

    This is what makes the slot count self-adjusting: as RULES.md and MEMORY.md grow, the same
    input simply yields more chunks and the next slot picks them up. Nobody has to re-partition
    the hooks by hand — which is exactly what went wrong when ctx_memory silently hit 10 088
    chars and would have been truncated with no signal.
    """
    if not text:
        return []
    out, cur = [], ""

    def flush():
        nonlocal cur
        if cur:
            out.append(cur)
            cur = ""

    def add(piece: str, sep: str):
        nonlocal cur
        candidate = (cur + sep + piece) if cur else piece
        if len(candidate) <= budget:
            cur = candidate
        else:
            flush()
            cur = piece

    for para in text.split("\n\n"):
        if len(para) <= budget:
            add(para, "\n\n")
            continue
        flush()
        for line in para.split("\n"):
            if len(line) <= budget:
                add(line, "\n")
                continue
            flush()
            for i in range(0, len(line), budget):
                out.append(line[i:i + budget])
    flush()
    return out


def slot_output(chunks: list, index: int, total_slots: int) -> str:
    """Return the chunk this slot carries, warning loudly on the last slot if any were lost."""
    body = chunks[index] if index < len(chunks) else ""
    if index == total_slots - 1 and len(chunks) > total_slots:
        # Never let overflow be silent — that is the failure mode this whole redesign exists
        # to kill. If the tail cannot fit, the agent is told its context is incomplete.
        body = (body or "") + OVERFLOW_WARNING.format(n=len(chunks) - total_slots)
    return body


def emit(ci, context: str) -> None:
    """Print the hook response. Empty context = no additionalContext at all."""
    if hasattr(ci, "emit"):
        ci.emit(context)
        return
    if context:
        print(json.dumps({"continue": True, "hookSpecificOutput": {
            "hookEventName": "UserPromptSubmit", "additionalContext": context}}))
    else:
        print(json.dumps({"continue": True}))
