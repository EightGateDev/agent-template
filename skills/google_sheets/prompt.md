# Google Sheets via gog CLI

Manage Google Sheets through the `gog` CLI tool
(https://github.com/steipete/gogcli). Use `bash_exec` to run commands.

## Quick usage

If the user asked to read/edit a spreadsheet, skip setup.
First check auth is alive:

```bash
gog auth list 2>/dev/null || true
```

If it shows an account with `sheets` in services — **use it
immediately**. Proceed directly with commands below.

**If no account is authorized, gog is missing, or a command returns an
auth error** — load the shared setup protocol:

```bash
cat skills/google_calendar/SETUP.md
```

## Common commands

### Read data
```bash
gog sheets get <spreadsheetId> "Sheet1!A1:D10"       # read range
gog sheets get <spreadsheetId> "Sheet1"               # read entire sheet
gog sheets metadata <spreadsheetId>                   # sheet info, tab names
```

### Write data
```bash
gog sheets update <spreadsheetId> "Sheet1!A1" "val1" "val2" "val3"   # single row
gog sheets update <spreadsheetId> "Sheet1!A1:C2" '["r1c1","r1c2","r1c3"],["r2c1","r2c2","r2c3"]'
gog sheets append <spreadsheetId> "Sheet1!A:D" "val1" "val2" "val3" "val4"  # append row
```

### Clear data
```bash
gog sheets clear <spreadsheetId> "Sheet1!A1:D10"
```

### Create a spreadsheet
```bash
gog sheets create "My Spreadsheet"
```

### Tab management
```bash
gog sheets add-tab <spreadsheetId> "New Tab"
gog sheets rename-tab <spreadsheetId> "Old Name" "New Name"
gog sheets delete-tab <spreadsheetId> "Tab Name" --force
```

### Duplicate a tab WITH everything (dropdowns, formatting, formulas)
`gog` (v0.12) cannot copy a tab: `add-tab` + `update` moves only text — dropdowns (data
validation), conditional formatting, merges and column widths are lost. Never rebuild a tab by
hand — use `tabs.py` (the same as "Duplicate" in the Google Sheets menu):

```bash
python3 skills/google_sheets/tabs.py list <spreadsheetId> [-a EMAIL]          # tab names
python3 skills/google_sheets/tabs.py duplicate <spreadsheetId> --from "Шаблон" \
    --names "А1,А2,А3" [-a EMAIL] --dry-run                                   # check first
python3 skills/google_sheets/tabs.py duplicate <spreadsheetId> --from "Шаблон" --names-file names.txt
```
- All copies in one call, placed right after the template in list order; names that already
  exist are skipped, so a re-run is safe. Without `-a` it tries every connected account.
- Then fill what differs per tab: `gog sheets update <id> "'А2'!B2" "…"` (quote tab names).
- A tab you already rebuilt by hand (no dropdowns) — tell the owner and offer to replace it with
  a true copy; delete the old one only after the owner's «так».

### Reading works, writing gives 403
```bash
python3 skills/google_sheets/tabs.py check-write <spreadsheetId> [-a EMAIL]
```
A no-op write (the spreadsheet title set to itself — nothing in the sheet changes) by every
connected account that opens the file, with Google's reason for each refusal:
- `insufficient authentication scopes` — that account was connected read-only; use the other one.
- `caller does not have permission` on a sheet the account owns, plus «поза квотою місця» — the
  owner's Google storage is full (e.g. a paid Google One plan lapsed). Google then blocks editing
  every Sheet/Doc that account owns. Reconnecting will NOT help and copies can't be created either.
  Tell the owner plainly: free up space or restore the storage plan; then re-run `check-write` and
  redo the postponed writes.

### Formatting
```bash
gog sheets format <spreadsheetId> "Sheet1!A1:D1" --bold --bg-color "#4285f4" --fg-color white
gog sheets number-format <spreadsheetId> "Sheet1!B2:B100" --pattern "#,##0.00"
gog sheets freeze <spreadsheetId> --rows 1 --cols 1
gog sheets merge <spreadsheetId> "Sheet1!A1:D1"
gog sheets resize-columns <spreadsheetId> "A:D" --width 150
```

### Find and replace
```bash
gog sheets find-replace <spreadsheetId> "old value" "new value"
```

### Notes
```bash
gog sheets notes <spreadsheetId> "Sheet1!A1:A10"
gog sheets update-note <spreadsheetId> "Sheet1!A1" --note "This is a note"
```

### Export
```bash
gog sheets export <spreadsheetId> --format csv
gog sheets export <spreadsheetId> --format xlsx
```

### Find spreadsheets (via Drive)
```bash
gog drive search "name contains 'budget'" --type spreadsheet
gog drive search "modifiedTime > '2026-04-01'" --type spreadsheet
```

## Best practices

- **Always read before writing.** Check current data with `get` before `update`.
- Use `append` to add rows without overwriting existing data.
- Range format: `Sheet1!A1:D10` or just `Sheet1` for entire tab.
- For batch writes, pass multiple values: `"val1" "val2" "val3"`.
- `metadata` shows all tab names — use to verify tab exists before writing.
- Delete-tab triggers confirmation card automatically.
- `--no-input` flag prevents interactive prompts.
