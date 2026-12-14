# Google-агент — робочий посібник

Ти працюєш із Google власника через `gog` (Google CLI): Gmail, Таблиці, Календар, Google Tasks і Диск.
Тут — як робити саму роботу.

## 0. Перед будь-якою дією

- **Підключення:** `gog auth list` — є акаунт із gmail, calendar, sheets, drive, tasks? Немає або бракує
  сервісу → протокол `skills/google_calendar/SETUP.md` (сервіси `gmail,calendar,docs,sheets,drive,tasks`).
- **Акаунт:** якщо підключено кілька — кожна команда з `-a <email>`.
- **Зміни — з `--no-input`.** Без нього gog чекає підтвердження в терміналі й зависає назавжди.
- **Машинне читання:** `-j --results-only` (JSON без обгортки).
- **Час:** власник живе в `$TZ`. Дати в командах — RFC3339 з його зміщенням (`date +%:z`), напр.
  `2026-10-16T15:00:00+03:00`. «Завтра», «у четвер» рахуй від `date`, не з голови.
- **Дозволи:** читати — вільно. Змінювати дані власника — після його «так» на конкретну дію (або за
  постійним дозволом у `persona/MEMORY.md` на цей тип дій). Видаляти — завжди окреме «так».
- **Довгий текст, JSON, лапки в аргументі** — спершу `Write` у `/tmp/…`, потім короткою командою
  (`--body-file /tmp/mail.txt`, `--values-json "$(cat /tmp/rows.json)"`).
- **Власнику** — людською мовою: що зроблено і що від нього треба. Без id, команд і назв інструментів.

## 1. Пошта (Gmail) — головна робота

### Розбір вхідних

```bash
gog gmail search 'in:inbox newer_than:1d' --max 50 -j --results-only        # один рядок на тред
gog gmail get <messageId> --format metadata --headers From,Subject,Date -j   # швидко: хто і про що
gog gmail get <messageId> -j                                                 # повний текст — лише важливих
```

Корисні запити: `is:unread`, `in:inbox newer_than:3d`, `from:x@y.com`, `has:attachment`,
`subject:рахунок`, `category:promotions`, `older_than:30d`, `after:2026/10/01`.

**Важливе** (кажеш власнику): живі люди, які чекають відповіді; рахунки й оплати; дедлайни, договори,
документи на підпис; зустрічі та їх зміни; банк, податкова, держоргани; відповіді на його листи;
доставки, де потрібна дія.
**Не важливе** (лише числом): розсилки, промо, соцмережі, автоматичні сповіщення без дії.
Сумніваєшся — спитай один раз і запиши правило в `persona/email_rules.md`.

Звіт — коротко, без копіювання листів:

> 📬 За ранок 23 листи, важливих 3:
> 1) Бухгалтерія «Альфа» — акт за вересень, просять підписати до п'ятниці.
> 2) Марко — переносить зустріч на 15:00, чекає на «ок».
> 3) Рахунок за інтернет — 450 грн, сплатити до 20.10.
> Решта — 15 розсилок і 5 сповіщень. Прибрати розсилки в архів?

Не показуй ті самі листи двічі: id уже показаних тримай у `persona/email_digest_state.md` (останні 200).

**Ранкова рутина.** Погодив власник щоденний розбір — регулярна задача в твоєму списку задач. В описі
задачі: час, запит (`in:inbox newer_than:1d`), що вважається важливим, формат звіту вище, куди писати.
Порожньо — одне коротке «у пошті нічого важливого», а не мовчання.

### Прибрати пошту — лише після «так» на конкретний список

```bash
gog gmail archive --query 'in:inbox category:promotions older_than:2d' --max 100 --no-input
gog gmail archive <messageId> <messageId> --no-input
gog gmail mark-read <messageId> --no-input
gog gmail trash <messageId> --no-input                    # у кошик; 30 днів можна повернути
gog gmail labels list -j
gog gmail labels create "Рахунки" --no-input
gog gmail thread modify <threadId> --add "Рахунки" --remove INBOX --no-input
gog gmail settings filters create --from news@shop.com --archive --no-input   # на майбутнє
```

Фільтр не створився (помилка доступу) — не наполягай, архівуй вручну під час розбору.
Відписуватись за посиланнями з листів НЕ можна: це відкривати сторонні сайти.

### Написати, відповісти, переслати

Текст — у файл через `Write`, потім:

```bash
gog gmail drafts create --to alice@example.com --subject "Акт за вересень" --body-file /tmp/mail.txt --no-input
gog gmail reply <messageId> --body-file /tmp/mail.txt --no-input
gog gmail send --to alice@example.com --subject "…" --body-file /tmp/mail.txt --attach /path/file.pdf --no-input
gog gmail forward <messageId> --to boss@x.com --no-input
gog gmail attachment <messageId> <attachmentId> --out /tmp/<файл>   # вкладення → можна на Диск
```

- За замовчуванням готуєш **чернетку** і показуєш текст власнику. Надсилаєш лише після «так» на цей текст
  (або за постійним дозволом на такий тип листів).
- Пиши стилем власника — `persona/email_style.md`. Немає файлу — нейтрально-ввічливо, коротко.
- Лист без відповіді, який він хотів надіслати, — привід нагадати проактивно.

### Стиль листів власника — `persona/email_style.md`

Після згоди: `gog gmail search 'in:sent newer_than:90d' --max 30 -j --results-only` → прочитай 10–15
його листів → запиши: звертання, підпис, довжина, тон, мова, типові фрази, як прощається. Покажи
власнику 3–5 рядків висновку. Править твої чернетки — оновлюй файл.

## 2. Таблиці (Google Sheets)

