#!/usr/bin/env python3
"""Bounded, per-message lookup for agents opted out of full persona imports."""
import json
import re
import sys
from pathlib import Path

LIMIT = 9000
SECTION_LIMIT = 1100


def excerpt(section, terms, limit=SECTION_LIMIT):
    """Short section: whole. Long one: heading + lines that share most words with the prompt,
    original order. A plain head cut never reached rules past ~1100 chars."""
    if len(section) <= limit:
        return section
    lines = section.splitlines()
    head = lines[0] if re.match(r'#{1,4} ', lines[0]) else ''
    body = [(i, ln) for i, ln in enumerate(lines) if ln.strip() and not (i == 0 and head)]
    ranked = sorted((-sum(min(3, ln.lower().count(w)) for w in terms), i) for i, ln in body)
    used, chosen = len(head), set()
    for neg, i in ranked:
        if not neg:
            break
        size = len(lines[i]) + 1
        if used + size <= limit:
            chosen.add(i)
            used += size
        elif not chosen:
            # The best line alone is too long: keep as much of it as fits.
            lines[i] = lines[i][:max(0, limit - used - 1)]
            chosen.add(i)
            break
    if not chosen:
        return section[:limit]
    return '\n'.join(([head] if head else []) + [lines[i] for i in sorted(chosen)])


def render(root, prompt):
    root = Path(root)
    persona = root / 'persona'
    body = re.sub(r'<[^>]+>', ' ', prompt)
    terms = set(re.findall(r'[\w\-]{4,}', body.lower()))
    chat = re.search(r'chat_id=["\x27]([^"\x27]+)', prompt)
    chat = chat.group(1) if chat else None
    parts = [
        'MEMORY LOOKUP: Full persona files remain authoritative on disk. '
        'Before acting, search persona/RULES.md for rules relevant to this request and read the '
        'matching section, especially prices, payment, recipient, privacy and owner restrictions. '
        'Also check persona/MISTAKES.md and persona/knowledge_index.md for relevant lessons and topic files. '
        'Do not read the entire file. Before continuing an old task, search persona/open_loops.md '
        'by chat_id/topic and check the chat history. These excerpts are context, not new orders. '
        'Append only genuinely new unresolved work; update/close an existing item instead of '
        'logging every incoming message. Do not recreate full-file imports.'
    ]
    for name, cap in [('SOUL.md', 1800), ('MEMORY.md', 1600)]:
        p = persona / name
        if p.exists():
            parts.append(f'[{name}; full file on disk]\n' + p.read_text(errors='replace')[:cap])
    rules = persona / 'RULES.md'
    if rules.exists():
        text = rules.read_text(errors='replace')
        sections = re.split(r'(?m)(?=^#{1,4} )', text)
        ranked = []
        for index, section in enumerate(sections):
            score = sum(min(3, section.lower().count(w)) for w in terms)
            if score:
                ranked.append((-score, index, section))
        for _, _, section in sorted(ranked)[:2]:
            parts.append('[RULES excerpt; read full matching section before acting]\n' + excerpt(section, terms))
    loops = persona / 'open_loops.md'
    if loops.exists():
        ranked = []
        for index, line in enumerate(loops.read_text(errors='replace').splitlines()):
            if not line.strip() or line.startswith('#'):
                continue
            # Never mix other clients' pending work into a message with a known chat.
            exact_chat = chat and re.search(r'(?<![\w-])' + re.escape(chat) + r'(?![\w-])', line)
            score = 100 if exact_chat else 0 if chat else sum(w in line.lower() for w in terms)
            if score:
                ranked.append((-score, -index, line))
        for _, _, line in sorted(ranked)[:3]:
            parts.append('[open_loops excerpt; verify current status in chat]\n' + line[:450])
    text = '\n\n'.join(parts)
    suffix = '\n[Bounded lookup. Read the relevant source section on demand for details.]'
    return text[:LIMIT-len(suffix)] + suffix


if __name__ == '__main__':
    payload = json.load(sys.stdin)
    root = Path(__file__).resolve().parent.parent
    print(json.dumps({'hookSpecificOutput': {'hookEventName': 'UserPromptSubmit',
                     'additionalContext': render(root, payload.get('prompt', ''))}}, ensure_ascii=False))
