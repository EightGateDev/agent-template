#!/usr/bin/env python3
"""Idempotent settings.json self-heal for an agent's HOME-isolated .claude/settings.json.

Ensures the per-turn wiring exists on EVERY launch, WITHOUT clobbering Claude-Code-managed
keys (theme, enabledPlugins, hasCompletedProjectOnboarding, autoUpdaterStatus, …):
  - hooks.UserPromptSubmit -> hooks/context_injector.py   (memory / fresh-now / routing inject)
  - hooks.Stop             -> hooks/reply_guard.py         (don't-drop-the-reply guard)
  - hooks.PreToolUse(Bash) -> hooks/outbound_guard.py      (no raw Bot API sends behind the log)
  - hooks.PreToolUse(reply)-> hooks/brevity_guard.py       (bounce a reply too long to be read)
  - hooks.Stop             -> hooks/promise_guard.py       (no time promise without an alarm)
  - hooks.PreToolUse(reply)-> hooks/absolute_guard.py      (only with guard/guard.env)
  - env  AGENT_NAME / AGENT_TIMEZONE / TZ                  (owner-zone process clock)
  - permissions.allow                                      (skip-permission tool allowlist)

Why this exists: agents provisioned before settings.json.tmpl carried this block got the hook
SCRIPTS on disk but UNWIRED — so context_injector never fired (no last-40 / MemPalace / persona
memory / fresh-now / routing injection). start.sh runs this on every launch, so the wiring converges. A no-op once correct.

Usage: heal_settings.py <agent_dir> [slug] [timezone]
"""
import json
import os
import re
import sys

# ── Persona note files, auto-loaded via @-import in CLAUDE.md  ──
# NOTE: keep these stubs BYTE-IDENTICAL to persona/MISTAKES.md.tmpl / persona/RULES.md.tmpl
# (test_heal_settings.py asserts equality). Two carriers, one text: a fresh install gets the .tmpl;
# an older install (that predates the .tmpl) gets these constants via create-if-missing.
MISTAKES_STUB = """# MISTAKES — мої помилки

<!-- ПРИЗНАЧЕННЯ: сюди я записую свої помилки, щоб не повторювати їх. Цей файл авто-
завантажується у контекст КОЖНОЇ сесії (@-import у CLAUDE.md) — усе, що тут записано,
я бачу перед тим як відповідати.

СКОУП УНІВЕРСАЛЬНИЙ (за замовчуванням): кожен запис стосується моєї роботи з КИМ ЗАВГОДНО —
власник, команда, клієнти, партнери — якщо у самому записі явно не сказано інше.

ЯК ЗАПИСУВАТИ (коли людина вказала на помилку і попросила занести):
• кожна помилка — ОКРЕМА одиниця (НЕ об'єднуй два різні принципи в один блок);
• розписуй обширно, не одним рядком — за форматом нижче, щоб з двох слів було зрозуміло, як діяти;
• тримай стислим: одна одиниця = кілька рядків. Дублі й застарілі — прибирай/об'єднуй.

ФОРМАТ ОДНОГО ЗАПИСУ:
## <короткий заголовок однієї помилки>
- Суть: <що саме я роблю не так>.
- Як правильно: <бажана поведінка>.
- Тригер (коли можна інакше): <виняток, якщо є; інакше «винятків нема»>.
- Чому: <причина і наслідок>.
-->

<!-- ↓ записи нижче ↓ -->
"""
RULES_STUB = """# RULES — правила від людини

<!-- ПРИЗНАЧЕННЯ: сюди я записую правила, які мені дали люди (власник, команда, клієнт). Цей
файл авто-завантажується у контекст КОЖНОЇ сесії (@-import у CLAUDE.md) — усе, що тут
записано, я бачу перед тим як відповідати.

СКОУП УНІВЕРСАЛЬНИЙ (за замовчуванням): правило діє у роботі з КИМ ЗАВГОДНО — власник,
команда, клієнти, партнери — якщо у самому записі явно не сказано інше.

ЯК ЗАПИСУВАТИ (коли людина дала правило і попросила занести):
• кожне правило — ОКРЕМА одиниця (НЕ об'єднуй два різні правила в один блок);
• розписуй обширно, не одним рядком — за форматом нижче;
• тримай стислим: одна одиниця = кілька рядків. Дублі й застарілі — прибирай/об'єднуй.

ФОРМАТ ОДНОГО ЗАПИСУ:
## <короткий заголовок одного правила>
- Правило: <що робити / чого не робити>.
- Як застосовувати: <конкретна поведінка>.
- Тригер (коли діє / коли виняток): <контекст; інакше «завжди»>.
- Чому / хто дав: <причина, джерело правила>.
-->

<!-- ↓ записи нижче ↓ -->
"""
CORE_RULES_STUB = """<!-- core_rules.md: сюди — лише правила, які я вже порушував ПОВТОРНО (до 4 КБ). Файл у контексті кожної сесії, RULES.md — лише уривками. -->
"""
NOTE_STUBS = {"MISTAKES.md": MISTAKES_STUB, "RULES.md": RULES_STUB, "core_rules.md": CORE_RULES_STUB}


