#!/usr/bin/env python3
"""Outbound phone calls via Vapi.ai (multilingual).

Usage: python handler.py <phone_number> <task_description> [--lang uk|ru|en|sk|de|es] [--ivr]
                 [--greeting "<first line>"] [--wait]
       python handler.py check                 (are calls wired for you at all — run before promising a call)
       python handler.py status <call_id>
       python handler.py recording <call_id>   (audio file + full transcript of an ended call)
       python handler.py history [N] [--full]  (ALL calls of your number, newest first: yours, inbound, made by hand)
Env:   VAPI_API_KEY, VAPI_PHONE_NUMBER_ID, VAPI_ASSISTANT_ID   (your own Vapi account, vapi.ai)
       VAPI_VOICE_ID_<LANG> — ElevenLabs voiceId for calls in that language (the default language
         uses the assistant's own voice), VAPI_GREETING_<LANG> — the opening line
       optional: VAPI_VOICE_MODEL (default eleven_v4_turbo), VAPI_DEFAULT_LANG (default ru)

Language handling (SMALL prompt+param tweak — no LLM/TTS-model change):
  The Vapi assistant persona takes a {{language}} variable; its own voice/STT/greeting are the
  defaults. For a non-default language the call sends an assistantOverride that swaps ONLY the
  voice-id + STT language + greeting language. The LLM (gpt-4.1) and the TTS *model*
  (eleven_v4_turbo) stay identical across languages.
  ⚠ Before calling, if you are NOT 100% sure which language the person speaks, ASK THE OWNER,
  then pass --lang. Full assistant config = REFERENCE_ASSISTANT.md.
"""
import sys
import os

try:
    sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "_shared"))
    from http_err import http_err_detail as _http_err
except Exception:
    def _http_err(e): return str(e)
import json
import urllib.request
import urllib.error


