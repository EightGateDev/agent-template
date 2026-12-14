#!/usr/bin/env python3
"""Підготувати HOME фонового виконавця: /opt/<slug>-<імʼя>.

Свій HOME потрібен, бо діалогова сесія стартує з `--continue` і бере НАЙНОВІШИЙ
транскрипт у своєму HOME: прогін `claude -p` у тому ж HOME лишає транскрипт, який сесія
підхопить після рестарту (пробний транскрипт зациклив би старт).
А ще в каталозі агента лежить `.claude/settings.json` з хуками діалогу (інжектори персони,
reply_guard, outbound_guard тощо) — виконавцю вони не потрібні й заважають.

Усе спільне — симлінками на каталог агента (skills, data, persona, scratchpad, .env,
.config для gog, кеші). Своє — `.claude/` (CLAUDE.md з роллю, мінімальний settings.json,
копія credentials, `channels` → симлінк на messages.db агента) і `logs/`.

    python3 skills/worker/setup_home.py writer
    python3 skills/worker/setup_home.py writer --check
"""
import argparse
import json
import os
import shutil
import sys

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG = os.path.join(AGENT_DIR, "data", "workers.json")
SHARED = ["skills", "data", "persona", "scratchpad", "hooks", ".env", ".config", ".cache", ".local",
          ".npm", ".venv", ".agent-browser", "google-chrome-for-testing", "agent-mvp", "gogcli"]


def link(src, dst):
    if os.path.islink(dst):
        if os.readlink(dst) == src:
            return "є"
        os.unlink(dst)
    elif os.path.exists(dst):
        return f"⛔ {dst} існує і не симлінк — не чіпаю"
    os.symlink(src, dst)
    return "створено"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("name")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    cfg = json.load(open(CONFIG, encoding="utf-8"))
    w = cfg["workers"][a.name]
    home = w["home"]
    print(f"── виконавець «{a.name}» · HOME {home}")
    if a.check:
        for d in SHARED + [".claude/CLAUDE.md", ".claude/settings.json", ".claude/.credentials.json",
                           ".claude/channels", "logs", ".claude.json"]:
            p = os.path.join(home, d)
            print(f"   {'✅' if os.path.exists(p) else '⛔'} {d}" + (f" → {os.readlink(p)}" if os.path.islink(p) else ""))
        return
    os.makedirs(home, exist_ok=True)
    os.makedirs(os.path.join(home, ".claude"), exist_ok=True)
    os.makedirs(os.path.join(home, "logs"), exist_ok=True)
    for d in SHARED:
        src = os.path.join(AGENT_DIR, d)
        if not os.path.exists(src):
            print(f"   · {d}: у агента немає — пропускаю")
            continue
        print(f"   {d}: {link(src, os.path.join(home, d))}")
    print(f"   .claude/channels: {link(os.path.join(AGENT_DIR, '.claude', 'channels'), os.path.join(home, '.claude', 'channels'))}")
    # credentials + стан CLI — копії (не симлінки: CLI переписує їх при оновленні токена)
    for f in (".claude/.credentials.json",):
        src, dst = os.path.join(AGENT_DIR, f), os.path.join(home, f)
        if os.path.exists(src):
            shutil.copy2(src, dst)
            os.chmod(dst, 0o600)
            print(f"   {f}: скопійовано")
    src = os.path.join(AGENT_DIR, ".claude.json")
    dst = os.path.join(home, ".claude.json")
    if os.path.exists(src) and not os.path.exists(dst):
        d = json.load(open(src, encoding="utf-8"))
        keep = {k: d[k] for k in ("hasCompletedOnboarding", "oauthAccount", "userID", "installMethod",
                                  "firstStartTime", "opusProMigrationComplete", "sonnet1m45MigrationComplete",
                                  "hasResetAutoModeOptInForDefaultOffer") if k in d}
        keep["projects"] = {}
        json.dump(keep, open(dst, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
        print("   .claude.json: створено (онбординг пройдено, без чужих проєктів)")
    tz = os.environ.get("AGENT_TIMEZONE") or os.environ.get("TZ") or "UTC"
    settings = {
        "env": {"AGENT_NAME": os.path.basename(AGENT_DIR), "AGENT_TIMEZONE": tz, "TZ": tz},
        "permissions": {"allow": ["Bash(*)", "Read(*)", "Write(*)", "Edit(*)", "WebFetch(*)", "WebSearch(*)"]},
        "model": w.get("model") or "claude-sonnet-5-5",
        "effortLevel": "medium",
        "skipDangerousModePermissionPrompt": True,
        "dangerouslySkipPermissions": True,
        "hooks": {},
    }
    json.dump(settings, open(os.path.join(home, ".claude", "settings.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=2)
    print("   .claude/settings.json: записано (без хуків діалогу)")
    # "role" — чужа роль для логічного виконавця-помічника (writer2 = роль writer у своєму HOME).
    role = os.path.join(AGENT_DIR, "skills", "worker", f"CLAUDE.{w.get('role') or a.name}.md")
    if os.path.exists(role):
        shutil.copy2(role, os.path.join(home, ".claude", "CLAUDE.md"))
        print("   .claude/CLAUDE.md: роль виконавця скопійовано")
    else:
        print(f"   ⛔ немає {role} — без ролі виконавець не знає, хто він")
    print("готово")


if __name__ == "__main__":
    main()
