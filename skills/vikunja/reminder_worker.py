#!/usr/bin/env python3
"""
Vikunja reminder WAKER — systemd timer, every 60s.

Architecture (tmux send-keys, NOT direct Telegram):
  - Finds due / not-done / not-"reminded"-labelled tasks
  - Checks if the agent's tmux session is idle and alive
  - Injects a СИСТЕМА-НАГАДУВАННЯ: system prompt via tmux send-keys
  - The AGENT then: pulls task via MCP → formulates in its own voice
                    → sends via Telegram reply tool → marks via MCP label

What this worker does NOT do:
  - Never sends Telegram messages directly (would bypass the agent)
  - Never creates a new Claude session (claude -p / --continue)
  - Never marks tasks itself (agent does it after delivery confirmation)

If session is busy or crashed → retry on next tick. No delivery without agent.

Session REFUSES wakes with an API error (subscription limit, "Autocompact is thrashing"): the
tmux screen still looks ready, so the worker HOLDS wakes instead of burning attempts on it
(`session_blocked`), does not count a refused wake as an attempt, and once the session is back
delivers what it missed (default catch-up window, see `catchup_window`). For one-offs it also
sends the bare task title itself right away (`deliver_fallback`) — the event stays open, so the
agent still does the work after recovery.
"""
from __future__ import annotations
import calendar
import json, os, re, sys, time, urllib.request
from datetime import datetime, timezone, timedelta
from zoneinfo import ZoneInfo
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "_shared"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from waker import session_ready, wake_session as _wake_session  # noqa: E402,F401
import chat_acl  # noqa: E402
import reminder_receipt as receipts


