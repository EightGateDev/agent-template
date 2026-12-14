# WHOOP — setup protocol (client connects their own WHOOP app)

Official WHOOP Developer API: Recovery, HRV, Sleep, Strain, Workouts. Pulls the
client's wearable data and can send morning/evening briefings.

This skill ships with NO credentials and NO data. WHOOP **app credentials
(`client_id` / `client_secret`) are personal to each client** — they create their
own free WHOOP developer app and hand over the two values. Do NOT reuse anyone
else's WHOOP app credentials.

## Files (created during setup, per client)

```
~/.config/whoop/credentials.json   # {"client_id": "...", "client_secret": "..."} (600)
~/.config/whoop/tokens.json        # access/refresh tokens after OAuth (600)
~/.config/whoop/tokens_spare.json  # STANDBY grant — promoted automatically (600)
~/.config/whoop/rotation_lost.json # forensic record if a rotation was ever lost
```

## Step 0 — ALWAYS check the state first (do not skip)

WHOOP breaks in three different ways and they need three different answers. Never
guess from an API error — run this and branch on the `STATE=` line:

```bash
python skills/whoop/whoop_auth.py status --probe
```

| STATE | What it means | What you do |
|---|---|---|
| `ok` | token valid | nothing |
| `no_creds` | no `credentials.json` — client has no WHOOP app | Step 1 (create the app) |
| `no_tokens` | app exists, never authorized | Step 3 (OAuth) — **no new app** |
| `dead_grant` | app + creds FINE, the grant expired/was revoked on WHOOP's side | Step 3 (OAuth) — **no new app** |
| `bad_client` | `client_id`/`client_secret` rejected — app deleted or secret rotated | Step 1 (re-check the app) |
| `transient` | network / WHOOP hiccup | say nothing, retry later |

> **HARD RULE — if `~/.config/whoop/credentials.json` EXISTS, never ask the client
> to create a WHOOP app.** A dead grant looks like a generic `invalid_request`
> error, which reads like "everything is broken" — it is not. Re-authorization is
> one click. (A dead grant typically shows up after a month or so of flawless operation; an agent
> that tells the owner to rebuild an app that was alive the whole time wastes their time.)
>
> The refresher messages the owner automatically after 3 consecutive
> unrecoverable failures — **exactly once per outage, never a repeat** (the
> refresh keeps failing every 30 min until they act, so a time-based repeat would
> nag them for weeks). After that one message it is on YOU: whenever the client
> next mentions WHOOP, run Step 0 and hand them the link again.

## Why access is really lost — it is NOT expiry

Do not tell a client their access "expired". It almost never does. What actually
happens:

1. we POST the refresh grant and WHOOP **rotates successfully** — old refresh
   token spent, new one issued;
2. the **response** dies on the way back (`api.prod.whoop.com` is behind
   Cloudflare, which replies with a bare `error code: 502` when the origin gives
   it nothing usable);
3. the new refresh token is lost with that response. **The grant stays alive on
   WHOOP's side** — we simply no longer hold its only key, so every later attempt
   returns `400` forever.

Verified directly against WHOOP with two fresh grants (when this was written):

| tested | result |
|---|---|
| replay a just-spent refresh token, 0.3 s after rotation | `HTTP 400` |
| is the legitimate new token still valid right after that? | **yes, `HTTP 200`** |
| do two grants for the same user+client coexist? | **yes** |
| does burning one affect the other? | **no — fully isolated** |

Two consequences you must not get wrong:

- **Retrying is safe** (WHOOP does not revoke on reuse) but **cannot recover a
  lost rotation.** The refresher now retries immediately, in-run, which rescues
  the case where the edge never reached the origin at all.
- **The standby grant is the actual cure.** Because grants are isolated, the
  refresher promotes the spare by itself and the client is never interrupted.
  This is why Step 3 asks for **two** approvals.

Keep the hourly refresh cadence — that is WHOOP's own documented recommendation,
not something to "optimize".

## Step 1 — ask the client to create their WHOOP app

Only when STATE is `no_creds` (or `bad_client`). When the user wants WHOOP
("підключи whoop", health/recovery features) and there's no
`~/.config/whoop/credentials.json`, send them this (plain text, friendly):

```
Щоб я бачив твій WHOOP (відновлення, сон, навантаження) — треба раз створити
ТВІЙ власний WHOOP developer-застосунок. Безкоштовно, ~2 хв:

1. Зайди на developer.whoop.com і увійди своїм WHOOP-акаунтом
2. Create New App (назва будь-яка, напр. твоє ім'я)
3. Redirect URI встав рівно ось так: http://localhost:8765/callback
4. Scopes познач: read:recovery, read:sleep, read:workout, read:cycles,
   read:profile, read:body_measurement, offline
5. Збережи, скопіюй Client ID і Client Secret і кинь їх мені сюди

Креди бачу тільки я, нікуди не передаю.
```

## Step 2 — store the credentials (when the client sends client_id + client_secret)

Do NOT echo the secret back. Write the file:

