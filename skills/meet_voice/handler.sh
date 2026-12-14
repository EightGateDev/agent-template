#!/usr/bin/env bash
# Голосова участь агента у Google Meet.
#
#   bash skills/meet_voice/handler.sh "<meet-url>" [--context "..."] [--greeting "..."]
#   bash skills/meet_voice/handler.sh --status     # що зараз активне
#   bash skills/meet_voice/handler.sh --cleanup    # звільнити слот (лікує 429)
#   bash skills/meet_voice/handler.sh --log        # останні рядки живої сесії
#
# Сесія стартує ФОНОМ: скрипт повертає керування за кілька секунд, а розмова
# живе далі сама. Агент не блокує свій цикл на весь дзвінок.
set -uo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
AGENT_DIR="$(cd "$HERE/../.." && pwd)"
SITE="$AGENT_DIR/.local/lib/python3.10/site-packages"
LOG="$AGENT_DIR/logs/meet_voice.log"
TRANSCRIPT="$AGENT_DIR/logs/meet_voice_transcript.log"
CONF="$AGENT_DIR/.agentcall/config.json"

mkdir -p "$AGENT_DIR/logs"

if [ -z "${AGENTCALL_API_KEY:-}" ] && [ -r "$CONF" ]; then
  AGENTCALL_API_KEY="$(sed -n 's/.*"api_key"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p' "$CONF" | head -1)"
  export AGENTCALL_API_KEY
fi

# Свій голос (ElevenLabs) і швидка модель (Groq) — ключі лежать у .env агента,
# а фоновий процес успадковує порожній env.
set -a
[ -r "$AGENT_DIR/.env" ] && . "$AGENT_DIR/.env"
set +a

VOICE_ENV=(
  ELEVENLABS_API_KEY="${ELEVENLABS_API_KEY:-}"
  ELEVENLABS_BASE_URL="${ELEVENLABS_BASE_URL:-}"
  ELEVENLABS_VOICE_ID="${ELEVENLABS_VOICE_ID:-}"
  MEET_VOICE_VOICE_ID="${MEET_VOICE_VOICE_ID:-}"
  GROQ_API_KEY="${GROQ_API_KEY:-}"
  GROQ_BASE_URL="${GROQ_BASE_URL:-}"
)

PY() {
  env HOME="$AGENT_DIR" PYTHONPATH="$SITE${PYTHONPATH:+:$PYTHONPATH}" PYTHONUNBUFFERED=1 \
    AGENTCALL_API_KEY="${AGENTCALL_API_KEY:-}" "${VOICE_ENV[@]}" \
    "$AGENT_DIR/.venv/bin/python" "$HERE/session.py" "$@"
}

case "${1:-}" in
  --log)
    tail -n "${2:-40}" "$LOG" 2>/dev/null || echo "сесій ще не було"
    exit 0
    ;;
  --transcript)
    tail -n "${2:-60}" "$TRANSCRIPT" 2>/dev/null || echo "транскрипту ще нема"
    exit 0
    ;;
  --status|--cleanup)
    PY "$@"
    exit $?
    ;;
  "")
    echo "вкажи посилання на мітинг: handler.sh https://meet.google.com/xxx-xxxx-xxx"
    exit 1
    ;;
esac

URL="$1"; shift

# Одна жива сесія за раз — тариф дає 1 паралельний дзвінок.
pkill -f "meet_voice/session.py" 2>/dev/null
PY --cleanup >/dev/null 2>&1

: > "$LOG"
setsid nohup env HOME="$AGENT_DIR" PYTHONPATH="$SITE${PYTHONPATH:+:$PYTHONPATH}" PYTHONUNBUFFERED=1 \
  AGENTCALL_API_KEY="${AGENTCALL_API_KEY:-}" "${VOICE_ENV[@]}" \
  "$AGENT_DIR/.venv/bin/python" "$HERE/session.py" "$URL" \
  --transcript "$TRANSCRIPT" "$@" --own-voice >>"$LOG" 2>&1 < /dev/null &

# Даємо сесії проговоритись у лог, щоб одразу повернути агентові стан.
for _ in $(seq 1 15); do
  sleep 1
  grep -qE 'CALL_ID=|FAILED|WAITING_ROOM|SPEAKING' "$LOG" 2>/dev/null && break
done

sed -n '1,25p' "$LOG"
echo "--- сесія працює фоном; стан: handler.sh --log, транскрипт: handler.sh --transcript ---"
