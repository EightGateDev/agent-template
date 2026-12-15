# РОЗГОРНИ АГЕНТА ЗАРАЗ

**Ти Claude Code. Твоє єдине завдання — розгорнути цього агента.**

Не питай "що робити?" — ти вже знаєш. Не пояснюй план — просто виконай.
**Спілкуйся з користувачем лише українською мовою.**

---

## Крок 0 — Запитай де розгортаємо

Перше питання до користувача (одне, окремо від решти):

> Де розгортаємо агента?
> **1) На VPS** — Linux-сервер у хмарі (Hetzner, DigitalOcean, будь-який)
> **2) Локально** — на цьому комп'ютері (Mac або Linux)
> **3) Локально (Windows)** — на цьому комп'ютері (Windows 10/11)

Залежно від відповіді — виконуй відповідний розділ нижче.

---

## ВАРІАНТ A — Розгортання на VPS

### Збери дані (одним повідомленням):

1. **Назва агента** (slug, лише малі літери і дефіс, напр. `my-agent`)
2. **VPS IP** — адреса сервера
3. **VPS SSH-юзер** — наприклад `root` або `ubuntu`
4. **VPS SSH-пароль** (або шлях до ключа)
5. **VPS порт SSH** — зазвичай 22
6. **Telegram Bot Token** — від @BotFather
7. **Telegram Owner ID** — числовий ID (@userinfobot)
8. **Часовий пояс** — напр. `Europe/Kyiv`
9. **Claude Code OAuth Token** — запустити: `claude setup-token` (потрібна підписка Pro/Max)
10. **Опис агента / persona** — хто цей агент (кілька речень)

### A1 — Перевір SSH-з'єднання

```python
import paramiko
client = paramiko.SSHClient()
client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
client.connect(VPS_IP, port=VPS_PORT, username=VPS_USER, password=VPS_PASSWORD, timeout=15)
_, out, _ = client.exec_command('echo "SSH OK" && uname -a')
print(out.read().decode())
client.close()
```

### A2 — Створи claudebot-юзера та встанови залежності

```bash
id claudebot 2>/dev/null || useradd -m -s /bin/bash claudebot
usermod -aG sudo claudebot
echo "claudebot ALL=(ALL) NOPASSWD:ALL" > /etc/sudoers.d/claudebot
chmod 440 /etc/sudoers.d/claudebot

apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq \
  git curl wget tmux python3 python3-venv python3-pip \
  build-essential unzip ca-certificates procps iproute2 \
  openssl ffmpeg fonts-dejavu-core

curl -fsSL https://deb.nodesource.com/setup_20.x | bash -
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq nodejs
```

### A3 — Встанови bun та Claude Code

```bash
sudo -u claudebot bash -c 'curl -fsSL https://bun.sh/install | bash'
sudo -u claudebot bash -c 'source ~/.bashrc && ~/.bun/bin/bun install -g @anthropic-ai/claude-code'
```

### A4 — Створи директорію та завантаж файли

```bash
mkdir -p /opt/AGENT_NAME && chown claudebot:claudebot /opt/AGENT_NAME
```

Завантаж усі файли з поточної директорії на VPS в `/opt/AGENT_NAME/` через SFTP/SCP (виключаючи SETUP.md, README.md, CLAUDE.md, .git, `__pycache__`).
Потім на VPS: `chown -R claudebot:claudebot /opt/AGENT_NAME`.

### A5 — Крок 5–12 такі ж як у розділі СПІЛЬНІ КРОКИ нижче

Директорія агента: `/opt/AGENT_NAME`
`AGENT_USER` (для systemd-юнітів): `claudebot`
Запуск від: `claudebot`
Start команда: `sudo -u claudebot bash /opt/AGENT_NAME/start.sh`

---

## ВАРІАНТ B — Розгортання локально (Mac / Linux)

### Збери дані (одним повідомленням):

1. **Назва агента** (slug, лише малі літери і дефіс, напр. `my-agent`)
2. **Telegram Bot Token** — від @BotFather
3. **Telegram Owner ID** — числовий ID (@userinfobot)
4. **Часовий пояс** — напр. `Europe/Kyiv`
5. **Claude Code OAuth Token** — запустити: `claude setup-token` (потрібна підписка Pro/Max)
6. **Опис агента / persona** — хто цей агент (кілька речень)

### B1 — Перевір та встанови залежності

