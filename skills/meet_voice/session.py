#!/usr/bin/env python3
"""Автономна голосова сесія в Google Meet через AgentCall.

Навіщо окремий демон, а не vendor/scripts/join.py:
  join.py лише створює дзвінок і виходить — ніхто не тримає WebSocket,
  тому бот заходить і МОВЧИТЬ (у collaborative режимі GetSun говорить
  тільки коли агент дав контекст і/або попросив сказати першим).
  Плюс join.py не прибирає за собою: тариф дозволяє 1 паралельний
  дзвінок, і забутий дзвінок у waiting room блокує все наступне 429-ю.

Цей скрипт:
  1) звільняє слот (DELETE усіх зареєстрованих дзвінків),
  2) створює дзвінок з таймаутами, щоб слот не міг зависнути,
  3) на call.bot_ready одразу шле voice.context_update + привітання,
  4) тримає сесію, пише транскрипт у файл,
  5) НА БУДЬ-ЯКОМУ виході віддає слот назад.
"""

import argparse
import asyncio
import base64
import json
import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request

API = os.environ.get("AGENTCALL_API_URL", "https://api.agentcall.dev")
KEY = os.environ.get("AGENTCALL_API_KEY", "")

# --- власний голосовий тракт -------------------------------------------
# Вендорський голос — 10 англійських голосів без клонування, тож для української
# і власного голосу говоримо самі: ElevenLabs eleven_v4_turbo з вашим ключем,
# а звук вкидаємо в кімнату сирим PCM через audio.inject.
EL_BASE = os.environ.get("ELEVENLABS_BASE_URL", "https://api.elevenlabs.io").rstrip("/")
EL_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
GROQ_BASE = os.environ.get("GROQ_BASE_URL", "https://api.groq.com").rstrip("/")
GROQ_KEY = os.environ.get("GROQ_API_KEY", "")

# Формат каналу заданий вендором: 16 кГц, 16 біт, моно.
PCM_RATE = 16000
PCM_BYTES_PER_SEC = PCM_RATE * 2

# Cloudflare у Groq відбиває стандартний "Python-urllib/3.x" сторінкою 403 Access denied
# (така сама пастка, що з Vapi). Тож підписуємось браузером.
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36")

# Дописується до контексту в голосовому режимі. Розпізнавання мови часто чує не те
# ("I said can you help me improve my English?" після того, як бот відповів на
# спотворену фразу) — модель має перепитати, а не вигадувати, що людина сказала.
SPEECH_RULES = """

You are speaking out loud in a live call, and you receive SPEECH-TO-TEXT output.
- The text may be garbled or mis-heard. If a line does not make sense, ask a short
  clarifying question instead of guessing or "correcting" what the person said.
- Never invent a correction for a phrase you are not sure about.
- One turn may contain several sentences. Answer all of it ONCE, briefly.
- Keep replies to one or two short sentences: long answers get interrupted.
- Reply with plain spoken words only: no markdown, no lists, no emoji.
"""


def _log(msg):
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


