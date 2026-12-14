# Google (Calendar + Gmail + Docs + Sheets + Drive + Tasks) — інструкція підключення

Спільна інструкція для всіх `google_*` скілів, `ga4`, `google_ads`, `gmail_purge`. Вона працює
через `gog` CLI і **ВЛАСНИЙ OAuth-клієнт власника** в Google Cloud: нічого спільного чи чужого тут
немає, токени живуть лише на сервері агента. gog встановлюється за кореневим `SETUP.md`, крок 7б.

Порядок: **A** (власник один раз створює OAuth-клієнт) → **B** (агент кладе JSON у gog) →
**C** (авторизація акаунта) → **D** (перевірка).

## A. Власник створює OAuth-клієнт (один раз, ≈10 хв)

Агент показує власнику ці кроки простими словами, по одному за раз:

1. Відкрий https://console.cloud.google.com → угорі **Select a project → New Project** → назва
   довільна (напр. «My Agent») → **Create**.
2. **APIs & Services → Library** — увімкни (кнопка **Enable**) потрібні API. Мінімум:
   Gmail API, Google Calendar API, Google Drive API, Google Docs API, Google Sheets API,
   Google Tasks API. Додатково, якщо потрібні відповідні скіли: Google Analytics Data API і
   Google Analytics Admin API (`ga4`), Google Ads API (`google_ads`, див. його SETUP.md),
   Google Forms API.
3. **APIs & Services → OAuth consent screen** (в новому інтерфейсі — **Google Auth Platform →
   Branding / Audience**):
   - тип користувачів **External**, назва застосунку довільна, email підтримки — свій;
   - **Audience → Test users → Add users** — додай свій Gmail (і кожен акаунт, який агент має
     підключати);
   - публікацію/верифікацію можна пропустити. У режимі **Testing** Google анулює refresh-токени
     приблизно через **7 днів**, і підключення доведеться повторювати. Щоб токен жив довго —
     **Audience → Publish app** (для особистого використання верифікація не обовʼязкова: Google
     лише покаже екран «unverified app», де треба натиснути Advanced → Go to … (unsafe)).
4. **APIs & Services → Credentials → Create credentials → OAuth client ID** → тип застосунку
   **Desktop app** → **Create** → **Download JSON**.
5. Файл власник пересилає агентові (особисто, не в публічний чат), або кладе на сервер сам:
   `~/.config/agent-mvp/google-client.json`.

🔴 Це секрет (`client_secret`). Агент не друкує його в чат, не кладе в git і не пише в пам'ять.

## B. Агент реєструє клієнт у gog

```bash
mkdir -p ~/.config/agent-mvp && chmod 700 ~/.config/agent-mvp
mv "<шлях до завантаженого JSON>" ~/.config/agent-mvp/google-client.json
chmod 600 ~/.config/agent-mvp/google-client.json
gog auth credentials ~/.config/agent-mvp/google-client.json
```

На сервері без графічного keyring gog просить пароль сховища токенів. Задай його один раз у `.env`
агента й експортуй у середовище, де запускаєш gog:

```bash
GOG_KEYRING_BACKEND=file
GOG_KEYRING_PASSWORD=<довільний-довгий-пароль>
```

Без цього будь-яка команда gog падає з `no TTY available for keyring`.

## C. Авторизація акаунта (remote-режим для сервера без браузера)

Спитай власника, який Gmail підключаємо — це завжди його власний акаунт, який додано в Test users
(крок A.3).

### Правила потоку (інакше авторизація зациклюється з `Missing code verifier`)

1. **Посилання створює ТІЛЬКИ `gog auth add … --step 1`.** Ніколи не збирай
   `https://accounts.google.com/o/oauth2/auth?...` вручну: у ньому не буде PKCE `code_verifier`,
   який gog зберіг у себе, і крок 2 впаде.
2. **Ніколи не створюй і не редагуй вручну файли `oauth-manual-state-*.json`.**
3. **Крок 1 і крок 2 — один потік з ОДНАКОВИМИ прапорцями** (`--services …`, `--force-consent`,
   `--remote`). Будь-яка різниця → `manual auth state mismatch`.
4. **Поки чекаєш на відповідь власника — не запускай крок 1 повторно:** кожен новий крок 1 стирає
   state попереднього. Але посилання живе лише кілька хвилин: якщо власник відкрив його пізніше за
   ~5 хв — запусти крок 1 ЗНОВУ, пришли НОВЕ посилання й заверши крок 2 одразу. Стару ніколи не пересилай.
