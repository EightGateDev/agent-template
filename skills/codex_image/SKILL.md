# codex_image — картинки через Codex CLI на підписці ChatGPT

Малює й редагує картинки локальним `codex` на **ChatGPT-підписці користувача** (Plus/Pro/Business).
Без API-ключа й без проксі: нічого не йде нікуди, крім OpenAI (через `codex`) і Telegram-бота користувача.

## Коли
- Користувач просить намалювати/змінити картинку, а `codex` встановлено й залогінено (`codex login`).
- Альтернатива — `nanobanana` (Gemini/OpenAI-ключ). Обирай один: якщо в `.env` є `GEMINI_API_KEY` чи
  `OPENAI_API_KEY` і нема `codex` — `nanobanana`; якщо є `codex` — `codex_image` (ключ не потрібен).
  Не змішуй їх в одній серії правок.

## Команди
Нова картинка з тексту (`--new-series` обов'язковий у чаті: так ти кажеш, що попередніх референсів нема):
```bash
python skills/codex_image/handler.py "<повний опис картинки>" [chat_id] [--size 1024x1024] --new-series
```
Редагування фото користувача (передавай реальний файл, не опис; до 16 `--ref`, можна через кому):
```bash
python skills/codex_image/handler.py "<що змінити>" <chat_id> --ref /abs/photo.jpg
```
Ще одна правка того самого результату — той самий виклик без `--ref` (серія в чаті живе 6 годин: джерела
+ останній варіант підхоплюються самі). Кілька фото, кожне окремо — по одному виклику на фото.

Без `chat_id` файл лишається в `/tmp`, шлях у відповіді. З `chat_id` — `sendPhoto` у Telegram.

## Відповіді
- `IMAGE_DELIVERY_CONFIRMED` — картинку надіслано; тільки тоді можна казати, що вона у чаті.
- `IMAGE_GENERATION_FAILED …` — нічого не доставлено; перекажи причину людською мовою.
  - `Codex CLI is not installed` → `npm i -g @openai/codex` (або `CODEX_BIN=/шлях/до/codex`).
  - `not logged in` / `CODEX_NOT_LOGGED_IN` → `codex login` від того ж Linux-користувача, що й агент
    (на VPS без браузера: `codex login --device-auth`, або скопіюй `~/.codex/auth.json`).
  - `IMAGE_QUOTA_LIMIT until …` — ліміт підписки; скажи, коли повернеться, не повторюй раніше.
  - `CONTENT_DECLINED_LIKELY` — модель відмовилась (відомі персонажі/бренди); запропонуй оригінальний аналог.
- Запускай у передньому плані (не `run_in_background`). Не малюй PIL/HTML замість цього скіла.

## Змінні (усі необов'язкові)
`CODEX_BIN` (шлях до codex, дефолт — з PATH), `CODEX_HOME` (дефолт `~/.codex`), `CODEX_IMAGE_MODEL`,
`CODEX_IMAGE_REASONING` (дефолт `low`), `CODEX_IMAGE_TIMEOUT_S` (дефолт 300), `CODEX_IMAGE_SERIES_DIR`.
