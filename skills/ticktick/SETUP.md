# TickTick — setup protocol

Two-way task management on the user's TickTick account: projects/lists, tasks, checklists
(subtasks), due dates, priorities, recurring. Read + write via the official **TickTick Open
API** (OAuth, scope `tasks:read tasks:write`).

You need **your own TickTick developer app** (free, 2 minutes — see below). After that,
connecting is one link plus one copied address.

## ⚠ Premium needed for calendar sync — tell the owner up front

The agent works with TickTick over the API. For **2-way Google Calendar sync** (events ↔ tasks)
the owner must turn on TickTick's **native** calendar integration, which needs **TickTick
Premium** (~$2.99/mo): TickTick app → Settings → Import & Integration → Calendar → Google.
We do NOT sync via API — TickTick does it once the owner enables it. Mention it during onboarding.

## One-time setup: your TickTick app

1. Register an app at https://developer.ticktick.com → get **Client ID** + **Client Secret**.
2. Set the app's redirect/OAuth URL to `http://localhost:8080/callback` (nothing has to
   listen there — the browser will show "can't connect" and you copy the address).
3. Put the creds in the agent's `.env` (`~/.claude/channels/telegram/.env`):
   ```
   TICKTICK_CLIENT_ID=...
   TICKTICK_CLIENT_SECRET=...
   ```

## Connect flow

1. **Get the link:**
   ```bash
   python skills/ticktick/ticktick_auth.py url
   ```
   Send the printed link to the owner:
   > "Відкрий посилання, увійди в TickTick і дозволь доступ. Потім браузер покаже сторінку, що
   > не відкривається (localhost) — це нормально. Скопіюй повну адресу з рядка браузера й пришли сюди."

2. **Exchange the address:**
   ```bash
   python skills/ticktick/ticktick_auth.py exchange '<full url>'
   ```
   (Accepts the full pasted callback URL or the bare code.)

3. **Verify:**
   ```bash
   python skills/ticktick/ticktick_auth.py status
   python skills/ticktick/ticktick_client.py projects
   ```
   Tell the owner: "TickTick підключено."

## Daily use

```bash
python skills/ticktick/ticktick_client.py projects                 # list lists + ids
python skills/ticktick/ticktick_client.py tasks <projectId>        # open tasks in a list
python skills/ticktick/ticktick_client.py create "Подзвонити юристу" --due 2026-06-20T18:00:00+0000 --priority 3
python skills/ticktick/ticktick_client.py create "Купити квитки" --content "дедлайн пʼятниця"   # → Inbox
python skills/ticktick/ticktick_client.py update <taskId> --project <pid> --due 2026-06-21T10:00:00+0000
python skills/ticktick/ticktick_client.py complete <projectId> <taskId>
```

## Notes & limits

- **No refresh token (usually).** TickTick's token is long-lived (~6 months) but it typically
  does NOT issue a refresh_token. When it finally expires, just re-run `url` + `exchange`.
  `status` shows remaining validity.
- **No comments API** — put any "comment with a deadline" text in the task `content` field.
- **No global task list** — list per project: `projects`, then `tasks <id>`. Without `--project`
  a new task goes to the **Inbox**.
- Priority: 0 none · 1 low · 3 medium · 5 high.
- Checklists/subtasks live in a task's `items[]` (extend the owner if you need to set them).

## Rules

- Never mention OAuth / tokens / scopes to the owner — say "відкрий посилання", "пришли адресу",
  "TickTick підключено".
- Remind the owner that **calendar sync needs TickTick Premium** (native, in-app, not via this skill).
