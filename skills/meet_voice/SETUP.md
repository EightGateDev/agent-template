# meet_voice — підключення

Перевірка стану в будь-який момент:

```bash
python skills/meet_voice/status.py
```

Останній рядок `STATE=` каже, що саме робити. `READY` — можна заходити в мітинги.

## Що має бути на місці

| Що | Звідки | Де взяти |
|---|---|---|
| ключ AgentCall | `.agentcall/config.json` або `AGENTCALL_API_KEY` у `.env` | свій акаунт на agentcall.dev, див. нижче |
| `ELEVENLABS_API_KEY` | `.env` | elevenlabs.io -> Profile -> API Keys |
| `MEET_VOICE_VOICE_ID` | `.env` | голос саме для Meet; якщо порожній — береться `ELEVENLABS_VOICE_ID` |
| `GROQ_API_KEY` | `.env` | console.groq.com -> API Keys |
| пакет `websockets` | venv агента | `pip install websockets` |
| `ffmpeg` | система | `apt install ffmpeg`; потрібен лише як запасний шлях озвучки |

Необовʼязково: `MEET_VOICE_LLM` — модель Groq для реплік у розмові (типово `openai/gpt-oss-120b`),
`ELEVENLABS_BASE_URL` / `GROQ_BASE_URL` / `AGENTCALL_API_URL` — лише якщо потрібен інший ендпойнт.

## Ключ AgentCall

Безкоштовний/базовий тариф вендора дає **один паралельний дзвінок на акаунт**. Другий одночасний захід
отримає `429 concurrent call limit reached` — це зайнятий слот, а не бан (див. SKILL.md, `--cleanup`).

```bash
curl -X POST https://api.agentcall.dev/v1/auth/register \
  -H "Content-Type: application/json" \
  -d '{"email": "you@example.com", "password": "<пароль>"}'

curl -X POST https://api.agentcall.dev/v1/auth/login \
  -H "Content-Type: application/json" \
  -d '{"email": "you@example.com", "password": "<пароль>"}'
# -> {"token": "<jwt>"}

curl -X POST https://api.agentcall.dev/v1/auth/api-keys \
  -H "Authorization: Bearer <jwt>" -H "Content-Type: application/json" \
  -d '{"name": "my-agent"}'
# -> {"key": "<api-key>"}   показується ОДИН раз
```

Ключ покласти в `$AGENT_DIR/.agentcall/config.json`:

```json
{"api_key": "<api-key>"}
```

Умови тарифу (безкоштовні години, доплата) дивись на сайті вендора: коли години скінчаться, бот
перестане заходити в кімнату.

## Голос

Голос задає і тембр, і мову: модель `eleven_v4_turbo` багатомовна, тож українська
вмикається саме голосом, а не окремим прапорцем.

Для Meet став **`MEET_VOICE_VOICE_ID`**, а не `ELEVENLABS_VOICE_ID`: другий керує голосовими
в Telegram, і перезапис змінив би голос у переписці. Meet бере `ELEVENLABS_VOICE_ID` лише як
запасний, коли свого не задано.

Список голосів акаунта:

```bash
curl -s --compressed -H "xi-api-key: $ELEVENLABS_API_KEY" \
  "https://api.elevenlabs.io/v1/voices" | grep -o '"voice_id":"[^"]*","name":"[^"]*"'
```

Для іншої мови в конкретній розмові голос передається прапорцем `--el-voice`,
`.env` чіпати не треба.

## Скільки це коштує

Орієнтовно **$1.3–2.1 за годину розмови**: бот ~$0.35/год і розпізнавання ~$0.12/год вендору,
озвучка ~$0.8–1.55/год в ElevenLabs, модель реплік ~$0.04/год. Година розмови — це ~350 реплік,
тож стеж за кредитами ElevenLabs: `status.py` показує залишок (`ELEVENLABS_CREDITS_LEFT`).

## Чого цей скіл НЕ робить

Розмову в мітингу веде окремий фоновий процес зі швидкою моделлю, а **не сесія
агента**. Він знає тільки те, що агент передав у `--context`, і останні репліки
самого дзвінка — ні памʼяті агента, ні його інструментів там немає. Агент
дізнається про розмову після дзвінка, коли перечитає транскрипт. Це свідоме
рішення: хід агента триває секунди, а розмовний бюджет — менше секунди.
