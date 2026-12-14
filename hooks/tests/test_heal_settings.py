"""Tests for the persona-notes / CLAUDE.md-import self-heal in heal_settings.py.

These cover the NEW behaviour added for @mistakes/@rules rollout to the fleet:
- create-if-missing persona/MISTAKES.md + persona/RULES.md (never clobber agent's writes)
- idempotent @-import insertion into an existing (per-agent-rendered) CLAUDE.md
  (must not duplicate an @-ref the agent added by hand).
"""
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import heal_settings  # noqa: E402


def _claude_md(tmp_path, body):
    d = tmp_path / ".claude"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "CLAUDE.md"
    p.write_text(body, encoding="utf-8")
    return p


# ── create-if-missing note files ──────────────────────────────────────────────

def test_creates_missing_note_files(tmp_path):
    (tmp_path / "persona").mkdir()
    heal_settings.ensure_note_files(str(tmp_path))
    for name in ("MISTAKES.md", "RULES.md"):
        f = tmp_path / "persona" / name
        assert f.exists()
        assert "СКОУП УНІВЕРСАЛЬНИЙ" in f.read_text(encoding="utf-8")


def test_creates_persona_dir_if_absent(tmp_path):
    heal_settings.ensure_note_files(str(tmp_path))  # no persona/ yet
    assert (tmp_path / "persona" / "MISTAKES.md").exists()
    assert (tmp_path / "persona" / "RULES.md").exists()


def test_preserves_existing_note_files(tmp_path):
    persona = tmp_path / "persona"
    persona.mkdir()
    original = "# MISTAKES\n\n## моя реальна помилка\n- Суть: тест\n"
    (persona / "MISTAKES.md").write_text(original, encoding="utf-8")
    heal_settings.ensure_note_files(str(tmp_path))
    assert (persona / "MISTAKES.md").read_text(encoding="utf-8") == original
    # the missing one is still created
    assert (persona / "RULES.md").exists()


# ── idempotent CLAUDE.md @-import insertion ───────────────────────────────────

def _imp(base, name):
    """The @-import heal writes: rooted at the agent's OWN directory, not /opt/<slug>.
    ensure_note_files creates the stubs under agent_dir/persona/, so the import has to match —
    they could disagree (tree in one place, import to /opt/<slug>) and resolve to nothing."""
    return "@" + str(base).rstrip("/") + "/persona/" + name


def test_inserts_imports_after_memory_anchor(tmp_path):
    body = "# Agent\n\n## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n\nSome text.\n"
    p = _claude_md(tmp_path, body)
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    txt = p.read_text(encoding="utf-8")
    lines = txt.splitlines()
    i = lines.index("@/opt/myslug/persona/MEMORY.md")
    assert lines[i + 1] == _imp(tmp_path, "MISTAKES.md")
    assert lines[i + 2] == _imp(tmp_path, "RULES.md")