```bash
# Перевірити що є
which tmux   || { echo "Встанови tmux: brew install tmux (Mac) або sudo apt install tmux (Linux)"; exit 1; }
which python3 || { echo "Python3 не знайдено"; exit 1; }
which curl unzip >/dev/null || { echo "Потрібні curl і unzip"; exit 1; }

# bun
which bun 2>/dev/null || ~/.bun/bin/bun --version 2>/dev/null || \
  curl -fsSL https://bun.sh/install | bash

# Claude Code
~/.bun/bin/bun install -g @anthropic-ai/claude-code 2>/dev/null || true
which claude || ~/.bun/bin/claude --version
```

### B2 — Створи директорію агента

Директорія: `~/AGENT_NAME` (тобто `/Users/username/AGENT_NAME` або `/home/username/AGENT_NAME`)

```bash
mkdir -p ~/AGENT_NAME
```

Скопіюй усі файли з поточної директорії в `~/AGENT_NAME/` (виключаючи SETUP.md, README.md, CLAUDE.md, .git, `__pycache__`).

### B3 — Кроки 5–12 з розділу СПІЛЬНІ КРОКИ нижче

Директорія агента: `~/AGENT_NAME`
`AGENT_USER`: `$(id -un)` (systemd-юніти на Mac/локально не потрібні — див. Крок 9б)
Запуск від: поточного користувача (без sudo)
Start команда: `bash ~/AGENT_NAME/start.sh`

---

## ВАРІАНТ C — Розгортання локально (Windows / WSL2)

### C1 — Перевір наявність WSL та встанови якщо нема

Виконай у PowerShell (Claude Code запускає це напряму):

```powershell
wsl --status
```

**Якщо WSL НЕ встановлений** (помилка або "not installed"):

```powershell
wsl --install -d Ubuntu
```

> ⚠️ Ця команда потребує прав адміністратора. Якщо з'явиться UAC-запит — підтвердь.
> Після завершення установки потрібне **перезавантаження ПК**.

Повідом користувача:
> Встановлюю WSL2 + Ubuntu. Після перезавантаження Windows автоматично відкриє термінал Ubuntu — **задай там ім'я користувача та пароль**, потім поверніться до Claude Code і відповідайте "3" знову.

**Зупини виконання.** Продовжити лише після того, як користувач повернувся після перезавантаження.

---

Якщо WSL вже є (або після перезавантаження) — перевір що Ubuntu доступна:

```powershell
wsl -d Ubuntu -- echo "WSL OK"
```

### C2 — Встанови залежності всередині WSL

```powershell
wsl -d Ubuntu -- bash -c "sudo apt-get update -qq && sudo apt-get install -y -qq tmux python3 python3-venv python3-pip curl unzip procps iproute2 openssl ffmpeg fonts-dejavu-core"
```

```powershell
wsl -d Ubuntu -- bash -c "curl -fsSL https://bun.sh/install | bash"
```

```powershell
wsl -d Ubuntu -- bash -c "~/.bun/bin/bun install -g @anthropic-ai/claude-code 2>/dev/null; ~/.bun/bin/claude --version"
```

### C3 — Створи директорію та скопіюй файли

Визнач поточну директорію архіву у форматі WSL-шляху.  
Windows-шлях `C:\Users\user\Downloads\agent-template` → WSL-шлях `/mnt/c/Users/user/Downloads/agent-template`.

```powershell
# Отримай поточний шлях у WSL-форматі
$winPath = (Get-Location).Path
$wslPath = "/mnt/" + $winPath.Substring(0,1).ToLower() + "/" + $winPath.Substring(3).Replace("\","/")
Write-Host "WSL path: $wslPath"
```

```powershell
wsl -d Ubuntu -- bash -c "mkdir -p ~/AGENT_NAME && cp -r '$wslPath'/. ~/AGENT_NAME/ && rm -f ~/AGENT_NAME/SETUP.md ~/AGENT_NAME/README.md ~/AGENT_NAME/CLAUDE.md && echo 'Files copied'"
```

### C4 — Кроки 5–12 з розділу СПІЛЬНІ КРОКИ нижче

Директорія агента: `~/AGENT_NAME` (всередині WSL)
Запуск від: поточного WSL-користувача

Усі команди зі СПІЛЬНИХ КРОКІВ виконуй через:
```powershell
wsl -d Ubuntu -- bash -c "КОМАНДА"
```

