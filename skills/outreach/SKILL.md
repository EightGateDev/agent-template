# Outreach — холодна розсилка листів із журналом лідів

Єдині «двері» для вихідної sales-пошти: ліди, чернетки, відправка, відповіді, макети,
фінальна пропозиція, сповіщення власнику. Лише stdlib, стан — `data/outreach.db`.

## Режими (`OUTREACH_MODE` у `.env`, читається на кожен виклик)

| Режим | Що робить `send` |
|---|---|
| `dry` (за замовчуванням; будь-яке невідоме значення = dry) | нічого не відправляє, лише позначає `dry-sent` |
| `draft` | створює чернетку в Gmail (`gog gmail drafts create`), людина тисне «Надіслати» |
| `live` | реально відправляє (`gog gmail send`) — вмикай свідомо |

Обмеження в коді (live): денний ліміт ПЕРШИХ листів із прогрівом домену (20/день перший тиждень,
30 — другий, 40 далі; `OUTREACH_DAILY_CAP` перекриває, але не вище 50), список відписаних,
один перший лист на ліда й на домен компанії, `OUTREACH_FROM` обовʼязковий (і для `draft`).
Відповіді на вже живу переписку ліміт не рахує. Instagram вимкнений: потрібні
`OUTREACH_INSTAGRAM_ENABLED=true` і вхідне повідомлення від ліда менш ніж 24 год тому.

## Команди

```
python3 skills/outreach/outreach.py lead add --company "Acme" --email buyer@acme.example --site https://acme.example
python3 skills/outreach/outreach.py draft 1 --subject "Привіт" --body-file letter.txt
python3 skills/outreach/outreach.py send 1
python3 skills/outreach/outreach.py sync --days 14        # лише читання Gmail: відповіді та відмови доставки
python3 skills/outreach/outreach.py inbound 1 --text "Цікаво, скільки коштує?"
python3 skills/outreach/outreach.py mockup 1 --path /path/m.png   # до 5 макетів на ліда
python3 skills/outreach/outreach.py offer 1 --text "…"            # чернетка фінальної пропозиції, нічого не шле
python3 skills/outreach/outreach.py notify --list | --deliver     # короткі сповіщення власнику в Telegram
python3 skills/outreach/outreach.py optout buyer@acme.example
python3 skills/outreach/outreach.py stats [--json] | mode
```

Сповіщення йдуть через `skills/_shared/tg_send.py` лише коли режим не `dry` і
`OUTREACH_NOTIFY_ENABLED=true`; чат — `OUTREACH_NOTIFY_CHAT` або `TELEGRAM_OWNER_ID`.
Збій відправки не губиться: повідомлення лишається в черзі, власнику в Telegram видно «не відправлено».

## Налаштування

- `.env`: `OUTREACH_MODE`, `OUTREACH_FROM` (адреса відправника в Gmail), опційно `OUTREACH_DAILY_CAP`,
  `OUTREACH_NOTIFY_ENABLED`, `OUTREACH_NOTIFY_CHAT`, `OUTREACH_INSTAGRAM_ENABLED`, `AGENT_TIMEZONE`.
- Потрібен бінар `gog` з авторизованим акаунтом Gmail (`gog auth add <адреса>`).
- Тести: `python3 -m pytest skills/outreach -q` (без мережі).
