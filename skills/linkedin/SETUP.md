# LinkedIn — setup protocol (post-only)

Publish posts on the member's LinkedIn profile. Scope `w_member_social` via LinkedIn's self-serve
**Sign In** + **Share on LinkedIn** products (NO partner review). DMs, feed reading, connections
and analytics are LinkedIn partner-only and are OUT of scope (and no browser automation).

You need **your own LinkedIn developer app** (below). After that, connecting is one link plus
one copied address.

## One-time setup: your LinkedIn app

1. https://www.linkedin.com/developers/apps → **Create app** (must link to a Company Page).
2. **Products** tab → add: **Sign In with LinkedIn using OpenID Connect** + **Share on LinkedIn**
   (both self-serve, instant — no partner review).
3. **Auth** tab → add Redirect URL: `http://localhost:8080/callback` (nothing has to listen there).
4. Put creds in the agent's `.env` (`~/.claude/channels/telegram/.env`):
   ```
   LINKEDIN_CLIENT_ID=...
   LINKEDIN_CLIENT_SECRET=...
   ```

## Connect flow

1. `python skills/linkedin/linkedin_auth.py url` → send the printed link:
   > "Відкрий, увійди в LinkedIn, дозволь доступ. Потім браузер покаже сторінку, що не відкривається
> (localhost) — це нормально: скопіюй повну адресу з рядка браузера й пришли сюди."
2. `python skills/linkedin/linkedin_auth.py exchange '<full url>'`  (stores token + author URN)
3. Verify: `python skills/linkedin/linkedin_auth.py status`  ·  `python skills/linkedin/linkedin_client.py whoami`

## Use

```bash
python skills/linkedin/linkedin_client.py post "Текст допису…" --visibility PUBLIC
python skills/linkedin/linkedin_client.py post "Для контактів"  --visibility CONNECTIONS
```

## Notes & limits

- **POST-ONLY:** post / comment / like on the member's own profile. NO DMs, NO feed/monitoring,
  NO connections, NO analytics (LinkedIn partner-only).
- Token ~60 days; a refresh_token is issued only if the app has it enabled — otherwise just
  re-run `url` + `exchange`. `status` shows validity.
- The author URN comes from `/v2/userinfo` (needs the openid+profile scope). If missing → re-exchange.

## Rules

- Member's own profile only.
- Never log the Client Secret; never mention OAuth/tokens to the member — say "відкрий лінк", "пришли адресу".
