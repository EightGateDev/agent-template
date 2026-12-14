# Stripe — setup protocol

Monitor the client's **OWN** Stripe account (incoming payments, subscriptions, balance, invoices)
and — with explicit owner confirmation — issue refunds or cancel recurring subscriptions. The
client connects their own Stripe via a **Restricted API key**; there is nothing else to register.

## ⚠ Default read-only — money moves only on confirmation

`refund` and `cancel` DO NOTHING without `--yes` (they dry-run and print the intended action).
Always confirm with the owner before passing `--yes`. Never log or echo the API key.

## Connect (per client)

1. Client → Stripe Dashboard → **Developers → API keys → Create restricted key**.
2. Scope it MINIMALLY:
   - **Read:** Charges, PaymentIntents, Subscriptions, Invoices, Balance
   - **Write (only if the agent should act):** Refunds; Subscriptions (only if cancel is wanted)
   - everything else: **None**
3. Client sends the `rk_live_…` key. Store it in the agent env (`~/.claude/channels/telegram/.env`):
   ```
   STRIPE_API_KEY=rk_live_...
   ```
   Verify: `python skills/stripe/stripe_client.py balance`.

## Daily use

```bash
python skills/stripe/stripe_client.py balance
python skills/stripe/stripe_client.py payments --days 7
python skills/stripe/stripe_client.py subscriptions               # active (--all = any status)
python skills/stripe/stripe_client.py invoices --limit 10
# money-moving — confirm with owner, THEN add --yes:
python skills/stripe/stripe_client.py refund ch_123 --yes
python skills/stripe/stripe_client.py refund pi_123 --amount 500 --yes   # partial: 500 = $5.00
python skills/stripe/stripe_client.py cancel sub_123 --at-period-end --yes
```

## Notes

- This is the client's **own merchant account** (money they RECEIVE) — NOT for paying bills with a card.
- Amounts are in minor units (cents). `--amount` omitted on refund = full refund.
- Idempotency-Key is set automatically, so a retried refund/cancel won't double-act.
- 403 / permission error = the restricted key lacks that scope; ask the client to widen it.

## Rules

- READ-ONLY by default. Get explicit owner confirmation before any `--yes` (refund / cancel).
- Never paste/store the key anywhere but the agent env; never echo it back in chat.
