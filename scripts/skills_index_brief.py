#!/usr/bin/env python3
"""skills/index_skills.yaml → skills/index_skills.brief.yaml: what CLAUDE.md @-imports on every call.

    skills_index_brief.py [<agent_dir>]        # default: $AGENT_DIR or the parent of this script's dir

The full index can be 20–85 KB and is re-read by every API call; two thirds of it are `notes` and
`key_operations` that matter only when that skill is used. The brief keeps what the agent needs to
pick a skill (desc, run, requires_*) and points to the full index for the rest. index_skills.yaml
stays the one source of truth; mcp_watchdog regenerates the brief whenever it is older.
"""
import os
import sys
from pathlib import Path

KEEP = ("user_facing_name", "desc", "run", "requires_env", "requires_auth", "requires_setup")

# A skill whose desc grew into a long per-site router can be given a hand-written short desc here
# (name -> text): the brief keeps WHEN to use it, the routes stay in the full index and SKILL.md.
BRIEF_DESC: dict = {}
# Any other desc that outgrows this is cut at a sentence end with a pointer to the full index.
DESC_MAX = 1500
DESC_CUT = 600


def _brief_desc(name: str, desc):
    if name in BRIEF_DESC:
        return BRIEF_DESC[name]
    if not isinstance(desc, str) or len(desc) <= DESC_MAX:
        return desc
    cut = max(desc.rfind(". ", 0, DESC_CUT), desc.rfind("; ", 0, DESC_CUT))
    head = desc[:cut + 1] if cut > 200 else desc[:DESC_CUT]
    return head.rstrip() + f" … Повний опис — skills/index_skills.yaml → {name}: прочитай перед використанням."
HEADER = (
    "# Короткий індекс скілів — він у контексті завжди. Точні команди (key_operations) і правила\n"
    "# (notes) кожного скіла — у skills/index_skills.yaml: перед першим використанням скіла в розмові\n"
    "# відкрий його розділ звідти через Read. Файл генерується з index_skills.yaml — не правити руками.\n"
)


def _entry(name: str, v):
    if not isinstance(v, dict):
        return v
    out = {f: v[f] for f in KEEP if f in v}
    if "desc" in out:
        out["desc"] = _brief_desc(name, out["desc"])
    return out


def build(src: Path, dst: Path, force: bool = False) -> bool:
    """Write the brief when it is missing or older than the index (or force). True when written."""
    import yaml
    if not src.is_file():
        return False
    if not force and dst.is_file() and dst.stat().st_mtime >= src.stat().st_mtime:
        return False
    data = yaml.safe_load(src.read_text(encoding="utf-8")) or {}
    brief = {}
    for section, entries in data.items():
        if not isinstance(entries, dict):
            continue
        brief[section] = {k: _entry(k, v) for k, v in entries.items()}
    tmp = dst.with_name(dst.name + ".tmp")
    tmp.write_text(HEADER + yaml.safe_dump(brief, allow_unicode=True, sort_keys=False, width=110),
                   encoding="utf-8")
    os.replace(tmp, dst)
    return True


def for_agent(agent_dir, force: bool = False) -> bool:
    skills = Path(agent_dir) / "skills"
    return build(skills / "index_skills.yaml", skills / "index_skills.brief.yaml", force=force)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--force"]
    base = args[0] if args else os.environ.get("AGENT_DIR") or str(Path(__file__).resolve().parents[1])
    print("written" if for_agent(base, force="--force" in sys.argv) else "up to date")
