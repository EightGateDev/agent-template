# Miro — setup protocol (connect your own Miro team)

Official Miro REST API v2: boards, frames, sticky notes, shapes, text, cards, connectors,
invitations. Reads and writes boards in the client's own Miro team.

This skill ships with NO credentials. The token is **personal to each client** — they
create a free app in their own Miro account and hand over one value. Never reuse another
client's Miro token.

**Why not Miro's hosted MCP server (`mcp.miro.com`):** it is OAuth 2.1 only — the consent
has to finish in a browser that can reach the Claude Code process, and a headless agent on
a VPS has none. Its tokens would also live in `.claude/.credentials.json`, which our fleet
credential sync overwrites. A static app token through the REST API has neither problem.

## Step 0 — ALWAYS check the state first (do not skip)

Never guess from an API error — run this and branch on the `STATE=` line:

```bash
python3 skills/miro/miro_client.py status
```

| STATE | What it means | What you do |
|---|---|---|
| `ok` | token valid, `boards:read` + `boards:write` | nothing (after the first save — Step 2) |
| `no_token` | nothing stored | Step 1 |
| `bad_token` | Miro refused the token (400/401) | Step 1. Most often the app was made WITH "Expire user authorization token" — such a token dies after ~1 hour. A new app WITHOUT that tick fixes it for good |
| `no_scope` | token works, but a permission is missing | client ticks `boards:read` / `boards:write` in the app's "Permissions", presses "Install app and get OAuth token" again, sends the NEW token → `save-token` |
| `transient` | network / rate limit / Miro 5xx | say nothing to the client, retry later |
| `error` | anything else | read the line; if it repeats, tell the owner |

## Step 1 — client creates a Miro app (once, ~5 minutes)

Only when STATE is `no_token` or `bad_token`. Send them this, plain text — the button
names are Miro's own English UI, so do not translate or "improve" them:

```
Щоб я міг створювати дошки у твоєму Miro, треба один раз дати мені доступ. Це безкоштовно, займе хвилин 5, зручніше з компʼютера:

1. Зайди на miro.com у свій акаунт.
2. Натисни на свою аватарку → "Settings" → вкладка "Your apps" → "+ Create new app".
3. Якщо Miro попросить створити окрему команду для розробників (вікно "Create new team") — постав галочку згоди з умовами і натисни "Create team". Це службова команда, дошок там не буде.
4. У полі "App name" напиши, наприклад, My Assistant.
   Важливо: галочку "Expire user authorization token" НЕ став — інакше доступ зникне через годину.
   Натисни "Create app".
5. На сторінці застосунку в розділі "Permissions" постав галочки boards:read і boards:write.
6. Прокрути вниз і натисни "Install app and get OAuth token".
7. У списку "Select a team" обери свою ОСНОВНУ команду — ту, де мають жити дошки (не "Developer team" / "Dev team"). Натисни "Install & authorize".
8. Скопіюй токен, який покаже Miro, і надішли його мені сюди.

Токен бачу тільки я і нікуди не передаю. Він безстроковий — повторювати це не доведеться.
```

Store it — validated first, saved only if Miro accepts it, never printed back:

```bash
printf %s '<token>' | python3 skills/miro/miro_client.py save-token
```

`printf` is a shell builtin, so the token never shows up in the process list. The file is
`~/.config/miro/credentials.json` (0600). The output carries only the token's sha256
prefix. Never repeat the token to the client and never write it into memory, persona or
notes.

## Step 2 — confirm the team (the step that saves a wasted afternoon)

```bash
python3 skills/miro/miro_client.py status    # STATE=ok + the team name
python3 skills/miro/miro_client.py boards    # what the token can see
```

Tell the client, by name, which team you landed in: «Дошки створюватиму в команді «…» —
це твоя основна?». If it is the Developer team (the client says so, or the name says
Dev/Developer) — create nothing there: it is a watermarked sandbox, not for real work.
The client repeats steps 6–8 and picks the main team.

If "Select a team" offers **only** the Developer team, stop and tell the owner exactly that — do not improvise another
route and do not build boards in the dev team.