def test_imports_idempotent(tmp_path):
    p = _claude_md(tmp_path, "## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    txt = p.read_text(encoding="utf-8")
    assert txt.count("persona/MISTAKES.md") == 1
    assert txt.count("persona/RULES.md") == 1


def test_imports_skip_when_pilot_ref_present(tmp_path):
    # agent with hand-added @-refs: agent already hand-added the @-refs — must not duplicate.
    body = (
        "## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n"
        "@/opt/myslug/persona/MISTAKES.md\n@/opt/myslug/persona/RULES.md\n"
    )
    p = _claude_md(tmp_path, body)
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    txt = p.read_text(encoding="utf-8")
    assert txt.count("persona/MISTAKES.md") == 1
    assert txt.count("persona/RULES.md") == 1


def _mkindex(base):
    """The skill index only gets an @-import when it actually exists on disk."""
    d = base / "skills"
    d.mkdir(parents=True, exist_ok=True)
    (d / "index_skills.yaml").write_text("skills: {}\n", encoding="utf-8")
    return "@" + str(base).rstrip("/") + "/skills/index_skills.yaml"


def test_imports_skill_index_when_present(tmp_path):
    # A rule written into the index binds nothing while the index is merely referenced —
    # the agent has to see the index itself in every call.
    want = _mkindex(tmp_path)
    p = _claude_md(tmp_path, "## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    assert want in p.read_text(encoding="utf-8")


def test_skill_index_import_idempotent(tmp_path):
    _mkindex(tmp_path)
    p = _claude_md(tmp_path, "## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    assert p.read_text(encoding="utf-8").count("skills/index_skills.yaml") == 1


def test_no_skill_index_import_when_file_absent(tmp_path):
    # Never import a path that resolves to nothing.
    p = _claude_md(tmp_path, "## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    assert "index_skills.yaml" not in p.read_text(encoding="utf-8")


# The short index goes into every call, the full one is read on demand. The hook has to know the
# short one IS the index import, or it puts the full one back on the next start and both get loaded.

def _mkbrief(base):
    (base / "skills" / "index_skills.brief.yaml").write_text("skills: {}\n", encoding="utf-8")
    return "@" + str(base).rstrip("/") + "/skills/index_skills.brief.yaml"


def test_brief_index_counts_as_the_index(tmp_path):
    full = _mkindex(tmp_path)
    brief = _mkbrief(tmp_path)
    p = _claude_md(tmp_path, f"## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n{brief}\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    txt = p.read_text(encoding="utf-8")
    assert brief in txt.splitlines()
    assert full not in txt


def test_full_index_put_back_next_to_brief_is_removed(tmp_path):
    full = _mkindex(tmp_path)
    brief = _mkbrief(tmp_path)
    mention = "Exact commands live in `skills/index_skills.yaml` — Read that skill's entry there."
    p = _claude_md(tmp_path, f"## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n{full}\n{brief}\n{mention}\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    lines = p.read_text(encoding="utf-8").splitlines()
    assert full not in lines
    assert lines.count(brief) == 1
    assert mention in lines  # a mention is not an import


def test_brief_line_without_brief_file_keeps_the_full_index(tmp_path):
    # The short file was never built — the full one must stay, or the agent has no index at all.
    full = _mkindex(tmp_path)
    brief = "@" + str(tmp_path).rstrip("/") + "/skills/index_skills.brief.yaml"
    p = _claude_md(tmp_path, f"## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n{brief}\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    assert full in p.read_text(encoding="utf-8").splitlines()


def test_imports_append_when_no_anchor(tmp_path):
    p = _claude_md(tmp_path, "# Agent\n\nNo memory import here.\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    txt = p.read_text(encoding="utf-8")
    assert _imp(tmp_path, "MISTAKES.md") in txt
    assert _imp(tmp_path, "RULES.md") in txt


def test_imports_noop_when_no_claude_md(tmp_path):
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")  # must not raise


# ── edge cases: inline @-refs + lowercase mistakes.md ──

def test_note_files_case_insensitive_skip(tmp_path):
    # The agent wrote lowercase mistakes.md — must NOT create an uppercase MISTAKES.md sibling.
    persona = tmp_path / "persona"
    persona.mkdir()
    (persona / "mistakes.md").write_text("# Помилки\n\n## 2026-07-21\n- ...\n", encoding="utf-8")
    (persona / "rules.md").write_text("# Правила\n", encoding="utf-8")
    heal_settings.ensure_note_files(str(tmp_path))
    names = {p.name for p in persona.iterdir()}
    assert "MISTAKES.md" not in names and "RULES.md" not in names
    assert names == {"mistakes.md", "rules.md", "core_rules.md"}


def test_imports_skip_inline_ref(tmp_path):
    # my-agent: @-refs are inline (not at line start) and relative — must not duplicate.
    body = (
        "## IDENTITY\n"
        "Facts about the user: @persona/MEMORY.md\n"
        "My past mistakes (do not repeat): @persona/MISTAKES.md\n"
        "Explicit rules given by owner and team: @persona/RULES.md\n"
    )
    p = _claude_md(tmp_path, body)
    heal_settings.ensure_claude_md_imports(str(tmp_path), "my-agent")
    txt = p.read_text(encoding="utf-8")
    assert txt.count("MISTAKES.md") == 1
    assert txt.count("RULES.md") == 1


def test_imports_skip_lowercase_ref(tmp_path):
    # a hypothetical agent that DID wire a lowercase @-import — case-insensitive match.
    body = "## MEMORY\n\n@/opt/x/persona/MEMORY.md\n@/opt/x/persona/mistakes.md\n@/opt/x/persona/rules.md\n"
    p = _claude_md(tmp_path, body)
    heal_settings.ensure_claude_md_imports(str(tmp_path), "x")
    txt = p.read_text(encoding="utf-8")
    assert txt.lower().count("persona/mistakes.md") == 1
    assert txt.lower().count("persona/rules.md") == 1


def test_imports_use_real_lowercase_filename(tmp_path):
    # Lowercase files on disk, no @-ref yet → heal must @-import the REAL (lowercase)
    # names, else the import resolves to nothing on a case-sensitive FS.
    persona = tmp_path / "persona"
    persona.mkdir()
    (persona / "mistakes.md").write_text("# Помилки\n", encoding="utf-8")
    (persona / "rules.md").write_text("# Правила\n", encoding="utf-8")
    p = _claude_md(tmp_path, "## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    txt = p.read_text(encoding="utf-8")
    assert _imp(tmp_path, "mistakes.md") in txt
    assert _imp(tmp_path, "rules.md") in txt
    assert "MISTAKES.md" not in txt and "RULES.md" not in txt


def test_imports_anchor_matches_inline_memory(tmp_path):
    # when only MEMORY is present (inline), MISTAKES/RULES get inserted right after it.
    body = "## IDENTITY\nFacts: @persona/MEMORY.md\nmore text\n"
    p = _claude_md(tmp_path, body)
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    lines = p.read_text(encoding="utf-8").splitlines()
    i = next(k for k, ln in enumerate(lines) if "persona/MEMORY.md" in ln)
    assert lines[i + 1] == _imp(tmp_path, "MISTAKES.md")
    assert lines[i + 2] == _imp(tmp_path, "RULES.md")


# ── stub / .tmpl drift guard ──────────────────────────────────────────────────

def test_stub_matches_tmpl():
    """heal's inline stub (for old agents) must equal the .tmpl (for new agents) — else
    old and new agents diverge on the note-file preamble/format."""
    persona = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "persona",
    )
    for name, stub in heal_settings.NOTE_STUBS.items():
        path = os.path.join(persona, name + ".tmpl")
        if not os.path.exists(path):      # the archive may ship the stubs only inline
            continue
        with open(path, encoding="utf-8") as f:
            assert f.read() == stub, f"{name}.tmpl drifted from heal_settings.{name} stub"


# ── split-hook coexistence ────────────────────────────────────────────────────
# heal re-adds context_injector.py on every agent start (start.sh runs it), while an agent
# configured with the split slots must NOT keep it — keeping both delivers the same
# persona/history twice, once whole through the slots and once truncated to a ~2 KB
# preview through the injector. heal must therefore stand down once slots are present.

def _agent_dir(tmp_path):
    """A tree that actually HAS the hook scripts.

    heal refuses to register a hook whose script is missing (a Stop hook that cannot run exits 2,
    and exit 2 on Stop means BLOCK — so the agent loops), so tests that expect
    a registration must put the files on disk.
    """
    d = tmp_path / "opt" / "demo"
    (d / "hooks").mkdir(parents=True)
    for n in ("context_injector.py", "reply_guard.py", "outbound_guard.py"):
        (d / "hooks" / n).write_text("# stub", encoding="utf-8")
    return d


def _settings_with(commands):
    return {"hooks": {"UserPromptSubmit": [{"matcher": "", "hooks": [
        {"type": "command", "command": c} for c in commands]}]}}


def test_injector_added_when_no_hooks_at_all(tmp_path):
    """Unmigrated agent: heal still installs the single injector."""
    d = _agent_dir(tmp_path)
    s = {}
    heal_settings.ensure_hooks(s, str(d))
    cmds = [h["command"] for b in s["hooks"]["UserPromptSubmit"] for h in b["hooks"]]
    assert any("context_injector.py" in c for c in cmds)


def test_injector_not_readded_when_slots_present():
    """Split-hook agent: heal must NOT bring the injector back — that is the doubling bug."""
    s = _settings_with([
        "python3 /opt/demo/hooks/ctx_core.py",
        "python3 /opt/demo/hooks/ctx_slot.py persona 0 6",
        "python3 /opt/demo/hooks/ctx_slot.py history 0 3",
    ])
    heal_settings.ensure_hooks(s, "/opt/demo")
    cmds = [h["command"] for b in s["hooks"]["UserPromptSubmit"] for h in b["hooks"]]
    assert not any("context_injector.py" in c for c in cmds), (
        "heal re-added context_injector alongside the slots — persona/history delivered twice"
    )


def test_ctx_core_alone_is_enough_to_stand_down():
    """Slot count is tunable and may be zero; ctx_core alone already means 'migrated'."""
    s = _settings_with(["python3 /opt/demo/hooks/ctx_core.py"])
    heal_settings.ensure_hooks(s, "/opt/demo")
    cmds = [h["command"] for b in s["hooks"]["UserPromptSubmit"] for h in b["hooks"]]
    assert not any("context_injector.py" in c for c in cmds)


def test_reply_guard_still_healed_on_split_agents(tmp_path):
    """Standing down applies ONLY to the injector — the Stop guard is unrelated."""
    d = _agent_dir(tmp_path)
    s = _settings_with(["python3 /opt/demo/hooks/ctx_core.py"])
    heal_settings.ensure_hooks(s, str(d))
    stop = [h["command"] for b in s["hooks"].get("Stop", []) for h in b["hooks"]]
    assert any("reply_guard.py" in c for c in stop)


def test_outbound_guard_wired_on_bash(tmp_path):
    """The raw-send guard only works if it is matched against Bash, not the reply tool."""
    d = _agent_dir(tmp_path)
    s = {}
    heal_settings.ensure_hooks(s, str(d))
    blocks = [b for b in s["hooks"]["PreToolUse"]
              if any("outbound_guard.py" in h["command"] for h in b["hooks"])]
    assert len(blocks) == 1
    assert blocks[0]["matcher"] == "Bash"


def test_outbound_guard_not_duplicated(tmp_path):
    d = _agent_dir(tmp_path)
    s = {}
    heal_settings.ensure_hooks(s, str(d))
    heal_settings.ensure_hooks(s, str(d))
    cmds = [h["command"] for b in s["hooks"]["PreToolUse"] for h in b["hooks"]]
    assert sum("outbound_guard.py" in c for c in cmds) == 1


def test_outbound_guard_not_wired_without_the_script(tmp_path):
    """Same rule as reply_guard: never register a hook whose script is not on disk."""
    d = tmp_path / "opt" / "bare"
    (d / "hooks").mkdir(parents=True)
    s = {}
    heal_settings.ensure_hooks(s, str(d))
    cmds = [h["command"] for b in s.get("hooks", {}).get("PreToolUse", []) for h in b["hooks"]]
    assert not any("outbound_guard.py" in c for c in cmds)


def test_injector_not_duplicated_when_already_present():
    s = _settings_with(["python3 /opt/demo/hooks/context_injector.py"])
    heal_settings.ensure_hooks(s, "/opt/demo")
    cmds = [h["command"] for b in s["hooks"]["UserPromptSubmit"] for h in b["hooks"]]
    assert sum("context_injector.py" in c for c in cmds) == 1


def test_main_survives_a_fully_healed_agent(tmp_path, monkeypatch, capsys):
    """The steady state right after a rollout must not crash heal.

    `changed` used to be left unbound until an env or permission branch fired, so an agent whose
    settings were already correct blew up with UnboundLocalError and heal silently did nothing.
    Running main() twice reproduces it: the second pass has nothing
    left to change.
    """
    d = tmp_path / "opt" / "demo"
    (d / ".claude").mkdir(parents=True)
    (d / "hooks").mkdir()
    (d / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(heal_settings.sys, "argv",
                        ["heal_settings.py", str(d), "demo", "Europe/Kyiv"])
    heal_settings.main()
    heal_settings.main()          # second pass: everything already wired
    out = capsys.readouterr().out
    assert "already wired" in out


def test_hook_only_change_is_persisted(tmp_path, monkeypatch):
    """A settings file whose env and permissions are already right, but whose hooks are not,
    still gets written — the hook fix used to be computed and then thrown away."""
    d = _agent_dir(tmp_path)
    (d / ".claude").mkdir(parents=True)
    p = d / ".claude" / "settings.json"
    p.write_text(json.dumps({
        "env": {"AGENT_NAME": "demo", "AGENT_TIMEZONE": "Europe/Kyiv", "TZ": "Europe/Kyiv"},
        "permissions": {"allow": ["Bash(*)"]},
    }), encoding="utf-8")
    monkeypatch.setattr(heal_settings.sys, "argv",
                        ["heal_settings.py", str(d), "demo", "Europe/Kyiv"])
    heal_settings.main()
    cmds = [h["command"] for b in json.loads(p.read_text(encoding="utf-8"))
            ["hooks"]["UserPromptSubmit"] for h in b["hooks"]]
    assert any("context_injector.py" in c or "ctx_core.py" in c for c in cmds)


def test_missing_hook_script_is_never_registered(tmp_path):
    """Heal must not wire <dir>/hooks/reply_guard.py on a clone that keeps its hooks
    in <dir>/agent/hooks/ — the file does not exist, `python3 <missing>` exits 2, and exit 2 on a
    Stop hook means BLOCK — the agent could no longer end a turn."""
    d = tmp_path / "opt" / "clone"
    (d / "hooks").mkdir(parents=True)          # dir exists, scripts do not
    s = {}
    heal_settings.ensure_hooks(s, str(d))
    cmds = [h["command"] for blk in s.get("hooks", {}).values()
            for b in blk for h in b.get("hooks", [])]
    assert not any("reply_guard.py" in c for c in cmds)
    assert not any("context_injector.py" in c for c in cmds)


# ── робочий стан переживає автокомпакт лише через @-import ────────────────────

def test_open_loops_and_goals_are_imported_when_present(tmp_path):
    """CLAUDE.md велить вести open_loops.md/goals.md, але @-рядка їм не давав.
    Після автокомпакту це єдиний файл, де записано «це вже питали / це вже занесено» —
    і без @-рядка він у контекст не потрапляв."""
    persona = tmp_path / "persona"
    persona.mkdir()
    for n in ("MISTAKES.md", "RULES.md", "open_loops.md", "goals.md"):
        (persona / n).write_text("x", encoding="utf-8")
    p = _claude_md(tmp_path, "## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    txt = p.read_text(encoding="utf-8")
    assert _imp(tmp_path, "open_loops.md") in txt
    assert _imp(tmp_path, "goals.md") in txt


def test_absent_open_loops_gets_no_dangling_import(tmp_path):
    """@-рядок у неіснуючий файл нічого не дає — не додаємо."""
    persona = tmp_path / "persona"
    persona.mkdir()
    (persona / "MISTAKES.md").write_text("x", encoding="utf-8")
    (persona / "RULES.md").write_text("x", encoding="utf-8")
    p = _claude_md(tmp_path, "## MEMORY\n\n@/opt/myslug/persona/MEMORY.md\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    assert "open_loops.md" not in p.read_text(encoding="utf-8")


def test_promise_guard_is_wired_only_when_the_script_is_there(tmp_path):
    (tmp_path / "hooks").mkdir()
    s = {}
    heal_settings.ensure_hooks(s, str(tmp_path))
    assert "promise_guard" not in json.dumps(s)          # dormant без файлу
    (tmp_path / "hooks" / "promise_guard.py").write_text("x", encoding="utf-8")
    heal_settings.ensure_hooks(s, str(tmp_path))
    assert "promise_guard.py" in json.dumps(s.get("hooks", {}).get("Stop", []))


def test_agent_can_opt_out_of_heavy_imports(tmp_path):
    # Повний індекс скілів і журнал правок читаються на вимогу, а heal_settings
    # не повертає їх у CLAUDE.md, якщо агент явно відмовився позначкою.
    (tmp_path / ".claude").mkdir()
    (tmp_path / "persona").mkdir()
    (tmp_path / "skills").mkdir()
    for n in ("MEMORY.md", "MISTAKES.md", "RULES.md", "self_fixes.md", "open_loops.md"):
        (tmp_path / "persona" / n).write_text("x", encoding="utf-8")
    (tmp_path / "skills" / "index_skills.yaml").write_text("x", encoding="utf-8")
    md = tmp_path / ".claude" / "CLAUDE.md"
    md.write_text(f"## MEMORY\n@{tmp_path}/persona/MEMORY.md\n"
                  "<!-- heal-settings-skip-import: index_skills.yaml self_fixes.md -->\n", encoding="utf-8")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    txt = md.read_text(encoding="utf-8")
    assert "persona/MISTAKES.md" in txt and "persona/RULES.md" in txt and "persona/open_loops.md" in txt
    assert "@" + str(tmp_path) + "/persona/self_fixes.md" not in txt
    assert "/skills/index_skills.yaml" not in txt.replace("skip-import: index_skills.yaml", "")


# ── persona/core_rules.md: короткий список повторених помилок ────────────────

def test_core_rules_stub_created_and_never_overwritten(tmp_path):
    heal_settings.ensure_note_files(str(tmp_path))
    f = tmp_path / "persona" / "core_rules.md"
    stub = f.read_text(encoding="utf-8")
    assert "ПОВТОРНО" in stub and len(stub.encode()) <= 4096
    f.write_text("- моє правило\n", encoding="utf-8")
    heal_settings.ensure_note_files(str(tmp_path))
    assert f.read_text(encoding="utf-8") == "- моє правило\n"


def test_core_rules_imported_only_when_file_exists(tmp_path):
    _claude_md(tmp_path, "@/opt/x/persona/MEMORY.md\n")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    assert "core_rules.md" not in (tmp_path / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    (tmp_path / "persona").mkdir()
    (tmp_path / "persona" / "core_rules.md").write_text("x", encoding="utf-8")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    heal_settings.ensure_claude_md_imports(str(tmp_path), "myslug")
    txt = (tmp_path / ".claude" / "CLAUDE.md").read_text(encoding="utf-8")
    assert txt.count(_imp(tmp_path, "core_rules.md")) == 1
