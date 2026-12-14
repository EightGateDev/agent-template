# tg_big_file — файли з Telegram понад 20 МБ

Хмарний Bot API віддає боту файли лише до 20 МБ: `download_attachment` відповідає
«400: file is too big», тож плагін такі файли не отримує. Скіл заходить у Telegram
як **той самий бот** напряму через MTProto (Telethon: токен бота + ваші api_id/api_hash з my.telegram.org) і качає
файл потрібного повідомлення — до 2 ГБ — у теку inbox плагіна.

```
python skills/tg_big_file/handler.py --chat <chat_id> --message <message_id>          # → JSON з path
python skills/tg_big_file/handler.py --chat <chat_id> --message <message_id> --info   # лише назва/розмір
```

## Чому так, а не локальний Bot API сервер

Локальний `telegram-bot-api --local` теж знімає ліміт, але вимагає `logOut` бота з хмари: тоді на
локальний сервер мусять переїхати **всі** споживачі токена (плагін, скіли, watchdog-и, сповіщення),
а поки хоч один ходить у хмару, оновлення можуть губитися. Тут нічого не переїжджає:

- сесія відкривається на один виклик з `receive_updates=False` (`invokeWithoutUpdates`) — Telegram
  не шле їй оновлень, тож забрати їх у плагіна вона не може;
- файл сесії лишається (`<agent>/.config/tg_big_file/bot.session`, 0600) — бот входить один раз,
  а не на кожне скачування (часті `importBotAuthorization` ловлять flood wait);
- лок на файлі сесії — два виклики одночасно чекають один одного, а не ламають SQLite.

Для приватних чатів і звичайних груп id повідомлення в бота спільні (один «ящик»), тож вистачає
самого `message_id`; для супергруп (`-100…`) скіл бере канал. `chat_id` повідомлення звіряється з
переданим — чуже повідомлення не скачається.

## Підключення

1. Створіть застосунок на https://my.telegram.org → «API development tools» і візьміть `api_id` та `api_hash`.
2. У `.env` агента: `TELETHON_API_ID=…`, `TELETHON_API_HASH=…` (токен бота `TELEGRAM_BOT_TOKEN` уже там).
3. У venv агента: `.venv/bin/pip install -r skills/tg_big_file/requirements.txt` (`cryptg` — прискорення; без нього
   достатньо самого Telethon, лише повільніше).
4. Додайте скіл в `skills/index_skills.yaml` і коротке правило агенту: «файл понад 20 МБ — не відмовляй,
   а качай через `skills/tg_big_file`». Рестарт не потрібен.

Handler сам переходить у `<agent>/.venv`, якщо Telethon не імпортується (у частини систем `.venv` немає в PATH),
і бере токен бота з env → `.env` агента → `.env` каналу (`.claude/channels/telegram/.env`).

Перевірка: `python skills/tg_big_file/handler.py --chat <chat_id> --message <message_id> --info` на реальному
повідомленні з файлом понад 20 МБ.

## Надсилання понад 50 МБ (`--send`)

Bot API приймає від бота лише до 50 МБ, тож довге відео в канал агент не надішле. Тим самим шляхом, тією самою
сесією бота:

```
python3 skills/tg_big_file/handler.py --send <файл> --chat <chat_id> [--caption "…"] [--as-file]
python3 skills/tg_big_file/handler.py --send <файл> --chat <chat_id> --dry-run   # права + upload, без поста
```

- до 2000 МБ (4000 частин × 512 КБ); відео — як відео (`supports_streaming`, тривалість і розмір з
  ffprobe, а де статичний ffmpeg без ffprobe — з `ffmpeg -i`; прев'ю 320 px кадром з ffmpeg);
- канал `-100…`: до завантаження перевіряє, що бот — адмін із `post_messages` (exit 6 інакше), бо
  інакше десять хвилин upload закінчуються `ChatWriteForbidden`;
- `--dry-run` завантажує файл (`upload_file`) і нічого не шле — так можна перевірити без поста;
- `out`-рядок у `messages.db` через `hooks/tg_mirror.py` (якщо такий хук встановлено); той самий файл + підпис у той самий чат
  протягом години вдруге не йде (`<agent>/.config/tg_big_file/sent.jsonl`, `--force` — так), бо довгий
  upload переживає таймаут Bash і модель повторює команду (так само, як у `_shared/tg_send.py`).

Не вміє: дістати файл, якого бот не бачив (повідомлення в чаті, де бота не було).
