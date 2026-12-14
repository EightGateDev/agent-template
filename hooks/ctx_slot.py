#!/usr/bin/env python3
"""Parameterised UserPromptSubmit hook — one slot of a self-partitioning context section.

    ctx_slot.py <persona|history> <index> <total_slots>

Claude Code caps each hook's additionalContext at 10 000 chars and cannot be told at runtime
to run one more hook — the hook list is read from settings.json before the turn. So the count
of slots is fixed at registration, but WHAT goes in them is decided per turn: each slot rebuilds
its section, runs the same deterministic chunker, and emits its own index. Add rules to
RULES.md and the section simply yields another chunk, which the next slot picks up. Nobody
re-partitions anything by hand.

That hand-partitioning is what this replaces. ctx_memory was split off ctx_identity manually
after it grew to 10 088 chars — over the cap, and it would have been truncated silently.

Cost, accepted deliberately: every slot of a section recomputes that section (persona files, or
ten rows of SQLite). Slots run in parallel, so wall-clock barely moves; it buys the property
that no slot depends on another's state, which would be a race between parallel hooks.

Overflow is never silent: if a section yields more chunks than there are slots, the last slot
appends an explicit warning telling the agent its context is incomplete and the operator to add
slots. Empty slots cost one no-op process.

Repeats are dropped (ctx_dedup): a unit of a section the session was already given
within 15 minutes does not travel again. Re-sending all of it on every prompt made a flood of
hundreds of forwarded messages carry ~20K chars of context each. If ctx_dedup is missing or fails, the slot sends the full section as before.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import context_injector as ci  # noqa: E402
import ctx_common as cc  # noqa: E402

try:
    import ctx_dedup  # noqa: E402
except Exception:          # a box that got ctx_slot without its sibling keeps the old behaviour
    ctx_dedup = None


def persona_section(text: str) -> str:
    root = Path(__file__).resolve().parent.parent
    if (root / 'data/lean_memory_enabled.json').exists():
        import memory_on_demand
        return memory_on_demand.render(root, text)
    if hasattr(ci, "persona_memory_block"):
        return ci.persona_memory_block(text) or ""
    return ""


def history_section(text: str) -> str:
    if hasattr(ci, "history_parts"):
        parts = ci.history_parts(text)
    else:
        tg = ci.extract_telegram_source(text)
        chat_id = tg["chat_id"] if tg else ci.get_current_chat_id()
        parts = []
        if chat_id:
            recent = ci.read_recent(chat_id)
            if recent:
                parts.append(recent)
            if hasattr(ci, "query_mempalace"):
                mem = ci.query_mempalace(chat_id, text)
                if mem:
                    parts.append("MemPalace context:\n" + mem)
        if hasattr(ci, "query_mempalace") and getattr(ci, "MEMEPALACE_URL", "") and text.strip():
            lessons = ci.query_mempalace("lessons", text[:200])
            if lessons:
                parts.append("Relevant lessons from past experience:\n" + lessons)
    # The message window is parts[0], so it lands in chunk 0 — the slot most certain to be
    # delivered. Retrieval extras trail behind it and are the first to overflow.
    return "\n\n".join(p for p in parts if p)


SECTIONS = {"persona": persona_section, "history": history_section}


def main() -> None:
    if len(sys.argv) < 4:
        cc.emit(ci, "")
        return
    kind, index, total = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
    if kind not in SECTIONS:
        cc.emit(ci, "")
        return

    if ctx_dedup is None:
        payload = {"prompt": cc.read_input(ci), "session": "", "transcript": ""}
    else:
        # Read stdin here, once: the dedup needs session_id and transcript_path besides the prompt.
        payload = ctx_dedup.read_payload(sys.stdin.buffer.read().decode("utf-8", "replace"))
    text = payload["prompt"]

    def full() -> str:
        return SECTIONS[kind](text)

    section = ctx_dedup.section_text(kind, payload, full) if ctx_dedup is not None else None
    if section is None:
        section = full()
    chunks = cc.chunk_text(section)
    cc.emit(ci, cc.slot_output(chunks, index, total))


if __name__ == "__main__":
    main()
