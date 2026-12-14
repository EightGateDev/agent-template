---
name: miro
description: Miro boards of the owner — create a board or a workspace with blocks (frames with sticky notes), add stickies, shapes, cards, arrows, invite people, and connect Miro in the first place. Use for any request about Miro / міро / мірo-дошку / дошку чи робочу область у Miro, and when the owner asks to connect or set up Miro.
---

# Miro

Official Miro REST API v2 with the owner's own static token. Full protocol, ready-to-send
connection message and limits — `skills/miro/SETUP.md`. Read it before the first connection.

## Every time

1. `python3 skills/miro/miro_client.py status` — branch ONLY on the `STATE=` line.
   - `no_token` / `bad_token` → send the owner the connection message from SETUP.md, step 1
     (plain text, button names exactly as written). When the token arrives:
     `printf %s '<token>' | python3 skills/miro/miro_client.py save-token`.
     Never echo the token back, never store it anywhere else.
   - `no_scope` → SETUP.md table: permissions, not a new app.
   - `transient` → retry later, say nothing.
2. A board or workspace: first propose the structure in words (blocks and what goes into
   each), wait for the owner's «так», then build it in one call:
   `python3 skills/miro/miro_client.py layout --new-board "<name>" spec.json`
   (or `layout <board link> spec.json` to add to an existing board).
3. Send the owner the board link from the output (`link …`). No link in the output = no board
   — never say a board exists without it.

## Limits to say upfront

- Free Miro plan: 3 editable boards per team — offer to extend an existing board first.
- Boards go to the owner's MAIN team, never to "Developer team" (`status` shows the team).
