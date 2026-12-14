# Finmap — setup protocol (client connects their own account)

Personal finance via the Finmap API: balances, operations, spending-by-category,
and safe category tagging. **Read-only + a single pre-authorized write** (assigning
a category to an existing expense). The skill can NEVER create, edit, or delete money
operations — that's hard-blocked in the code.

This skill ships with NO account and NO data. The client connects their own Finmap.

## What the agent needs from the client — ONE thing: a Finmap API key

When the user asks for anything finance-related (balance, spending, "підключи фінанси",
"connect finmap") and there's no key yet, ask the user for their **Finmap API key**.
Give them this (plain text, friendly):

```
Щоб я бачив твої фінанси (баланси, витрати по категоріях) — дай мені свій Finmap API-ключ.
Він тільки в тебе:
1. Зайди у свій Finmap → Налаштування → API (Settings → API / Integrations)
2. Створи / скопіюй API key
3. Кинь його мені сюди

Ключ бачу тільки я, нікуди не передаю. Я працюю в режимі ЧИТАННЯ — гроші не рухаю,
операції не створюю і не видаляю (це технічно заблоковано).
```

## When the client sends the key

Store it in the agent's env file (do NOT echo the key back):

```bash
mkdir -p ~/.claude/channels/telegram
# append if missing, else replace the line
grep -q '^FINMAP_API_KEY=' ~/.claude/channels/telegram/.env 2>/dev/null \
  && sed -i "s|^FINMAP_API_KEY=.*|FINMAP_API_KEY=<KEY>|" ~/.claude/channels/telegram/.env \
  || echo "FINMAP_API_KEY=<KEY>" >> ~/.claude/channels/telegram/.env
chmod 600 ~/.claude/channels/telegram/.env
```

(The client may also set it as the `FINMAP_API_KEY` env var — the code checks env first.)

## Verify

```bash
python skills/finmap/finmap_client.py balance
```
Shows account balances → connected. Then tell the user: "Фінанси підключено ✅".

## Commands

```bash
python skills/finmap/finmap_client.py balance                          # account balances
python skills/finmap/finmap_client.py operations --days 30             # operations + by-category
python skills/finmap/finmap_client.py operations --from 2026-01-01 --to 2026-01-31
python skills/finmap/finmap_client.py categories                       # list categories + their ids
python skills/finmap/finmap_client.py categorize --days 30 --dry-run   # plan auto-tagging (see below)
```

## Auto-categorization (optional, per-client rules)

`categorize` auto-assigns categories to uncategorized expenses by matching keywords.
The rules are **specific to each client's vendors/categories**, so the template ships
with NONE. To enable, build the client's rules once:

1. `python skills/finmap/finmap_client.py categories` → note the `id=...` of each category.
2. Write `~/.config/finmap/category_rules.json`:
   ```json
   [
     {"keywords": ["VARUS", "NOVUS"], "categoryId": "<id>", "name": "Groceries"},
     {"keywords": ["Uklon", "Bolt"],  "categoryId": "<id>", "name": "Taxi"}
   ]
   ```
3. `categorize --dry-run` to preview, then without `--dry-run` to apply.

Until rules exist, `balance` / `operations` / `categories` all work fully — only the
auto-tagging waits on the client's rules.

## Rules for the agent

- NEVER ask the client to "open a terminal" / run commands — you do it; the client only sends the key.
- NEVER echo the API key or balances into public logs.
- You are read-only on money. If a user asks you to create/move/delete an operation, explain you can only READ and TAG categories — Finmap stays the source of truth.
