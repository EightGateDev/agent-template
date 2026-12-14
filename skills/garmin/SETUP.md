# Garmin Connect — setup protocol (client connects their own account)

Garmin wearable data: Body Battery, resting HR, sleep, stress, steps, calories,
intensity minutes, workouts + morning/evening briefings.

⚠️ **Not yet verified against a live Garmin account.** Treat the first real connect as the test:
run `garmin_auth.py status` and a `briefing.py morning` and confirm real data comes back.

## How Garmin auth differs (important)

Garmin has **no consumer OAuth app**. The only way in is the client's own Garmin
Connect **email + password**, exchanged (via the `garth` library) for session tokens.
- The password is used **once** and is **never stored** — only the resulting tokens
  land in `~/.config/garmin/`.
- Pass the password transiently via the `GARMIN_PASSWORD` env var; do not write it to a file.
- Garmin may require **MFA** (a one-time code) — the agent relays it (see below).

## Dependency

```bash
pip install garth
```
The handlers print `pip install garth` if it's missing.

## Step 1 — ask the client for their Garmin login

When the user wants Garmin and there's no `~/.config/garmin/` session yet, send (plain text):

```
Щоб я бачив твій Garmin (Body Battery, сон, пульс, кроки) — увійду в твій Garmin Connect.
Скинь мені:
1. Email від Garmin Connect
2. Пароль

Пароль використовую ОДИН раз щоб отримати токени — не зберігаю його. Якщо Garmin
попросить код підтвердження (MFA) — я перепитаю його в тебе.
```

## Step 2 — log in (you, transiently)

```bash
GARMIN_PASSWORD='<password>' python skills/garmin/garmin_auth.py login "<email>"
```
- If it prints "MFA required": ask the client for the code, then write it:
  ```bash
  mkdir -p ~/.config/garmin && echo "<CODE>" > ~/.config/garmin/mfa_code
  ```
  The login call is waiting (~3 min) and will pick it up automatically.
- On success: tokens saved to `~/.config/garmin/`. Do not keep the password anywhere.

## Step 3 — verify + use

```bash
python skills/garmin/garmin_auth.py status     # "Connected as ..."
python skills/garmin/briefing.py morning       # Body Battery / RHR / sleep / stress
python skills/garmin/briefing.py evening        # steps / calories / intensity minutes
```
Briefings print empty (exit 0) if not connected. Once real data shows, tell the
user "Garmin підключено ✅". Schedule the briefings as Vikunja recurring tasks if wanted.

## Rules for the agent

- NEVER store or echo the client's Garmin password. Use it once via GARMIN_PASSWORD, then drop it.
- NEVER tell the client to "open a terminal" / SSH — you run everything; the client only sends email+password (and an MFA code if asked).
- Garmin's internal API is undocumented and can change — if a metric is missing, report what you got, don't fabricate.
