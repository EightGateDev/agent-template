#!/usr/bin/env python3
"""
Sembly MCP — connect the user's Sembly meeting intelligence (read-only) to this agent.

Sembly ships a hosted MCP server (read meeting transcripts, notes, extracted tasks, history).
This agent is Claude Code, which speaks MCP natively — so "connecting" is just wiring that MCP
server into the agent's config. There is NO python data-skill and NO web route. Per user:
each user makes their own read-only token in the Sembly web app.

Commands:
  connect <token> [--region us|eu]   — wire the SemblyAI MCP server into this agent
  status                             — show whether it's configured
  disconnect                         — remove it

Security: the token goes into ~/.env (gitignored); ~/.mcp.json references it via
${SEMBLY_MCP_TOKEN} (NO secret in the committed/backed-up file). After connect, RESTART the
agent so Claude Code loads the MCP server. See SETUP.md.
"""
import json
import os
import sys
from pathlib import Path

HOME = Path.home()
ENV_FILE = HOME / ".env"
MCP_FILE = HOME / ".mcp.json"
SETTINGS_FILE = HOME / ".claude" / "settings.json"
SERVER_NAME = "SemblyAI"
ALLOW_PREFIX = f"mcp__{SERVER_NAME}__*"
URLS = {"us": "https://mcp.sembly.ai/mcp", "eu": "https://mcp-eu.sembly.ai/mcp"}


def _set_env_var(name: str, value: str) -> None:
    lines = ENV_FILE.read_text().splitlines() if ENV_FILE.exists() else []
    out, found = [], False
    for ln in lines:
        if ln.strip().startswith(f"{name}="):
            out.append(f"{name}={value}")
            found = True
        else:
            out.append(ln)
    if not found:
        out.append(f"{name}={value}")
    ENV_FILE.write_text("\n".join(out) + "\n")
    ENV_FILE.chmod(0o600)


def _env_has(name: str) -> bool:
    if ENV_FILE.exists():
        for ln in ENV_FILE.read_text().splitlines():
            if ln.strip().startswith(f"{name}="):
                return bool(ln.split("=", 1)[1].strip())
    return bool(os.environ.get(name))


def _load_json(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            return {}
    return {}


def cmd_connect(token: str, region: str) -> None:
    url = URLS.get(region, URLS["us"])

    # 1) token → agent .env (gitignored). .mcp.json references it via ${SEMBLY_MCP_TOKEN}.
    _set_env_var("SEMBLY_MCP_TOKEN", token)
    _set_env_var("SEMBLY_MCP_URL", url)

    # 2) ~/.mcp.json — add/replace the SemblyAI server (NO secret in the file: env expansion).
    mcp = _load_json(MCP_FILE)
    mcp.setdefault("mcpServers", {})[SERVER_NAME] = {
        "type": "streamable-http",
        "url": "${SEMBLY_MCP_URL}",
        "headers": {"Authorization": "Bearer ${SEMBLY_MCP_TOKEN}"},
    }
    MCP_FILE.write_text(json.dumps(mcp, indent=2))

    # 3) ~/.claude/settings.json — enumerate mcp__SemblyAI__* (bare mcp__* breaks Claude Code)
    #    + auto-enable project MCP servers (headless agent, no trust prompt).
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    settings = _load_json(SETTINGS_FILE)
    allow = settings.setdefault("permissions", {}).setdefault("allow", [])
    if ALLOW_PREFIX not in allow:
        allow.append(ALLOW_PREFIX)
    settings["enableAllProjectMcpServers"] = True
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2))

    print(f"[+] Sembly MCP wired ({region.upper()} -> {url}).")
    print("    token → ~/.env (SEMBLY_MCP_TOKEN); server → ~/.mcp.json; allow rule + enableAllProjectMcpServers set.")
    print("[!] RESTART the agent so Claude Code loads the MCP server (touch the watchdog restart flag).")
    print("    Then verify with /mcp or ask the agent for a recent meeting summary.")


def cmd_status() -> None:
    mcp = _load_json(MCP_FILE)
    settings = _load_json(SETTINGS_FILE)
    has_server = SERVER_NAME in mcp.get("mcpServers", {})
    has_token = _env_has("SEMBLY_MCP_TOKEN")
    has_allow = ALLOW_PREFIX in settings.get("permissions", {}).get("allow", [])
    print(f"MCP server in ~/.mcp.json:   {'yes' if has_server else 'no'}")
    print(f"token in ~/.env:             {'yes' if has_token else 'no'}")
    print(f"allow rule {ALLOW_PREFIX}:    {'yes' if has_allow else 'no'}")
    ok = has_server and has_token and has_allow
    print("STATUS: " + ("connected (restart agent if just configured)" if ok else "NOT fully connected"))


def cmd_disconnect() -> None:
    mcp = _load_json(MCP_FILE)
    if SERVER_NAME in mcp.get("mcpServers", {}):
        del mcp["mcpServers"][SERVER_NAME]
        MCP_FILE.write_text(json.dumps(mcp, indent=2))
    _set_env_var("SEMBLY_MCP_TOKEN", "")
    print("[+] Sembly MCP removed from ~/.mcp.json and token cleared. Restart the agent.")


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: sembly_connect.py {connect <token> [--region us|eu]|status|disconnect}", file=sys.stderr)
        sys.exit(2)
    cmd = sys.argv[1]
    if cmd == "connect":
        if len(sys.argv) < 3:
            print("usage: sembly_connect.py connect <token> [--region us|eu]", file=sys.stderr)
            sys.exit(2)
        token = sys.argv[2]
        region = "us"
        if "--region" in sys.argv:
            try:
                region = sys.argv[sys.argv.index("--region") + 1].lower()
            except IndexError:
                pass
        cmd_connect(token, region)
    elif cmd == "status":
        cmd_status()
    elif cmd == "disconnect":
        cmd_disconnect()
    else:
        print("usage: sembly_connect.py {connect <token> [--region us|eu]|status|disconnect}", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
