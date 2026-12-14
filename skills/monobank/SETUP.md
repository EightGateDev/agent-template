# Monobank — setup protocol (client connects their own account)

Personal finance via the **official Monobank Personal API** (`api.monobank.ua`):
account balances + a transactions statement. **Read-only** — the personal API has
no write endpoints, so this skill can never move money or make payments.

This is the *official* Monobank API used directly (X-Token) — **no third-party
service, nothing paid**. It ships with NO account and NO token: the client connects
their own Monobank.

## What the agent needs from the client — ONE thing: a personal Monobank token

When the user asks for anything Monobank / bank-related (balance, "скільки в мене на
картці", "останні операції", "підключи монобанк") and there's no token yet, send them
this (plain text, friendly):

```
Щоб я бачив твій Monobank (баланс, останні операції) — дай мені свій персональний
токен Monobank. Він тільки в тебе:

1. Відкрий у браузері https://api.monobank.ua/
2. Натисни «Отримати токен» → відскануй QR у застосунку Monobank → підтверди
3. Скопіюй виданий токен і кинь його мені сюди

Токен лише для ЧИТАННЯ (баланс і виписка) — грошима він не керує і платежів робити не
може. Бачу його тільки я, нікуди не передаю.
```

(Це персональний токен Monobank для перегляду — рахунки + виписка. Ліміт від Monobank:
1 запит на 60 секунд, тому баланс і виписка кешуються на 60с.)

## When the client sends the token

Store it in the agent's env file (do NOT echo the token back):

```bash
mkdir -p ~/.claude/channels/telegram
grep -q '^MONOBANK_TOKEN=' ~/.claude/channels/telegram/.env 2>/dev/null \
  && sed -i "s|^MONOBANK_TOKEN=.*|MONOBANK_TOKEN=<TOKEN>|" ~/.claude/channels/telegram/.env \
  || echo "MONOBANK_TOKEN=<TOKEN>" >> ~/.claude/channels/telegram/.env
chmod 600 ~/.claude/channels/telegram/.env
```

(The client may also set it as the `MONOBANK_TOKEN` env var — the code checks env first.)

## Second owner (spouse, partner) — one more token

One token sees ONE person's accounts. If the household wants both people's cards and
FOP accounts in the book, the second person gets their own token the same way and the
agent stores it under its own name — never over `MONOBANK_TOKEN`:

```bash
echo "MONOBANK_TOKEN_WIFE=<TOKEN>" >> ~/.claude/channels/telegram/.env   # any MONOBANK_TOKEN_<NAME>
chmod 600 ~/.claude/channels/telegram/.env
```

The hourly `sync` then reads the accounts of every `MONOBANK_TOKEN*` into the book, each
through its own token; `ledger.py accounts` shows them with a fresh `last_synced_at`.
If an extra token dies, only its accounts stop moving (stderr says so) — check
`last_synced_at` before quoting a balance from the book.

## Verify

```bash
python skills/monobank/monobank_client.py balance
```
Shows account balances → connected. Then tell the user: "Monobank підключено ✅".

## Commands

```bash
python skills/monobank/monobank_client.py balance                 # accounts + jars
python skills/monobank/monobank_client.py statement --days 30     # last-30-days txns + totals
python skills/monobank/monobank_client.py statement --days 7 --account <id>
python skills/monobank/monobank_client.py statement --from 2026-03-01 --to 2026-03-31
python skills/monobank/monobank_client.py sync --days 31          # → книга (ledger)
python skills/monobank/monobank_client.py --json balance          # machine-readable
```

- `balance` — all accounts (type, last-4, balance) + jars, from `client-info`.
- `statement --days N` / `--from ISO --to ISO` — transactions for one account (default:
  the first UAH account; pass `--account <id>` from `balance` to pick another). Monobank
  caps a statement at **31 days + 1 год / 500 txns** per call — the code clamps the
  window. Exactly 500 rows means the period is CUT OFF, not finished: the command says so
  on stderr, and the full history goes into the book through `sync`, which walks the
  remaining pages (60 s of waiting per extra page — that is the rate limit, not caution).
- `sync --days N` — writes accounts and transactions into the `ledger` skill's book and
  prints only a one-line summary. Needs the `ledger` skill installed; without it `sync`
  says so and `balance`/`statement` keep working as before. Normally driven by the
  finance sync timer, not by hand.

## Rules for the agent

- NEVER ask the client to "open a terminal" / run commands — you do everything; the
  client only sends the token (and picks it up at https://api.monobank.ua/).
- NEVER echo the token or raw balances/statement into public logs or group chats.
- You are **read-only**: Monobank's personal API exposes no writes. If the user asks you
  to send money / pay someone, explain you can only SHOW balances and transactions.
- Respect the rate limit: don't loop calls — balance/statement are cached 60s; on a
  "1 запит/60с" message just wait, don't retry in a tight loop.
- NEVER run `sync` inside a conversation turn "to be sure the numbers are fresh": each
  extra page of a statement costs a 60 s wait, so it reads as a hang. Answer from the
  book (`ledger`), and let the timer fill it.
- A card in a currency the book doesn't know yet is SKIPPED with a line on stderr — never
  reported as UAH. If the client asks about such an account, say it is not in the book
  yet rather than quoting a converted number.