def api(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={"Authorization": f"Bearer {KEY}", "Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            raw = r.read().decode().strip()
            if raw[:1] in "{[":
                return r.status, json.loads(raw)
            return r.status, raw
    except urllib.error.HTTPError as e:
        raw = e.read().decode().strip()
        try:
            return e.code, json.loads(raw)
        except Exception:
            return e.code, raw
    except Exception as e:  # мережа лягла — хай викликач вирішує
        return 0, str(e)


def release_slot():
    """Звільнити єдиний паралельний слот: завершити всі відомі дзвінки."""
    st, calls = api("GET", "/v1/calls")
    freed = []
    if st == 200 and isinstance(calls, list):
        for c in calls:
            cid = c.get("call_id")
            if not cid:
                continue
            api("DELETE", f"/v1/calls/{cid}")
            freed.append(f"{cid} ({c.get('status')})")
    return freed


def tts_pcm(text, args):
    """Озвучити текст власним голосом агента і повернути сирий PCM 16 кГц моно.

    Модель і параметри: ElevenLabs v4, у живій розмові — eleven_v4_turbo (перший звук ~0.2 с проти ~1 с у eleven_v4);
    stability 0.5, style 0.2, similarity_boost 0.75.
    Мова змінюється ВИКЛЮЧНО голосом (voiceId), не моделлю.
    """
    url = f"{EL_BASE}/v1/text-to-speech/{args.el_voice}?output_format=pcm_16000"
    body = {
        "text": text,
        "model_id": args.el_model,
        "voice_settings": {"stability": 0.5, "style": 0.2, "similarity_boost": 0.75},
    }
    req = urllib.request.Request(
        url, data=json.dumps(body).encode(), method="POST",
        headers={"xi-api-key": EL_KEY, "Content-Type": "application/json", "User-Agent": UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()
    except urllib.error.HTTPError as e:
        detail = e.read()[:300].decode(errors="ignore")
        _log(f"TTS pcm_16000 не вийшов ({e.code} {detail}) — пробую mp3 + ffmpeg")

    # Запасний шлях: pcm_* доступний не на всіх тарифах ElevenLabs, mp3 — завжди.
    req = urllib.request.Request(
        f"{EL_BASE}/v1/text-to-speech/{args.el_voice}?output_format=mp3_44100_128",
        data=json.dumps(body).encode(), method="POST",
        headers={"xi-api-key": EL_KEY, "Content-Type": "application/json", "User-Agent": UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            mp3 = r.read()
    except Exception as e:
        _log(f"TTS FAILED: {e}")
        return b""
    try:
        p = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-f", "s16le", "-acodec", "pcm_s16le", "-ar", str(PCM_RATE), "-ac", "1", "pipe:1"],
            input=mp3, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60,
        )
        return p.stdout
    except Exception as e:
        _log(f"ffmpeg FAILED: {e}")
        return b""


def llm_reply(system, history):
    """Швидка репліка для голосового контуру.

    Через головний цикл агента це пускати не можна: його хід триває секунди,
    а розмова живе на сотнях мілісекунд. Тому окрема швидка модель, а знання
    агента приходять у system-промпті.
    """
    body = {
        "model": os.environ.get("MEET_VOICE_LLM", "openai/gpt-oss-120b"),
        "messages": [{"role": "system", "content": system}] + history[-12:],
        "max_tokens": 160,
        "temperature": 0.7,
    }
    req = urllib.request.Request(
        f"{GROQ_BASE}/openai/v1/chat/completions",
        data=json.dumps(body).encode(), method="POST",
        headers={"Authorization": f"Bearer {GROQ_KEY}", "Content-Type": "application/json", "User-Agent": UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read().decode())
        return (data["choices"][0]["message"]["content"] or "").strip()
    except Exception as e:
        _log(f"LLM FAILED: {e}")
        return ""


def create_call(args):
    body = {
        "meet_url": args.url,
        "bot_name": args.bot_name,
        "mode": "audio",
        "voice_strategy": "direct" if args.own_voice else "collaborative",
        "transcription": True,
        # Слот не має права зависнути: бот сам помирає, якщо його не впустили,
        # якщо лишився сам або якщо всі мовчать.
        "alone_timeout": args.alone_timeout * 1000,
        "silence_timeout": args.silence_timeout * 1000,
        "max_duration": args.max_duration * 1000,
    }
    if args.own_voice:
        # У direct говоримо ми самі через audio.inject — вендорський голосовий
        # шар тут не бере участі взагалі.
        return api("POST", "/v1/calls", body)
    body["collaborative"] = {
            # GetSun сам реагує ТІЛЬКИ коли чує bot_name або тригер-слово.
            # Для розмови один-на-один цього мало, тому тригери — лише страховка,
            # а основний механізм — trigger.speak на кожну репліку (див. нижче).
            "trigger_words": [w.strip() for w in args.trigger_words.split(",") if w.strip()],
            "barge_in_prevention": True,
            "interruption_use_full_text": True,
            "context": args.context,
            # Без явного голосу голосовий шар не має чим говорити.
            "voice": args.voice,
    }
    return api("POST", "/v1/calls", body)


async def run(args):
    import websockets

    freed = release_slot()
    if freed:
        _log(f"звільнив завислі слоти: {', '.join(freed)}")

    st, resp = create_call(args)
    if st != 201 or not isinstance(resp, dict):
        _log(f"CREATE FAILED http={st} {resp}")
        if st == 429:
            _log("429 = зайнятий слот, а не бан. Запусти ще раз — слот уже звільнено.")
        return 2

    call_id = resp["call_id"]
    _log(f"call_id={call_id} url={args.url}")
    print(f"CALL_ID={call_id}", flush=True)

    ws_url = f"{API.replace('https://', 'wss://').replace('http://', 'ws://')}/v1/calls/{call_id}/ws?api_key={KEY}"

    stop = asyncio.Event()

    def _bye(*_):
        stop.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            asyncio.get_running_loop().add_signal_handler(sig, _bye)
        except (NotImplementedError, RuntimeError):
            signal.signal(sig, _bye)

    transcript = open(args.transcript, "a", encoding="utf-8") if args.transcript else None
    greeted = False
    history = []
    ready_deadline = time.time() + args.join_timeout

    # Стан однієї розмовної черги. Без нього кожен уривок мови запускав окрему
    # відповідь: людина каже дві фрази з паузою — бот відповідає двічі, друга
    # відповідь доганяє її вже посеред наступної репліки і звучить як марення.
    turn = {
        "pending": [],        # уривки, які людина сказала з останньої відповіді
        "last_at": 0.0,       # коли прилетів останній уривок
        "id": 0,              # росте на КОЖЕН уривок — ним відсікаємо протухлі відповіді
        "speak_task": None,
        "reply_task": None,
    }

    try:
        async with websockets.connect(ws_url, ping_interval=20) as ws:

            async def send(cmd, **fields):
                # На дроті команда — це "type", а не "command".
                # "command" — це формат stdin у vendor/bridge.py, сервер його
                # мовчки ковтає: бот заходить і не говорить ані слова.
                await ws.send(json.dumps({"type": cmd, **fields}))

            async def speak(text):
                """Сказати текст власним голосом просто в кімнату.

                Переривається ззовні: щойно людина почала говорити, задачу
                скасовують, і ми глушимо те, що вже пішло в буфер.
                """
                if not text:
                    return
                pcm = await asyncio.get_running_loop().run_in_executor(
                    None, tts_pcm, text, args)
                if not pcm:
                    return
                _log(f"→ говорю: {text[:120]}")
                if transcript:
                    transcript.write(f"{time.strftime('%H:%M:%S')} {args.bot_name}: {text}\n")
                    transcript.flush()
                # Віддаємо приблизно в реальному часі: одним шматком приймач
                # ковтає буфер і ріже кінець, надто дрібними — рветься ритм.
                chunk = PCM_BYTES_PER_SEC // 5  # 200 мс
                try:
                    for i in range(0, len(pcm), chunk):
                        part = pcm[i:i + chunk]
                        await send("audio.inject", data=base64.b64encode(part).decode())
                        await asyncio.sleep(len(part) / PCM_BYTES_PER_SEC * 0.9)
                except asyncio.CancelledError:
                    # Буфер на їхньому боці вже має шматки наперед — без audio.clear
                    # бот договорює поверх людини ще секунду-дві.
                    await send("audio.clear")
                    _log("… мене перебили — замовкаю")
                    raise

            def speaking():
                t = turn["speak_task"]
                return t is not None and not t.done()

            async def barge_in():
                """Людина заговорила: замовкнути й викинути протухлу відповідь."""
                if speaking():
                    turn["speak_task"].cancel()
                r = turn["reply_task"]
                if r is not None and not r.done():
                    r.cancel()

            async def respond(text, my_turn):
                """Одна відповідь на ВСЕ, що людина сказала в цьому ході."""
                history.append({"role": "user", "content": text})
                answer = await asyncio.get_running_loop().run_in_executor(
                    None, llm_reply, args.context + SPEECH_RULES, history)
                if not answer:
                    return
                if my_turn != turn["id"]:
                    # Людина заговорила, поки ми думали. Відповідь уже не на те
                    # питання — сказати її зараз означає перебити й збрехати.
                    _log(f"↯ відповідь протухла, викидаю: {answer[:80]}")
                    history.pop()
                    return
                history.append({"role": "assistant", "content": answer})
                turn["speak_task"] = asyncio.create_task(speak(answer))

            async def turn_taker():
                """Чекає, поки людина домовить, і аж тоді відповідає — одним разом."""
                while not stop.is_set():
                    await asyncio.sleep(0.1)
                    if not turn["pending"] or speaking():
                        continue
                    if time.time() - turn["last_at"] < args.silence_gap:
                        continue
                    r = turn["reply_task"]
                    if r is not None and not r.done():
                        continue
                    text = " ".join(turn["pending"]).strip()
                    turn["pending"] = []
                    if text:
                        turn["reply_task"] = asyncio.create_task(respond(text, turn["id"]))

            async def watchdog():
                while not stop.is_set():
                    await asyncio.sleep(5)
                    if not greeted and time.time() > ready_deadline:
                        _log(
                            f"бот не потрапив у мітинг за {args.join_timeout}с "
                            "(найчастіше: власник не натиснув Admit). Виходжу і звільняю слот."
                        )
                        stop.set()
                        return

            wd = asyncio.create_task(watchdog())
            tt = asyncio.create_task(turn_taker()) if args.own_voice else None

            while not stop.is_set():
                try:
                    raw = await asyncio.wait_for(ws.recv(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
                except Exception as e:
                    _log(f"ws closed: {e}")
                    break

                try:
                    ev = json.loads(raw)
                except Exception:
                    continue

                # Два різні конверти: життєвий цикл дзвінка приходить під "event",
                # а події мітингу й голосу — під "type". Читати треба обидва,
                # інакше transcript.final ніколи не видно.
                name = ev.get("event") or ev.get("type") or ""

                if name in ("call.created", "call.bot_joining", "call.bot_joining_meeting"):
                    _log(name + (f" {ev.get('detail','')}" if ev.get("detail") else ""))

                elif name == "call.bot_waiting_room":
                    _log("бот у лобі — потрібен Admit від власника мітингу")
                    print("WAITING_ROOM", flush=True)

                elif name == "call.bot_ready" and not greeted:
                    greeted = True
                    await send("meeting.mic", action="on")
                    if args.own_voice:
                        _log("bot_ready → вітаюся своїм голосом")
                        await asyncio.sleep(1.0)
                        # Задачею, а не await: привітання теж можна перебити.
                        turn["speak_task"] = asyncio.create_task(speak(args.greeting))
                        history.append({"role": "assistant", "content": args.greeting})
                    else:
                        _log("bot_ready → вмикаю мікрофон, даю контекст, вітаюся першим")
                        await send("voice.context_update", text=args.context[:4000])
                        await asyncio.sleep(1.5)
                        await send("inject.verbatim", text=args.greeting, priority="high")
                    print("SPEAKING", flush=True)

                elif name == "transcript.partial":
                    # Найшвидший сигнал «людина відкрила рота». Чекати final —
                    # це ще секунда, за яку бот договорює їй в обличчя.
                    who = (ev.get("speaker") or {}).get("name", "?")
                    if greeted and who != args.bot_name and args.own_voice and speaking():
                        await barge_in()

                elif name in ("transcript.final", "text.full"):
                    who = (ev.get("speaker") or {}).get("name", "?")
                    text = (ev.get("text") or "").strip()
                    _log(f"{who}: {text}")
                    if transcript:
                        transcript.write(f"{time.strftime('%H:%M:%S')} {who}: {text}\n")
                        transcript.flush()
                    if not (greeted and text and who != args.bot_name):
                        pass
                    elif args.own_voice:
                        # Не відповідаємо одразу: кладемо уривок у чергу ходу.
                        # Відповідь піде одна — на все сказане, коли людина домовить.
                        turn["id"] += 1
                        turn["pending"].append(text)
                        turn["last_at"] = time.time()
                        await barge_in()
                    elif not args.name_only:
                        # Розмова один-на-один: відповідати на КОЖНУ репліку людини,
                        # а не лише коли назвали імʼя. trigger.speak примушує відповісти.
                        await send("trigger.speak", text=text, speaker=who)

                elif name == "participant.joined":
                    who = (ev.get("participant") or {}).get("name", "?")
                    _log(f"приєднався: {who}")
                    if greeted and args.greet_each:
                        await send("inject.natural", text=f"Say hello to {who}.", priority="normal")

                elif name == "call.ended":
                    _log(f"call.ended reason={ev.get('reason')} min={ev.get('duration_minutes')} cost={ev.get('cost')}")
                    break

                else:
                    # Мовчазне ігнорування невідомих подій одного разу вже коштувало
                    # дня: сервер відповідає command.error на кривий формат команди,
                    # а ми цього не бачили. Тепер у лог іде все, чого не розпізнали.
                    _log(f"« {raw[:400]}")

            wd.cancel()
            for t in (tt, turn["speak_task"], turn["reply_task"]):
                if t is not None and not t.done():
                    t.cancel()
    except Exception as e:
        _log(f"session error: {e}")
    finally:
        if transcript:
            transcript.close()
        freed = release_slot()
        _log(f"слот звільнено ({len(freed)})")

    return 0


def main():
    p = argparse.ArgumentParser()
    p.add_argument("url", nargs="?", help="посилання на Google Meet")
    p.add_argument("--context", default="", help="контекст для голосового шару (до 4000 символів)")
    p.add_argument("--greeting", default="Hi! I'm here. How are you doing today?",
                   help="що сказати одразу після входу")
    p.add_argument("--bot-name", default="Agent")
    p.add_argument("--voice", default="voice.heart",
                   help="голос GetSun: voice.heart, voice.bella, voice.echo, voice.eric")
    p.add_argument("--trigger-words", default="agent,hey agent,agents",
                   help="альтернативні написання імені через кому (страховка для STT)")
    p.add_argument("--name-only", action="store_true",
                   help="відповідати лише коли назвали імʼя (для групових зустрічей)")
    p.add_argument("--own-voice", action="store_true",
                   help="говорити власним голосом (ElevenLabs eleven_v4_turbo) замість вендорського")
    # Окремий від ELEVENLABS_VOICE_ID навмисно: той керує голосовими в Telegram.
    # Якби Meet брав його ж, налаштування цього скіла міняло б голос у переписці.
    p.add_argument("--el-voice",
                   default=os.environ.get("MEET_VOICE_VOICE_ID")
                           or os.environ.get("ELEVENLABS_VOICE_ID", ""),
                   help="voiceId ElevenLabs — саме він задає мову й тембр")
    p.add_argument("--el-model", default="eleven_v4_turbo",
                   help="модель ElevenLabs; типово eleven_v4_turbo")
    p.add_argument("--silence-gap", type=float, default=1.2,
                   help="скільки секунд тиші чекати, перш ніж відповісти (менше — перебиває, "
                        "більше — тягне паузу). Типово 1.2")
    p.add_argument("--transcript", default="", help="файл для транскрипту")
    p.add_argument("--join-timeout", type=int, default=420,
                   help="скільки секунд чекати Admit, перш ніж вийти (за замовчуванням 420)")
    p.add_argument("--alone-timeout", type=int, default=120)
    p.add_argument("--silence-timeout", type=int, default=600)
    p.add_argument("--max-duration", type=int, default=3600)
    p.add_argument("--greet-each", action="store_true", help="вітати кожного, хто приєднується")
    p.add_argument("--cleanup", action="store_true", help="лише звільнити слот і вийти")
    p.add_argument("--status", action="store_true", help="показати активні дзвінки і вийти")
    args = p.parse_args()

    if not KEY:
        _log("нема AGENTCALL_API_KEY")
        return 1

    if args.status:
        st, calls = api("GET", "/v1/calls")
        print(json.dumps(calls, ensure_ascii=False, indent=2) if isinstance(calls, (list, dict)) else calls)
        return 0

    if args.cleanup:
        freed = release_slot()
        print(f"звільнено: {freed or 'нічого не висіло'}")
        return 0

    if not args.url:
        _log("не вказано посилання на мітинг")
        return 1

    if args.own_voice:
        missing = [n for n, v in (("ELEVENLABS_API_KEY", EL_KEY), ("GROQ_API_KEY", GROQ_KEY),
                                  ("voiceId", args.el_voice)) if not v]
        if missing:
            _log(f"для свого голосу бракує: {', '.join(missing)}")
            return 1

    return asyncio.run(run(args))


if __name__ == "__main__":
    sys.exit(main())
