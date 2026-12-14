# Zoom — setup protocol

Create Zoom meetings/links on the client's **OWN** Zoom account via Server-to-Server OAuth
(account-level, no per-user browser flow). The client creates the app in their Zoom account;
nothing to register on our side, nothing paid by us.

**Any Zoom problem → `python3 skills/zoom/zoom_client.py status` first.** Branch only on `STATE=`:

| STATE | meaning | what to do |
|---|---|---|
| `ok` | connected, can create meetings | just work |
| `no_creds` | nothing stored yet | send the owner step 1 below |
| `bad_creds` | Zoom refused the three values | a typo, or the app is not **Activated** → re-check, `connect` again |
| `no_scope` | values work, scope missing | owner adds the scopes (step 1.4) and saves; **no need to resend anything** |
| `transient` | Zoom/network down | retry later; not the owner's problem |

## 1. What the owner does (≈5 min, in their own Zoom)

Send this to the owner in plain words (their language), one step per line:

1. Open https://marketplace.zoom.us → sign in with the Zoom account the meetings should live on.
2. Top right **Develop → Build App** → choose **Server-to-Server OAuth App** → give it any name
   (e.g. "Assistant").
3. **App Credentials** page: copy three values — **Account ID**, **Client ID**, **Client Secret**.
4. **Scopes → Add Scopes → Meeting**: tick *create a meeting* (`meeting:write:meeting:admin`),
   *view meetings* (`meeting:read:meeting:admin`, `meeting:read:list_meetings:admin`),
   *delete a meeting* (`meeting:delete:meeting:admin`). Older UI: just `meeting:write:admin`
   + `meeting:read:admin`.
5. **Information** tab: fill the required contact fields → **Activation → Activate your app**.
6. Send the three values to the assistant in a private chat.

Notes for the owner: the app needs account-admin rights — on a personal Zoom account the owner
already is the admin; in a company account the admin must allow "Server-to-Server OAuth app" in
Role Management. On the free Zoom plan meetings with 3+ people end after 40 minutes.

## 2. What the agent does when the values arrive

```bash
printf %s '<Client Secret>' | python3 skills/zoom/zoom_client.py connect --account-id <Account ID> --client-id <Client ID>
```
- The secret goes **only via stdin**; never echo it, never repeat it in chat, never write it to
  memory/notes. Account ID and Client ID are not secret.
- `connect` asks Zoom for a token right away and stores the values in
  `~/.config/zoom/credentials.json` (600) **only if Zoom accepted them** (`ok` / `no_scope`).
  `bad_creds` → nothing saved; ask the owner to re-check the values / activation.
- Tell the owner it is connected only after `STATE=ok`.
- If the owner's messages with the secret are still in chat, suggest deleting them.

## Daily use

```bash
python3 skills/zoom/zoom_client.py create "Дзвінок з юристом" --start 2026-06-20T15:00:00 --duration 30
python3 skills/zoom/zoom_client.py list
python3 skills/zoom/zoom_client.py get <meetingId>
python3 skills/zoom/zoom_client.py delete <meetingId>
```
`create` prints the **join_url** (for participants), the passcode, and start_url (host — never
send start_url to guests: it starts the meeting as the owner).

If `create` answers that user `me` does not exist, reconnect with the owner's Zoom e-mail as host:
`connect … --user <email>` (the secret again via stdin).

## Pair with Google Calendar

«Створи зум на 15:00 і додай гостя» = one flow:
1. `zoom_client.py create "<тема>" --start <ISO> --duration <min>` → take `join_url` (+ passcode).
2. Calendar event via gog with the link and the guest:
   new event — put `join_url` in location and description, guests as attendees;
   an event that already exists — `gog calendar update <calendarId> <eventId> --location "<join_url>"
   --description "Zoom: <join_url> …" --add-attendee <email>`.
3. Reply to the owner with the time, the guest and the join link.

## Notes

- Token: Server-to-Server (grant `account_credentials`), lives 1h, **no refresh** — the skill
  fetches a fresh token on every call.
- Times: `--start` is interpreted in `--tz` (default `$AGENT_TIMEZONE`, else `$TZ`, else UTC).
  Omit `--start` → a meeting with no fixed time (still returns a join_url).
- Older installs may still carry `ZOOM_ACCOUNT_ID/ZOOM_CLIENT_ID/ZOOM_CLIENT_SECRET` in `.env`;
  they are used only when `credentials.json` does not exist.

## Rules

- Client's own Zoom account — we register nothing.
- Never print or log the Client Secret.
