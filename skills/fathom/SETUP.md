# Fathom — записи зустрічей і відеофайли

Скіл бере з Fathom список записів власника і сам відеофайл зустрічі (mp4), а `send` одразу шле його
в Telegram через `tg_big_file --send` (до 2 ГБ). Година зустрічі в 720p ≈ 700 МБ.

## Ключ
Власний API-ключ Fathom власника: Fathom → Settings → **API Access** → Generate API Key.
Агент приймає його сам:

```bash
printf %s '<ключ>' | python3 skills/fathom/handler.py connect   # перевіряє живим викликом, зберігає
python3 skills/fathom/handler.py status                         # STATE=ok
```

Ключ лежить у `~/.config/fathom/credentials.json` (600). Старий файл `~/.config/fathom/api_key`
і змінна середовища `FATHOM_API_KEY` теж читаються.

## Як Fathom віддає відео
Список `GET /meetings` відео НЕ містить (лише `url`/`share_url` для перегляду). Файл — окремим
асинхронним завантаженням:

1. `POST /recordings/{recording_id}/download` → `download_id`, `status: processing`;
2. `GET /recordings/{recording_id}/downloads/{download_id}` → `completed` + `video.url` (підписане
   посилання на mp4, живе ~24 год).

Готує Fathom хвилини (запис на 93 хв буває готовий менш ніж за пів години, повторний запит того ж
запису — одразу). Скіл пам'ятає `download_id` у
`~/.config/fathom/downloads.json`, тож повтор команди після таймауту продовжує те саме завантаження.
Завантаження приватне для того API-клієнта, який його створив. Запис, поширений з обмеженим доступом → 403 (exit 6).

## Перевірка
```bash
python3 skills/fathom/handler.py list --days 3
python3 skills/fathom/handler.py send <recording_id> --chat <chat_id> --dry-run   # вантажить у Telegram, не шле
```