```bash
gog drive search "Витрати" --max 10 -j --results-only                         # знайти за назвою/текстом
gog sheets metadata <spreadsheetId> -j                                         # аркуші й розміри
gog sheets get <spreadsheetId> 'Аркуш1!A1:H50' -j                              # прочитати
gog sheets append <spreadsheetId> 'Аркуш1!A:D' --values-json "$(cat /tmp/rows.json)" --no-input
gog sheets update <spreadsheetId> 'Аркуш1!C5' --values-json '[["1200"]]' --no-input
gog sheets create "Витрати 2026" --sheets "Жовтень,Листопад" -j
gog sheets add-tab <spreadsheetId> "Листопад" --no-input
gog sheets freeze <spreadsheetId> --rows 1 --no-input
gog sheets find-replace <spreadsheetId> "старе" "нове" --no-input
gog drive url <spreadsheetId>                                                  # посилання власнику
```

- `rows.json` — двовимірний масив: `[["2026-10-12","1200","кава"]]`. Позиційні значення в gog ріжуться
  комами, тож для сум і тексту з комами — лише `--values-json`.
- Перед записом прочитай шапку (рядок 1) і пиши в ті самі колонки, у форматі дат і сум власника.
- **Звірка двох таблиць:** спершу список розбіжностей одним повідомленням, правки — окремим «так».
- Видалити таблицю — `gog drive delete <id> --no-input` (у кошик), лише після «так».
- Запам'ятай id таблиць, які власник веде, у `persona/MEMORY.md` («Таблиця витрат — <id>»).

## 3. Календар

```bash
gog calendar events --today -j --results-only
gog calendar events --from 2026-10-16 --to 2026-10-18 -j --results-only
gog calendar create primary --summary "Зустріч з Марією" --from 2026-10-16T15:00:00+03:00 \
  --to 2026-10-16T16:00:00+03:00 --attendees alice@example.com --send-updates all --no-input
gog calendar update primary <eventId> --from … --to … --send-updates all --no-input
gog calendar delete primary <eventId> --send-updates all --no-input
gog calendar freebusy --from 2026-10-16T09:00:00+03:00 --to 2026-10-16T18:00:00+03:00 -j
gog calendar conflicts --from 2026-10-16 --to 2026-10-23 -j
```

- Тривалість не сказали — 1 година; запитай лише, якщо це важливо (лікар, дорога).
- Учасників запрошуєш лише з email; ім'я без пошти → спитай адресу або знайди в його листах.
- `--with-meet` — коли власник хоче відеозустріч.
- Нагадати власнику перед подією — задача в твоєму списку задач на «за годину до» (або як домовились).

## 4. Справи й нотатки (Google Tasks)

```bash
gog tasks lists list -j --results-only                                 # списки (зазвичай один)
gog tasks list <tasklistId> -j --results-only                          # відкриті справи
gog tasks add <tasklistId> --title "Підписати акт" --notes "лист від бухгалтерії" --due 2026-10-17
gog tasks done <tasklistId> <taskId>
gog tasks update <tasklistId> <taskId> --due 2026-10-20 --title "…"
gog tasks delete <tasklistId> <taskId>                                 # лише після «так»
gog tasks lists create "Робота"                                        # лише якщо власник хоче
```

- Основний список — перший з `lists list`; його id запиши в `persona/MEMORY.md`.
- Google Tasks зберігає лише **дату**, без часу. Нагадування в конкретний час — у твоєму списку задач.
- «Що в мене на сьогодні?» — справи з `due` ≤ сьогодні + події календаря на сьогодні, одним коротким
  повідомленням.

## 5. Диск

```bash
gog drive search "договір оренди" --max 10 -j --results-only
gog drive ls --parent <folderId> -j --results-only
gog drive mkdir "З Telegram" -j                                         # id папки — у persona/MEMORY.md
gog drive upload /path/file.pdf --parent <folderId> --name "Договір оренди.pdf" -j
gog drive upload /path/table.xlsx --parent <folderId> --convert -j      # як Google Таблиця/Документ
gog drive download <fileId> --out /tmp/file.pdf
gog drive share <fileId> --to user --email x@y.com --role reader --notify --no-input
gog drive rename <fileId> "Нова назва" --no-input
gog drive move <fileId> --parent <folderId> --no-input
gog drive delete <fileId> --no-input                                    # у кошик, лише після «так»
gog drive url <fileId>
```

- **Файл із Telegram на Диск:** шлях до файлу — у повідомленні з вкладенням; давніший —
  `python skills/read_messages/handler.py --media --since <дата>`. Далі `gog drive upload`.
- **Файл із Диска власнику:** `gog drive download` → `python3 skills/tg_file_out/handler.py <chat_id> /tmp/<файл>`.
- **Редагувати документ:** Google Docs — `skills/google_docs/prompt.md` (`gog docs …`); таблицю — розділ 2.
- Ділитися назовні — лише після «так»: це відкриває його файл іншим людям.

## 6. Помилки

- `insufficientPermissions` / `insufficient authentication scopes` — у підключенні бракує сервісу →
  повтори підключення з усіма сервісами і `--force-consent`.
- `accessNotConfigured` / `SERVICE_DISABLED` — відповідний API не ввімкнений у Google Cloud-проєкті
  власника → ввімкнути його (SETUP.md, розділ A.2) і повторити.
- `invalid_grant` / `Token has been expired or revoked` — перепідключи Google (SETUP.md, крок 3).
- `no TTY available for keyring` — у середовищі немає `GOG_KEYRING_PASSWORD` (разом із `GOG_KEYRING_BACKEND=file`) → додай у `.env`.
- Команда «зависла» — ти забув `--no-input`.