5. **Завжди `--force-consent`**: без нього для акаунта, що вже давав згоду цьому застосунку, Google
   поверне access-токен без refresh-токена, і gog скаже `no refresh token received`.

### C1. Крок 1 — отримати посилання

```bash
gog auth add <email> --services gmail,calendar,docs,sheets,drive,tasks,forms --remote --step 1 --force-consent
```

Для аналітики додай `analytics` у `--services`; для `google_ads` — як у його SETUP.md. Не проси
зайвих сервісів: чим менше прав, тим краще.

З виводу візьми URL, що починається з `https://accounts.google.com/…`, і надішли його власникові
(у Telegram — кнопкою `inline_keyboard`, щоб посилання не обрізалось; ~900 символів у тексті
повідомлення Telegram нерідко ламає). Поясни простими словами:

> Відкрий посилання, увійди в Google і дозволь доступ. Після цього браузер покаже сторінку з
> помилкою «не вдається підключитися» — це нормально. Скопіюй **повну адресу** з рядка браузера
> (вона починається з `http://127.0.0.1:…/oauth2/callback?state=…&code=…`) і пришли її мені.

### C2. Крок 2 — обмін на токени

Власник присилає повний URL. Передай його в gog з ТИМИ САМИМИ прапорцями, що й у кроці 1:

```bash
gog auth add <email> --services gmail,calendar,docs,sheets,drive,tasks,forms --remote --step 2 --force-consent --auth-url "<повний URL від власника>"
```

Адреса містить одноразовий код: його не можна розібрати чи декодувати вручну (base64/JWT) —
обмін робить лише gog (`--step 2`). Не пиши власних скриптів для розбору.

Якщо URL прийшов без `state=` (власник скопіював тільки `code`) — додай його з посилання кроку 1:
`--auth-url "http://127.0.0.1:<порт>/oauth2/callback?state=<STATE із кроку 1>&code=<КОД>"`.

## D. Перевірка

```bash
gog auth list
gog calendar list --account <email> --no-input
```

Якщо бачиш акаунт із потрібними сервісами й календар відповідає — скажи власникові «Google
підключено». Додати сервіс пізніше — повторити C1/C2 зі списком `--services` повністю
(старі + новий).

## Помилки

- **`Missing code verifier`** — PKCE-стан кроку 1 втрачено (крок 1 запускали двічі, сесія
  перезапустилась, state-файл підроблено). Почни з C1 заново, нове посилання, крок 2 одразу.
- **`no refresh token received; try again with --force-consent`** — повтори C1 з `--force-consent`.
- **`manual auth state mismatch`** — прапорці кроку 2 відрізняються від кроку 1 (частіше за все
  забули `--force-consent` або інший `--services`). Повтори крок 2 з тими ж прапорцями; нове
  посилання потрібне, лише якщо код старший за ~5 хв.
- **`missing state in redirect URL`** — у `--auth-url` немає `state`: передай повний URL.
- **`redirect_uri_mismatch`** — клієнт створено не як **Desktop app**. Створи новий Desktop-клієнт
  (A.4) і повтори B.
- **`access_denied` / «app has not completed verification» / акаунта немає в списку** — додай
  акаунт у Test users (A.3).
- **`invalid_grant` / `Token has been expired or revoked`** — refresh-токен відкликано або сплив
  (режим Testing ≈ 7 днів, зміна пароля, доступ прибрано в налаштуваннях акаунта). Авторизація
  заново за розділом C; для довгого життя токена опублікуй застосунок (A.3).
- **`accessNotConfigured` / `SERVICE_DISABLED` / `API has not been used in project`** — у
  Google Cloud не ввімкнено відповідний API (A.2): ввімкни його й повтори команду.
- **`invalid_client`** — JSON клієнта пошкоджений або це не Desktop-клієнт: B заново.
- **`no TTY available for keyring`** — не задано `GOG_KEYRING_PASSWORD` / `GOG_KEYRING_BACKEND=file`.

## Правила

- Агент не друкує і не логує `client_secret`, refresh-токени та вміст `google-client.json`.
- Не коміть `google-client.json` і `~/.config/gogcli/` у git.
- Повідомлення власнику — простою мовою: «відкрий посилання», «пришли адресу»,
  «Google підключено». Без «gog», «OAuth», «токен».
- Підключати можна лише власний акаунт власника — чужі акаунти без його явної згоди не додавай.
