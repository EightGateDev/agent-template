#!/usr/bin/env python3
"""Чи готовий meet_voice говорити — і якщо ні, то чого саме бракує.

Друкує рядки виду KEY=value, останній — STATE. Читати треба STATE, а не
здогадуватись із помилки: бракувати може одна з чотирьох незалежних речей,
і кожна лікується по-своєму (skills/meet_voice/SETUP.md).
"""
import json
import os
import sys
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
AGENT_DIR = os.path.abspath(os.path.join(HERE, "..", ".."))
UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"


def env(key: str) -> str:
    """Env, а якщо порожньо — .env агента (щоб щойно вписаний ключ уже бачився)."""
    v = os.environ.get(key)
    if v:
        return v
    try:
        for line in open(os.path.join(AGENT_DIR, ".env"), encoding="utf-8", errors="ignore"):
            line = line.strip()
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except Exception:
        pass
    return ""


def agentcall_key() -> str:
    v = env("AGENTCALL_API_KEY")
    if v:
        return v
    try:
        with open(os.path.join(AGENT_DIR, ".agentcall", "config.json"), encoding="utf-8") as f:
            return json.load(f).get("api_key", "")
    except Exception:
        return ""


def get(url: str, headers: dict, timeout: int = 15):
    req = urllib.request.Request(url, headers={**headers, "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode(errors="ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode(errors="ignore")
    except Exception as e:
        return 0, str(e)


def main() -> int:
    problems = []

    ac = agentcall_key()
    print(f"AGENTCALL_KEY={'yes' if ac else 'MISSING'}")
    if not ac:
        problems.append("NEEDS_AGENTCALL_KEY")
    else:
        st, body = get("https://api.agentcall.dev/v1/calls", {"Authorization": f"Bearer {ac}"})
        print(f"AGENTCALL_API={st}")
        if st == 401:
            problems.append("AGENTCALL_KEY_INVALID")
        elif st == 200:
            active = 0
            try:
                active = len(json.loads(body) or [])
            except Exception:
                pass
            # Один паралельний дзвінок на акаунт: зайнятий слот = наступний захід
            # отримає 429, і це НЕ бан сервісу.
            print(f"AGENTCALL_ACTIVE_CALLS={active}")
            if active:
                problems.append("SLOT_BUSY")

    el_key, el_base = env("ELEVENLABS_API_KEY"), env("ELEVENLABS_BASE_URL")
    voice = env("MEET_VOICE_VOICE_ID") or env("ELEVENLABS_VOICE_ID")
    print(f"VOICE_ID={voice or 'MISSING'}")
    if not voice:
        problems.append("NEEDS_VOICE_ID")
    if not el_key:
        print("ELEVENLABS=MISSING")
        problems.append("NEEDS_ELEVENLABS")
    else:
        base = (el_base or "https://api.elevenlabs.io").rstrip("/")
        st, body = get(f"{base}/v1/user/subscription", {"xi-api-key": el_key})
        print(f"ELEVENLABS_API={st}")
        if st == 403:
            # Ключ ElevenLabs не має доступу до озвучки (не той ключ або обмежені права).
            problems.append("ELEVENLABS_KEY_FORBIDDEN")
        elif st == 200:
            try:
                sub = json.loads(body)
                left = sub.get("character_limit", 0) - sub.get("character_count", 0)
                # ~0.5 кредита на символ у eleven_v4_turbo, ~29k символів на щільну годину.
                print(f"ELEVENLABS_CREDITS_LEFT={left}  (~{left / 16000:.1f} год розмови)")
                if left <= 0:
                    problems.append("ELEVENLABS_OUT_OF_CREDITS")
            except Exception:
                pass

    if not env("GROQ_API_KEY"):
        print("GROQ=MISSING")
        problems.append("NEEDS_GROQ")

    print("STATE=" + (problems[0] if problems else "READY"))
    if problems:
        print("SEE=skills/meet_voice/SETUP.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