def ensure_note_files(agent_dir):
    """Create persona/MISTAKES.md, RULES.md and core_rules.md from the stub if absent.
    NEVER overwrites — the agent mutates these files; clobbering would lose its writes.
    Case-INSENSITIVE existence check: an agent may have written lowercase mistakes.md/rules.md.
    On a case-sensitive FS, creating an uppercase sibling would split the data and shadow the
    real file via @-import — so if ANY case-variant exists, leave it alone."""
    persona = os.path.join(agent_dir, "persona")
    existing = {fn.lower() for fn in os.listdir(persona)} if os.path.isdir(persona) else set()
    for name, stub in NOTE_STUBS.items():
        if name.lower() in existing:
            continue
        os.makedirs(persona, exist_ok=True)
        path = os.path.join(persona, name)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(stub)
        os.replace(tmp, path)
        print(f"[hooks-heal] created persona/{name}")


def ensure_claude_md_imports(agent_dir, slug):
    """Idempotently add @-import lines for MISTAKES.md/RULES.md and the skill index to an
    existing CLAUDE.md.
    Matches by the 'persona/<NAME>.md' suffix so a manual pilot @-ref (any path form) is NOT
    duplicated. Inserts right after the persona/MEMORY.md @-import when present, else appends a
    small block. Touches nothing else in the file.

    skills/index_skills.yaml is in here for the same reason as the persona notes: CLAUDE.md
    only MENTIONS it, so the agent saw it solely if it chose to open the file. Without it
    a rule written into the index — "never call an image API yourself" — never reaches the
    model, and the agent writes its own script that calls the API directly. The index is the tool-level contract; it has to be in context, not
    merely on disk."""
    path = os.path.join(agent_dir, ".claude", "CLAUDE.md")
    if not os.path.exists(path):
        return
    try:
        txt = open(path, encoding="utf-8").read()
    except Exception:
        return
    lines = txt.splitlines()
    persona = os.path.join(agent_dir, "persona")
    by_lower = {fn.lower(): fn for fn in os.listdir(persona)} if os.path.isdir(persona) else {}

    def already(name):
        # Match @<path>persona/<name> anywhere on a line — absolute or relative, leading OR
        # inline ("My past mistakes: @persona/MISTAKES.md"), case-insensitive on the
        # filename (UPPER or lower). Prevents a duplicate @-import.
        return re.search(r"@\S*persona/" + re.escape(name), txt, re.IGNORECASE) is not None

    # Відмова конкретного агента від авто-імпорту важкого файлу: коли @-імпорти разом дуже великі,
    # контекст стискається десятки разів на добу і домовленості живуть недовго. Повний індекс скілів
    # і журнал власних правок такий агент читає на вимогу; без цієї позначки heal_settings
    # повертав би їх на кожному старті. Формат у CLAUDE.md агента:
    #   <!-- heal-settings-skip-import: index_skills.yaml self_fixes.md -->
    skip = set()
    for m in re.finditer(r"heal-settings-skip-import:([^>]*)-->", txt):
        skip |= {x.lower() for x in re.findall(r"[\w.\-]+\.(?:md|yaml)", m.group(1))}

    missing = []
    # open_loops.md і goals.md — це робочий стан («що ще висить», «до чого йдемо»).
    # CLAUDE.md ВЕЛИТЬ їх вести і тут же забороняє лишати .md без @-рядка — а самі
    # вони @-рядка не мали. Наслідок видно після автокомпакту: він лишає <1%
    # розмови, і єдиний файл,
    # де записано «це вже питали, це вже занесено», у контекст не потрапляє.
    # Тільки якщо файл реально є: @-рядок у нікуди нічого не дає.
    # self_fixes.md — журнал правок, які агент вносить у власні скіли. CLAUDE.md велить
    # писати туди рядок про кожну правку, а без @-імпорту агент про файл згадував лише
    # якщо сам вирішить його відкрити. Той самий клас проблеми, що з open_loops.md:
    # правило є, носій правила в контекст не потрапляє.
    # core_rules.md — короткий список правил, які вже порушувались повторно: RULES.md на lean-памʼяті
    # приходить лише уривками, а цей файл (≤ 4 КБ) агент бачить завжди.
    for name in ("MISTAKES.md", "RULES.md", "open_loops.md", "goals.md", "self_fixes.md", "core_rules.md"):
        if already(name) or name.lower() in skip:
            continue
        if name in ("open_loops.md", "goals.md", "self_fixes.md", "core_rules.md") and name.lower() not in by_lower:
            continue
        # Point the @-import at the REAL file (respects the on-disk case): an agent may have lowercase
        # mistakes.md — an uppercase @-ref would resolve to nothing on a case-sensitive FS.
        # And point it at THIS agent's directory, not a hardcoded /opt/<slug>: ensure_note_files
        # creates the stubs under agent_dir/persona/, so on any agent whose tree is not /opt/<slug>
        # the two disagreed and the import resolved to nothing.
        real = by_lower.get(name.lower(), name)
        missing.append(f"@{agent_dir.rstrip('/')}/persona/{real}")

    # The skill index, same treatment. Only when the file is actually there — a tree without one must not gain an @-import that resolves to nothing.
    # The short index (skills/index_skills.brief.yaml) IS the index import; the full one is read on
    # demand. Not knowing that, this hook would put the full one back on the next start and the agent
    # would load both (tens of KB more on every call). So with the short file on disk and @-imported, a full-index
    # @-line is that leftover and goes; a plain mention of the file (no @) stays.
    idx = os.path.join(agent_dir, "skills", "index_skills.yaml")
    brief = os.path.isfile(os.path.join(agent_dir, "skills", "index_skills.brief.yaml")) and re.search(
        r"@\S*skills/index_skills\.brief\.yaml", txt, re.IGNORECASE) is not None
    dropped = 0
    if brief:
        kept = [ln for ln in lines if not re.match(r"\s*@\S*skills/index_skills\.yaml\s*$", ln, re.IGNORECASE)]
        dropped, lines = len(lines) - len(kept), kept
    elif os.path.isfile(idx) and "index_skills.yaml" not in skip and not re.search(
            r"@\S*skills/index_skills\.yaml", txt, re.IGNORECASE):
        missing.append(f"@{agent_dir.rstrip('/')}/skills/index_skills.yaml")

    if not missing and not dropped:
        return

    anchor = next((i for i, ln in enumerate(lines)
                   if re.search(r"@\S*persona/MEMORY\.md", ln, re.IGNORECASE)), None)
    if not missing:
        pass
    elif anchor is not None:
        lines[anchor + 1:anchor + 1] = missing
    else:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("<!-- persona notes auto-loaded every session (heal_settings) -->")
        lines.extend(missing)

    new = "\n".join(lines)
    if txt.endswith("\n"):
        new += "\n"
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new)
    os.replace(tmp, path)
    if missing:
        print(f"[hooks-heal] added {len(missing)} @-import(s) to CLAUDE.md: "
              + ", ".join(m.rsplit("/", 1)[-1] for m in missing))
    if dropped:
        print(f"[hooks-heal] removed {dropped} full index_skills.yaml @-import(s): the short index is loaded")