## Working rule — propose first, build second, link always

1. Propose the structure in chat in plain words: which blocks (frames) and what goes
   into each.
2. Wait for the owner's yes or edits.
3. Build it with `layout` — one call makes the board, the frames and the stickies.
4. Send the board link from the command's output (`link …`). No link in the output = no
   board. Never say «готово» without it.
5. Ask before deleting anything on a board.
6. A layout that STOPPED half-way prints what already exists. Say so honestly, then
   finish it (a second `layout` with the remaining blocks) or remove the pieces with
   `delete`.

## layout — a whole workspace in one call

```bash
python3 skills/miro/miro_client.py layout --new-board "Робоча область" - <<'EOF'
{"columns": 3, "frames": [
  {"title": "Цілі на квартал", "color": "#d5f692", "stickies": ["Запустити курс", "10 нових клієнтів"]},
  {"title": "Задачі", "sticky_color": "light_blue", "stickies": ["Сценарій уроку 1", "Зняти відео"]},
  {"title": "Ідеї", "stickies": []},
  {"title": "Контакти", "stickies": [{"text": "Марія — дизайн", "color": "pink"}]}
]}
EOF
python3 skills/miro/miro_client.py layout "<board link>" spec.json    # add blocks to an existing board
```

- Frames fill a grid, `columns` per row (default up to 3), 200 px apart. Stickies go
  inside their frame, 4 per row, as its children — they move with the frame.
- An empty `stickies` list makes an empty block, ready to be filled.
- On an existing board the grid lands to the right of what is already there — nothing
  gets covered.
- The whole spec is checked before anything is created; an error names the frame and
  sticky number.
- `color` — frame fill, hex. Miro's palette: `#f5f6f8 #d5f692 #d0e17a #93d275 #67c6c0
  #23bfe7 #a6ccf5 #7b92ff #fff9b1 #f5d128 #ff9d48 #f16c7f #ea94bb #ffcee0 #b384bb #000000`.
- `sticky_color` (default for the frame) and per-sticky `color` — names only: `gray
  light_yellow yellow orange light_green green dark_green cyan light_pink pink violet red
  light_blue blue dark_blue black`.
- Limits per call: 24 frames, 40 stickies per frame, 300 stickies, 1000 characters per
  sticky.

## Everyday commands

```bash
miro_client.py boards [--query "назва"]
miro_client.py create-board "Назва" [--description "…"]
miro_client.py board <link>                       # name, link, what is on it
miro_client.py items <link> [--type frame]        # ids for the commands below
miro_client.py frame <link> "Назва" --x 0 --y 0 --w 1040 --h 700 --color "#fff9b1"
miro_client.py sticky <link> "текст" --frame <frame-id> [--color light_green]
miro_client.py shape <link> "текст" --shape round_rectangle --x 0 --y 0 --w 300 --h 120 --color "#a6ccf5"
miro_client.py text <link> "Заголовок" --x 0 --y -700 --size 48
miro_client.py card <link> "Задача" --description "…" --due 2026-10-15
miro_client.py connect <link> <from-id> <to-id> [--caption "веде до"] [--style elbowed]
miro_client.py move <link> <item-id> --x 100 --y 100 [--frame <frame-id>]
miro_client.py delete <link> <item-id>
miro_client.py share <link> --email someone@example.com [--role editor]
```

Pass the board **link** exactly as the client sent it — the id is extracted from it.
Coordinates: the board centre is (0, 0), y grows DOWN, x/y point at the item's centre.
Inside a frame (`--frame`) x/y count from the frame's top-left corner; leave them out and
the item lands in the middle of the frame. Every command takes `--json` for the raw
answer.

## Limits worth knowing before you hit them

- **Free Miro plan: 3 editable boards per team.** Before creating a new board for a Free
  client, offer to add the blocks to an existing board instead (`layout <link> …`).
- A token sees only the team it was installed to — a board from another team answers 404.
- A sticky takes a width OR a height, never both (Miro refuses the pair).
- One automatic retry on a rate limit (429); if it repeats, wait a minute.
- Due dates on cards are stored as midday UTC, so the date reads the same everywhere.
