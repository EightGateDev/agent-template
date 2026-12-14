# TikTok — setup + connect protocol

TikTok video/reel publishing via the social-media MCP (`tiktok_*` tools).
Posting is a two-layer thing: **your TikTok developer app** (created once) and an
**account connection** (your own TikTok, via OAuth).

---

## Layer 1 — your TikTok developer app (one-time)

1. Create an app at https://developers.tiktok.com and add the **Login Kit** and
   **Content Posting API** products.
2. Add scope **`video.publish`** (and `user.info.basic`).
3. Register a redirect URI **exactly** as it will be in `.env`. It must be an `https://` address you
   control (TikTok requires it; for URL properties it asks to verify the domain). The page itself can
   be anything, even an empty static page: the agent only needs the `?code=...` that ends up in the
   browser's address bar after the redirect.
4. Put the keys into the agent's `.env`:

```
TIKTOK_CLIENT_KEY=<Client key from the app's page>
TIKTOK_CLIENT_SECRET=<Client secret from the app's page>
TIKTOK_REDIRECT_URI=https://your-domain.example/tiktok-callback
TIKTOK_SANDBOX=true                                  # until the app is audited
```

### Sandbox vs production (the hard limit)

- **Sandbox / unaudited app** → can ONLY post `SELF_ONLY` (private, visible to the
  creator) AND TikTok routes each upload to the user's app inbox to **confirm manually**.
  This is a TikTok platform rule, not a bug. Keep `TIKTOK_SANDBOX=true`.
- **Audited app** → submit the app for TikTok review (Content Posting API / Direct Post).
  Once approved, set `TIKTOK_SANDBOX=false` and posts go `PUBLIC_TO_EVERYONE` directly.

---

## Layer 2 — connect the TikTok account (OAuth)

When TikTok is wanted and there's no token yet:

1. Run `tiktok_get_auth_url()` → send the link to the owner (plain text).
2. The owner opens it, logs into **their** TikTok, approves video publishing.
3. TikTok redirects to `TIKTOK_REDIRECT_URI?code=...`. The page may show nothing useful — that is fine.
   The owner copies the **whole address from the address bar** and pastes it into the chat.
4. Run `tiktok_exchange_code(code)` (the whole address is accepted) → stores access + **refresh** token + expiry.

What to send the owner (plain text):

```
Щоб я постив у твій TikTok — підключи акаунт:
1. Відкрий це посилання й увійди у свій TikTok: <link from tiktok_get_auth_url>
2. Дозволь публікацію відео
3. Коли відкриється сторінка (навіть порожня) — скопіюй повну адресу з адресного рядка
4. Встав її сюди в чат
```

### Token lifetime

TikTok access tokens live ~24h. The skill stores the `refresh_token` and
auto-refreshes before each post — no need to re-connect daily. If refresh fails
(access revoked), re-run the connect flow.

---

## Posting (incl. reels)

```bash
# 1. get the video locally (reel/cobalt_dl skill, or any .mp4)
VIDEO=$(python skills/cobalt_dl/handler.py "<reel URL>" /tmp)
# 2. publish
tiktok_post_video(file_path="$VIDEO", title="Опис #хештеги")
```

- `post_video` does NOT hang. On a sandbox/unaudited app it uploads and returns an
  instruction to **confirm the post in the TikTok app**. On an audited app it posts
  publicly and returns the share URL.
- Privacy is auto-picked from `TIKTOK_SANDBOX` (override with `TIKTOK_PRIVACY_LEVEL`).

## Rules for the agent

- NEVER tell the owner to open a terminal / SSH. They only open the link, copy the address, paste it.
- One TikTok account per agent (tokens in `~/.env`). Re-connect overwrites it.
- If posting errors with auth: the token likely couldn't refresh → re-run the connect flow.