def ensure_hooks(s, agent_dir):
    """Self-heal the hook registrations in a settings dict. Returns True if it changed anything.

    The one subtlety is the context injector. When settings.json registers the split hooks `ctx_core` +
    `ctx_slot`, `context_injector.py` must NOT also be registered: the slots already carry persona
    and history — keeping both delivers the same sections twice, once whole through the slots and
    once truncated to a ~2 KB preview through the injector (Claude Code caps each hook's
    additionalContext at 10 000 chars).

    heal runs on EVERY agent start (start.sh), so a naive "injector missing → add it" would undo
    the split setup on the first restart. Hence: if settings.json already has the split hooks, the
    injector is not re-added. Everything else still heals normally, including on split agents.
    """
    changed = False
    ci = f"python3 {agent_dir}/hooks/context_injector.py"
    rg = f"python3 {agent_dir}/hooks/reply_guard.py"
    h = s.get("hooks") or {}

    def has(evt, needle):
        for blk in (h.get(evt) or []):
            for hk in (blk.get("hooks") or []):
                if needle in (hk.get("command") or ""):
                    return True
        return False

    # Split-hook agents serve persona/history through ctx_core + ctx_slot; ctx_core alone is
    # enough to call the agent split, since the slot count is tunable and may legitimately be 0.
    split_installed = has("UserPromptSubmit", "ctx_core.py") or has("UserPromptSubmit", "ctx_slot.py")

    if os.path.exists(os.path.join(agent_dir, "hooks", "context_injector.py"))             and not split_installed and not has("UserPromptSubmit", "context_injector.py"):
        h.setdefault("UserPromptSubmit", []).append(
            {"matcher": "", "hooks": [{"type": "command", "command": ci}]})
        changed = True
    # NEVER register a hook whose script is not on disk. A Stop hook that cannot be executed
    # exits 2, and exit 2 on Stop means BLOCK — Claude Code refuses to end the turn and feeds the
    # error back, so the agent loops forever. That happens when the hooks live in a
    # different directory than the one heal wires.
    if os.path.exists(os.path.join(agent_dir, "hooks", "reply_guard.py")) \
            and not has("Stop", "reply_guard.py"):
        h.setdefault("Stop", []).append(
            {"matcher": "", "hooks": [{"type": "command", "command": rg}]})
        changed = True
    # Outbound guard (PreToolUse on Bash) — denies a raw Bot API send, which reaches Telegram
    # but does not write the messages.db `out` row, so the chat keeps
    # showing as waiting and the unanswered sweep nudges for an answer already given. Unconditional: every agent that can run Bash can make this mistake.
    og = f"python3 {agent_dir}/hooks/outbound_guard.py"
    if os.path.exists(os.path.join(agent_dir, "hooks", "outbound_guard.py")) \
            and not has("PreToolUse", "outbound_guard.py"):
        h.setdefault("PreToolUse", []).append(
            {"matcher": "Bash", "hooks": [{"type": "command", "command": og}]})
        changed = True
    # Brevity gate (PreToolUse on the Telegram reply tool) — bounces a reply that is too long to
    # be read. Deliberately NOT the LLM guard's job: absolute_guard tells its model to preserve
    # the meaning word-for-word, and shortening means dropping content, so a length rule there is
    # a contradiction (persona/GUARD.md.tmpl says as much). It also runs on the same
    # subscription and dies with the quota. A char count survives that.
    # Wired only where the script is on disk.
    bg = f"python3 {agent_dir}/hooks/brevity_guard.py"
    if os.path.exists(os.path.join(agent_dir, "hooks", "brevity_guard.py")) \
            and not has("PreToolUse", "brevity_guard.py"):
        h.setdefault("PreToolUse", []).append(
            {"matcher": "mcp__plugin_telegram_telegram__reply",
             "hooks": [{"type": "command", "command": bg}]})
        changed = True
    # Guard hook (PreToolUse on the Telegram reply tool) — wired ONLY when this agent has a
    # provisioned guard (guard/guard.env with a Claude token). Without guard.env the hook is dormant. Activate: drop guard.env + rules in
    # persona/GUARD.md + start <slug>-guard.service; the next heal wires the hook automatically.
    ag = f"python3 {agent_dir}/hooks/absolute_guard.py"
    if os.path.exists(os.path.join(agent_dir, "guard", "guard.env"))             and os.path.exists(os.path.join(agent_dir, "hooks", "absolute_guard.py"))             and not has("PreToolUse", "absolute_guard.py"):
        h.setdefault("PreToolUse", []).append(
            {"matcher": "mcp__plugin_telegram_telegram__reply",
             "hooks": [{"type": "command", "command": ag}]})
        changed = True
    # Promise guard (Stop) — блокує кінець турну, коли агент назвав користувачу час
    # («до 16:00», «за 30 хв», «сьогодні»), але не поставив будильник. Між турнами
    # агент не працює: «Прийняв — сьогодні. Роблю.» і години тиші до наступного пробудження.
    # Wired only where the script is on disk.
    pg = f"python3 {agent_dir}/hooks/promise_guard.py"
    if os.path.exists(os.path.join(agent_dir, "hooks", "promise_guard.py")) \
            and not has("Stop", "promise_guard.py"):
        h.setdefault("Stop", []).append(
            {"matcher": "", "hooks": [{"type": "command", "command": pg}]})
        changed = True
    if changed:
        s["hooks"] = h
    return changed


