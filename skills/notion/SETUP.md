# Notion — setup protocol (client connects their own workspace)

Official Notion API: pages, databases, search, comments. Reads and writes the
client's own Notion workspace.

This skill ships with NO credentials. The token is **personal to each client** —
they create a free internal connection inside their own workspace and hand over
one value. Never reuse another client's Notion token.

## Step 0 — ALWAYS check the state first (do not skip)

Notion breaks in ways that look identical from the outside. Never guess from an
API error — run this and branch on the `STATE=` line:

```bash
python skills/notion/notion_client.py status
```

| STATE | What it means | What you do |
|---|---|---|
| `ok` | token valid, pages visible | nothing |
| `no_token` | nothing stored | Step 1 (client creates the connection) |
| `no_access` | token FINE, but zero pages shared | Step 2 — **do not ask for a new token** |
| `bad_token` | 401 — revoked or mistyped | Step 1 (re-check / recreate) |
| `transient` | network / rate limit / Notion 5xx | say nothing, retry later |

> **HARD RULE — `no_access` is not a broken token.** It means the client made the
> connection and stopped there. Notion returns **404 `object_not_found` for a page
> that exists but was never shared with the connection** — byte-identical to the
> answer for a page that truly does not exist. If you read that as "wrong token"
> you will send the client to rebuild something that was never broken. This is
> the same trap WHOOP set for us with its generic `invalid_request`.

## Step 1 — client creates an internal connection (once, ~2 minutes)

Only when STATE is `no_token` (or `bad_token`). Send them this, plain text and
friendly — the wording below is ready to paste, the button names match the Notion
UI exactly, so do not "improve" them:

```
Щоб я міг працювати з твоїм Notion — треба раз створити підключення
у твоєму ж просторі. Безкоштовно, ~2 хв:

1. Відкрий notion.so/profile/integrations
   (це те саме, що Notion → Settings → Connections → Develop or manage integrations)
2. Натисни "New integration"
3. Назва — будь-яка, напр. "My Assistant"; простір — обери свій;
   тип — "Internal"
4. У Capabilities познач: Read content, Update content, Insert content
5. Відкрий вкладку "Configuration", скопіюй "Internal Integration Secret"
   (починається на ntn_) і кинь його мені сюди

Токен бачу тільки я, нікуди не передаю. Він безстроковий — на відміну від
інших видів доступу, повторювати це не доведеться.
```

Store it (mode 600, never in the repo, never echoed back to the client):

```bash
mkdir -p ~/.config/notion && chmod 700 ~/.config/notion
printf '{"token": "ntn_..."}' > ~/.config/notion/credentials.json
chmod 600 ~/.config/notion/credentials.json
```

**Why an internal connection and not a Personal Access Token:** a PAT expires
(7 days … 1 year) and would drag the client through re-authorization forever —
exactly the treadmill WHOOP already costs us. An internal connection token is
static and does not expire.

## Step 2 — client shares the pages (the step everyone forgets)

A new connection sees **nothing** by default — this is also the FIX for
`STATE=no_access`, and it needs no new token. Ready to paste:

```
Токен зберіг. Лишився один крок: підключення поки не бачить жодної сторінки —
у Notion доступ дається окремо, вручну.

Відкрий сторінку, з якою я маю працювати →  •••  (вгорі праворуч) →
"Connections" → "+ Add connection" → обери "My Assistant" → підтверди.

Порада: досить дати доступ до ВЕРХНЬОЇ сторінки розділу — усі вкладені
підхопляться самі. Якщо в тебе все лежить в одному просторі, це один клік.

Скажи, коли зробиш, — перевірю, що я бачу.
```

After they confirm, run `status` again and tell them what you can actually see
(`search ""` lists it) — a client who granted the wrong page finds out now, not
a week later when an answer comes back empty.

Verify immediately:

```bash
python skills/notion/notion_client.py status      # expect STATE=ok
python skills/notion/notion_client.py search ""   # what the agent can actually see
```

## Everyday commands

```bash
notion_client.py search "roadmap"                   # find pages / databases
notion_client.py read <page-url>                    # page as markdown
notion_client.py append <page-url> "text"           # add to the end of a page
notion_client.py create <parent-url> "Title" --text "body"
notion_client.py db <database-url>                  # data sources + property schema
notion_client.py rows <data_source_id> --limit 25   # rows of a database
notion_client.py add-row <data_source_id> --props '{"Name":{"title":[{"text":{"content":"New"}}]}}'
notion_client.py comment <page-url> "text"
```

Paste **URLs**, not UUIDs — the client will always send a URL, and the id is
extracted from it. A database URL carries two ids (`…/<database-id>?v=<view-id>`);
the view id is ignored on purpose.

`rows`/`add-row` take a **data_source_id**, not a database id — run
`notion_client.py db <url>` once to get it and the property names, then reuse it.

## Limits worth knowing before you hit them

- ~3 requests/second per connection. A 429 carries `Retry-After` — honour it.
- 2000 characters per rich-text chunk, 100 blocks per request (the client splits
  long text automatically), 500 KB per request.
- `read` returns `truncated: true` past ~20 000 blocks.

## Notion Calendar

Notion Calendar has **no public API** — only a `cron://` deep link that opens the
desktop app, which is useless from a server. It is a viewer over two sources:
Google Calendar accounts and Notion databases with a date property. So:

- events the client keeps in **Google Calendar** → use the `google_calendar`
  skill; they show up in Notion Calendar through the client's own Google sync;
- dated rows in a **Notion database** → this skill (`rows` / `add-row`).

Do not promise "Notion Calendar integration" as a separate capability, and do not
build one — there is nothing to integrate against.
