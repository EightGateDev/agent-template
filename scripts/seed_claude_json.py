#!/usr/bin/env python3
"""Засіває <AGENT_DIR>/.claude.json, щоб Claude Code не показував діалогів першого запуску.

Використання: seed_claude_json.py AGENT_DIR

Ідемпотентно: читає наявний файл, лише доповнює потрібні ключі (вхід, облікові дані, історію
проєктів не чіпає) і пише назад атомарно з правами 600. Битий JSON не перезаписує мовчки —
start.sh сам відновлює його з бекапу до виклику цього скрипта.
"""
import json
import os
import sys
import tempfile


def seed(agent_dir: str) -> dict:
    path = os.path.join(agent_dir, ".claude.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            data = {}
    except FileNotFoundError:
        data = {}
    # Битий файл (не JSON) — не чіпаємо, нехай відновлення з бекапу зробить start.sh.
    except ValueError:
        raise SystemExit(f"{path}: invalid JSON, not seeding")

    data["hasCompletedOnboarding"] = True  # вітання, вибір теми, логін-екран
    data.setdefault("theme", "dark")

    projects = data.setdefault("projects", {})
    entry = projects.setdefault(agent_dir, {})
    for key, default in (
        ("allowedTools", []),
        ("mcpContextUris", []),
        ("mcpServers", {}),
        ("enabledMcpjsonServers", []),
        ("disabledMcpjsonServers", []),
        ("hasClaudeMdExternalIncludesApproved", False),
        ("hasClaudeMdExternalIncludesWarningShown", False),
    ):
        entry.setdefault(key, default)
    entry["hasTrustDialogAccepted"] = True  # «Do you trust this folder?»
    entry["projectOnboardingSeenCount"] = max(int(entry.get("projectOnboardingSeenCount") or 0), 1)

    os.makedirs(agent_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=agent_dir, prefix=".claude.json.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    return data


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    seed(os.path.abspath(sys.argv[1]))