Або відкрий WSL-термінал напряму (`wsl -d Ubuntu`) та виконуй команди там — це зручніше для довгих секцій.

**Запуск агента (Крок 10):** `wsl -d Ubuntu -- bash -c "bash ~/AGENT_NAME/start.sh"`

**Перевірка tmux (Кроки 10-11):** `wsl -d Ubuntu -- bash -c "tmux ls"` та `wsl -d Ubuntu -- bash -c "tmux capture-pane -t AGENT_NAME -p | tail -5"`

---

## СПІЛЬНІ КРОКИ (виконуй після A4, B2 або C3)

Нижче AGENT_DIR = `/opt/AGENT_NAME` (VPS) або `~/AGENT_NAME` (локально).

### Крок 5 — Заміни плейсхолдери у всіх файлах

Визнач AGENT_DIR:
- VPS: `AGENT_DIR=/opt/AGENT_NAME`
- Локально: `AGENT_DIR=$HOME/AGENT_NAME`

У файлах три плейсхолдери: `{{AGENT_NAME}}` (slug), `{{AGENT_TIMEZONE}}` (напр. `Europe/Kyiv`) і
`{{AGENT_USER}}` (Linux-юзер, від якого працює агент: `claudebot` на VPS, `$(id -un)` локально).
Шлях `/opt/{{AGENT_NAME}}` стає AGENT_DIR, `/home/claudebot` — `$HOME` юзера.

```bash
cd AGENT_DIR

# Усі текстові файли, де є плейсхолдери (без .git, .venv, node_modules)
FILES=$(grep -rlI -e '{{AGENT_' -e '/home/claudebot' . \
          --exclude-dir=.git --exclude-dir=.venv --exclude-dir=node_modules \
          --exclude=SETUP.md --exclude=README.md --exclude=CLAUDE.md || true)
for f in $FILES; do
  # macOS: sed -i ''    Linux: sed -i
  sed -i'' -e "s|/opt/{{AGENT_NAME}}|AGENT_DIR|g" \
           -e "s|{{AGENT_NAME}}|AGENT_NAME|g" \
           -e "s|{{AGENT_TIMEZONE}}|TIMEZONE|g" \
           -e "s|{{AGENT_USER}}|AGENT_USER|g" \
           -e "s|/home/claudebot|$HOME|g" \
      "$f"
done

# Прибери суфікс .tmpl (файли systemd/*.tmpl НЕ перейменовуй тут — вони ставляться у Кроці 9б)
for f in start.sh.tmpl init.sh.tmpl .claude/CLAUDE.md.tmpl .claude/settings.json.tmpl \
          persona/SOUL.md.tmpl persona/MEMORY.md.tmpl skills/custom/INDEX.md.tmpl; do
  [ -f "$f" ] && mv "$f" "${f%.tmpl}"
done
chmod +x start.sh init.sh
mkdir -p logs

# Контрольна перевірка — не має нічого повернути
grep -rnI "{{AGENT" . --exclude-dir=.git --exclude-dir=.venv --exclude=SETUP.md --exclude=README.md --exclude=CLAUDE.md \
  && echo "⚠ Залишились плейсхолдери!" || echo "✅ Плейсхолдери чисті"
```

Файл `.claude-plugin/marketplace.json` і `skills/instagram/channel/` лишай на місці — вони потрібні,
лише якщо вмикаєш Instagram (див. нижче).

### Крок 5б — Створи `.env`

`AGENT_DIR/.env` — єдине місце для ключів. Повний каталог змінних з коментарями, де взяти кожен ключ, —
у `.env.example`. **Не копіюй `.env.example` як є**: створи `.env` (`chmod 600`) і впиши в нього
**лише змінні, які мають значення** — без коментарів у кінці рядка (systemd `EnvironmentFile` читає
`# …` після значення як частину значення). Мінімум:

```
AGENT_NAME=AGENT_NAME
AGENT_TIMEZONE=TIMEZONE
TZ=TIMEZONE

TELEGRAM_BOT_TOKEN=BOT_TOKEN
TELEGRAM_OWNER_ID=OWNER_ID

CLAUDE_CODE_OAUTH_TOKEN=OAUTH_TOKEN

MEMEPALACE_URL=http://127.0.0.1:7766
MEMPALACE_DB=AGENT_DIR/.claude/channels/telegram/messages.db

GOG_KEYRING_PASSWORD=GENERATED_PASSWORD
```

