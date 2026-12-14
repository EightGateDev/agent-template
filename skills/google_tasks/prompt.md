# Google Tasks via gog CLI

The owner's own to-do list and notes in their Google account — they see it in Gmail, Calendar and the
Google Tasks app. Same Google connection as Gmail/Calendar, but it needs the `tasks` service:

```bash
gog auth list      # the account must list `tasks`; if not — reconnect with
                   # --services gmail,calendar,docs,sheets,drive,tasks (skills/google_calendar/SETUP.md)
```

## Commands

```bash
gog tasks lists list -j --results-only                                 # task lists (usually one)
gog tasks list <tasklistId> -j --results-only                          # open tasks
gog tasks list <tasklistId> --show-completed --show-hidden -j          # with done ones
gog tasks add <tasklistId> --title "Підписати акт" --notes "лист від бухгалтерії" --due 2026-10-17
gog tasks done <tasklistId> <taskId>
gog tasks undo <tasklistId> <taskId>
gog tasks update <tasklistId> <taskId> --title "…" --due 2026-10-20 --notes "…"
gog tasks delete <tasklistId> <taskId>                                 # only after the owner's "yes"
gog tasks lists create "Робота"                                        # only if the owner wants a new list
```

- Google Tasks keeps a **date only** — the time of day is dropped. A reminder at a specific time belongs
  in your own task list (it is what wakes you up); add the to-do here with the same date as well.
- Remember the owner's main list id in `persona/MEMORY.md`.

## Errors

- `insufficientPermissions` / `insufficient authentication scopes` — the connection lacks `tasks` →
  reconnect with all services and `--force-consent`.
- `accessNotConfigured` / `Google Tasks API has not been used in project … or it is disabled` — Google Tasks
  are not enabled in the owner's Google Cloud project. Either enable the Google Tasks API there
  (skills/google_calendar/SETUP.md, section A.2) or keep the to-dos in your own task list and remind on
  time; to the owner, one sentence at most: «справи веду у своєму списку й нагадую вчасно».

## Mirror sync (multi-owner agents only)

`sync.py` mirrors the agent's own task list into each owner's Google Tasks for agents with
`data/owners.json` (routing by `for:<owner>` labels). A single-owner agent does not use it.