def _env(key: str, default: str = "") -> str:
    """os.environ first; fall back to the agent .env so vars added AFTER the agent process
    started (e.g. a freshly added VAPI_VOICE_ID_EN) take effect without a full restart."""
    v = os.environ.get(key)
    if v not in (None, ""):
        return v
    seen = set()
    for base in (os.environ.get("HOME", ""), os.getcwd(),
                 os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))):
        p = os.path.join(base or ".", ".env")
        if p in seen:
            continue
        seen.add(p)
        try:
            for line in open(p, encoding="utf-8", errors="ignore"):
                line = line.strip()
                if line.startswith(key + "="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
        except Exception:
            pass
    return default


# Read through _env, not os.environ: a value added to .env after the agent started takes
# effect without a restart.
VAPI_KEY = _env("VAPI_API_KEY")
VAPI_BASE_URL = _env("VAPI_BASE_URL", "https://api.vapi.ai").rstrip("/")
PHONE_NUMBER_ID = _env("VAPI_PHONE_NUMBER_ID")
ASSISTANT_ID = _env("VAPI_ASSISTANT_ID")

# TTS *model* + tuning stay identical for every language — only the voiceId / language change.
# ElevenLabs v4 TURBO on a live call: lowest first-audio latency of the v3/v4 models.
VOICE_MODEL = _env("VAPI_VOICE_MODEL", "eleven_v4_turbo")
_VOICE_TUNE = {"stability": 0.4, "similarityBoost": 0.85, "style": 0.3,
               "useSpeakerBoost": True, "optimizeStreamingLatency": 2}

# language code -> persona language name (Russian grammatical form), deepgram STT language,
# the env var holding that language's ElevenLabs voiceId, and an EXPLICIT first greeting.
# RU = the assistant's built-in default (no override sent). Add rows to support more languages.
#
# ⚠ The greeting is passed as an explicit `firstMessage` (assistant-speaks-first), NOT
# firstMessageMode="...model-generated-message". Model-generated puts an LLM inference on the
# critical path BEFORE the first word, which on a cold assistant costs 17-24s of dead air on the
# first call after a pause An explicit string goes straight to TTS (~2s).
# The greeting names WHOSE assistant is calling, so it is per agent: VAPI_GREETING_<LANG> in .env.
LANGS = {
    "ru": {"name": "русском",    "stt": "ru", "voice_env": "VAPI_VOICE_ID",
           "greeting": _env("VAPI_GREETING_RU", "Добрый день! Это личный ассистент. Скажите, удобно сейчас говорить?")},
    "uk": {"name": "украинском", "stt": "uk", "voice_env": "VAPI_VOICE_ID_UK",
           "greeting": _env("VAPI_GREETING_UK", "Добрий день! Це особистий асистент. Вам зручно зараз говорити?")},
    "en": {"name": "английском", "stt": "en", "voice_env": "VAPI_VOICE_ID_EN",
           "greeting": _env("VAPI_GREETING_EN", "Hello! This is a personal assistant calling. Is it convenient to talk right now?")},
    "sk": {"name": "словацком",  "stt": "sk", "voice_env": "VAPI_VOICE_ID_SK",
           "greeting": _env("VAPI_GREETING_SK", "Dobrý deň! Tu je osobný asistent. Môžete teraz hovoriť?")},
    "de": {"name": "немецком",   "stt": "de", "voice_env": "VAPI_VOICE_ID_DE",
           "greeting": _env("VAPI_GREETING_DE", "Guten Tag! Hier spricht ein persönlicher Assistent. Passt es Ihnen gerade?")},
    "es": {"name": "испанском",  "stt": "es", "voice_env": "VAPI_VOICE_ID_ES",
           "greeting": _env("VAPI_GREETING_ES", "¡Buenos días! Le llama un asistente personal. ¿Tiene un momento para hablar?")},
}
DEFAULT_LANG = (_env("VAPI_DEFAULT_LANG", "ru") or "ru").lower()
if DEFAULT_LANG not in LANGS:
    DEFAULT_LANG = "ru"


# Hotlines answer with an automated menu («натисніть 1…»). --ivr turns the call into menu mode.
# A plain greeting answered a robot with «Добрий день, це особистий асистент…», never pressed a digit,
# and Vapi hung up on silence. So the menu rule rides IN the call: it goes to the top of the system
# prompt (model override built from the assistant's own saved model, plus the dtmf tool if the
# assistant lacks it) and into {{task}}, which every assistant prompt already reads.
IVR_RULE = (
    "ЗАРАЗ ТИ ДЗВОНИШ НА ГАРЯЧУ ЛІНІЮ З АВТОМАТИЧНИМ ГОЛОСОВИМ МЕНЮ. Поки говорить автомат, не кажи "
    "НІЧОГО: не вітайся, не представляйся, не вимовляй цифри вголос — автомат голосу не розуміє. Щоб "
    "обрати пункт, виклич інструмент dtmf з цифрою, напр. dtmf(keys=\"0\"); кілька цифр — через w, "
    "напр. dtmf(keys=\"1w0\"). Обирай пункт, що веде до мети дзвінка; якщо потрібна жива людина — пункт "
    "«з'єднати з оператором» / «інші питання» або 0. Якщо меню скінчилось, а потрібного пункту не "
    "прозвучало, — натисни 0. Після натискання знову мовчи й слухай наступне меню, повторюй, доки не "
    "відповість жива людина. Лише тоді коротко привітайся і переходь до мети дзвінка."
)


# Calling an organisation (hotel, restaurant, office): a person answers with their own line first
# («Готель «Меркурій», слухаю»). The fixed assistant-speaks-first greeting would play over it, and the
# saved prompt says «ти ВЖЕ привіталася — НЕ представляйся вдруге», so the company and the purpose
# would never reach the line. --greeting sets the opening line; --wait lets the other side speak first.
def _wait_rule(greeting: str) -> str:
    first = (f"дослівно: «{greeting}»" if greeting else
             "коротке привітання й одразу, хто дзвонить (чий ти асистент чи яка компанія, якщо це є в меті)")
    return (
        "ЗАРАЗ ТИ ДЗВОНИШ В ОРГАНІЗАЦІЮ (готель, заклад, офіс). Першою говорить людина на тому боці — зазвичай "
        "назва закладу («Готель …, слухаю»). Поки вона не договорила, мовчи. Твоя ПЕРША репліка — "
        f"{first}, і в тій самій репліці одразу мета дзвінка — перше питання. Не питай «чи зручно говорити»: "
        "це робочий телефон, на ньому відповідають саме для цього. Правило «ти вже привіталася» до першої "
        "репліки НЕ діє — ти ще не віталася. Далі — одне питання за раз, як у меті."
    )


def _ivr_model() -> tuple:
    return _model_with_rule(IVR_RULE, dtmf=True)


def _model_with_rule(rule: str, dtmf: bool = False) -> tuple:
    """The assistant's saved model + `rule` on top of its system prompt (+ the dtmf tool for menus).
    Vapi takes `model` in assistantOverrides as a whole object, so it is built from the assistant's
    own config. Returns (model | None, note for the agent)."""
    req = urllib.request.Request(
        f"{VAPI_BASE_URL}/assistant/{ASSISTANT_ID}",
        headers={"Authorization": f"Bearer {VAPI_KEY}", "Accept-Encoding": "identity",
                 "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0 Safari/537.36"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read()
            if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
                import gzip
                raw = gzip.decompress(raw)
            model = (json.loads(raw) or {}).get("model") or {}
    except Exception as e:
        return None, f"налаштування асистента не прочитано ({e}) — правило лише в завданні"
    if not model.get("provider") or not model.get("model"):
        return None, "в асистента немає моделі — правило лише в завданні"
    model = dict(model)
    note = "правило додано на цей дзвінок"
    if dtmf:
        tools = [t for t in (model.get("tools") or []) if isinstance(t, dict)]
        had_dtmf = any(t.get("type") == "dtmf" for t in tools)
        if not had_dtmf:
            tools.append({"type": "dtmf"})
        model["tools"] = tools
        note = "набір цифр є в асистента" if had_dtmf else "набір цифр додано на цей дзвінок"
    msgs = [dict(m) for m in (model.get("messages") or []) if isinstance(m, dict)]
    for m in msgs:
        if m.get("role") == "system":
            m["content"] = rule + "\n\n" + (m.get("content") or "")
            break
    else:
        msgs.insert(0, {"role": "system", "content": rule})
    model["messages"] = msgs
    return model, note


# The skill sitting in the index does not mean a number and assistant are wired: say so before promising a call.
NOT_WIRED = ("⛔ Дзвінки для тебе ще НЕ підключені (немає номера чи асистента) — дзвінок не зроблено. "
             "Не кажи власнику, що вмієш дзвонити, і не обіцяй дзвінок, доки `check` не покаже ✅. "
             "Скажи власнику, що треба задати VAPI_API_KEY, VAPI_PHONE_NUMBER_ID і VAPI_ASSISTANT_ID у .env "
             "(див. SKILL.md), а поки дай номер, щоб він подзвонив сам.")


def check() -> tuple[bool, str]:
    """Whether calls are wired at all — no network, nothing dialled."""
    if not VAPI_KEY or not PHONE_NUMBER_ID or not ASSISTANT_ID:
        return False, NOT_WIRED
    return True, (f"✅ Дзвінки підключено. Мови: {', '.join(LANGS)}; без --lang — {DEFAULT_LANG}. "
                  "Чи дійде дзвінок за кордон чи на короткий/сервісний номер — видно лише зі `status` після дзвінка.")


GREETING_MAX = 300


def make_call(to_number: str, task: str, lang: str = DEFAULT_LANG, ivr: bool = False,
              greeting: str = "", wait: bool = False) -> str:
    wired, msg = check()
    if not wired:
        return msg
    greeting = " ".join((greeting or "").split())
    if len(greeting) > GREETING_MAX:
        return (f"Перший рядок задовгий ({len(greeting)} знаків, можна до {GREETING_MAX}) — дзвінок не зроблено. "
                "Скороти --greeting до одного-двох речень: хто дзвонить і навіщо.")
    lang = (lang or DEFAULT_LANG).lower()
    if lang not in LANGS:
        return (f"Мова «{lang}» для дзвінків не налаштована — дзвінок не зроблено. Доступні: "
                f"{', '.join(LANGS)}. Спитай власника, якою з них дзвонити.")
    meta = LANGS[lang]

    # {{language}} drives the persona; {{task}} the goal. Every call sends an EXPLICIT greeting
    # in the call language via assistant-speaks-first (instant TTS, no cold-start). Default RU
    # values already live on the assistant, but we pass them too so behaviour is identical
    # regardless of the assistant's saved default.
    overrides = {
        "variableValues": {"task": task, "language": meta["name"], "ivr_mode": "так" if ivr else "ні"},
        "firstMessage": greeting or meta["greeting"],
        "firstMessageMode": "assistant-speaks-first",
    }
    ivr_note = ""
    wait = wait and not ivr                       # a menu is handled by --ivr, which already waits
    if wait:
        overrides.pop("firstMessage", None)
        overrides["firstMessageMode"] = "assistant-waits-for-user"
        rule = _wait_rule(greeting)
        model, ivr_note = _model_with_rule(rule)
        if model:
            overrides["model"] = model
        else:
            overrides["variableValues"]["task"] = f"{rule}\n\nМЕТА: {task}"
    if ivr:
        # No greeting into the robot: wait for the line, then the model answers under IVR_RULE.
        overrides.pop("firstMessage", None)
        overrides["firstMessageMode"] = "assistant-waits-for-user"
        model, ivr_note = _ivr_model()
        if model:
            overrides["model"] = model
        else:
            overrides["variableValues"]["task"] = f"{IVR_RULE}\n\nМЕТА: {task}"
    if lang != DEFAULT_LANG:
        voice_id = _env(meta["voice_env"], "")
        if voice_id:
            overrides["voice"] = dict(_VOICE_TUNE, provider="11labs",
                                      voiceId=voice_id, model=VOICE_MODEL)
        overrides["transcriber"] = {"provider": "deepgram", "model": "nova-3",
                                    "language": meta["stt"]}

    payload = json.dumps({
        "phoneNumberId": PHONE_NUMBER_ID,
        "assistantId": ASSISTANT_ID,
        "customer": {"number": to_number},
        "assistantOverrides": overrides,
    }).encode()
    req = urllib.request.Request(
        f"{VAPI_BASE_URL}/call/phone",
        data=payload,
        headers={
            "Authorization": f"Bearer {VAPI_KEY}",
            "Content-Type": "application/json",
            # api.vapi.ai is Cloudflare-protected and 403s the default python-urllib UA
            # (error 1010): set a browser UA or every call is blocked before it reaches Vapi.
            "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0 Safari/537.36",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            result = json.loads(r.read())
            call_id = result.get("id", "unknown")
            opening = ""
            if wait:
                opening = ("☎ Першою говорить людина на тому боці, асистент відповідає після неї"
                           + (f" рядком: «{greeting}»" if greeting else "") + f" ({ivr_note}).\n")
            elif not ivr:
                opening = f"☎ Перший рядок: «{overrides['firstMessage']}»\n"
            return (f"Call initiated ({lang}): {call_id} → {to_number}\n"
                    + opening
                    + (f"☎ Режим голосового меню: {ivr_note}. У status побачиш, які цифри натиснуто.\n" if ivr else "")
                    + f"⏳ Дзвінок лише ЗАПУЩЕНО: ще невідомо, чи телефон задзвонить і чи візьмуть слухавку. НЕ кажи власнику «подзвонив» чи «розмова йде», доки status не покаже «✅ Зʼєднання відбулось».\n"
                    f"   1) Постав собі нагадування у Vikunja на ~2 хв: «перевірити результат дзвінка {call_id}».\n"
                    f"   2) Коли нагадування спрацює — виконай: python skills/phone_call/handler.py status {call_id}\n"
                    f"   3) Доповіси власнику РЕАЛЬНИЙ результат (взяли трубку? тривалість? про що домовились). Якщо ще триває — почекай і перевір ще раз.")
    except urllib.error.HTTPError as e:
        if e.code == 429:
            return "Call error: HTTP 429 (забагато запитів) — спробуй за хвилину."
        return f"Call error: {_http_err(e)}"
    except Exception as e:
        return f"Call error: {e}"


def _dtmf_presses(d: dict):
    """Digits the assistant pressed (dtmf tool calls in the call messages); None = no messages."""
    msgs = d.get("messages") or (d.get("artifact") or {}).get("messages")
    if not isinstance(msgs, list):
        return None
    keys = []
    for m in msgs:
        for tc in (m.get("toolCalls") or []) if isinstance(m, dict) else []:
            fn = (tc or {}).get("function") or {}
            if fn.get("name") != "dtmf":
                continue
            args = fn.get("arguments")
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except Exception:
                    args = {"keys": args}
            keys.append(str((args or {}).get("keys", "?")))
    return keys


# endedReason → what it means for the owner. Without this the agent reads every failure as
# «не взяли трубку» (e.g. a SIP-480 is an unreachable number, not an unanswered phone).
_ENDED_HINTS = (
    ("sip-480", "Номер зараз недосяжний: телефон вимкнений, поза зоною, або оператор людини не пропускає "
                "дзвінок. Апарат НЕ дзвонив, тож це не «не взяли слухавку». Скажи власнику саме так. Повтор — "
                "не раніше ніж за 15-30 хв, не підряд. Якщо так само падають 2+ РІЗНІ номери (зокрема той, що "
                "раніше відповідав) — це вже лінія: скажи власнику й дай call_id."),
    ("busy", "Лінія зайнята або людина відхилила дзвінок. Повтор — за 10-15 хв або за словом власника."),
    ("did-not-answer", "Телефон дзвонив, але слухавку не взяли."),
    ("no-answer", "Телефон дзвонив, але слухавку не взяли."),
    ("voicemail", "Відповів автовідповідач, людини на лінії не було."),
)


def _ended_hint(ended: str) -> str:
    for marker, hint in _ENDED_HINTS:
        if marker in ended:
            return hint
    return ""


_UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/121.0 Safari/537.36"


def _get_call(call_id: str) -> dict:
    """GET /call/{id}. Raises on HTTP/network errors."""
    req = urllib.request.Request(
        f"{VAPI_BASE_URL}/call/{call_id}",
        headers={"Authorization": f"Bearer {VAPI_KEY}", "Accept-Encoding": "identity", "User-Agent": _UA},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=15) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
            import gzip
            raw = gzip.decompress(raw)
        return json.loads(raw)


def get_status(call_id: str) -> str:
    """Fetch the outcome of a placed call."""
    if not VAPI_KEY:
        return "VAPI_API_KEY not set."
    try:
        d = _get_call(call_id)
    except urllib.error.HTTPError as e:
        return f"Status error: {_http_err(e)}"
    except Exception as e:
        return f"Status error: {e}"
    status = d.get("status")
    ended = d.get("endedReason") or ""
    if status != "ended":
        return f"Дзвінок ще ТРИВАЄ (status={status}). Перевір ще раз за 30-60 секунд."
    s, e = d.get("startedAt"), d.get("endedAt")
    dur = ""
    if s and e:
        try:
            from datetime import datetime
            sec = (datetime.fromisoformat(e.replace("Z", "+00:00"))
                   - datetime.fromisoformat(s.replace("Z", "+00:00"))).total_seconds()
            dur = f"{int(sec)}с"
        except Exception:
            pass
    bad = any(x in ended for x in ("error", "no-answer", "did-not-answer", "busy", "failed"))
    connected = bool(s and e) and not bad
    hint = _ended_hint(ended) if not connected else ""
    out = ["✅ Зʼєднання відбулось" if connected
           else "❌ Не зʼєдналось" if hint else "❌ Не зʼєдналось / не взяли трубку"]
    out.append(f"endedReason: {ended}" + (f" | тривалість: {dur}" if dur else ""))
    if hint:
        out.append("Що це означає: " + hint)
    keys = _dtmf_presses(d)
    if keys is not None:
        out.append("Натиснуто цифри: " + ", ".join(keys) if keys else "Цифр не натискав (dtmf не викликався)")
    if d.get("summary"):
        out.append(f"Підсумок: {d['summary']}")
    tr = d.get("transcript")
    if tr:
        out.append("Транскрипт:\n" + (tr if len(tr) < 2000 else tr[:2000]
                   + f"…\n(обрізано — повний транскрипт збереже `recording {call_id}`)"))
    # recordingUrl is a raw private-bucket address: it never opens. Never hand
    # it to the owner; the audio file comes from the `recording` subcommand.
    if connected and (d.get("recordingUrl") or (d.get("artifact") or {}).get("recording")):
        out.append(f"Запис розмови є. Аудіофайл для власника: python skills/phone_call/handler.py recording {call_id}"
                   " (посилання з Vapi не відкривається — його не пересилай).")
    return "\n".join(out)


# ── call history ───────────────────────────────────────────────────────────────────────────────
# The agent only knows the calls its own session placed. A call on the agent's number is the agent's
# call whoever placed it (by hand through Vapi, or inbound), so `history` lists them all; the client
# filters by phoneNumberId.
def _get_json(path: str):
    req = urllib.request.Request(
        f"{VAPI_BASE_URL}{path}",
        headers={"Authorization": f"Bearer {VAPI_KEY}", "Accept-Encoding": "identity", "User-Agent": _UA},
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        raw = r.read()
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip":
            import gzip
            raw = gzip.decompress(raw)
        return json.loads(raw)


def _parse_dt(s):
    from datetime import datetime
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None


def _local_time(s) -> str:
    dt = _parse_dt(s)
    if not dt:
        return "—"
    try:
        from zoneinfo import ZoneInfo
        dt = dt.astimezone(ZoneInfo(_env("AGENT_TIMEZONE") or _env("TZ") or "UTC"))
    except Exception:
        pass
    return dt.strftime("%d.%m %H:%M")


def _call_line(c: dict, full: bool = False) -> str:
    ended = c.get("endedReason") or ""
    status = c.get("status")
    inbound = "inbound" in str(c.get("type") or "").lower()
    who = "".join(ch for ch in ((c.get("customer") or {}).get("number") or "") if ch.isdigit())
    who = f"…{who[-4:]}" if who else "—"
    s, e = _parse_dt(c.get("startedAt")), _parse_dt(c.get("endedAt"))
    if status != "ended":
        state = f"ТРИВАЄ зараз (status={status})"
    elif s and e:
        sec = int((e - s).total_seconds())
        bad = any(x in ended for x in ("error", "no-answer", "did-not-answer", "busy", "failed"))
        state = ("❌ не зʼєдналось" if bad else f"✅ розмова {sec // 60}:{sec % 60:02d}") + f" ({ended or '—'})"
    else:
        state = f"❌ не зʼєдналось ({ended or '—'})"
    head = (f"• {_local_time(c.get('startedAt') or c.get('createdAt'))} | "
            f"{'ВХІДНИЙ від' if inbound else 'ВИХІДНИЙ до'} {who} | {state} | id {c.get('id', '?')}")
    body = c.get("summary") or (c.get("analysis") or {}).get("summary") or ""
    label = "Підсумок"
    if not body:
        body = c.get("transcript") or (c.get("artifact") or {}).get("transcript") or ""
        label = "Розмова"
    if not body:
        return head
    body = " ".join(str(body).split()) if not full else str(body).strip()
    limit = 1500 if full else 220
    if len(body) > limit:
        body = body[:limit].rstrip() + "…"
    return head + f"\n   {label}: {body}"


def get_history(limit: int = 10, full: bool = False) -> str:
    """The latest calls on THIS agent's number — who rang, when, how long, what was said."""
    if not VAPI_KEY:
        return "VAPI_API_KEY not set."
    if not PHONE_NUMBER_ID:
        return "VAPI_PHONE_NUMBER_ID not set — історію дзвінків номера не знаю де брати."
    limit = max(1, min(int(limit), 50))
    try:
        data = _get_json(f"/call?limit={limit}&phoneNumberId={PHONE_NUMBER_ID}")
    except urllib.error.HTTPError as e:
        if e.code == 403:
            return ("History error: Vapi не віддав історію цього номера (403) — перевір VAPI_API_KEY і "
                    "VAPI_PHONE_NUMBER_ID. Скажи власнику, що історію дзвінків зараз перевірити не можу.")
        return f"History error: {_http_err(e)}"
    except Exception as e:
        return f"History error: {e}"
    calls = [c for c in (data if isinstance(data, list) else []) if isinstance(c, dict)
             and c.get("phoneNumberId") in (None, PHONE_NUMBER_ID)]
    if not calls:
        return "Дзвінків на цьому номері поки немає (ні вихідних, ні вхідних)."
    calls.sort(key=lambda c: str(c.get("startedAt") or c.get("createdAt") or ""), reverse=True)
    out = [f"Останні дзвінки номера ({len(calls)}), нові зверху. Це ВСІ дзвінки номера й асистента — "
           "і ті, що запускала ти, і ті, що власник зробив напряму через Vapi, і вхідні. "
           "Відповідай власнику за цим списком, а не лише за своєю памʼяттю."]
    out += [_call_line(c, full) for c in calls]
    out.append("Деталі одного дзвінка: python skills/phone_call/handler.py status <id> · "
               "запис: python skills/phone_call/handler.py recording <id>")
    return "\n".join(out)


# ── call recording ─────────────────────────────────────────────────────────────────────────────
# recordingUrl / artifact.recording.* point at Vapi's private bucket and answer 400 to anyone.
# The only way to the audio is GET /call/{id}/<kind>-recording with the key → 302 to a pre-signed
# URL (30 min) that must be fetched WITHOUT Authorization (urllib would carry it across the redirect,
# so the redirect is taken by hand).
_REC_DIR = os.path.join(os.environ.get("HOME") or ".", "files", "call_recordings")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def _signed_recording_url(call_id: str, kind: str = "mono") -> str:
    req = urllib.request.Request(
        f"{VAPI_BASE_URL}/call/{call_id}/{kind}-recording",
        headers={"Authorization": f"Bearer {VAPI_KEY}", "Accept-Encoding": "identity", "User-Agent": _UA},
        method="GET",
    )
    try:
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=20) as r:
            loc = r.headers.get("Location") or ""
    except urllib.error.HTTPError as e:
        if e.code not in (301, 302, 303, 307, 308):
            raise
        loc = e.headers.get("Location") or ""
    if not loc.startswith("https://"):
        raise RuntimeError("Vapi не дав посилання на запис")
    return loc


def get_recording(call_id: str) -> str:
    """Download the mono recording of an ENDED call of THIS agent → mp3 (or wav) + full transcript."""
    if not VAPI_KEY:
        return "VAPI_API_KEY not set."
    if not call_id or not all(c.isalnum() or c == "-" for c in call_id):
        return "Невірний call_id."
    try:
        d = _get_call(call_id)
    except urllib.error.HTTPError as e:
        return f"Recording error: {_http_err(e)}"
    except Exception as e:
        return f"Recording error: {e}"
    # Only calls of this agent's own assistant/number are given out.
    if (ASSISTANT_ID and d.get("assistantId") != ASSISTANT_ID) or \
            (PHONE_NUMBER_ID and d.get("phoneNumberId") != PHONE_NUMBER_ID):
        return "⛔ Це не твій дзвінок (інший асистент чи номер) — запис не віддаю."
    if d.get("status") != "ended":
        return f"Дзвінок ще не завершено (status={d.get('status')}). Запис буде після кінця дзвінка."
    if not (d.get("recordingUrl") or (d.get("artifact") or {}).get("recording")):
        return ("Запису цього дзвінка немає: розмова не відбулась (endedReason: "
                f"{d.get('endedReason') or '—'}). Скажи власнику саме так.")
    try:
        url = _signed_recording_url(call_id)
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": _UA}), timeout=120) as r:
            audio = r.read()
    except urllib.error.HTTPError as e:
        return f"Recording error: {_http_err(e)}"
    except Exception as e:
        return f"Recording error: {e}"
    if len(audio) < 1000:
        return "Recording error: Vapi віддав порожній файл."
    os.makedirs(_REC_DIR, exist_ok=True)
    day = (d.get("startedAt") or d.get("createdAt") or "")[:10] or "call"
    num = "".join(c for c in ((d.get("customer") or {}).get("number") or "") if c.isdigit())[-4:]
    base = os.path.join(_REC_DIR, f"dzvinok_{day}_{num or 'x'}_{call_id[:8]}")
    wav = base + ".wav"
    with open(wav, "wb") as f:
        f.write(audio)
    path = wav
    import shutil
    import subprocess
    if shutil.which("ffmpeg"):
        mp3 = base + ".mp3"
        try:
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-i", wav, "-ac", "1", "-b:a", "64k", mp3],
                           check=True, timeout=180, stdin=subprocess.DEVNULL)
            os.remove(wav)
            path = mp3
        except Exception:
            pass
    out = [f"✅ Запис дзвінка збережено: {path} ({os.path.getsize(path) / 1024 / 1024:.1f} МБ)"]
    tr = d.get("transcript") or (d.get("artifact") or {}).get("transcript") or ""
    if tr:
        with open(base + ".txt", "w", encoding="utf-8") as f:
            f.write(tr)
        out.append(f"Повний транскрипт: {base}.txt")
    out.append(f'👉 Надішли власнику: reply з files: ["{path}"] у той чат, де він просив запис. Це запис розмови '
               "з іншою людиною — лише тому, хто дав доручення на дзвінок, не в групи без його слова. "
               "Посилання з Vapi не пересилай: воно не відкривається.")
    return "\n".join(out)


if __name__ == "__main__":
    args = sys.argv[1:]
    if args and args[0] == "recording":
        if len(args) < 2:
            print("Usage: handler.py recording <call_id>", file=sys.stderr)
            sys.exit(1)
        print(get_recording(args[1]))
        sys.exit(0)
    if args and args[0] == "check":
        wired, msg = check()
        print(msg)
        sys.exit(0 if wired else 1)
    if args and args[0] == "history":
        rest = [a for a in args[1:] if a != "--full"]
        n = int(rest[0]) if rest and rest[0].isdigit() else 10
        print(get_history(n, "--full" in args))
        sys.exit(0)
    if args and args[0] == "status":
        if len(args) < 2:
            print("Usage: handler.py status <call_id>", file=sys.stderr)
            sys.exit(1)
        print(get_status(args[1]))
        sys.exit(0)
    # optional --lang xx anywhere in args
    ivr = "--ivr" in args
    if ivr:
        args.remove("--ivr")
    wait = "--wait" in args
    if wait:
        args.remove("--wait")
    greeting = ""
    if "--greeting" in args:
        i = args.index("--greeting")
        if i + 1 < len(args):
            greeting = args[i + 1]
        del args[i:i + 2]
    lang = DEFAULT_LANG
    if "--lang" in args:
        i = args.index("--lang")
        if i + 1 < len(args):
            lang = args[i + 1]
            del args[i:i + 2]
    if len(args) < 2:
        print("Usage: handler.py <phone_number> <task> [--lang uk|ru|en|sk|de|es] [--ivr] [--greeting \"…\"] [--wait]   |   handler.py status|recording <call_id>   |   handler.py history [N] [--full]   |   handler.py check", file=sys.stderr)
        sys.exit(1)
    print(make_call(args[0], " ".join(args[1:]), lang, ivr, greeting, wait))
