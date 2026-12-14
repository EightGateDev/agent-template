# Google Drive via gog CLI

Same Google connection as Gmail and Calendar. Check it first:

```bash
gog auth list            # the account must list `drive` among its services
```

No account or no `drive` → `cat skills/google_calendar/SETUP.md` (one connection covers every Google service).

## Find

```bash
gog drive search "договір оренди" --max 10 -j --results-only            # full text + names
gog drive search "name contains 'Витрати' and mimeType='application/vnd.google-apps.spreadsheet'" --raw-query -j
gog drive ls -j --results-only                                         # root folder
gog drive ls --parent <folderId> -j --results-only
gog drive get <fileId> -j                                              # metadata
gog drive url <fileId>                                                 # web link for the owner
```

## Save and organize

```bash
gog drive mkdir "З Telegram" -j                                        # remember the folder id
gog drive upload /path/file.pdf --parent <folderId> --name "Договір.pdf" -j
gog drive upload /path/table.xlsx --parent <folderId> --convert -j     # as a native Google Sheet/Doc
gog drive rename <fileId> "Нова назва"
gog drive move <fileId> --parent <folderId>
gog drive copy <fileId> "Копія — Договір"
```

A file the owner sent in Telegram has a local path in the message with the attachment; older ones:
`python skills/read_messages/handler.py --media --since <date>`.

## Get a file back to the owner

```bash
gog drive download <fileId> --out /tmp/file.pdf                        # Google Docs export: --format pdf|docx|xlsx
python3 skills/tg_file_out/handler.py <chat_id> /tmp/file.pdf
```

## Out of space (`storageQuotaExceeded`)

`Google API error (403 storageQuotaExceeded)` on copy, upload or a new Doc/Sheet = the CONNECTED
account's storage is full. A copy of someone else's file counts against the account that makes the
copy (yours), even inside their folder. Before telling anyone "Drive is full", see what takes the space:

```bash
python3 skills/google_drive/storage.py            # used/limit, Drive vs trash vs Gmail+Photos, biggest files
python3 skills/google_drive/storage.py --top 30 -a <email>
```

Read-only. Then: show the owner the biggest files in plain words and let them pick what goes (trash only
with their "yes", then empty the trash in Drive — trash still counts). Gmail and Photos only the owner
cleans up; or the owner buys more space in Google One. Meanwhile do the work without a copy: write into
the original if the person allowed it, or send the result as a file.

## Share and delete — only after the owner's explicit "yes"

```bash
gog drive share <fileId> --to user --email someone@example.com --role reader --notify --no-input
gog drive permissions <fileId> -j
gog drive unshare <fileId> <permissionId> --no-input
gog drive delete <fileId> --no-input                                   # to trash (restorable)
```

Never pass `--permanent` to `delete` unless the owner asked for permanent deletion in so many words.
Always pass `--no-input` to commands that change or delete something — without it gog waits for a
terminal confirmation that never comes.