```bash
mkdir -p ~/.config/whoop && chmod 700 ~/.config/whoop
python3 - "<CLIENT_ID>" "<CLIENT_SECRET>" <<'PY'
import json, sys
json.dump({"client_id": sys.argv[1], "client_secret": sys.argv[2]},
          open("%s/.config/whoop/credentials.json" % __import__("os").path.expanduser("~"), "w"))
PY
chmod 600 ~/.config/whoop/credentials.json
```

## Step 3 — OAuth (the client authorizes)

This is also the FIX for `dead_grant` / `no_tokens` — same two commands, no new app.

**Ask for TWO approvals, always.** The second one arms the standby grant, which is
what stops the "re-authorize again, please" treadmill (see the section above).

```bash
python skills/whoop/whoop_auth.py login-url                  # 1. print the auth URL
python skills/whoop/whoop_auth.py exchange '<URL-1>'         # 2. primary grant
python skills/whoop/whoop_auth.py login-url                  # 3. print a second URL
python skills/whoop/whoop_auth.py exchange '<URL-2>' --spare # 4. standby grant
```

Send the URL to the client. They open it, log in to WHOOP, approve, then the browser
lands on `http://localhost:8765/callback?code=...` (the page won't load — that's fine).
They copy the FULL URL from the address bar and send it back; feed it to `exchange`.
(`offline` scope → a refresh_token, so it auto-renews from then on.)

Ask for both clicks in one message so it reads as a single 30-second task:

```
Треба два кліки (другий — резервний доступ, щоб наступного разу полагодилось
саме, без тебе). Відкрий перший лінк, підтверди, і надішли мені адресу зі
смужки браузера. Потім те саме з другим.
```

When the spare is later used up, the refresher tells the client itself — as
housekeeping, not as an outage — and asks for one click to re-arm it. Feed that
callback to `exchange '<URL>' --spare`.

`login` is the interactive TTY variant — it blocks on stdin, so it **cannot be used
from a Claude session**. Over Telegram always use `login-url` + `exchange`.

### The link breaks easily — treat `invalid_scope` as a mangled link, not a broken app

The auth URL is ~330 characters. A terminal wraps it across four lines, and copying
it from there loses or corrupts characters. That does happen:
`offline` arrived at WHOOP as `offl$ne`, WHOOP answered

```
error=invalid_scope … the Client is not allowed to request scope "offl$ne"
```

and the agent paraphrased it as "add the `offline` scope to your app" — for an app
that already had it. Verified by probe: `offline` alone and the full 7-scope set
are both accepted for that client_id.

Rules:
- `login-url --verify` asks WHOOP to accept the URL **before** the client sees it.
- Send the link in ONE piece, in Telegram where it stays clickable. Never ask
  anyone to copy it out of a terminal.
- On `error=invalid_scope`, compare the scope WHOOP names against `SCOPES` in
  `whoop_auth.py`. **Not in our list → the link is corrupt, regenerate it.** Only
  if it IS in our list does the app genuinely lack the permission.
- `exchange` already refuses a callback carrying `?error=` and prints the right
  explanation — feed it the callback verbatim instead of eyeballing the error.

## Step 4 — verify + use

```bash
python skills/whoop/whoop_auth.py status        # token validity
python skills/whoop/briefing.py morning         # recovery / sleep / verdict
python skills/whoop/briefing.py evening         # strain / bedtime recommendation
```
Briefings print empty (exit 0) if not yet authenticated. Once it works, tell the
user "WHOOP підключено ✅". You can then schedule the briefings as Vikunja recurring tasks
(e.g. morning ~11:30, evening ~21:30 local).

If the API returns empty / 401, go back to **Step 0** — `status --probe` tells you
whether a plain `refresh` is enough or the owner has to re-authorize.

## Recovery zones / Strain scale (for interpreting briefings)

- Recovery: green ≥67% (full load) · yellow 34–66% (moderate) · red <33% (rest)
- Strain: <10 light · 10–14 moderate · 14–18 hard · 18–21 max

## Rules for the agent

- WHOOP app creds are the CLIENT'S — never reuse another client's app, never ship defaults.
- NEVER tell the client to "open a terminal" / SSH / run commands — you run them; the client only creates the app, sends the two values, and pastes one callback URL.
- NEVER echo `client_secret` or tokens into replies/logs.
- **NEVER ask for a new WHOOP app while `~/.config/whoop/credentials.json` exists.** Run Step 0 and branch on `STATE=`. An auth error alone is not evidence the app is gone — only `bad_client` is.
- Do not report "WHOOP не підключений" when the creds exist. The honest wording is "мій доступ до WHOOP відпав, треба один клік щоб поновити" + the link. Do NOT say "протермінувався" — it is a lost rotation, not an expiry, and that wording sends everyone hunting for a timeout that does not exist.
- **Always arm the standby grant** (`exchange '<URL>' --spare`). `status` prints `spare grant: armed|NONE` — if it says `NONE`, get it armed at the next natural opportunity.
- Never invent a time of failure. `status` prints `last lost rotation:` with the real timestamp and `cf-ray` when there was one. (An agent once reported the wrong time of failure because it grabbed the only visually distinct line out of a wall of identical log errors.)