def main():
    agent_dir = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("AGENT_DIR", "")
    slug = sys.argv[2] if len(sys.argv) > 2 else os.path.basename(agent_dir.rstrip("/"))
    tz = sys.argv[3] if len(sys.argv) > 3 else (os.environ.get("AGENT_TIMEZONE") or "Europe/Kyiv")
    if not agent_dir:
        print("[hooks-heal] no agent_dir given", file=sys.stderr)
        return

    p = os.path.join(agent_dir, ".claude", "settings.json")
    try:
        s = json.load(open(p)) if os.path.exists(p) else {}
        if not isinstance(s, dict):
            s = {}
    except Exception:
        s = {}

    # Seed `changed` from ensure_hooks, not from the branches below. It used to be left unbound
    # until an env or permission branch happened to fire, so on a fully-healed agent — the steady
    # state right after setup — `if changed:` raised UnboundLocalError and heal did nothing
    # at all. And because the return value was discarded, a hook-only fix was never written out
    # even when it did run. 
    changed = ensure_hooks(s, agent_dir)

    # Nobody sits at an agent's terminal: a prompt suggestion (a guessed next message, generated by a
    # full-context call after every turn) and the «while you were away» recap only cost tokens — and
    # the dim suggestion in the input box keeps the watchdog from rotating the session.
    # The model is NOT forced here: pick it with ANTHROPIC_MODEL in .env or "model" in settings.json.
    for k, v in (("promptSuggestionEnabled", False), ("awaySummaryEnabled", False)):
        if s.get(k) != v:
            s[k] = v
            changed = True

    env = s.get("env") or {}
    for k, v in (("AGENT_NAME", slug), ("AGENT_TIMEZONE", tz), ("TZ", tz)):
        if env.get(k) != v:
            env[k] = v
            changed = True
    s["env"] = env

    perms = s.get("permissions") or {}
    if not perms.get("allow"):
        perms["allow"] = ["Bash(*)", "Read(*)", "Write(*)", "Edit(*)", "WebFetch(*)", "WebSearch(*)"]
        s["permissions"] = perms
        changed = True

    if changed:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + ".tmp"
        with open(tmp, "w") as f:
            json.dump(s, f, indent=2, ensure_ascii=False)
        os.replace(tmp, p)
        print(f"[hooks-heal] wired hooks/env/permissions in {p}")
    else:
        print("[hooks-heal] settings.json already wired — no change")

    # Persona notes (mistakes/rules): create-if-missing + idempotent CLAUDE.md @-imports.
    # For OLD agents whose repo predates the persona/*.md.tmpl + the CLAUDE.md @-lines.
    ensure_note_files(agent_dir)
    ensure_claude_md_imports(agent_dir, slug)


if __name__ == "__main__":
    main()
