# Sembly — setup protocol (MCP, read-only)

Connect the user's Sembly meeting intelligence so the agent can read meeting transcripts,
notes, extracted tasks and history. Sembly ships a **hosted MCP server**; this agent (Claude Code)
speaks MCP natively, so connecting is just wiring that server into the agent's config — there is
**no python data-skill and no web route**. Read-only, per user.

## What the user does (their Sembly account)

1. A Sembly **workspace admin enables MCP** (off by default) in Sembly settings.
   Needs a Sembly plan that includes MCP / custom automations (usually paid).
2. User creates a **read-only token**: Sembly web → **My Automations → MCP tab → Create token**
   (grants read-only access to all their meetings). Copy it.
3. User tells you their region: **US → mcp.sembly.ai**, **EU → mcp-eu.sembly.ai**.
4. (Already done earlier by the user: Sembly auto-joins their meetings — not part of this skill.)

## Wire it

```bash
python skills/sembly/sembly_connect.py connect <token> --region us   # or --region eu
```
This writes:
- the token to `~/.env` (`SEMBLY_MCP_TOKEN`) — gitignored, never inside `.mcp.json`,
- the `SemblyAI` server to `~/.mcp.json` (references `${SEMBLY_MCP_TOKEN}` — no secret in the file),
- `mcp__SemblyAI__*` into `~/.claude/settings.json` `permissions.allow` + `enableAllProjectMcpServers`.

Then **RESTART the agent** so Claude Code loads the MCP server .
Verify: `python skills/sembly/sembly_connect.py status`; after restart check `/mcp` or ask the
agent for a recent meeting summary.

## Use (after restart)

The agent calls the Sembly MCP tools directly — e.g. "перекажи самарі останньої зустрічі",
"які таски з учорашнього дзвінка". Action items can then be turned into tasks with your task skill.

## Notes & limits

- Read-only. The token grants read access to ALL the user's Sembly meetings — store it only in `~/.env`.
- `${SEMBLY_MCP_TOKEN}` in `.mcp.json` is expanded from the agent's environment (start.sh sources
  `~/.env` at launch) — that's why a restart is required after connect. If a given launcher sources a
  different env file, put `SEMBLY_MCP_TOKEN` there.
- Auto-join + recording is Sembly's own feature (user configures in Sembly), not this skill's.
- File transcription (a recorded audio/video file) is already covered by the `reel` / `tg_voice_input` skills.

## Rules

- Never paste the token into chat/logs; it lives only in `~/.env`.
- If `/mcp` shows SemblyAI as failed: token invalid/expired, MCP not enabled in the workspace,
  or wrong region (try the other `--region`).
