# phone_call — outbound AI phone calls (multilingual)

Place a real phone call where your voice assistant talks to a person on the owner's behalf,
holds a full conversation, and reports back what was agreed.

## Перш ніж сказати «можу подзвонити» — `check`
```
python skills/phone_call/handler.py check   # ✅ підключено / ⛔ не підключено; нікуди не дзвонить
```
Скіл у списку ще не означає, що дзвінки працюють: потрібні `VAPI_API_KEY`, `VAPI_PHONE_NUMBER_ID` і
`VAPI_ASSISTANT_ID` у `.env` (див. SETUP.md і REFERENCE_ASSISTANT.md). ⛔ → не обіцяй дзвінків, дай номер, щоб
власник подзвонив сам, і скажи йому, чого бракує. ✅ показує й мови: не називай інших.

## 0. «Хто дзвонив? Ти дзвонила?» → СПЕРШУ `history`, потім відповідь
```
python skills/phone_call/handler.py history          # останні 10 дзвінків номера, нові зверху
python skills/phone_call/handler.py history 30       # більше
python skills/phone_call/handler.py history --full   # з довшим уривком розмови
```
Номер і асистент — твої, і дзвінки на ньому бувають **не лише ті, що запустила ця сесія**: їх міг зробити
власник напряму через Vapi, і є вхідні. У твоїй памʼяті й логах їх немає,
у `history` — є: коли, вхідний/вихідний, скільки тривав, чим закінчився, підсумок або початок розмови.
- Власник питає про дзвінок («ти вже дзвониш», «що там з дзвінком», «хто мені дзвонив») → **першою дією `history`**,
  потім відповідь за списком. Не кажи «я нікому не дзвонила» / «не знаю про такий дзвінок», поки не виконала його:
  дзвінок могли зробити з твого номера, не запускаючи цю сесію.
- Дзвінок, якого ти не запускала, але він у списку, — це дзвінок твого номера. Скажи, що бачиш його, коли й чим
  закінчився, і що запускала не ти (хто саме — невідомо, не вгадуй). Деталі — `status <id>`, запис — `recording <id>`.
- `History error … 403` — для цього номера історію ще не підключено: скажи власнику чесно, що перевірити не можеш,
  і підкажи, що перевірити в акаунті Vapi — не відповідай «дзвінків не було».

## 1. Pick the language FIRST
If you are **not 100% sure** which language the person speaks, **ask the owner before dialling**
(in the owner's language) — e.g. «Якою мовою дзвонити — українською, російською чи
англійською?». Do not guess. Once the language is clear, place the call with it; the assistant
speaks that language.

Supported: `uk` · `ru` · `en` · `sk` · `de` · `es`. Without `--lang` the call goes in your default call
language (`VAPI_DEFAULT_LANG`). Any other language is refused — tell the owner, do not improvise. Only the language (and, where configured, the
voice) switches per call — the same brain (LLM) and the same speech model are used everywhere.

## 2. Place the call
```
python skills/phone_call/handler.py <phone_number> "<task>" --lang uk|ru|en [--greeting "<first line>"] [--wait]
```
- `<phone_number>` — international form, e.g. `+380...`, `+971...`.
- `<task>` — the goal, in the call language or plainly described; the assistant pursues it and
  conducts a real dialogue (it greets as the owner's personal assistant, asks if convenient,
  and does not hang up first).
- `--lang` optional; without it — your default call language.

## 2a. Hotline with a voice menu («натисніть 1…») → `--ivr`
Calling a company hotline (post office, bank, telecom operator…) where a robot answers
first? Add `--ivr`:
```
python skills/phone_call/handler.py +380XXXXXXXXX "<task: e.g. з'єднатися з оператором і …>" --lang uk --ivr
```
- The assistant does not greet the robot; it stays silent, presses menu digits (dtmf) towards
  the goal — for a live person the operator item or `0` — and speaks only when a human answers.
- The tool line «☎ Режим голосового меню: …» says whether the digit tool was on the call.
- `status` shows «Натиснуто цифри: …» or «Цифр не натискав». Tell the owner what was actually
  pressed. If no digits were pressed or the menu ignored them, give the owner the number to dial
  themselves and the call_id — do not retry the same call in a loop.
- Without `--ivr` the assistant greets first, which is right for people and wrong for robots.

## 2b. Calling an organisation (hotel, restaurant, shop, office) → `--wait` + `--greeting`
A person at a reception picks up with their own line («Hotel reception, how can I help?»). Without flags the
assistant speaks first with the fixed «Добрий день! Це особистий асистент. Вам зручно зараз говорити?» —
over their greeting, without saying who calls or why. Calls to a reception desk die on it: the
receptionist hangs up before a single question.
```
python skills/phone_call/handler.py +380XXXXXXXXX "<task>" --lang uk --wait \
  --greeting "Добрий вечір! Це Марко, асистент компанії Your Company. Хочу дізнатися про вільні номери на шістнадцяте грудня."
```
- `--greeting "<line>"` — the exact first line (≤ 300 chars, words in the call language, numbers in words):
  who calls (whose assistant / which company) and the purpose, in one or two sentences. No «чи зручно
  говорити» — a work phone is answered exactly for this.
- `--wait` — the other side speaks first; the assistant answers after them with that line and goes
  straight to the first question.
- «Перший рядок: …» written INSIDE the task is never said first — the opening line is only `--greeting`.
- The tool output names the line that went out (`☎ Перший рядок: …`) — check it is the one you meant.
- A private person (owner's acquaintance) — plain call, `--greeting` optional. A voice menu — `--ivr`.
- Hung up within seconds again → `recording <id>`: if the assistant never got to the question, change
  the line, not the number; do not redial the same line more than twice.

## 3. The call is ASYNC (1–3 min) — always follow up
Set a Vikunja reminder ~2 min, then:
```
python skills/phone_call/handler.py status <call_id>
```
Report the **real** outcome to the owner (answered? duration? what was agreed). If it is still
running, wait and check again. Never say just «подзвонив» without the result.

## 3a. The owner wants the recording → `recording`
Every connected call is recorded. The owner gets the AUDIO FILE, never a link:
```
python skills/phone_call/handler.py recording <call_id>
```
It saves `files/call_recordings/dzvinok_<date>_<last4>_<id>.mp3` (+ the full transcript `.txt` — `status`
cuts the transcript at 2000 chars) and prints the path. Send it with `reply` + `files: ["<path>"]` to the
owner who asked. The `recordingUrl` from Vapi never opens — do not forward it and do not file it as a bug.
No recording = the call did not connect; say so. Only your own calls are given out.

> Assistant config (voice `eleven_v4_turbo`, STT, persona, per-language voiceIds) =
> `REFERENCE_ASSISTANT.md` in this folder.

## 4. The number you call from
Check whose number it is (`VAPI_PHONE_NUMBER_ID` in your Vapi account). If it is not the owner's own phone:
- Never tell the person on the line (or the owner) that it is the owner's number, and never
  dictate it as a contact.
- Never promise a callback to it. If the person wants to reach the owner back, take their
  number and times, and pass them to the owner — that is the whole point of the follow-up
  report in §3.
- If someone asks who is calling, you are the owner's assistant calling on their behalf; say
  that plainly instead of improvising about the number.
