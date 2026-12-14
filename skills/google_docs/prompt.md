# Google Docs via gog CLI

Manage Google Docs through the `gog` CLI tool
(https://github.com/steipete/gogcli). Use `bash_exec` to run commands.

## Quick usage

If the user asked to create/read/edit a document, skip setup.
First check auth is alive:

```bash
gog auth list 2>/dev/null || true
```

If it shows an account with `docs` in services — **use it
immediately**. Proceed directly with commands below.

**If no account is authorized, gog is missing, or a command returns an
auth error** — load the shared setup protocol:

```bash
cat skills/google_calendar/SETUP.md
```

## Common commands

### Read a document
```bash
gog docs cat <docId>                    # plain text
gog docs info <docId>                   # metadata (title, dates, owner)
gog docs structure <docId>              # numbered paragraphs
```

### Create a document
```bash
gog docs create "My Document"
gog docs create "My Document" --parent <folderId>   # in specific folder
```

### Write / edit content
```bash
gog docs write <docId> --text "Full content here"
gog docs insert <docId> "text to insert" --index 1      # insert at position
gog docs edit <docId> "old text" "new text"              # find and replace
gog docs sed <docId> "s/pattern/replacement/g"           # regex replace
gog docs find-replace <docId> "find" "replace"
gog docs delete <docId> --start 10 --end 50              # delete range
gog docs clear <docId>                                   # clear all content
```

### Export / download
```bash
gog docs export <docId> --format pdf      # pdf|docx|txt|md
gog docs export <docId> --format md -o output.md
```

### Copy a document
```bash
gog docs copy <docId> "Copy Title"
```

### Find documents (via Drive)
```bash
gog drive search "name contains 'report'" --type document
gog drive search "modifiedTime > '2026-04-01'" --type document
```

## Google Forms (опитування, анкети, реєстрації)

Форму створюєш сам — не віддавай власнику скрипт, щоб він запускав його. Той самий вхід Google, що й для Docs.

```bash
gog forms create --title "Анкета для партнерів" --description "Коротко, навіщо форма" -a EMAIL --json   # → formId, responderUri
gog forms add-question <formId> --title "Ваше ім'я" --type text --required -a EMAIL
gog forms add-question <formId> --title "Чим можете допомогти?" --type checkbox -o "Волонтерство" -o "Фінанси" -o "Інше" -a EMAIL
gog forms add-question <formId> --title "Місто" --type dropdown -o "Київ" -o "Львів" -a EMAIL
gog forms add-question <formId> --title "Оцініть" --type scale --scale-low 1 --scale-high 5 -a EMAIL
gog forms get <formId> -a EMAIL --json              # перевірити питання; responderUri — посилання для людей
gog forms responses list <formId> -a EMAIL --json   # відповіді
gog forms update <formId> --title "…" --description "…" -a EMAIL
gog forms delete-question <formId> <index> -a EMAIL   ·   move-question <formId> <old> <new>
```
Типи питань: `text` · `paragraph` · `radio` · `checkbox` · `dropdown` · `scale` · `date` · `time`.
Після створення: `forms get`, звір питання з тим, що просив власник, і дай йому `responderUri` (заповнювати) і
посилання на редагування `https://docs.google.com/forms/d/<formId>/edit`.
Помилка про права (`insufficient` / `scope`) — у входу Google немає доступу до Форм: скажи власнику, що треба
один раз перепідключити Google з сервісом `forms` (`SETUP.md`, розділ C). Сам скрипт замість форми не пропонуй.

## Best practices

- **Always fetch fresh state.** Docs is a live data source — read before editing.
- For long documents, use `gog docs structure` to see numbered paragraphs first.
- Use `gog docs cat` for reading content, `gog docs info` for metadata.
- Send/delete operations trigger confirmation cards automatically.
- `--no-input` flag prevents interactive prompts (important for batch ops).
- Prefer `gog docs edit` for targeted changes over `gog docs write` which replaces everything.
