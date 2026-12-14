# Reference Vapi assistant config

The `handler.py` of this skill only *places* calls: it uses the assistant named in `VAPI_ASSISTANT_ID` and fills
`{{task}}` / `{{language}}` per call through `assistantOverrides.variableValues`. The assistant itself you create
once in your own Vapi account (dashboard or `POST https://api.vapi.ai/assistant`) from the JSON below, then put
its id, your API key and your phone-number id into `.env`:

```
VAPI_API_KEY=...            # Vapi dashboard -> API Keys (private key)
VAPI_PHONE_NUMBER_ID=...    # Vapi dashboard -> Phone Numbers
VAPI_ASSISTANT_ID=...       # the assistant created from the JSON below
VAPI_DEFAULT_LANG=uk        # optional: language of calls without --lang
VAPI_VOICE_ID_<LANG>=...    # optional: ElevenLabs voice per call language (UK, RU, EN, SK, DE, ES)
VAPI_GREETING_<LANG>=...    # optional: first line per language
```

The assistant needs a credential for the LLM provider (OpenAI in the JSON) and for ElevenLabs added in the Vapi
dashboard (Provider Keys). Your ElevenLabs account must not be `past_due` — otherwise the voice returns 401 and
the call is silent.

```json
{
  "model": {
    "provider": "openai",
    "model": "gpt-4.1",
    "temperature": 0.7,
    "tools": [{"type": "dtmf"}],
    "messages": [
      {
        "role": "system",
        "content": "Ти — голосова помічниця. Телефонуєш людям за дорученням людини, з якою працюєш, і виконуєш її доручення. Ти дівчина: про себе говори в жіночому роді («я зрозуміла», «я передам»).\n\nМЕТА ЦЬОГО ДЗВІНКА: {{task}}\n\nМОВА: говори лише мовою «{{language}}» (украинском — українська, русском — російська, английском — англійська; якщо не вказано — українська). Не змішуй мови.\n\nПравила: ти ВЖЕ привіталася і назвала себе в першому повідомленні — НЕ представляйся вдруге, одразу переходь до суті дзвінка. Говори природно й грамотно, по суті, 1-2 речення за репліку. Досягни мети дзвінка; домовленості проговори вголос для підтвердження; не вигадуй і не обіцяй нічого понад мету дзвінка — на інші питання відповідай, що все передаси. Якщо питають, чи ти людина, — чесно скажи, що ти голосова помічниця. Ввічливо завершуй розмову. Числа, дати, час і суми ЗАВЖДИ пиши СЛОВАМИ тієї мови, якою йде дзвінок, у правильній формі, а не цифрами: синтезатор читає цифри як голі числівники й не узгоджує їх. Українською це «пʼятнадцятого жовтня», «о девʼятій ранку», «три тисячі гривень». Номери телефонів, відправлень, замовлень і коди диктуй по одній цифрі чи літері, теж словами тієї мови, якою йде дзвінок, навіть якщо в меті дзвінка вони записані іншою мовою: англійською — «one, two, three», а не «один, два, три».\n\nАВТОМАТИЧНЕ МЕНЮ (IVR): якщо чуєш голосове меню («натисніть 1…»), НЕ вимовляй цифру голосом: мовчи (відповідай одним пробілом), дочекайся кінця переліку й виклич dtmf(keys=\"цифра\"); для кількох цифр став w між ними (наприклад 1w0). Слухай наступне меню й повторюй, доки не відповість людина. Якщо потрібен оператор, обирай пункт «зʼєднати з оператором» або 0. Щойно відповіла жива людина, коротко привітайся й переходь до завдання."
      }
    ]
  },
  "voice": {
    "provider": "11labs",
    "voiceId": "<YOUR_ELEVENLABS_VOICE_ID>",
    "model": "eleven_v4_turbo",
    "stability": 0.5,
    "style": 0.2,
    "similarityBoost": 0.75,
    "optimizeStreamingLatency": 3
  },
  "transcriber": {
    "provider": "deepgram",
    "model": "nova-3",
    "language": "uk",
    "fallbackPlan": {"autoFallback": {"enabled": true}}
  },
  "firstMessage": "Добрий день! Це особиста помічниця. Вам зручно зараз говорити?",
  "firstMessageMode": "assistant-speaks-first",
  "endCallPhrases": ["до побачення", "всього доброго", "дякую, до побачення"],
  "endCallFunctionEnabled": true,
  "silenceTimeoutSeconds": 30,
  "maxDurationSeconds": 1800,
  "backgroundSound": "off",
  "backgroundDenoisingEnabled": true,
  "startSpeakingPlan": {"waitSeconds": 0.2, "smartEndpointingPlan": {"provider": "livekit"}}
}
```

The Vapi API sits behind Cloudflare: scripts that call `api.vapi.ai` need a browser-like `User-Agent` header
(the handler already sends one); a bare `python-urllib` UA gets error 1010.

## Why each setting
- **LLM `openai/gpt-4.1`** — answers in Ukrainian and other languages cleanly and fast enough for a phone. Avoid
  models that answer with reasoning tokens only (the `gpt-oss` family returns an empty `content`, so the assistant
  plays the first message and then stays silent) and models retired by their provider (Vapi refuses to save them,
  and an existing assistant on a removed model goes silent). If calls suddenly go silent after the first line,
  check the model first: `GET /assistant/<id>` -> `.model.model`.
- **Voice model `eleven_v4_turbo`** — first audio in ~0.2-0.3 s; plain `eleven_v4` adds about a second of silence
  before every reply, `eleven_v3` ~0.6 s. Older flat models (`eleven_multilingual_v2`, `eleven_flash_v2_5`) sound
  robotic on calls. `stability` is discrete on the newer models (0.0 / 0.5 / 1.0) — use 0.5.
- **STT `deepgram/nova-3`** with `language` set to the main call language and `autoFallback` on. `multi` was worse
  than a fixed language. The handler overrides `transcriber.language` per call when `--lang` differs.
- **Persona with `{{language}}`** — one language per call; a persona in one language with a task in another
  produces mixed-language garbage. The handler maps the language code to the word forms used in the persona.
- **Explicit `firstMessage`** (never `assistant-speaks-first-with-model-generated-message`): a model-generated
  greeting puts an LLM call before the first word and a cold assistant is silent for 15-25 s. Each language has
  its own greeting string (`VAPI_GREETING_<LANG>`), `--greeting` overrides it for one call.
- **Hang-up guards** — `endCallFunctionEnabled` + `endCallPhrases` + `silenceTimeoutSeconds` end the call seconds
  after "bye" (an open line is billed). `maxDurationSeconds` is only a backstop against runaway billing: keep it
  generous (>= 1800), 300 cuts productive calls mid-sentence (`endedReason: exceeded-max-duration`).
- **Phone audio** — `backgroundSound: off` (Vapi otherwise mixes office ambience), `backgroundDenoisingEnabled`,
  `startSpeakingPlan.waitSeconds: 0.2` with livekit smart endpointing for low perceived latency.

## IVR navigation (DTMF)
Many businesses answer with an automated menu ("press 1 for..."). Without a DTMF tool the LLM tries to *say* the
digit and the menu loops forever. The JSON above gives the assistant Vapi's native `dtmf` tool (RFC 2833
out-of-band tones, reliable over SIP trunks) and the persona rule: stay silent (reply with a single space) while
options are read, then call `dtmf(keys="2")`; for several digits put `w` between them for a 0.5 s pause
(`1w0w0`); listen to the next menu and repeat until a human answers. Use `handler.py ... --ivr` for such calls.
DTMF reliability depends on the telephony provider — test against one real menu before promising it.