_DAY_CODES = {"mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6, "sun": 7}


_NL = chr(10)
_NL2 = chr(10) + chr(10)


def parse_rep_label(labels):
    """First label whose title starts with 'rep:' → pattern dict, else None.
       {'kind':'weekday','days':set[int]} | {'kind':'monthly','dom':int} | None."""
    for lb in labels or []:
        t = (lb.get("title") or "").strip().lower()
        if not t.startswith("rep:"):
            continue
        spec = t[4:].strip()
        if spec == "weekdays":
            return {"kind": "weekday", "days": {1, 2, 3, 4, 5}}
        if spec == "weekends":
            return {"kind": "weekday", "days": {6, 7}}
        if spec.startswith("day-"):
            try:
                dom = int(spec[4:])
            except ValueError:
                return None
            return {"kind": "monthly", "dom": dom} if 1 <= dom <= 31 else None
        days = set()
        for part in spec.split(","):
            part = part.strip()
            if part in _DAY_CODES:
                days.add(_DAY_CODES[part])
            elif part.isdigit() and 1 <= int(part) <= 7:
                days.add(int(part))
        return {"kind": "weekday", "days": days} if days else None
    return None


# >>> rep-from-description
# A `rep:` pattern written into the DESCRIPTION instead of attached as a label.
#
# A typical failure: the agent creates a task with repeat_after=86400 and writes «Recurring on
# weekends (rep:weekends label)» into the description, but never attaches the label itself. Patterns
# were read from labels only, so to this worker it was a plain daily task: it woke the agent every
# day, and every weekday the agent read "rep:weekends" in the contract and decided the platform was
# broken.
#
# The label stays the source of truth. The description is only a fallback, and it only says WHICH
# days a task that ALREADY repeats may fire: it never turns a one-off into a recurring task, so a dead
# one-off whose text mentions a pattern stays dead. Keep this block self-contained (module
# globals it may use: re, _DAY_CODES, parse_rep_label).
_REP_IN_TEXT = re.compile(r"(?<![\w:/])rep:\s*([a-z0-9-]+(?:\s*,\s*[a-z0-9-]+)*)", re.I)


def parse_rep_description(description):
    """The one `rep:<spec>` a description declares → parse_rep_label's dict plus "spec", else None.

    Descriptions are prose (HTML from the editor, markdown-escaped by the MCP), so this is strict:
    each token is cut to its valid part (`rep:weekends, 09:00` → weekends, `rep:mon, wed, fri о 9`
    → mon,wed,fri), and anything but exactly ONE distinct valid pattern — none, `rep:*`, `rep:1-7`,
    two different ones — decides nothing. Days are taken by NAME only: in prose a bare digit is far
    more often the hour that follows (`rep:tue,thu, 7:00` must not add Sunday).
    """
    text = re.sub(r"<[^>]+>", " ", description or "").replace("\\", "")
    found = {}
    for m in _REP_IN_TEXT.finditer(text):
        items = [p.strip().lower() for p in m.group(1).split(",")]
        if items[0] in ("weekdays", "weekends") or items[0].startswith("day-"):
            spec = items[0]
        else:
            days = []
            for p in items:
                if p not in _DAY_CODES:
                    break
                days.append(p)
            spec = ",".join(days)
        pat = parse_rep_label([{"title": "rep:" + spec}]) if spec else None
        if pat is not None:
            key = (pat["kind"], tuple(sorted(pat.get("days") or ())), pat.get("dom"))
            found[key] = dict(pat, spec=spec)
    return next(iter(found.values())) if len(found) == 1 else None


def task_rep_pattern(task):
    """Weekday/monthly pattern of a task: its `rep:` label; failing that, and only while the task
    repeats (repeat_after > 0), the one `rep:` its description declares (marked src=description)."""
    pat = parse_rep_label(task.get("labels"))
    if pat is not None or not (task.get("repeat_after") or 0) > 0:
        return pat
    pat = parse_rep_description(task.get("description"))
    return dict(pat, src="description") if pat is not None else None
# <<< rep-from-description

AGENT_DIR = Path(os.environ.get("AGENT_DIR", "/opt/{{AGENT_NAME}}"))
REMINDED_LABEL = "reminded"
TIMER_LABEL = "timer"        # задачу виконує systemd-таймер, будилка її не інжектить
WORKER_LABEL_PREFIX = "worker:"   # задачу веде фоновий виконавець, будилка її не чіпає
# Лейбл `catchup` — повторювана задача, пропущений слот якої треба ДОГНАТИ, а не пропустити
# (тижневі звіти: у понеділок сесія годинами зайнята, і STALE SLOT мовчки зʼїдав звіт).
# Догоняємо один раз, хоч би скільки слотів минуло: _advance_next ставить наступний у майбутнє.
CATCHUP_LABEL = "catchup"
NOCATCHUP_LABEL = "nocatchup"
CATCHUP_MAX_SEC = 7 * 86400
CATCHUP_DEFAULT_MAX_SEC = 12 * 3600   # старше тижня — уже не догонка, а шум; такий слот пропускаємо
OWNERS_FILE = AGENT_DIR / "data" / "owners.json"
# Кому саме адресована задача. Vikunja у цій схемі не має ні виконавця, ні автора
# (один користувач `agent_<slug>`, один проєкт — це силоміць тримає `consolidate_to_mon`),
# тому єдине, що переживає `_task_update` (він робить `body.pop("labels")`) — ЛЕЙБЛ.
FOR_PREFIX = "for:"      # for:alice — кому доставити нагадування
BY_PREFIX = "by:"        # by:bob    — хто попросив завести задачу
# chat:-100… — нагадування йде в ГРУПУ власника (гілку агент бере з опису задачі). Без нього
# тригер казав «chat_id=<власник>, саме туди», а квитанція чекала outbound саме там; опис, що
# велить слати в гілку групи, означав вічне «No matching outbound». Приймається лише група з `groups` в access.json — та, яку пускає gate().
CHAT_PREFIX = "chat:"
TG_STATE_DIR = AGENT_DIR / ".claude" / "channels" / "telegram"
STATE_FILE = AGENT_DIR / "vikunja-data" / "reminder_state.json"
WAKE_DEBOUNCE_SEC = 600  # do not re-wake for same task within 10 min
# Скільки разів воркер готовий переспитати ОДНОРАЗОВУ задачу, перш ніж закрити її сам.
# Лейбл `reminded` на CC-шляху ставить АГЕНТ (через MCP) — і поки він цього не зробив,
# задача підходить під умову «due і не reminded» кожні 10 хв. Це задумувалось як
# страхувальна сітка на випадок, коли агент зайнятий; але якщо агент лейбл не поставить
# ніколи, сітка стає вічним циклом (агент доставив нагадування, але лейбл не поставив —
# і задача будила б сесію кожні 10 хв цілу добу).
# Три спроби ≈ 30 хв: досить, щоб пережити зайняту сесію, і скінченно.
MAX_ONEOFF_WAKES = 3
# Повторне нагадування про ОДНОРАЗОВУ задачу, яка так і не закрилась. Без нього вона вмирає тихо:
# після MAX_ONEOFF_WAKES будінь без квитанції подія стає `needs_attention`, воркер лише пише PENDING
# і більше задачі не чіпає: агент її «прийняв» і забув, а будилка вже нічого не питала.
# Через REMINDER_RENUDGE_HOURS годин після останнього руху по задачі (зміна у Vikunja, будіння,
# попередній повтор) будимо ще раз, до REMINDER_RENUDGE_MAX разів, із прямою вимогою: зроби і
# підтверди квитанцією, або допиши в опис, що блокує. 0 = вимкнено; вмикається per-agent у .env.
#
# ЧОМУ ЦІЛЬ — `needs_attention`, А НЕ `reminded`. Тут `reminded` ставить ВОРКЕР і тільки після підтвердженої квитанції, тобто він
# означає «ВИКОНАНО» (агентові прямо сказано не чіпати done і лейбли). Повтор за цим лейблом смикав
# би вже виконані задачі. Незакрита тут — одноразова, чия подія застрягла в `needs_attention`/
# `executing`. Повтор №n — НОВА подія квитанції (ключ від due + «#renudge<n>»): агент підтверджує
# саме її, а її підтверджена доставка закриває й оригінал (див. run). Codex повтору не має.
RENUDGE_HOURS_DEFAULT = 0.0
RENUDGE_MAX_DEFAULT = 2
# Agent-readable operational log: the worker is an EXTERNAL process the agent cannot
# see (journald is root-only). Without this file the agent has no ground truth for
# "why didn't my reminder fire?" and resorts to guessing. Every wake / not-ready skip /
# self-heal is recorded here so the agent can diagnose itself instead of fabricating.
LOG_FILE = AGENT_DIR / "logs" / "vikunja-reminder.log"
LOG_MAX_BYTES = 262_144  # ~256 KB ring; trim to last half when exceeded
# Скільки воркер може мовчати, поки це ще норма. Таймер тікає щохвилини, тож усе
# понад ~10 хв означає, що процес не працював. Без цього простій не лишав би сліду,
# бо єдиний запис у лог робиться при спрацюванні. Тому простій сам себе називає.
WORKER_GAP_ALERT_SEC = 600


def agent_tz(env):
    """IANA tz from AGENT_TIMEZONE; UTC on missing/invalid."""
    try:
        return ZoneInfo(env.get("AGENT_TIMEZONE") or "UTC")
    except Exception:
        return ZoneInfo("UTC")


def _parse_local(due, tz):
    """ISO due (Z / offset / naive-as-UTC) → aware datetime in tz; fallback now."""
    try:
        d = datetime.fromisoformat((due or "").replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(tz)
    except Exception:
        return datetime.now(tz)


def _fmt_utc(d):
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _advance_weekday(due, days, tz, now_l):
    """Next strictly-future datetime whose local isoweekday ∈ days, keeping the
    local time-of-day of `due`. Each candidate is rebuilt from date + time in tz,
    so DST transitions keep wall-clock time correct."""
    d = _parse_local(due, tz)
    h, mi, s = d.hour, d.minute, d.second
    cur = d.date()
    for _ in range(3660):                        # ~10y safety bound
        cand = datetime(cur.year, cur.month, cur.day, h, mi, s, tzinfo=tz)
        if cand > now_l and cand.isoweekday() in days:
            return _fmt_utc(cand)
        cur = cur + timedelta(days=1)
    return _fmt_utc(now_l + timedelta(days=1))    # unreachable in practice


def _advance_monthly(due, dom, tz, now_l):
    """Next strictly-future occurrence of day-of-month `dom` (clamped to the month's
    length), keeping local time-of-day of `due`."""
    d = _parse_local(due, tz)
    h, mi, s = d.hour, d.minute, d.second
    y, mo = d.year, d.month
    for _ in range(48):                           # ≤4y bound
        day = min(dom, calendar.monthrange(y, mo)[1])
        cand = datetime(y, mo, day, h, mi, s, tzinfo=tz)
        if cand > now_l:
            return _fmt_utc(cand)
        mo += 1
        if mo > 12:
            mo, y = 1, y + 1
    return _fmt_utc(now_l + timedelta(days=1))     # unreachable in practice


def _advance_next(task, tz):
    """Pattern-aware next-due dispatcher; legacy +repeat_after when no rep: pattern."""
    pat = task_rep_pattern(task)
    due = task.get("due_date", "")
    if pat and pat["kind"] == "weekday" and pat["days"]:
        return _advance_weekday(due, pat["days"], tz, datetime.now(tz))
    if pat and pat["kind"] == "monthly":
        return _advance_monthly(due, pat["dom"], tz, datetime.now(tz))
    return _advance_due(due, task.get("repeat_after") or 0)


def _due_weekday_allowed(task, tz):
    """False only when a weekday pattern exists and the due lands off its day set."""
    pat = task_rep_pattern(task)
    if not (pat and pat["kind"] == "weekday" and pat["days"]):
        return True
    return _parse_local(task.get("due_date", ""), tz).isoweekday() in pat["days"]


def load_owners() -> list:
    """Реєстр людей, до яких агент має право адресувати нагадування.

    Файл `data/owners.json`, формат — список:
        [{"key": "alice", "name": "Alice", "chat_id": "111111111", "primary": true},
         {"key": "bob", "name": "Bob", "chat_id": "222222222"}]

    Нема файлу — нема реєстру, і воркер поводиться рівно як раніше: єдиний адресат
    TELEGRAM_OWNER_ID. Саме тому агент з одним власником нічого не помічає.
    """
    try:
        data = json.loads(OWNERS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []
    if isinstance(data, dict):
        data = data.get("owners") or []
    out = []
    if not isinstance(data, list):
        return out
    for o in data:
        if not isinstance(o, dict):
            continue
        key = str(o.get("key") or "").strip().lower()
        chat = str(o.get("chat_id") or o.get("chatId") or "").strip()
        if not key or not chat:
            continue
        out.append({"key": key, "chat_id": chat,
                    "name": str(o.get("name") or key),
                    "primary": bool(o.get("primary"))})
    return out


def label_value(labels, prefix: str):
    """Значення першого лейбла з цим префіксом, у нижньому регістрі. Інакше None."""
    for lb in labels or []:
        t = (lb.get("title") or "").strip().lower()
        if t.startswith(prefix) and len(t) > len(prefix):
            return t[len(prefix):].strip()
    return None


def recipient_for(task, owners, fallback_chat: str):
    """(chat_id, ім'я) адресата нагадування.

    Порядок: лейбл `chat:<id групи>` → ця група, якщо її пускає access.json; лейбл
    `for:<key>` → людина з реєстру; інакше — той, кого реєстр позначив `primary`; інакше
    TELEGRAM_OWNER_ID. Невідомий ключ чи чужа група НЕ мовчить: падає у fallback,
    бо нагадування, яке нікуди не пішло, гірше за нагадування не тій людині — і в лог
    лягає рядок про це.
    """
    chat = label_value(task.get("labels"), CHAT_PREFIX)
    if chat:
        acl = chat_acl.load(TG_STATE_DIR)
        if acl and chat in acl["groups"]:
            return chat, "група"
        _log(f"task #{task.get('id')}: лейбл '{CHAT_PREFIX}{chat}' — не дозволена група "
             f"(немає в groups access.json) — шлю за звичайним адресатом")
    who = label_value(task.get("labels"), FOR_PREFIX)
    if who:
        for o in owners:
            if o["key"] == who:
                return o["chat_id"], o["name"]
        _log(f"task #{task.get('id')}: лейбл '{FOR_PREFIX}{who}' немає в data/owners.json "
             f"— шлю власнику за замовчуванням")
    for o in owners:
        if o["primary"]:
            return o["chat_id"], o["name"]
    return fallback_chat, ""


def load_env() -> dict:
    env: dict = {}
    f = AGENT_DIR / ".env"
    if f.exists():
        for line in f.read_text().splitlines():
            s = line.strip()
            if "=" in s and not s.startswith("#"):
                k, v = s.split("=", 1)
                env[k.strip()] = v.strip().strip('"\'')
    return {**os.environ, **env}


def _json_req(url: str, method: str = "GET", body=None, headers: dict | None = None):
    headers = headers or {}
    data = json.dumps(body).encode() if body is not None else None
    if data:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())
    except Exception as e:
        print(f"[vikunja] {method} {url}: {e}", file=sys.stderr)
        return None


def _stored_token(env: dict) -> str:
    """Credentials to fall back on when a fresh login is impossible.

    `VIKUNJA_TOKEN` is what setup wrote at provisioning time — a LOGIN JWT that Vikunja
    expires ~10 minutes later. It is therefore dead on every box older than an hour, and
    an agent that curls with it gets a 401 that reads like a broken installation (the agent
    takes that 401 for "the whole reminder system is down"). `VIKUNJA_API_TOKEN` is the long-lived `tk_...` one
    that start_mcp.sh already uses, so it goes first.
    """
    return env.get("VIKUNJA_API_TOKEN", "") or env.get("VIKUNJA_TOKEN", "")


def get_jwt(env: dict) -> str:
    u = env.get("VIKUNJA_USERNAME", "")
    p = env.get("VIKUNJA_PASSWORD", "")
    base = env.get("VIKUNJA_URL", "").rstrip("/")
    if not u or not base:
        return _stored_token(env)
    r = _json_req(f"{base}/api/v1/login", "POST", {"username": u, "password": p})
    return r["token"] if r and "token" in r else _stored_token(env)


def vikunja(env: dict, method: str, path: str, body=None):
    base = env.get("VIKUNJA_URL", "").rstrip("/")
    return _json_req(
        f"{base}/api/v1{path}", method, body,
        {"Authorization": f"Bearer {env['_jwt']}"},
    )


# How late a RECURRING occurrence may still be delivered. A recurring reminder is pinned to a
# time of day ("щодня о 19:00 за Europe/Kyiv"), so firing one hours after its slot is not a late
# reminder — it is a wrong one, and it lands on top of the same day's real firing.
#
# Example: yesterday's 19:00 slot was undeliverable all day; the moment the cause was fixed the
# backlog fired at 17:19 and the real slot fired again at 19:00 — the owner got the same greeting
# twice in 101 minutes. Nothing in the recurrence maths was wrong; there was simply no notion of
# "too late to be worth sending".
STALE_GRACE_MAX_SEC = 3600


def slot_grace(rep: int) -> int:
    """Grace window for a recurring slot: a quarter of its period, capped at an hour.

    Daily → 1 h (a restart or a few "session not ready" retries still get through); hourly →
    15 min. Floored at 5 min so a very short cadence stays deliverable at all.
    """
    rep = rep if rep and rep > 0 else 86400
    return max(300, min(rep // 4, STALE_GRACE_MAX_SEC))


# Догонка пропущеного слота. Буває, що сесія годинами відповідає на будіння «You've hit your
# weekly limit» / «session limit». Слоти минають поза slot_grace і йдуть під STALE — після
# відновлення агент їх просто не бачить, хоча користувач чекав саме на них. Тому за замовчуванням пропущений слот доставляється пізніше, з позначкою ДОГОНКА
# (агент сам вирішує, чи час-привʼязане ще має сенс), але не пізніше половини періоду і не
# пізніше 12 год — так догонка ніколи не сідає поруч зі справжнім наступним запуском
# (вчорашнє «Добрий вечір» о 17:19 і сьогоднішнє о 19:00).
#   • лейбл `catchup`   — вікно 7 днів (тижневі звіти);
#   • лейбл `nocatchup` — ніколи, лише STALE SLOT, як було до 30.11;
#   • `timer` / `worker:` — сесія їх не виконує, вікна немає (поведінка як була).
def catchup_window(task, rep: int) -> float:
    """Скільки секунд після слота повторювану задачу ще доставляємо із запізненням."""
    labels = {(lb.get("title") or "").strip().lower() for lb in (task.get("labels") or [])}
    if NOCATCHUP_LABEL in labels:
        return 0
    if CATCHUP_LABEL in labels:
        return CATCHUP_MAX_SEC
    if TIMER_LABEL in labels or any(lb.startswith(WORKER_LABEL_PREFIX) for lb in labels):
        return 0
    rep = rep if rep and rep > 0 else 86400
    return min(CATCHUP_DEFAULT_MAX_SEC, rep // 2)


def wants_catchup(task, age: float, rep: int = 86400) -> bool:
    """True when a stale recurring slot must still be delivered late."""
    return age <= catchup_window(task, rep)


def slot_age(due: str, now: datetime | None = None) -> float:
    """Seconds the slot is past due; 0.0 when it is future or unreadable."""
    now = now or datetime.now(timezone.utc)
    try:
        d = datetime.fromisoformat((due or "").replace("Z", "+00:00"))
    except Exception:
        return 0.0
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return max(0.0, (now - d).total_seconds())


def has_due(s: str) -> bool:
    """False for «без терміну». Vikunja віддає таку задачу не порожнім рядком, а
    `0001-01-01T00:00:00Z` — і для is_due() це «прострочено дві тисячі років тому»: задача без
    дати будила сесію одразу після створення."""
    if not s:
        return False
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).year > 1900
    except Exception:
        return False


def is_due(s: str) -> bool:
    if not has_due(s):
        return False
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")) <= datetime.now(timezone.utc)
    except Exception:
        return False


def fetch_all_tasks(env: dict, project_id) -> list:
    """Every task in the project, paged.

    Vikunja caps a page at 50 and IGNORES `limit`/`per_page` above it, so a single GET
    returns only the first 50 — and DONE tasks count toward that window. On a project with
    a backlog, a freshly created reminder sits past the cutoff, is never seen, and never
    fires; nothing appears in the log because from the worker's side the task simply does
    not exist.
    """
    out: list = []
    page = 1
    while page <= 100:            # safety backstop against a runaway loop
        batch = vikunja(env, "GET", f"/projects/{project_id}/tasks?page={page}&per_page=50") or []
        if not batch:
            break
        out.extend(batch)
        if len(batch) < 50:
            break
        page += 1
    return out


def _project_exists(env: dict, project_id) -> bool:
    """Is this project actually on this Vikunja instance?

    Told apart from "the project is empty" on purpose: fetch_all_tasks turns any HTTP
    failure into [], so without this check a 404 and a cleared backlog look identical.
    """
    return isinstance(vikunja(env, "GET", f"/projects/{project_id}"), dict)


def _discover_project(env: dict) -> str:
    """The first real project on the instance — what a blank VIKUNJA_PROJECT_ID falls back to."""
    for p in sorted(vikunja(env, "GET", "/projects") or [], key=lambda x: x.get("id", 0)):
        if not p.get("is_archived") and p.get("id", 0) > 0:
            return str(p["id"])
    return ""


def _task_update(env, task, **changes):
    """Change fields on a task without losing the rest of it.

    Vikunja treats POST /tasks/{id} as a REPLACE, not a patch: anything absent from the body
    is cleared. The worker advanced due dates with a four-field body, so the first firing of
    a recurring task wiped its description — and the description is the only place the
    contract lives (what to run, where to deliver, how to check). The next wake-up then
    arrived with nothing but a title, and the agent improvised.
    """
    body = dict(task)
    body.pop("labels", None)               # labels have their own endpoint
    body["id"] = task["id"]
    body.update(changes)
    return vikunja(env, "POST", f"/tasks/{task['id']}", body)


def _advance_due(due: str, rep: int) -> str:
    """Next occurrence STRICTLY in the future, preserving the original time-of-day cadence."""
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    try:
        d = datetime.fromisoformat((due or "").replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
    except Exception:
        d = now
    if rep <= 0:
        rep = 86400
    while d <= now:
        d = d + timedelta(seconds=rep)
    return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def periods_missed(due: str, rep: int, now: datetime | None = None) -> int:
    """Скільки спрацювань ПРОПУЩЕНО, перш ніж дійшли до найближчого майбутнього.

    Нормальний хід — 0: задача спрацювала вчасно, дедлайн зсунувся на один період.
    Все, що більше нуля, означає, що воркер не працював у ці вікна, а `_advance_due`
    мовчки перемотав через них (`while d <= now`). Так простій стає невидимим: у логу
    стоїть «due advanced», ніби все гаразд, а кілька запусків просто не пішли.
    """
    from datetime import timedelta
    now = now or datetime.now(timezone.utc)
    try:
        d = datetime.fromisoformat((due or "").replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
    except Exception:
        return 0
    if rep <= 0:
        rep = 86400
    missed = 0
    while d <= now:
        d += timedelta(seconds=rep)
        missed += 1
    return max(0, missed - 1)   # перший крок — це штатний зсув, а не пропуск


# session_ready lives in _shared/waker.py. This file was the ORIGINAL — the other three
# wakers each kept a hand-copied clone of these two functions ("copy of reminder_worker
# inject"), so every fix made here stopped at this file.


def wake_session(session: str, text: str) -> bool:
    """Inject text as a prompt into the running tmux session."""
    return _wake_session(session, text, _log)


# ── Codex delivery ──────────────────────────────────────────────────────────────────────────
# On Codex there is NO Claude tmux session to inject into (the CC session is dormant). incursa
# has no external inject API and keeps its state in memory, so a reminder cannot be queued into
# the live Codex conversation from outside. Instead — gated behind REMINDER_HARNESS=codex, set
# ONLY by a dedicated codex reminder unit, so the Claude Code path is unchanged
# — the worker: (1) has Codex FORMULATE the reminder in the agent's own voice (persona from
# AGENTS.md), then (2) posts it to Telegram itself (bot API), (3) mirrors it into mempalace so the
# ongoing Codex conversation keeps the reminder in its history, and (4) does the "reminded" /
# recurrence bookkeeping the CC agent would have done via MCP. Same Vikunja polling, patterns,
# recipients and recurrence-ownership as the CC path; only the delivery differs.
IS_CODEX = os.environ.get("REMINDER_HARNESS") == "codex"


def _tg_send(token: str, chat_id: str, text: str, event=None) -> bool:
    if not token or not chat_id or not text:
        return False
    for i in range(0, len(text), 4000):  # Telegram hard cap 4096
        if event and i < int(event.get("sent_chars", 0)):
            continue
        part = text[i:i + 4000]
        r = _json_req(f"https://api.telegram.org/bot{token}/sendMessage", "POST",
                      {"chat_id": chat_id, "text": part})
        if not (r and r.get("ok")):
            return False
        if event is not None:
            event["sent_chars"] = i + len(part)
            event["message_id"] = (r.get("result") or {}).get("message_id")
            receipts.write(AGENT_DIR, event)
    return True


def _mempalace_ingest(chat_id: str, text: str, username: str) -> None:
    """Best-effort: record the outbound reminder in mempalace so the Codex conversation keeps it
    in history (the user replying to a reminder then has context). Never fails the delivery."""
    url = os.environ.get("MEMPALACE_URL")
    if not url:
        return
    _json_req(f"{url.rstrip('/')}/ingest", "POST",
              {"chat_id": chat_id, "username": username, "direction": "out",
               "text": text, "ts": int(time.time() * 1000)})


def _codex_formulate(prompt: str, workspace: str) -> str:
    """Execute the scheduled contract with Codex; worker delivers the final answer separately."""
    import subprocess
    cmd = ["codex", "exec", "--json", "--skip-git-repo-check",
           "--dangerously-bypass-approvals-and-sandbox", "-C", workspace, prompt]
    try:
        # stdin=DEVNULL, not inherited: otherwise codex announces "Reading additional input from
        # stdin..." and waits to append it as a `<stdin>` block — harmless under systemd, where
        # stdin is already null, but a hang anywhere stdin is a pipe nobody closes.
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=180,
                           stdin=subprocess.DEVNULL,
                           env={**os.environ, **{k: v for k, v in load_env().items() if isinstance(v, str)},
                                "HOME": str(AGENT_DIR)})
    except Exception as e:
        _log(f"codex formulate failed to launch: {e}")
        return ""
    if p.returncode != 0:
        _log(f"codex execution failed (rc={p.returncode}); result not delivered")
        return ""
    answer, last_event = "", ""
    for line in (p.stdout or "").splitlines():  # --json: one event per line
        line = line.strip()
        if not line:
            continue
        try:
            o = json.loads(line)
        except Exception:
            continue
        last_event = line
        # GROUND TRUTH, codex-cli 0.145:
        #   {"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"…"}}
        # The shapes below — payload/phase=final_answer, or `text` at the event root — were written
        # from assumption and match NOTHING this CLI emits, so EVERY reminder logged "no final
        # answer (rc=0)" and was silently never delivered. They stay as fallbacks for other builds.
        item = o.get("item") or {}
        if o.get("type") == "item.completed" and item.get("type") == "agent_message":
            answer = (item.get("text") or "").strip() or answer
            continue
        pl = o.get("payload", o) or {}
        if pl.get("type") == "agent_message" and pl.get("phase") == "final_answer":
            answer = (pl.get("message") or "").strip() or answer
        elif o.get("type") == "item.completed" and (pl.get("text") or pl.get("message")):
            answer = (pl.get("text") or pl.get("message") or "").strip() or answer
    if not answer:
        # Log the LAST event as well: when codex changes its event schema again, that one line is
        # the difference between a one-minute fix and another silent outage.
        _log(f"codex formulate: no final answer (rc={p.returncode}) — "
             f"stderr={(p.stderr or '')[-120:]} last_event={last_event[:200]}")
    return answer


def _renudge_due(env: dict, task: dict, st: dict, now: float) -> int:
    """Номер повторного нагадування (1, 2, …) для застряглої одноразової задачі, або 0.

    Кличеться лише для одноразової, чия подія в `needs_attention`/`executing`: воркер уже здався,
    а задача відкрита. Рахуємо від останнього РУХУ: зміни задачі у Vikunja (`updated`), останнього
    будіння (`last`) і попереднього повтору (`renudged_at`). Задача, яку агент чіпав (дописав опис,
    переставив due), не смикається — лише та, що лежить без руху довше за поріг.
    Без REMINDER_RENUDGE_HOURS (або з нулем / сміттям) завжди 0 — воркер поводиться як раніше.
    """
    try:
        hours = float(env.get("REMINDER_RENUDGE_HOURS") or RENUDGE_HOURS_DEFAULT)
        limit = int(env.get("REMINDER_RENUDGE_MAX") or RENUDGE_MAX_DEFAULT)
    except ValueError:
        return 0
    if not hours > 0:                       # 0, мінус і NaN — вимкнено
        return 0
    done_n = int(st.get("renudges") or 0)
    if done_n >= limit:
        return 0
    try:
        d = datetime.fromisoformat((task.get("updated") or "").replace("Z", "+00:00"))
        if d.tzinfo is None:                # як скрізь у файлі: наївна дата = UTC
            d = d.replace(tzinfo=timezone.utc)
        upd = d.timestamp()
    except (ValueError, OverflowError, OSError):
        upd = 0.0
    last = max(upd, float(st.get("renudged_at") or 0), float(st.get("last") or 0))
    if now - last < hours * 3600:
        return 0
    return done_n + 1


def _renudge_task(task: dict, n: int) -> dict:
    """Задача, від якої береться ключ квитанції повтору №n: id і чат ті самі, due — інший
    (`<due>#renudge<n>`). Тож це окрема подія з нуля (attempts=0, свій created_at), і агент
    підтверджує саме її, а не оригінал, що вже стоїть у needs_attention."""
    return dict(task, due_date=f"{task.get('due_date', '')}#renudge{n}")


def _renudge_confirmed(task: dict, to_chat: str, upto: int) -> str:
    """Ключ підтвердженого повтору серед №1…upto (з найновішого) або ''. Перевіряємо всі, а не
    лише останній: агент міг відповісти на №1, коли воркер уже встиг надіслати №2."""
    for n in range(upto, 0, -1):
        rkey = receipts.event_key(_renudge_task(task, n), to_chat)
        if receipts.read(AGENT_DIR, rkey).get("status") == "delivered":
            return rkey
    return ""


def _mark_reminded_label(env: dict, task: dict) -> None:
    """One-off tasks: the CC agent adds the 'reminded' label via MCP after delivery; on Codex the
    worker does it (Codex has no MCP). Find-or-create the label, then attach it to the task.

    Already labelled → nothing to do. The «delivered» branch runs before the «skip reminded one-offs»
    check, so without this guard every tick re-PUT the label and Vikunja answered 400 (code 8001,
    «This label already exists on the task»): a few old one-offs produced hundreds of errors
    an hour in the log over pure noise."""
    if any((lb.get("title") or "") == REMINDED_LABEL for lb in (task.get("labels") or [])):
        return
    tid = task["id"]
    labels = vikunja(env, "GET", "/labels") or []
    lid = next((l["id"] for l in labels if (l.get("title") or "") == REMINDED_LABEL), None)
    if lid is None:
        made = vikunja(env, "PUT", "/labels", {"title": REMINDED_LABEL})
        lid = (made or {}).get("id")
    if lid is not None:
        vikunja(env, "PUT", f"/tasks/{tid}/labels", {"label_id": lid})


def deliver_codex(env: dict, task: dict, to_chat: str, to_name: str, is_recurring: bool) -> bool:
    """Execute once, checkpoint the result, then resume Telegram delivery independently."""
    workspace = os.environ.get("CODEX_WORKSPACE") or str(AGENT_DIR / "codex-workspace")
    event = receipts.prepare(AGENT_DIR, task, to_chat)
    if event.get("status") == "delivered":
        return True
    if event.get("status") in ("executing", "needs_attention"):
        _log(f"PENDING #{task['id']}: interrupted execution; inspect before rerunning")
        return False
    text = event.get("result", "")
    if not text:
        descr = re.sub(r"<[^>]+>", "", (task.get("description") or "").strip())
        prompt = (
            f"СИСТЕМА-НАГАДУВАННЯ: настав час задачі «{task.get('title', '')}» (#{task['id']}). "
            + (f"Опис (контракт): {descr}. " if descr else "")
            + f"Робочий каталог команд і локальних skills: {AGENT_DIR}. "
            "Цей worker-запуск має shell: прочитай інструкції потрібного skill з цього каталогу. "
            + "Якщо контракт вимагає виконати дію/команду — виконай її доступними інструментами "
            "та перевір результат. Не замінюй виконання нагадуванням про команду. "
            "Якщо це лише нагадування людині — сформулюй його своїм голосом. "
            "Якщо потрібний інструмент недоступний чи команда впала — чесно поверни причину, "
            "не заявляй успіх. Поверни кінцевий результат для адресата українською. "
            "Доставку цього тексту в Telegram виконає worker. Сам не надсилай його повторно."
        )
        event["status"] = "executing"
        receipts.write(AGENT_DIR, event)
        text = _codex_formulate(prompt, workspace)
        if not text:
            event["status"] = "needs_attention"
            receipts.write(AGENT_DIR, event)
            _log(f"PENDING #{task['id']}: execution outcome unknown; no automatic action replay")
            return False
        event.update(status="result_ready", result=text)
        receipts.write(AGENT_DIR, event)
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    if not _tg_send(token, to_chat, text, event):
        _log(f"codex reminder #{task['id']}: send failed; cached result retained")
        return False
    event.update(status="delivered", delivered_at=time.time())
    receipts.write(AGENT_DIR, event)
    _mempalace_ingest(to_chat, text, env.get("BOT_USERNAME", ""))
    return True


# ── Сесія в ліміті: нагадування шле сам воркер ─────────────────────────────────────────────
# Буває, що воркер будить одноразові нагадування вчасно, але сесія на кожне будіння за секунду
# відповідає синтетичним «You've hit your weekly limit» / «session limit» (акаунт у ліміті).
# Три будіння → `needs_attention`, а коли сесія ожила, нагадування приходять із запізненням.
# Нагадування — це годинник: «о 14:00» о 15:21 нікому не потрібне. Тож коли сесія ВІДМОВИЛА
# будінню помилкою API, а не просто зайнята, воркер сам шле назву задачі ботом агента.
#   • лише одноразові (повторювані — це часто контракти з командами, назва їх не заміняє);
#   • лише коли після будіння в транскрипті є помилка API і немає жодної нормальної відповіді
#     моделі (зайнята чи повільна сесія не рахується);
#   • у messages.db не пишемо: рядок `out` читається як «агент відповів», і справжнє питання
#     власника не повернулось би агенту;
#   • подію НЕ закриваємо: назва — лише сигнал «час настав». Після відновлення сесію
#     будимо як звичайно, з запискою, що назву вже надіслано (в одноразової може бути опис
#     з ДІЄЮ, і «⏰ назва» її не заміняє). Просте нагадування агент закриває
#     `--silent`, нічого не дублюючи.
# Вимкнути на агенті: REMINDER_LIMIT_FALLBACK=off у .env.
FALLBACK_TAIL_BYTES = 262_144

# ── Сесія в ліміті: не палити спроби, а чекати ─────────────────────────────────────────────
# Воркер будить кожну задачу до трьох разів з інтервалом 10 хв; якщо сесія на кожне будіння
# відповідає синтетичною помилкою (ліміт / thrashing), а `session_ready` дивиться лише на екран
# tmux — сесія в ліміті стоїть на порожньому промпті й виглядає готовою. Три відмови = три
# «спроби» → needs_attention → повторювані слоти йдуть під STALE PENDING, одноразові зависають, і
# після відновлення сесії ніхто нічого не виконує. Тому:
#   • відмова помилкою API — не спроба: attempts повертаємо (`refused` рахує їх окремо);
#   • поки найновіша відповідь моделі в транскрипті — помилка API, молодша за REFUSED_HOLD_SEC,
#     нікого не будимо (HOLD); після цього — одне пробне будіння за тік;
#   • коли сесія ожила, пропущене йде звичайним шляхом з позначкою ДОГОНКА (catchup_window).
REFUSED_HOLD_SEC = 15 * 60
LATE_ONEOFF_SEC = 30 * 60     # одноразова, запізніла більше — з позначкою ДОГОНКА
MAX_REFUSED_REFUNDS = 200     # ~2 доби пробних будінь; далі відмова знову рахується спробою


def session_blocked() -> tuple[str, float]:
    """(текст помилки, час) — якщо НАЙНОВІША відповідь моделі в свіжих транскриптах є помилкою
    API (ліміт, thrashing); інакше ('', 0). Будь-яка нормальна відповідь після неї знімає блок."""
    try:
        files = sorted((AGENT_DIR / ".claude" / "projects").glob("*/*.jsonl"),
                       key=lambda p: p.stat().st_mtime, reverse=True)[:3]
    except OSError:
        return "", 0.0
    best_ts, best = 0.0, None
    for path in files:
        try:
            with path.open("rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(max(0, size - FALLBACK_TAIL_BYTES))
                lines = fh.read().decode("utf-8", "replace").splitlines()[1:]
        except OSError:
            continue
        for raw in lines:
            if '"assistant"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if entry.get("type") != "assistant":
                continue
            ts = _entry_ts(entry)
            if ts >= best_ts:
                best_ts, best = ts, entry
    if not best or best.get("isApiErrorMessage") is not True:
        return "", 0.0
    content = (best.get("message") or {}).get("content")
    text = ""
    if isinstance(content, list):
        text = " ".join(str(b.get("text", "")) for b in content
                        if isinstance(b, dict) and b.get("type") == "text")
    return (" ".join(text.split())[:160] or "API error"), best_ts


def _fallback_enabled(env: dict) -> bool:
    return str(env.get("REMINDER_LIMIT_FALLBACK", "on")).strip().lower() not in ("0", "off", "false", "no")


def _entry_ts(entry: dict) -> float:
    stamp = entry.get("timestamp")
    if not isinstance(stamp, str):
        return 0.0
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def session_refused_since(since: float) -> str:
    """Текст помилки API, якою сесія відповіла після `since`, або ''.

    '' — якщо після `since` є хоч одна нормальна відповідь моделі (сесія працює, просто ще не
    доробила) або немає жодної. Читаємо кілька свіжих транскриптів: headless `claude -p` пише свій
    файл у ту саму теку, і «найновіший» не завжди живий."""
    if not since:
        return ""
    try:
        files = [p for p in (AGENT_DIR / ".claude" / "projects").glob("*/*.jsonl")
                 if p.stat().st_mtime >= since - 5]
    except OSError:
        return ""
    error, ok = "", False
    for path in sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:3]:
        try:
            with path.open("rb") as fh:
                size = fh.seek(0, 2)
                fh.seek(max(0, size - FALLBACK_TAIL_BYTES))
                lines = fh.read().decode("utf-8", "replace").splitlines()[1:]
        except OSError:
            continue
        for raw in lines:
            if '"assistant"' not in raw:
                continue
            try:
                entry = json.loads(raw)
            except ValueError:
                continue
            if entry.get("type") != "assistant" or _entry_ts(entry) < since - 2:
                continue
            if entry.get("isApiErrorMessage") is True:
                content = (entry.get("message") or {}).get("content")
                text = ""
                if isinstance(content, list):
                    text = " ".join(str(b.get("text", "")) for b in content
                                    if isinstance(b, dict) and b.get("type") == "text")
                error = " ".join(text.split())[:160] or "API error"
            else:
                ok = True
    return "" if ok else error


def fallback_text(task: dict) -> str:
    """Лише назва задачі: її написав сам агент мовою власника, тож службових слів не додаємо."""
    title = " ".join((task.get("title") or "").split())
    return f"⏰ {title}" if title else ""


def _bot_token(env: dict) -> str:
    token = env.get("TELEGRAM_BOT_TOKEN", "")
    if token:
        return token
    try:
        for line in (AGENT_DIR / ".claude" / "channels" / "telegram" / ".env").read_text().splitlines():
            if line.strip().startswith("TELEGRAM_BOT_TOKEN="):
                return line.split("=", 1)[1].strip().strip("\"'")
    except OSError:
        pass
    return ""


def deliver_fallback(env: dict, task: dict, event: dict, to_chat: str, why: str) -> bool:
    """Сесія відмовила будінню помилкою API → надіслати назву задачі ботом. Подія лишається
    відкритою: виконати задачу агент має після відновлення (записка — у промпті будіння)."""
    tid = task["id"]
    text, token = fallback_text(task), _bot_token(env)
    if not (text and token and to_chat):
        _log(f"FALLBACK #{tid}: сесія відмовила («{why}»), а надіслати самому нема чим "
             f"(назва/токен/чат) — чекаю сесію")
        return False
    r = _json_req(f"https://api.telegram.org/bot{token}/sendMessage", "POST",
                  {"chat_id": to_chat, "text": text[:4000]})
    mid = ((r or {}).get("result") or {}).get("message_id") if (r or {}).get("ok") else None
    if not mid:
        _log(f"FALLBACK #{tid}: сесія відмовила («{why}»), пряме надсилання теж не вдалось — "
             f"спробую наступного тіку")
        return False
    mid = int(mid)
    event.update(fallback_mid=mid, fallback_at=time.time(), note=f"сесія відмовила: {why}"[:300])
    receipts.write(AGENT_DIR, event)
    _log(f"FALLBACK #{tid}: сесія відповіла на будіння помилкою «{why}» — назву надіслав сам "
         f"ботом → {to_chat} (message_id {mid}); подія {event['key']} відкрита до відновлення сесії")
    return True


def fallback_note(event: dict, tz) -> str:
    """Записка для будіння після відновлення: назву вже надсилав бот."""
    mid = event.get("fallback_mid")
    if not mid:
        return ""
    at = datetime.fromtimestamp(float(event.get("fallback_at") or 0), tz).strftime("%H:%M")
    return (f"Назву цієї задачі власник уже отримав від бота о {at} (message_id {mid}), поки ти був "
            f"недоступний. Якщо задача — лише нагадування, НЕ надсилай його вдруге: закрий подію "
            f"командою --silent --note \"назву надіслав бот\". Якщо в описі є дія — виконай її зараз. ")


def _complete_occurrence(env, task, tz, cur_rep, pat):
    """Bookkeeping only after confirmed delivery. Retriable independently of execution."""
    if cur_rep > 0 or pat is not None:
        nd = _advance_next(task, tz)
        _task_update(env, task, due_date=nd, done=False,
                     repeat_after=cur_rep or 86400, repeat_mode=0)
    else:
        _mark_reminded_label(env, task)


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except Exception:
        return {}


def save_state(s: dict) -> None:
    try:
        STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        STATE_FILE.write_text(json.dumps(s))
    except Exception as e:
        _log(f"state save error: {e}")


def _log(msg: str) -> None:
    """Append one timestamped line to the agent-readable reminder log (and stderr)."""
    line = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ ") + msg
    print(line, file=sys.stderr)
    try:
        LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
        if LOG_FILE.exists() and LOG_FILE.stat().st_size > LOG_MAX_BYTES:
            tail = LOG_FILE.read_bytes()[-(LOG_MAX_BYTES // 2):]
            LOG_FILE.write_bytes(b"...[trimmed]\n" + tail)
        with LOG_FILE.open("a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _due_future(s: str) -> bool:
    """True only when the due date is strictly in the future (used to decide which tasks
    are worth moving during consolidation — stale/overdue ones are left to be archived)."""
    if not s:
        return False
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")) > datetime.now(timezone.utc)
    except Exception:
        return False


def consolidate_to_mon(env: dict, mon: str) -> None:
    """ENFORCER — keep exactly one active Vikunja project (`mon`) every tick.

    The agent's Vikunja MCP requires a project_id on task_create and has no server-side
    default; a prompt rule alone gets ignored, so this makes single-project MECHANICAL:
      1) set the user's default_project_id to `mon` — Vikunja then routes any no-project
         task there, AND it un-blocks archiving the old Inbox (Vikunja forbids archiving a
         project while it is the user's default: error 3013).
      2) for every OTHER active project (the old Inbox, or any project the agent creates
         despite the ban): move its open, still-future tasks into `mon`, then archive it.
    This is both the one-time backfill (first tick) and the standing guard (every tick).
    Defensive: any failure is logged and swallowed — it must NEVER break the reminder path."""
    try:
        u = vikunja(env, "GET", "/user") or {}
        s = u.get("settings") or {}
        if str(s.get("default_project_id")) != str(mon):
            s2 = dict(s); s2["default_project_id"] = int(mon)
            vikunja(env, "POST", "/user/settings/general", s2)
            _log(f"consolidate: default_project_id -> {mon}")
        others = [p for p in (vikunja(env, "GET", "/projects") or [])
                  if p.get("id", 0) > 0 and not p.get("is_archived") and str(p["id"]) != str(mon)]
        for p in others:
            pid = p["id"]
            moved = 0
            for t in fetch_all_tasks(env, pid):
                if t.get("done"):
                    continue
                # move only tasks still ahead; overdue ones are often already delivered
                # by hand (no 'reminded' label) — moving them would re-fire a stale reminder.
                if not has_due(t.get("due_date", "")) or _due_future(t.get("due_date", "")):
                    vikunja(env, "POST", f"/tasks/{t['id']}", {"id": t["id"], "project_id": int(mon)})
                    moved += 1
            full = dict(p); full["is_archived"] = True
            vikunja(env, "POST", f"/projects/{pid}", full)
            _log(f"consolidate: archived project {pid}({p.get('title')}) moved={moved}")
    except Exception as e:
        _log(f"consolidate error: {e}")


def run(env: dict) -> None:
    # Session name = agent slug (same as tmux session name in start.sh)
    session = env.get("TMUX_SESSION") or env.get("AGENT_NAME") or AGENT_DIR.name
    owner = env.get("TELEGRAM_OWNER_ID", "")
    owners = load_owners()
    project_id = env.get("VIKUNJA_PROJECT_ID", "")
    tz = agent_tz(env)

    if not project_id:
        project_id = _discover_project(env)
    if not project_id:
        return

    # Enforce single-project invariant BEFORE reading tasks (backfill + standing guard).
    consolidate_to_mon(env, project_id)

    tasks = fetch_all_tasks(env, project_id)

    # An empty list has two very different causes and they must not be confused.
    # A project that is genuinely empty is fine; a project that does not exist means
    # every reminder in it is invisible and nothing will ever fire.
    if not tasks and not _project_exists(env, project_id):
        real = _discover_project(env)
        _log(f"PROJECT MISSING: VIKUNJA_PROJECT_ID={project_id} не існує на "
             f"{env.get('VIKUNJA_URL', '?')} — жодне нагадування не спрацює, поки це так")
        if real and real != str(project_id):
            _log(f"PROJECT MISSING: перемикаюсь на знайдений проєкт {real}; "
                 f"виправ VIKUNJA_PROJECT_ID у .env, інакше це повторюватиметься щотіка")
            project_id = real
            tasks = fetch_all_tasks(env, project_id)

    state = load_state()
    now = time.time()
    woke = 0

    # ── Простій самого воркера ────────────────────────────────────────────────
    # Таймер тікає щохвилини, тож розрив між тіками — це не «тиша», а факт, що
    # процес не працював. Раніше такий розрив не лишав НІЯКОГО сліду: лог пишеться
    # лише при спрацюванні, тому довгий простій виглядав би в ньому як
    # звичайна пауза між двома вдалими нагадуваннями.
    hb = state.get("_worker") if isinstance(state.get("_worker"), dict) else {}
    last_tick = float(hb.get("last_tick") or 0)
    if last_tick and now - last_tick > WORKER_GAP_ALERT_SEC:
        gap_min = (now - last_tick) / 60
        _log(f"WORKER GAP: воркер мовчав {gap_min:.0f} хв "
             f"({time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(last_tick))} → зараз) "
             f"— заплановані нагадування у цьому вікні НЕ відпрацювали")
    state["_worker"] = {"last_tick": now, "hold": hb.get("hold")}

    # Сесія відповідає помилкою API (ліміт, thrashing) — див. REFUSED_HOLD_SEC.
    blocked_why, blocked_ts = ("", 0.0) if IS_CODEX else session_blocked()
    hold = bool(blocked_why) and now - blocked_ts < REFUSED_HOLD_SEC
    probe_used, held = False, []

    for task in tasks:
        tid = str(task["id"])
        cur_rep = task.get("repeat_after") or 0
        st = state.get(tid)
        if not isinstance(st, dict):            # migrate old {tid: <float ts>} state format
            st = {"last": float(st)} if st else {}
            state[tid] = st
        prev_rep = int(st.get("rep") or 0)

        # A user edit is authoritative. Never reconstruct recurrence or reopen done tasks.
        if prev_rep > 0 and cur_rep == 0:
            st["cancelled_due"] = task.get("due_date")
        st["rep"] = cur_rep
        if cur_rep == 0 and st.get("cancelled_due") == task.get("due_date"):
            continue

        if task.get("done"):
            continue
        if not is_due(task.get("due_date", "")):
            continue
        pat = task_rep_pattern(task)
        # Once per task, not per tick: the agent reads this log to answer «чому воно так
        # спрацювало», and a schedule that hangs on description text must be visible there.
        if pat is not None and pat.get("src") == "description" and st.get("rep_from_descr") != pat["spec"]:
            st["rep_from_descr"] = pat["spec"]
            _log(f"#{tid}: лейбла rep: на задачі немає — розклад «rep:{pat['spec']}» беру з її опису. "
                 f"Повісь лейбл rep:{pat['spec']} (label_create → label_add_to_task), "
                 f"щоб повтор не тримався на тексті опису")
        to_chat, to_name = recipient_for(task, owners, owner)
        key = receipts.event_key(task, to_chat)
        event = receipts.read(AGENT_DIR, key)
        renudge_no = 0
        # Лічильник повторів належить ОДНІЙ події. Переставили due — це вже нова подія, і її
        # повтори рахуються з нуля (інакше вичерпаний ліміт старого due глушив би новий).
        if st.get("renudge_key") not in (None, key):
            for k in ("renudges", "renudged_at", "renudge_key"):
                st.pop(k, None)
        # Підтверджена доставка повтору закриває й ОРИГІНАЛЬНУ подію: далі звичайна гілка
        # «delivered» повісить `reminded`. Лише для одноразових, які ми справді повторювали.
        if (st.get("renudges") and cur_rep == 0 and pat is None
                and event.get("status") in ("needs_attention", "executing")):
            rkey = _renudge_confirmed(task, to_chat, int(st["renudges"]))
            if rkey:
                event.update(status="delivered", closed_by=rkey)
                receipts.write(AGENT_DIR, event)
                _log(f"#{tid}: повторне нагадування підтверджене ({rkey}) — подію {key} закрито")
        if event.get("status") == "delivered":
            _complete_occurrence(env, task, tz, cur_rep, pat)
            st["status"] = "delivered"
            continue
        if event.get("status") in ("needs_attention", "executing"):
            st["status"] = "needs_attention"
            # Повторювана задача не може висіти на одному слоті вічно: її квитанцію вже ніхто не
            # підтвердить, а без переносу пропадають усі наступні запуски (тиха задача
            # стояла б добами, лог щохвилини писав би PENDING). Цей слот НЕ
            # повторюємо і НЕ рахуємо виконаним — подія лишається needs_attention для розбору,
            # due просто йде на наступний слот, як STALE SLOT нижче.
            if (cur_rep > 0 or pat is not None) and slot_age(task.get("due_date", "")) > slot_grace(cur_rep or 86400):
                old_due = task.get("due_date", "")
                nd = _advance_next(task, tz)
                _task_update(env, task, due_date=nd, done=False,
                             repeat_after=cur_rep or 86400, repeat_mode=0)
                _log(f"STALE PENDING #{tid}: слот {old_due or '?'} без квитанції ({key}) — "
                     f"не повторюю і не закриваю, наступний запуск {nd}")
                continue
            if st.get("pending_logged") != key:
                st["pending_logged"] = key
                _log(f"PENDING #{tid}: outcome requires review; occurrence is NOT completed ({key})")
            # Повтор — лише для одноразової, лише на CC (на Codex повтору немає) і лише коли
            # ввімкнено REMINDER_RENUDGE_HOURS. Не `continue`, а падіння нижче: ті самі ворота, що
            # й у звичайного будіння (reminded, worker:, timer, debounce, session_ready).
            if not IS_CODEX and cur_rep == 0 and pat is None:
                renudge_no = _renudge_due(env, task, st, now)
            if not renudge_no:
                continue
        # STALE-SLOT GATE — recurring only. See slot_grace: an occurrence far past its time of day
        # must be skipped, not delivered late, or it doubles up with the same day's real firing.
        # One-offs are deliberately exempt: a one-off is about its CONTENT, not the clock, and
        # dropping it loses it for good.
        #
        # Skipping must never be quiet — the STALE SLOT line below is the alarm that a plain
        # `while d <= now` rewind never rings.
        catchup_age = 0.0
        if (cur_rep > 0 or pat is not None) and not event:
            old_due = task.get("due_date", "")
            age, grace = slot_age(old_due), slot_grace(cur_rep or 86400)
            if age > grace and wants_catchup(task, age, cur_rep or 86400):
                catchup_age = age
                if st.get("catchup_logged") != old_due:
                    st["catchup_logged"] = old_due
                    _log(f"CATCHUP #{tid}: due {old_due or '?'} пропущено на {age / 3600:.1f} год — "
                         f"доставляю із запізненням один раз (вікно "
                         f"{catchup_window(task, cur_rep or 86400) / 3600:.0f} год)")
            elif age > grace:
                nd = _advance_next(task, tz)
                _task_update(env, task, due_date=nd, done=False,
                             repeat_after=cur_rep or 86400, repeat_mode=0)
                _log(f"STALE SLOT #{tid}: due {old_due or '?'} застарів на {age / 3600:.1f} год "
                     f"(поріг {grace / 3600:.1f} год) — НЕ доставляю, переношу на {nd}")
                continue
        # A weekday-pattern due that drifted onto a disallowed day must NOT fire —
        # realign to the next allowed day and wait for it.
        if not _due_weekday_allowed(task, tz):
            nd = _advance_next(task, tz)
            _task_update(env, task, due_date=nd, done=False, repeat_after=cur_rep or 86400)
            _log(f"realigned #{tid} off disallowed weekday → {nd}")
            continue
        # Skip one-offs already labelled "reminded" (recurring/pattern tasks are never labelled)
        if cur_rep == 0 and pat is None and any(lb.get("title") == REMINDED_LABEL for lb in (task.get("labels") or [])):
            continue
        # Лейбл `worker:<імʼя>` — задачу виконує фоновий виконавець (skills/worker/worker_loop.py):
        # він сам бере її з Vikunja, сам переставляє due або закриває. Будилка її не чіпає взагалі —
        # інакше двоє переставляли б due наввипередки, і виконавець міг би задачу не побачити.
        if any((lb.get("title") or "").strip().lower().startswith(WORKER_LABEL_PREFIX)
               for lb in (task.get("labels") or [])):
            continue
        # Лейбл `timer` — задачу виконує systemd-таймер (skills/scheduled/run_task.py), а не
        # сесія. Тут лише переставляємо due на наступний період, щоб графік у Vikunja лишався
        # правдивим (агент показує його користувачеві), і НЕ будимо агента: черга за чатом
        # могла б затримувати ранкові звіти на години. Одноразову задачу з цим
        # лейблом теж не інжектимо — вона чужа для сесії.
        if any((lb.get("title") or "").strip().lower() == TIMER_LABEL
               for lb in (task.get("labels") or [])):
            if cur_rep > 0 or pat is not None:
                nd = _advance_next(task, tz)
                _task_update(env, task, due_date=nd, done=False,
                             repeat_after=cur_rep or 86400, repeat_mode=0)
                _log(f"#{tid}: лейбл '{TIMER_LABEL}' — виконує таймер, due → {nd}, сесію не буджу")
            continue
        # Сесію вже будили, а вона відповіла помилкою API (ліміт, thrashing): це не спроба —
        # будіння до моделі не дійшло. Одноразовій ще й шлемо назву самі (deliver_fallback).
        if not IS_CODEX and event.get("status") == "awaiting_delivery":
            woke_at = float(event.get("woke_at") or 0)
            why = session_refused_since(woke_at) if woke_at else ""
            refused = int(event.get("refused") or 0)
            if why and event.get("refund_for") != woke_at and refused < MAX_REFUSED_REFUNDS:
                event.update(attempts=max(0, int(event.get("attempts") or 0) - 1),
                             refused=refused + 1, refund_for=woke_at)
                receipts.write(AGENT_DIR, event)
                _log(f"REFUSED #{tid}: сесія відповіла на будіння помилкою «{why}» — спробу не "
                     f"рахую (відмова №{refused + 1}), виконаю, коли сесія оживе")
            if (why and not renudge_no and cur_rep == 0 and pat is None
                    and not event.get("fallback_mid") and _fallback_enabled(env)):
                deliver_fallback(env, task, event, to_chat, why)
            # Повторювана, яку сесія не могла взяти довше за вікно догонки, — далі не чекаємо:
            # наступний слот ближче, ніж цей має сенс. Подію лишаємо для розбору.
            if event.get("refused") and (cur_rep > 0 or pat is not None):
                old_due = task.get("due_date", "")
                age, rep_s = slot_age(old_due), cur_rep or 86400
                if age > max(slot_grace(rep_s), catchup_window(task, rep_s)):
                    event["status"] = "needs_attention"
                    receipts.write(AGENT_DIR, event)
                    nd = _advance_next(task, tz)
                    _task_update(env, task, due_date=nd, done=False,
                                 repeat_after=rep_s, repeat_mode=0)
                    _log(f"STALE REFUSED #{tid}: слот {old_due or '?'} сесія не могла взяти "
                         f"{age / 3600:.1f} год (відмов {event['refused']}) — пізно навіть для "
                         f"догонки, наступний запуск {nd}")
                    st["status"] = "needs_attention"
                    continue
        # Debounce: skip if woken for this task recently
        if now - float(st.get("last") or 0) < WAKE_DEBOUNCE_SEC:
            continue
        # Сесія в ліміті виглядає готовою (порожній промпт), тож екран тут не допоможе: поки свіжа
        # відмова — не будимо взагалі, після REFUSED_HOLD_SEC — одне пробне будіння за тік.
        if not IS_CODEX and blocked_why and (hold or probe_used):
            held.append(tid)
            continue
        # Readiness gate (CC only): inject only if the Claude session is idle at its prompt.
        # On Codex there is no CC session — deliver_codex does its own delivery, no gate needed.
        if not IS_CODEX and not session_ready(session):
            _log(f"task #{tid} due but session '{session}' not ready — retry next tick")
            continue

        is_recurring = cur_rep > 0 or pat is not None
        tail = "НЕ змінюй done, due_date або лейбли: після підтвердженої доставки це зробить worker. "
        late = slot_age(task.get("due_date", ""))
        late_head = ""
        if catchup_age or late > (slot_grace(cur_rep or 86400) if is_recurring else LATE_ONEOFF_SEC):
            when = _parse_local(task.get("due_date", ""), tz).strftime("%d.%m %H:%M")
            late_head = (
                f"⏰ ДОГОНКА: час цієї задачі ({when}) минув {max(late, catchup_age) / 3600:.1f} год "
                f"тому, ти тоді не працював. Спершу перевір у своєму транскрипті, чи не виконав ти її "
                f"вже, — тоді лише підтверди. Інакше виконай зараз повністю, як звичайну, за той період, "
                f"про який задача. Якщо вона привʼязана до моменту, що вже минув, і зараз недоречна "
                f"(привітання, «нагадай за 10 хв до…»), нічого не шли й закрий подію командою "
                f"--silent --note \"пропущено: неактуально\". Причин запізнення власнику не пояснюй. ")
        late_head += fallback_note(event, tz)
        tail = late_head + tail
        renudge_head = ""
        if renudge_no:
            # Префікс повтору йде в `tail`, а не на початок промпта: хуки й REMINDER PROTOCOL
            # впізнають системний тригер за тим, що промпт ПОЧИНАЄТЬСЯ з «СИСТЕМА-НАГАДУВАННЯ:».
            renudge_head = (
                f"⚠ ПОВТОРНЕ НАГАДУВАННЯ №{renudge_no}: задача #{tid} досі відкрита і без підтвердження. "
                f"Або зроби її зараз і підтверди командою нижче, або допиши в опис задачі одним рядком, "
                f"що її блокує і на кого чекаєш — тоді вона не смикатиме. "
                f"«Прийняв» без дії більше не рахується. "
            )
            tail = renudge_head + tail
        # Опис задачі — це КОНТРАКТ: що запустити, куди доставити, як перевірити. Раніше він
        # у промпт не потрапляв, а агенту прямо казали «сформулюй своїм голосом», тож він
        # щоранку писав новий скрипт у scratchpad, а описи стояли порожні — їх ніхто не читав.
        # Тепер опис їде разом із тригером і має пріоритет над імпровізацією.
        # Кому це нагадування. Раніше адресат був у промпті ЛИШЕ в гілці «без опису»,
        # і був жорстко TELEGRAM_OWNER_ID; задача з описом ішла з фразою «маршрутизацію
        # зроби сам», тобто адресата вгадувала модель. На агенті з двома власниками це
        # означало, що нагадування одного власника приходило іншому.
        to_chat, to_name = recipient_for(task, owners, owner)
        to_who = f" ({to_name})" if to_name else ""
        descr = re.sub(r"<[^>]+>", "", (task.get("description") or "").strip())
        if len(descr) > 4000:
            descr = descr[:4000] + " …(обрізано, повний опис — task_get)"
        if descr:
            prompt = (
                "СИСТЕМА-НАГАДУВАННЯ: настав час задачі #%s «%s».%s"
                "--- ОПИС ЗАДАЧІ (контракт, виконуй саме його) ---%s%s%s"
                "--- кінець опису ---%s"
                "Якщо в описі вказано конкретну команду — запусти САМЕ ЇЇ. Не пиши новий скрипт "
                "у scratchpad і не рахуй руками: формати й формули живуть у коді, і саме тому "
                "вони не розʼїжджаються. Якщо опис суперечить твоїй памʼяті — правий опис. "
                "Якщо команда впала — скажи про це власнику, а не підміняй її своїм варіантом. "
                % (tid, task.get("title", ""), _NL2, _NL, descr, _NL, _NL2)
            ) + tail + (
                f" Це системний тригер без channel-тегу. Достав через Telegram reply-тул"
                f" з chat_id={to_chat}{to_who} — саме туди, і нікуди більше."
            )
        else:
            # Опису немає — стара поведінка, інакше задача без контракту просто не спрацює.
            prompt = (
                f"СИСТЕМА-НАГАДУВАННЯ: настав час задачі #{tid}. "
                f"Витягни її через `task_get` (#{tid}), сформулюй нагадування своїм голосом і "
                f"надішли в Telegram через reply-тул (chat_id={to_chat}{to_who}) — "
                f"саме туди, і нікуди більше. "
                f"{tail} "
                f"Це системний тригер без channel-тегу — доставка тільки через reply-тул."
            )
        if IS_CODEX:
            if deliver_codex(env, task, to_chat, to_name, is_recurring):
                _complete_occurrence(env, task, tz, cur_rep, pat)
                st.update(last=now, status="delivered")
                woke += 1
            continue

        # Повтор — НОВА подія квитанції (ключ від due + «#renudge<n>»): attempts=0, і агент
        # підтверджує саме її. З цього місця `key` — ключ події, яку чекаємо від агента; оригінал
        # лишається needs_attention, доки повтор не підтвердять (закриття — вище, біля `event`).
        origin_key = key
        evt_task = task
        if renudge_no:
            evt_task = _renudge_task(task, renudge_no)
            key = receipts.event_key(evt_task, to_chat)
        event = receipts.prepare(AGENT_DIR, evt_task, to_chat)
        if renudge_no and event.get("status") == "delivered":
            # Повтор уже підтверджено, хоч його будіння вважалось невдалим (промпт дійшов): ні
            # перезаписувати квитанцію, ні будити вдруге не можна. Лише фіксуємо номер — оригінал
            # закриє наступний тік (див. біля `event`).
            st.update(renudges=renudge_no, renudged_at=now, renudge_key=origin_key)
            continue
        attempts = int(event.get("attempts", 0))
        if attempts >= MAX_ONEOFF_WAKES:
            event["status"] = "needs_attention"
            receipts.write(AGENT_DIR, event)
            st["status"] = "needs_attention"
            if renudge_no:
                # Номер повтору витрачено, інакше ця гілка крутилась би кожен тік після порогу.
                st.update(renudges=renudge_no, renudged_at=now, renudge_key=origin_key)
            spent = f" (повторне №{renudge_no} витрачено)" if renudge_no else ""
            _log(f"PENDING #{tid}: no delivery receipt after {attempts} wakes; NOT marked reminded{spent}")
            continue
        if attempts:
            prompt = (
                f"СИСТЕМА-НАГАДУВАННЯ: відновлення події {key} для задачі #{tid}. "
                f"Попередній запуск міг уже виконати дію або надіслати результат у chat_id={to_chat}. "
                "Спочатку перевір свій транскрипт, артефакти й історію повідомлень. "
                "НЕ повторюй дію з побічними ефектами, якщо її результат невідомий. "
                "Якщо фінал уже надісланий — лише підтверди його message_id. "
                "Якщо дію ще не починали — прочитай task_get і виконай контракт. "
                "За невизначеності повідом власнику, що саме потребує перевірки. "
            ) + renudge_head + late_head  # без повтору / запізнення — порожні рядки
        prompt += (
            f" Після доставки ФІНАЛЬНОГО результату (не початкового ack) виконай: "
            f"python3 skills/vikunja/reminder_receipt.py --event {key} --message-id <ID_фінального_reply>. "
            "Команда перевіряє реальний outbound у правильний чат. Якщо доставка ще не відбулась, "
            "не підтверджуй. Для багаточастинного результату підтверди лише після всіх частин. "
            "ТИХА задача (опис каже власнику не писати, і писати нема про що): нічого не надсилай, "
            "а коли дія ЗАВЕРШИЛАСЬ, виконай "
            f"python3 skills/vikunja/reminder_receipt.py --event {key} --silent --note \"<що запустив і результат одним рядком>\". "
            "Без цієї команди запуск не закриється і наступний не настане."
        )
        # Persist before wake: a crash cannot silently consume the occurrence.
        event.update(attempts=attempts + 1, status="awaiting_delivery", woke_at=now)
        receipts.write(AGENT_DIR, event)
        st.update(last=now, status="awaiting_delivery")
        save_state(state)
        if wake_session(session, prompt):
            woke += 1
            probe_used = True
            if renudge_no:
                # Номер повтору фіксуємо лише після вдалого будіння: невдале повториться з тим
                # самим номером і тією самою подією (attempts>0 → «відновлення»).
                st.update(renudges=renudge_no, renudged_at=now, renudge_key=origin_key)
                _log(f"re-woke #{tid} (one-off, повторне №{renudge_no}) → {to_chat}{to_who}; "
                     f"awaiting receipt {key}")
            else:
                _log(f"accepted #{tid} → {to_chat}; awaiting receipt {key}")
        else:
            _log(f"wake uncertain #{tid}; retry will reconcile before executing")

    if held and state["_worker"].get("hold") != blocked_ts:
        state["_worker"]["hold"] = blocked_ts
        _log(f"HOLD: сесія відповідає помилкою «{blocked_why}» "
             f"({time.strftime('%H:%M:%SZ', time.gmtime(blocked_ts))}) — не буджу, спроб не витрачаю: "
             f"#{', #'.join(held)}; пробне будіння — через {REFUSED_HOLD_SEC // 60} хв після відмови")
    save_state(state)  # persist recurrence memory + debounce timestamps every tick
    if woke:
        _log(f"woke session '{session}' for {woke} task(s)")


def main() -> None:
    env = load_env()
    if not env.get("VIKUNJA_URL"):
        sys.exit(0)
    env["_jwt"] = get_jwt(env)
    if not env["_jwt"]:
        _log("no token — skip")
        sys.exit(0)
    run(env)


if __name__ == "__main__":
    main()