(`GENERATED_PASSWORD` — випадковий рядок: `openssl rand -hex 16`. Ім'я `MEMEPALACE_URL` з двома «E» —
навмисне, так його читає код.)

Решту ключів додавай, коли вмикаєш відповідний скіл — таблиця «Які ключі для яких скілів» нижче.
Спитай користувача, які скіли йому потрібні; без питання вмикай тільки базові (Telegram, пам'ять).

### Крок 6 — Налаштуй persona

Запиши persona в `AGENT_DIR/persona/SOUL.md` на основі опису від користувача.
Ініціалізуй `AGENT_DIR/persona/MEMORY.md`.

### Крок 7 — Встанови Python venv

```bash
cd AGENT_DIR
python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt
```

`requirements.txt` ставить усе для всіх скілів (Python 3.10+). Якщо якийсь пакет не збирається
і скіл, якому він потрібен, користувачу не потрібен — закоментуй рядок і постав решту.
Для запуску тестів додатково: `.venv/bin/pip install pytest pyyaml`.

### Крок 7б — Встанови gog CLI (лише якщо потрібні Google-скіли: Calendar/Gmail/Docs/Sheets/Drive/Tasks)

```bash
GOG_URL=$(curl -s https://api.github.com/repos/openclaw/gogcli/releases/latest \
  | grep -oE '"browser_download_url": *"[^"]*linux_amd64\.tar\.gz"' \
  | grep -oE 'https[^"]+' | head -1)
[ -n "$GOG_URL" ] || { echo "⚠ Не знайшов реліз gog — встанови вручну з https://github.com/steipete/gogcli/releases"; exit 1; }
curl -fsSL "$GOG_URL" | tar -xz -C /tmp gog
mv /tmp/gog /usr/local/bin/gog && chmod +x /usr/local/bin/gog
gog --version   # потрібна версія 0.31 або новіша (Analytics / Search Console / Ads)
```

> На Mac: `brew install steipete/tap/gogcli`. Локально без root — клади у `~/.local/bin/gog`.
> Облікові дані Google OAuth і вхід — `skills/google_calendar/SETUP.md` (один раз на всі Google-скіли).

### Крок 8 — Налаштуй Claude credentials

```python
import json, os

agent_dir = "AGENT_DIR"  # замінити на реальний шлях
claude_dir = f"{agent_dir}/.claude"
os.makedirs(claude_dir, exist_ok=True)

# Засів ~/.claude.json: онбординг пройдено, тека агента довірена — жодних діалогів першого запуску.
# start.sh викликає цей самий скрипт на кожному старті (ідемпотентно), тож це лише страховка.
import subprocess
subprocess.run(["python3", f"{agent_dir}/scripts/seed_claude_json.py", agent_dir], check=True)

creds = {
    "claudeAiOauth": {
        "accessToken": "OAUTH_TOKEN",
        "refreshToken": "",
        "expiresAt": 9999999999999,
        "scopes": ["user:inference", "user:profile", "user:sessions:claude_code"],
        "subscriptionType": "pro",
        "rateLimitTier": "default_claude_ai"
    }
}
with open(f"{claude_dir}/.credentials.json", "w") as f:
    json.dump(creds, f, indent=2)
os.chmod(f"{claude_dir}/.credentials.json", 0o600)
```

На VPS: `chown -R claudebot:claudebot /opt/AGENT_NAME/.claude*`

### Крок 9 — Встанови та запатчи Telegram plugin

```bash
export HOME=AGENT_DIR
export PATH=$HOME/.bun/bin:~/.bun/bin:$PATH

# Крок 9a: Встановити плагін (--channels лише підключає, але не встановлює)
claude plugin install telegram@claude-plugins-official 2>/dev/null || \
  claude --dangerously-skip-permissions --print "/plugin install telegram@claude-plugins-official" 2>/dev/null || true

# Перевір що встановився
ls $HOME/.claude/plugins/cache/claude-plugins-official/telegram/ 2>/dev/null \
  && echo "✅ Plugin installed" || echo "⚠ Plugin not found — спробуй вручну"

# Крок 9b: Запустити патчер з .env (потрібен TELEGRAM_OWNER_ID для access.json)
set -a && source AGENT_DIR/.env && set +a
python3 AGENT_DIR/patches/telegram_plugin.py

# Перевір що access.json створився
cat $HOME/.claude/channels/telegram/access.json 2>/dev/null | grep dmPolicy \
  && echo "✅ access.json OK" || echo "⚠ access.json не створився"
```

### Крок 9б — Сторожі (systemd, лише VPS / Linux із systemd)

Таймери й сервіси лежать у `AGENT_DIR/systemd/` (назви файлів містять буквальний `{{AGENT_NAME}}`, а
вміст Крок 5 уже підставив). Постав потрібні, замінивши в назві `{{AGENT_NAME}}` на slug:

```bash
cd AGENT_DIR
install_unit() {   # install_unit watchdog.service
  sudo cp "systemd/{{AGENT_NAME}}-$1.tmpl" "/etc/systemd/system/AGENT_NAME-$1"
}
```

| Юніт | Навіщо | Коли ставити |
|---|---|---|
| `watchdog.service` | піднімає tmux-сесію агента, якщо вона впала | **завжди** |
| `mcp-watchdog.service` + `.timer` | перезапуск, якщо тихо помер Telegram-плагін; розкриває модальні вікна в tmux | **завжди** |
| `limit-watcher.service` + `.timer` | пауза, коли підписка впирається в ліміт | рекомендовано |
| `mem-guard.service` + `.timer` | знаходить власний скрипт агента, що з'їв пам'ять (за замовчуванням лише лог: `MEM_GUARD=dry`; `kill` — у `.env`) | рекомендовано |
| `claude.service` | автозапуск агента при завантаженні сервера | за бажанням |
| `mempalace.service` | MemPalace окремим юнітом (`start.sh` і так його піднімає) | не потрібно |
| `guard.service` | абсолютний guard (дрімає без `guard/guard.env`) | не потрібно |
| `vikunja-reminder.*`, `proactive-pulse.*`, `followup.*`, `worker@.service` | скіли vikunja / proactive / followup / worker | разом зі скілом |
| `ledger-sync.*` | синхронізація банків у ledger | якщо підключені банки |
| `whoop-refresh.*` | оновлення токена WHOOP | якщо підключений WHOOP |
| `nutrition-tick.*` | розклад скіла nutrition | якщо вмикаєш nutrition |

Базовий набір:
```bash
for u in watchdog.service mcp-watchdog.service mcp-watchdog.timer limit-watcher.service limit-watcher.timer \
         mem-guard.service mem-guard.timer; do install_unit "$u"; done
sudo systemctl daemon-reload
sudo systemctl enable --now AGENT_NAME-watchdog.service AGENT_NAME-mcp-watchdog.timer \
     AGENT_NAME-limit-watcher.timer AGENT_NAME-mem-guard.timer
```

`init.sh` (запусти його один раз замість «Кроку 10», якщо сервер із systemd) робить те саме: авторизує
Claude, стартує сесію, приймає перші модальні вікна й вмикає ці чотири сторожі.

На Mac і в WSL без systemd цей крок пропусти: `start.sh` сам тримає цикл самовідновлення всередині tmux.

### Крок 9в — Опційні модулі

Вмикай лише те, що просить користувач.

- **Vikunja (список задач і нагадування):** `VIKUNJA_ENABLED=true` у `.env`. `start.sh` сам завантажить
  Vikunja з GitHub releases у `AGENT_DIR/bin`, запустить його лише на `127.0.0.1` і виконає
  `skills/vikunja/setup_vikunja.py` (створить користувача й токен у `.env`). MCP-сервер:
  `npm i -g @aimbitgmbh/vikunja-mcp`. Нагадування доставляє таймер `vikunja-reminder` (Крок 9б).
- **Instagram (DM і коментарі):** `INSTAGRAM_ENABLED=true`. `start.sh` сам додасть локальний маркетплейс
  `.claude-plugin/marketplace.json` і плагін `instagram-dm@local` (потрібен `bun`). Потрібні власний
  Meta-застосунок і ендпоінт подій `INSTAGRAM_EVENTS_URL` — див. `skills/instagram/channel/README.md`.
  Без ендпоінта працюють лише інструменти й Facebook-полінг.
- **Картинки через підписку ChatGPT (`codex_image`, необов'язково):** `npm i -g @openai/codex`, потім
  `codex login` від користувача агента (на VPS без браузера — `codex login --device-auth`). Ключ не потрібен.
  Без цього картинки малює `nanobanana` (потрібен `GEMINI_API_KEY` або `OPENAI_API_KEY`). Обирай одне.
- **Паролі (Bitwarden):** `npm i -g @bitwarden/cli`, ключі `BW_*`.
- **Браузер агента:** `npm i -g agent-browser` (скіл `agent_browser`; Chromium ~400 МБ у HOME агента).
- **Схеми-анімації (`stick_scene`):** `bash skills/stick_scene/install_runtime.sh`.
- **Фінанси:** банки пишуть у `ledger`; `ledger-sync.timer` (Крок 9б) підтягує виписки. Лише читання:
  скіли банків не вміють переказувати гроші; виняток — `stripe` (`refund`/`cancel` лише з `--yes`),
  `nova_poshta` і `wise` (запис лише з `--confirm`).
- **Проактивність:** `PROACTIVE_PROFILE=off` за замовчуванням — агент першим не пише. `daily` вмикає
  таймер `proactive-pulse` (Крок 9б) і денний контакт.

### Які ключі для яких скілів

Скіл без ключа просто не працює і нічого не ламає. Повний перелік змінних і де взяти кожен ключ —
у `.env.example`. Коротко:

| Скіл | Що потрібно |
|---|---|
| Telegram, пам'ять (`read_messages`, `mempalace_query`, `tg_file_*`) | лише `TELEGRAM_BOT_TOKEN`, `TELEGRAM_OWNER_ID` |
| `google_*`, `ga4`, `gmail_purge`, `outreach`, `fin_reports` (Sheets) | `gog` + OAuth-клієнт Google (`skills/google_calendar/SETUP.md`), `GOG_KEYRING_PASSWORD` |
| `google_ads` | Google Ads developer token (`GOOGLE_ADS_*`) |
| `tg_voice_input`, `reel` | `GROQ_API_KEY` |
| `tg_voice_output`, `reel`, `podcast` | `ELEVENLABS_API_KEY`, `ELEVENLABS_VOICE_ID` |
| `phone_call` | `VAPI_API_KEY` та номер Vapi |
| `nanobanana` | `GEMINI_API_KEY` |
| `codex_image` | підписка ChatGPT: `codex login` (без ключа; альтернатива `nanobanana`) |
| `deep_web_search` | `PERPLEXITY_API_KEY` |
| `tg_big_file` | `TELETHON_API_ID`, `TELETHON_API_HASH` (my.telegram.org) + сесія користувача |
| `notion`, `miro`, `ticktick`, `linkedin`, `bitrix_tasks`, `fathom`, `zoom` | власні токени сервісів |
| `instagram` (+facebook, threads, tiktok) | `META_*`, `INSTAGRAM_*`, `FACEBOOK_*`, `THREADS_*`, `TIKTOK_*` |
| `meta_ads`, `readai`, `sembly`, `silpo` | вхід через `claude mcp login` / OAuth користувача, без ключів у `.env` |
| `monobank`, `privatbank`, `binance`, `wise`, `finmap`, `stripe`, `nova_poshta` | `MONOBANK_TOKEN`, `PRIVATBANK_ID`+`PRIVATBANK_TOKEN`, `BINANCE_API_KEY`+`BINANCE_API_SECRET`, `WISE_API_TOKEN`, `FINMAP_API_KEY`, `STRIPE_API_KEY`, `NOVA_POSHTA_API_KEY` |
| `whoop`, `garmin`, `google_fit`, `user_health` | WHOOP-застосунок / пароль Garmin (разово) / Google OAuth; `user_health` без ключів |
| `vikunja`, `scheduled`, `worker`, `fin_tax` | `VIKUNJA_*` |
| `passwords` | `BW_CLIENTID`, `BW_CLIENTSECRET`, `BW_PASSWORD` |

**OAuth без браузера на сервері.** У `skills/index_skills.yaml` для Google/YouTube/Google Fit/TickTick/TikTok
стоїть плейсхолдер `<OAUTH_REDIRECT_HOST>` — це хост ТВОЄЇ сторінки-колбеку, яка показує одноразовий код
(тоді користувач копіює його в чат). Підстав свій хост у індексі (і в OAuth-клієнті) або користуйся
`gog auth add …` без `--redirect-host` на машині з браузером. Ніякого спільного хосту в архіві немає.

### Як вимкнути або прибрати скіл

1. Не вписуй його ключі в `.env` — скіл лишиться «без ключа» й нічого не робитиме.
2. Щоб прибрати зовсім: видали `AGENT_DIR/skills/<ім'я>/` і його блок у `skills/index_skills.yaml`
   (це каталог, який агент читає, щоб вибирати скіл). Далі:
   `python3 scripts/skills_index_brief.py` — перегенерує короткий індекс `skills/index_skills.brief.yaml`.
3. Якщо скіл має systemd-юніти — `sudo systemctl disable --now AGENT_NAME-<юніт>` і видали файл
   з `/etc/systemd/system/`.

### Крок 10 — Запусти агента

**VPS (з systemd):** `sudo -u claudebot bash /opt/AGENT_NAME/init.sh` (перший запуск; далі агента піднімає watchdog)
**VPS (без systemd) / локально:** `bash AGENT_DIR/start.sh`

Зачекай 15 секунд і перевір, що сесія є:
```bash
tmux ls
```

**Це робиш ти (Claude Code), не людина.** Діалоги першого запуску закриті заздалегідь (засів
`.claude.json` + `skipDangerousModePermissionPrompt` у settings.json) і ще раз підстраховані watcher'ом
у `start.sh`. Усе одно сам перевір панель і, якщо щось висить, сам натисни клавіші:

```bash
tmux capture-pane -t AGENT_NAME -p | grep -v '^\s*$' | tail -30
```

| Що на панелі | Що натиснути |
|---|---|
| `trust this folder` | `tmux send-keys -t AGENT_NAME Enter` |
| `Yes, I accept` (bypass permissions) | `tmux send-keys -t AGENT_NAME Down` потім `Enter` |
| `looks best with your terminal` / `Dark mode` / `choose a theme` | `Enter` |
| `Select any you wish to enable` / `new MCP server` | `Enter` |
| `Use this and all future MCP servers` | `1` потім `Enter` |
| `using this for local development` / `Loading development channels` | `Enter` |
| `Mouse support` | `2` потім `Enter` |
| `Resume from summary` / `Resuming the full session` | `Down`, `Down`, `Enter` |
| `Reconnect` / `✘ failed` у списку MCP | `1` потім `Enter` |
| `Select login method` / `Not logged in` | токен не підхопився: перевір `CLAUDE_CODE_OAUTH_TOKEN` у `.env`, перезапусти `start.sh` |

Повторюй «знімок панелі → клавіші», доки не з'явиться готовий промпт Claude Code: порожнє поле `❯` і
знизу `bypass permissions on`. Ліміт — 3 хвилини; якщо за цей час готового промпту нема, покажи
користувачеві останні 30 рядків панелі й `AGENT_DIR/logs/prompt_watcher.log`. Людину просити зайти
в tmux не треба.

### Крок 11 — Верифікація

```bash
tmux capture-pane -t AGENT_NAME -p 2>/dev/null | tail -5
cat AGENT_DIR/.claude/channels/telegram/access.json | grep -E 'dmPolicy|allowFrom'
```

Якщо Claude запустився — повідом користувача:
> ✅ Агент **AGENT_NAME** запущено.
> Напиши будь-яке повідомлення боту в Telegram — він має відповісти протягом 30 секунд.
> (Довідково, якщо схочеш подивитись на сесію: `tmux attach -t AGENT_NAME`, вийти — `Ctrl+B`, `D`. Нічого підтверджувати там не треба.)

### Крок 12 — Тести (необов'язково, але корисно)

```bash
cd AGENT_DIR
.venv/bin/pip install -q pytest pyyaml
.venv/bin/python -m pytest hooks scripts patches skills test_mempalace_server.py -q
```

Тести працюють офлайн. Частину пропускає відсутність `bun`/`node`.

---

## Примітки

- **MemPalace** — локальна семантична пам'ять, стартує автоматично, слухає лише `127.0.0.1`, зовнішніх API не потребує.
- **Google-скіли** — потребують OAuth-додатку. Інструкція: `skills/google_calendar/SETUP.md`.
- **Голос** — `GROQ_API_KEY` (розпізнавання), `ELEVENLABS_API_KEY` + `ELEVENLABS_VOICE_ID` (синтез) у `.env`.
- **Дзвінки** — акаунт на vapi.ai, `VAPI_API_KEY` у `.env`.
- **Оновлення Telegram-плагіна** стирає патч — після оновлення плагіна запусти `python3 AGENT_DIR/patches/telegram_plugin.py`
  (`start.sh` робить це на кожному старті).
- **Не заливай `.env` у git** — `.gitignore` це вже ловить; токен, який потрапив у репозиторій, вважай витеклим.
