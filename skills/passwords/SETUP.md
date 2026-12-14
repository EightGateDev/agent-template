# Passwords — setup protocol (Bitwarden custodian, full)

Full custodianship of the owner's credentials via **Bitwarden** (the `bw` CLI). The agent stores,
generates and rotates passwords in a **dedicated** Bitwarden account — but by design it **NEVER
reveals a password** into chat/logs. To use a credential, the owner opens Bitwarden.

> Bitwarden was chosen over KeePass / Proton Pass / NordPass: mature scriptable CLI, free tier,
> open-source, built-in generator, cloud sync the owner can also use.

## ⚠ Security model (non-negotiable)

- Passwords are NEVER printed by this skill. `get` shows title / username / url only.
- Rotation = generate + store a new password in the vault; the OWNER applies it on the website
  (no browser automation). The skill says "apply on site", never the value.
- `BW_CLIENTID` / `BW_CLIENTSECRET` / `BW_PASSWORD` live only in the agent env; never logged. A box
  compromise exposes the whole vault — so the Bitwarden account is **dedicated to this registry and
  holds nothing else** (the owner accepts this when choosing full custodianship).

## Connect

1. Install the Bitwarden CLI `bw` on the agent machine:
   `npm i -g @bitwarden/cli` (needs Node.js) — or download the standalone binary
   from https://bitwarden.com/help/cli/
2. The owner creates a **dedicated** Bitwarden account just for this registry (free tier is fine),
   ideally on a separate mailbox (e.g. `you@example.com`). Nothing else goes in it.
3. The owner gets the **API key**: Bitwarden web → **Settings → Security → Keys → API Key →
   View API Key** → copy `client_id` + `client_secret`.
4. Store everything in `~/.claude/channels/telegram/.env`:
   ```
   BW_CLIENTID=user.xxxxxxxx-xxxx-...
   BW_CLIENTSECRET=xxxxxxxxxxxxxxxxxxxx
   BW_PASSWORD=<the account master password>     # needed to unlock the vault
   # BW_REGION=eu                                # only if the account is on the EU cloud
   # BW_SERVER=https://vault.example.com         # only if self-hosted (Vaultwarden)
   ```
   Verify: `python skills/passwords/password_manager.py list`
   (first run logs in via the API key, unlocks with the master password, and syncs)

## Use

```bash
python skills/passwords/password_manager.py list
python skills/passwords/password_manager.py add "Electricity provider" --username you@example.com --url https://example.com
python skills/passwords/password_manager.py rotate "Electricity provider"   # new password generated + stored; apply on site
python skills/passwords/password_manager.py get "Electricity provider"      # title/username/url only (NO password)
```

If a name matches more than one item, pass the exact **item id** from `list`.

## Monthly rotation

1. `rotate <item>` for each account → new strong passwords land in Bitwarden.
2. The agent reminds the owner (via the task skill, if enabled) to APPLY each on its website — the owner
   does it (the agent can't log into sites; no browser). Track which are done there.

## Rules

- NEVER print/echo a password into chat. NEVER paste `BW_*` values anywhere but the env.
- Rotation changes the vault only; a human applies it on the site.
