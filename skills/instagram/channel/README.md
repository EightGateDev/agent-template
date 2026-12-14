# instagram-dm channel — events queue contract

The channel (`server.ts`, bun) pushes Instagram Direct messages and comments into the Claude Code session
and gives it a `reply` tool. **Facebook Page** messages/comments are polled straight from the Graph API
(needs `FACEBOOK_PAGE_TOKEN` + `FACEBOOK_PAGE_ID`, see `../FACEBOOK_SETUP.md`) — nothing else to host.

**Instagram** events are different: Meta delivers them only by webhook, so something of yours must
receive the webhook and keep the events until the channel picks them up. That small HTTPS service is
not part of this archive. Without it set `INSTAGRAM_EVENTS_URL` empty (the default): Instagram is then
not polled; the `reply` tool, the Facebook polling and all `instagram_*` tools still work.

## What the service has to do

1. Receive Meta's webhook (Instagram product → `messages`, `comments`, and message echoes for the
   handover feature) and verify its signature with your app secret.
2. Serve `GET $INSTAGRAM_EVENTS_URL?access_token=<IG token>&ack=true&max=50&echo=1`
   - check that `access_token` belongs to the account the events are for (401 otherwise: the channel
     reports "re-OAuth needed");
   - answer `{"events": [ ... ]}` and, because of `ack=true`, drop what it handed out;
   - `echo=1` asks for the messages the account itself sent as well (`kind: "echo"`).

The channel polls every 5 s. Put `INSTAGRAM_EVENTS_URL=https://your-host.example/instagram/events` in the agent's `.env`
(a changed `.env` is picked up within one poll).

## Event shape

```json
{
  "kind": "dm | comment | echo",
  "sender_id": "IGSID of the person",
  "recipient_id": "IGSID of the account (echo: of the person written to)",
  "username": "who, if known",
  "text": "message / comment text (may be empty for a photo-only DM)",
  "created_at": 1760000000,
  "raw": {"message": {"mid": "m_..."}},
  "attachments": [{"type": "image|video|audio|file", "url": "https://cdn..."}],
  "comment_id": "comment only",
  "media_id": "comment only: the post",
  "app_id": "echo only: Meta's sending app, diagnostics"
}
```

`created_at` is Unix seconds. Attachments are downloaded to `$AGENT_DIR/inbox/instagram-dm/` and handed to the
agent as `image_path(s)` / `file_path(s)`.

## .env switches

| Variable | Meaning |
|---|---|
| `INSTAGRAM_EVENTS_URL` | the queue above; empty = no Instagram polling |
| `INSTAGRAM_ACCESS_TOKEN`, `INSTAGRAM_USER_ID` | written by `instagram_exchange_code` |
| `INSTAGRAM_HUMAN_PAUSE_HOURS` | how long a dialog stays paused after a person answered from the app (default 24) |
| `INSTAGRAM_MAX_DM_AGE_MIN` | skip DMs older than this many minutes when picked up (0/unset = off) |
| `INSTAGRAM_STARTUP_GRACE_S` | wait before the first poll while Claude Code starts (default 60) |
| `INSTAGRAM_CHANNEL_POLL=off` | (process env, not `.env`) this session only has the tools, another one polls |

## Install

`.claude-plugin/marketplace.json` at the archive root registers this folder as the `instagram-dm@local` plugin;
`start.sh` enables it when `INSTAGRAM_ENABLED=true` (bun and `@modelcontextprotocol/sdk` are installed by the plugin's
`start` script). Tests: `bun test` in this folder.
