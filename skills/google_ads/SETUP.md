# Google Ads — звіти з вашого кабінету (лише читання)

Скіл читає статистику реклами: витрати, покази, кліки, конверсії. Нічого в кабінеті не змінює.

## Звідки беремо дані

Сам Google Ads API без **developer token** не відповідає жодним запитом (це вимога Google,
скоупом її не обійти). Тому три шляхи:

| Джерело | Що треба | Команда |
|---|---|---|
| **GA4** | рекламний кабінет звʼязаний з ресурсом GA4 (GA4 сам імпортує витрати Google Ads); у підключенні gog є сервіс `analytics` | `use-ga4` |
| **Таблиця від скрипта Ads** | один раз вставити скрипт у кабінет Ads (Інструменти → Масові дії → Скрипти), розклад «щодня»; скрипт пише аркуш `ads_daily` | `script --sheet <url>` → `use-sheet <url>` |
| **Прямий API** | ВАШ developer token у `.env`: `GOOGLE_ADS_DEVELOPER_TOKEN=…` (Google Ads → менеджерський акаунт → Інструменти → Центр API; потрібне схвалення Google) | `status`, `accounts`, `use`, `spend`, `campaigns`, `query` |

GA4 простіший (нічого вставляти), але показує лише витрати/покази/кліки і лише якщо звʼязок є.
Скрипт дає й конверсії та не залежить від GA4. Прямий API — найповніший, але developer token
отримати найважче.

## Підключення

1. Встановіть **gog v0.31+** (у старих версіях немає `analytics`/`ads`) і підключіть Google
   за `skills/google_calendar/SETUP.md`, додавши в `--services` значення `ads,analytics`:
   `--services gmail,calendar,docs,sheets,drive,ads,analytics`.
2. Спробуйте `use-ga4`. Якщо витрати за 30 днів = 0, звʼязку GA4↔Ads нема →
   `script --sheet <посилання на вашу таблицю>` друкує готовий текст скрипта; вставте його в Ads,
   запустіть, потім `use-sheet <посилання>`.
3. Для прямого API додайте `GOOGLE_ADS_DEVELOPER_TOKEN` у `.env` (за потреби
   `GOOGLE_ADS_BASE_URL`) і виконайте `status`.

## Стани `status`

| STATE | Що значить | Що робити |
|---|---|---|
| `ok` | дані йдуть (GA4 / таблиця / API) | — |
| `sheet_empty` | скрипт ще не запускався | «Запустити» в кабінеті Ads |
| `no_ga4` | у Google-акаунта нема GA4 | шлях зі скриптом |
| `no_google` / `reconnect` | Google не підключено / доступ відкликано | підключити Google знову |
| `no_ads_scope` | Google підключено без сервісу `ads` | перепідключити з `--services …,ads` |
| `no_dev_token` | джерело не обрано, а developer token немає | `use-ga4`, а якщо нуль — скрипт |
| `api_disabled` | Google Ads API вимкнено в Cloud-проєкті | увімкнути в Cloud Console |
| `dev_token` | Google відхиляє developer token | перевірити статус у Центрі API |

## `status` сам обирає GA4

Якщо джерело ще не обрано, а в Google-акаунта рівно один ресурс GA4 з ненульовими витратами
Google Ads за 30 днів, `status` записує його джерелом і відповідає `STATE=ok`. Звіт GA4 завжди
`date,sessionGoogleAdsCampaignName`, дні/разом складає скіл.
