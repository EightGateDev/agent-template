# Google Fit (Google Health) — setup protocol

Read-only health data from Google Fit: steps, heart rate, sleep, calories,
distance, active minutes, weight. Auto-refreshing OAuth. Never writes data.

Needs **your own Google OAuth client** (Desktop type) — the same one you created for gog
(`skills/google_calendar/SETUP.md`, section A), in a Cloud project that has the Fitness
API enabled (see the warning below).

## ⚠ Important — Google Fit REST API end-of-life

Google is **shutting down the Google Fit REST API at the end of 2026**, and no new
projects can sign up for it (closed since May 2024). This skill works **only** for a
Google Cloud project that already had Fit access enabled. If you cannot enable the
Fitness API in your project, the skill cannot work for you. There is **no REST replacement**; Google's successor,
Health Connect, is Android on-device only. Treat this as a time-boxed integration.

## Connect flow (per user)

1. **Get the link:**
   ```bash
   python skills/google_fit/google_fit_auth.py url
   ```
   Send the printed `https://accounts.google.com/...` link to the user as a clickable link:

   > "Відкрий посилання, увійди в Google і дозволь доступ до даних фітнесу.
   > Потім браузер покаже сторінку, що не відкривається (localhost) — це нормально.
   > Скопіюй повну адресу з рядка браузера й пришли сюди."

2. **Wait for the URL.** The redirect lands on `http://localhost:8080/callback?code=...`;
   nothing listens there, so the page does not load. The address bar holds the code.

3. **Exchange it:**
   ```bash
   python skills/google_fit/google_fit_auth.py exchange '<full url>'
   ```
   (Accepts the full pasted callback URL or the bare code.)

4. **Verify:**
   ```bash
   python skills/google_fit/google_fit_auth.py status
   python skills/google_fit/briefing.py morning
   ```
   Tell the user: "Google Health підключено."

## Daily use

```bash
python skills/google_fit/briefing.py morning    # sleep / resting HR / steps yesterday
python skills/google_fit/briefing.py evening     # steps / active min / calories / distance
python skills/google_fit/google_fit_client.py steps 7     # last 7 days of steps
python skills/google_fit/google_fit_client.py hr 3        # heart rate avg/max/min
python skills/google_fit/google_fit_client.py sleep 1     # last night's sleep
```
Once connected, schedule the briefings as Vikunja recurring tasks.

## Scopes

Default requested scopes (read-only):
`fitness.activity.read`, `fitness.heart_rate.read`, `fitness.sleep.read`, `fitness.body.read`.

If you enabled a **different** set on the OAuth consent screen, set them to match,
space-separated, in the agent's `~/.env`:
```
GOOGLE_FIT_SCOPES=https://www.googleapis.com/auth/fitness.activity.read https://www.googleapis.com/auth/fitness.sleep.read
```
A metric whose scope wasn't granted just returns no data (the others still work).

## Where things live

- Client creds: `~/.config/agent-mvp/google-client.json` (your downloaded Desktop client
  JSON), or `$GOOGLE_CLIENT_ID` / `$GOOGLE_CLIENT_SECRET`.
- Tokens: `~/.config/google_fit/tokens.json` (auto-refreshed before each call).
- Redirect: `http://localhost:8080/callback` (override `GOOGLE_FIT_REDIRECT_URI`).
  Desktop clients accept loopback redirects without registration.

## Errors

- `redirect_uri_mismatch` — the client is not of type Desktop, or you changed the redirect.
  Use a Desktop client, or set `GOOGLE_FIT_REDIRECT_URI` to a registered value.
- `refresh_token MISSING` after exchange — re-run `url` (it forces `prompt=consent`).
- 403 / `insufficient permissions` on one metric — that fitness scope wasn't granted;
  re-connect with the right `GOOGLE_FIT_SCOPES`.
- `invalid_grant` on refresh — if the OAuth app is in **Testing** mode the refresh token
  expires after 7 days; re-run the connect flow (publish the app to avoid this).

## Rules

- Never mention OAuth, tokens, scopes, JSON in user-facing messages — say "відкрий
  посилання", "пришли код", "Google Health підключено".
- Read-only. This skill never writes or deletes fitness data.
