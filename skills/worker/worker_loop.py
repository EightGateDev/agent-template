#!/usr/bin/env python3
"""Фоновий виконавець задач агента — окремий `claude -p` на кожну задачу, повз чат.

Навіщо: діалогова сесія, яка виконує довгі задачі всередині тієї самої розмови, що й чат
з людиною, змушує кожну таку задачу чекати в черзі за повідомленнями й читати сотні тисяч
токенів історії заради роботи, якій ця історія не потрібна.
Виконавець бере задачу з Vikunja (лейбл `worker:<імʼя>`), запускає СВІЖИЙ `claude -p`
зі своїм HOME (`/opt/<slug>-<імʼя>`), доставляє результат скриптами (без Telegram-плагіна)
і закриває задачу. Діалогова сесія лишається на розмову.

Один виконавець = одна задача за раз (flock). Кілька виконавців + діалог — це і є
«кілька задач одночасно».

Конфіг: `data/workers.json`. Черга: задачі проєкту Vikunja з лейблом `worker:<імʼя>`,
не done, due <= зараз. Рекурентні (repeat_after > 0) після виконання не закриваються —
due переставляється на наступний період (як у reminder_worker). Збій → 2 спроби, далі
лейбл `needs_attention`, задача агенту «розберись» і (за `alert_policy`) повідомлення
власнику в Telegram. Задача, завелика для одного заходу (таймаут чи стеля ходів), — одна
спроба й одразу агентові: друга її повторила б.

    python3 skills/worker/worker_loop.py writer            # цикл (systemd)
    python3 skills/worker/worker_loop.py writer --once     # один прохід
    python3 skills/worker/worker_loop.py writer --task 31  # конкретна задача, ігноруючи due

Також:
- черга — спершу `priority` задачі (Vikunja 0–5), потім due: «терміново» = priority 4–5;
- `assist` у data/workers.json: вільний виконавець бере задачі чужого лейбла як окремий
  логічний виконавець (`as`: свій HOME, роль, стан і лог), але лише коли до його власної
  задачі більше, ніж таймаут чужої + ASSIST_MARGIN_MIN;
- одну задачу не візьмуть двоє: `data/worker/claims.json` під flock;
- скасування: задача стала done або отримала лейбл `cancel` → прогін зупиняється за
  CANCEL_POLL_S, без повтору й без «⛔ не впорався».
"""
import argparse
import datetime
import fcntl
import glob
import html
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG = os.path.join(AGENT_DIR, "data", "workers.json")
STATE_DIR = os.path.join(AGENT_DIR, "data", "worker")
POLL_SEC = 30
MAX_ATTEMPTS = 2
NEEDS_ATTENTION = "needs_attention"
LABEL = os.path.basename(AGENT_DIR)

# Ліміт підписки — це НЕ провал задачі: інакше дві «спроби» за кілька секунд привели б до
# `needs_attention` (задача втрачена), а повторювана задача переставила б due на завтра і
# загубила сьогоднішній прогін. Тому такий вихід ми розпізнаємо окремо: спробу не рахуємо,
# задачу не чіпаємо, а виконавця ставимо на паузу до часу скидання — після нього черга
# розбереться сама.
LIMIT_RE = re.compile(r"(hit your (weekly|session|usage|5-hour) limit"
                      r"|usage limit reached|limit .{0,20}resets|rate.?limit)", re.I)
RESET_RE = re.compile(r"resets?\s+(?:at\s+)?(?:(\w{3})\s+(\d{1,2}),?\s*)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", re.I)
LIMIT_FALLBACK_MIN = 45          # не розпізнали час скидання — перевіряємо раз на 45 хв
# Час скидання з підказки — лише СТЕЛЯ паузи, не її тривалість. Квота повертається й
# раніше: акаунт могли замінити, або відмова була разовою. Виконавець же проспав би решту
# черги до самого скидання. Тому в паузі раз на LIMIT_PROBE_MIN хвилин робимо крихітний
# запит, і щойно він пройшов — працюємо.
# Повторна відмова одразу після вдалої перевірки подвоює інтервал (до LIMIT_PROBE_MAX_MIN):
# крихітний запит може пройти на крихтах квоти там, де справжня задача ще ні.
# Вкладення ще качається, а задача вже в черзі: людина надіслала альбом, агент за кілька секунд
# поставив задачу, виконавець її взяв — а плагін доклав файли в inbox лише за хвилини. «Не
# знайдено» у задачі, якій менше MEDIA_GRACE_MIN хвилин, означає «ще не готово»: спробу не
# рахуємо, задачу відкладаємо на MEDIA_RETRY_MIN.
MEDIA_NOT_READY_RE = re.compile(r"(media_recall[^.]{0,120}(не знай|не має|нема|404|no stored|not found)"
                                r"|no stored media|не знайш\w* (у|в) (inbox|архів))", re.I)
MEDIA_GRACE_MIN = 20
MEDIA_RETRY_MIN = 3
LIMIT_PROBE_MIN = 10
LIMIT_PROBE_MAX_MIN = 60
CANCEL_LABEL = "cancel"
CANCEL_POLL_S = 20
CLAIM_TTL_S = 2 * 3600           # захоплення вбитого виконавця не тримає задачу вічно
ASSIST_MARGIN_MIN = 5
# Обірваний прогін (юніт виконавця зупинили посеред задачі — наприклад, ядро вбило процес через
# нестачу пам'яті, а systemd з OOMPolicy=stop зупинив увесь юніт разом із claude -p).
# Повтор не одразу після рестарту, а за кілька хвилин: спершу задачу може взяти інший виконавець.
INTERRUPT_RETRY_MIN = 3
INTERRUPT_STALE_H = 24          # старший обрив — лише закрити запис, без повтору й передачі агенту
MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def claude_bin():
    """Шлях до CLI: `claude_bin` у конфігу виконавця, інакше CLAUDE_BIN, інакше `claude` з PATH."""
    return os.environ.get("CLAUDE_BIN") or shutil.which("claude") or "claude"


def env_file():
    out = {}
    try:
        for ln in open(os.path.join(AGENT_DIR, ".env"), encoding="utf-8", errors="replace"):
            ln = ln.strip()
            if "=" in ln and not ln.startswith("#"):
                k, v = ln.split("=", 1)
                out[k] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def now_utc():
    return datetime.datetime.now(datetime.timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_iso(text):
    """Зворотне до iso(). Python 3.10 не читає «Z» через fromisoformat — тому strptime."""
    try:
        return datetime.datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc)
    except (TypeError, ValueError):
        return None


def log(name, msg):
    line = f"{iso(now_utc())} {msg}"
    print(line, flush=True)
    try:
        os.makedirs(os.path.join(AGENT_DIR, "logs"), exist_ok=True)
        with open(os.path.join(AGENT_DIR, "logs", f"worker-{name}.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


# ── Vikunja ─────────────────────────────────────────────────────────────────────

class Vik:
    def __init__(self, env):
        self.url = (env.get("VIKUNJA_URL") or "").rstrip("/")
        self.tok = env.get("VIKUNJA_API_TOKEN") or env.get("VIKUNJA_TOKEN")
        self.project = env.get("VIKUNJA_PROJECT_ID") or "2"

    def req(self, method, path, body=None):
        r = urllib.request.Request(self.url + "/api/v1" + path,
                                   data=json.dumps(body).encode() if body is not None else None,
                                   headers={"Authorization": f"Bearer {self.tok}",
                                            "Content-Type": "application/json"}, method=method)
        with urllib.request.urlopen(r, timeout=30) as x:
            raw = x.read()
            return json.loads(raw) if raw else None

    def tasks(self):
        out = []
        for page in range(1, 60):
            d = self.req("GET", f"/projects/{self.project}/tasks?page={page}&per_page=50")
            if not d:
                break
            out += d
            if len(d) < 50:
                break
        return out

    def label_id(self, title):
        for l in self.req("GET", f"/labels?s={urllib.parse.quote(title)}") or []:
            if l.get("title") == title:
                return l["id"]
        return self.req("PUT", "/labels", {"title": title})["id"]

    def add_label(self, task_id, title):
        try:
            self.req("PUT", f"/tasks/{task_id}/labels", {"label_id": self.label_id(title)})
        except Exception:
            pass

    def update(self, task, **changes):
        body = dict(task)
        body.pop("labels", None)
        body["id"] = task["id"]
        body.update(changes)
        return self.req("POST", f"/tasks/{task['id']}", body)


def has_label(task, title):
    return any((l.get("title") or "").strip().lower() == title for l in (task.get("labels") or []))


def is_due(task):
    d = task.get("due_date") or ""
    if not d or d.startswith("0001"):
        return True
    try:
        due = datetime.datetime.fromisoformat(d.replace("Z", "+00:00"))
    except Exception:
        return False
    if due.tzinfo is None:
        due = due.replace(tzinfo=datetime.timezone.utc)
    return due <= now_utc() or bare_date_today(task, due)


def bare_date_today(task, due):
    """Задача з голою датою («2026-10-05») лежить у Vikunja як 00:00 UTC — для часових поясів
    східніше UTC це вже ранок, а не місцева північ.

    Від місцевої півночі до цього часу «сьогодні» агента вже ця дата, тож передача «на зараз»
    чекала б до ранку. Разова задача на рівно 00:00 UTC місцевого «сьогодні» — на зараз. Рекурентні не чіпаємо: їхній
    due рахує next_due(), а не агент руками.
    """
    if int(task.get("repeat_after") or 0):
        return False
    if (due.utcoffset(), due.hour, due.minute, due.second) != (datetime.timedelta(0), 0, 0, 0):
        return False
    try:
        import zoneinfo
        tz = zoneinfo.ZoneInfo(os.environ.get("AGENT_TIMEZONE") or "UTC")
    except Exception:
        return False
    return due.date() <= now_utc().astimezone(tz).date()


def next_due(task):
    """Наступний due для рекурентної задачі: +repeat_after, поки не в майбутньому."""
    rep = int(task.get("repeat_after") or 0)
    try:
        d = datetime.datetime.fromisoformat((task.get("due_date") or "").replace("Z", "+00:00"))
    except Exception:
        d = now_utc()
    if d.tzinfo is None:
        d = d.replace(tzinfo=datetime.timezone.utc)
    step = datetime.timedelta(seconds=rep or 86400)
    tz = None
    if step % datetime.timedelta(days=1) == datetime.timedelta(0):
        # Добовий крок — за місцевим годинником агента, не +86400 с в UTC: інакше після переходу
        # на літній/зимовий час задача «щодня о 12:00» зсунулась би на годину.
        try:
            import zoneinfo
            tz = zoneinfo.ZoneInfo(os.environ.get("AGENT_TIMEZONE") or "UTC")
        except Exception:
            tz = None
    if tz is None or d > now_utc():
        while d <= now_utc():
            d += step
        return iso(d)
    local = d.astimezone(tz).replace(tzinfo=None)
    while True:
        local += step
        d = local.replace(tzinfo=tz).astimezone(datetime.timezone.utc)
        if d > now_utc():
            return iso(d)


def parse_reset(text, tz_name="UTC"):
    """Час скидання ліміту з тексту Claude → UTC datetime. Не розпізнали — None.

    Формати, які реально приходять: «resets Sep 17, 5pm (Europe/London)», «resets at 3pm»,
    «resets 14:30». Місцева зона — агента, не сервера.
    """
    m = RESET_RE.search(text or "")
    if not m:
        return None
    mon, day, hour, minute, ampm = m.groups()
    try:
        hour = int(hour)
        minute = int(minute or 0)
        if ampm and ampm.lower() == "pm" and hour < 12:
            hour += 12
        if ampm and ampm.lower() == "am" and hour == 12:
            hour = 0
        try:
            import zoneinfo
            tz = zoneinfo.ZoneInfo(tz_name)
        except Exception:
            tz = datetime.timezone.utc
        now_l = datetime.datetime.now(tz)
        if mon and mon.lower()[:3] in MONTHS:
            d = now_l.replace(month=MONTHS[mon.lower()[:3]], day=int(day),
                              hour=hour, minute=minute, second=0, microsecond=0)
            if d < now_l - datetime.timedelta(days=180):
                d = d.replace(year=d.year + 1)
        else:
            d = now_l.replace(hour=hour, minute=minute, second=0, microsecond=0)
            if d <= now_l:
                d += datetime.timedelta(days=1)
        return d.astimezone(datetime.timezone.utc)
    except Exception:
        return None


# ── Claude ──────────────────────────────────────────────────────────────────────

# Лише справжні теги редактора Vikunja. Не `<[^>]+>`: той з'їдав би й плейсхолдери з опису —
# «Підпис: «<назва файлу без розширення>»» дійшов би до виконавця порожнім.
HTML_TAG_RE = re.compile(
    r"</?(?:p|br|hr|a|b|i|u|s|em|strong|code|pre|span|div|ul|ol|li|h[1-6]|blockquote|img|"
    r"mark|del|ins|sub|sup|table|thead|tbody|tr|td|th)(?:\s[^<>]*)?/?>", re.I)


def task_text(raw):
    """Опис задачі Vikunja (HTML) → текст для виконавця; `<назва файлу>` лишається як є."""
    return html.unescape(HTML_TAG_RE.sub("", raw or "")).strip()


# Звіт, який виконавець дописує в опис (`note` у finish): «\n\n--- виконавець «<імʼя>» <час>: ✅ …».
WORKER_NOTE_RE = re.compile(r"\s*--- виконавець «[^»]*» .*\Z", re.S)


def build_prompt(name, wcfg, task):
    descr = task_text(task.get("description"))
    if int(task.get("repeat_after") or 0):
        # Повторювана задача — новий прогін щоразу: старі звіти виконавця в контракт не потрапляють
        # (інакше виконавець прочитає «✅ виконано» й відмовиться: «задача вже виконана й закрита»).
        descr = WORKER_NOTE_RE.sub("", descr)
    me = wcfg.get("role") or name
    return (
        f"{wcfg.get('intro', '')}\n\n"
        # Нотатки в спільній персоні («це робить окремий виконавець, не ця сесія») написано для
        # діалогової сесії; без цього уточнення виконавець прочитає їх про себе й відмовиться.
        f"Ти і є фоновий виконавець «{me}»: цю задачу тобі передали за лейблом `worker:{me}`, "
        f"тож вона твоя. Нотатки в персоні на кшталт «це робить окремий виконавець «{me}», "
        f"не ця сесія» написані для діалогової сесії, а не для тебе: «{me}» — це ти, виконуй.\n\n"
        f"ЗАДАЧА #{task['id']} «{task.get('title', '')}»\n"
        f"--- ОПИС (контракт, виконуй саме його) ---\n{descr}\n--- кінець опису ---\n\n"
        "Правила виконання:\n"
        "1. Спершу прочитай persona/MEMORY.md і ті файли персони, на які посилається опис.\n"
        "2. Є канонічний скрипт — запускай його; новий код у scratchpad не пиши.\n"
        "3. У тебе НЕМАЄ Telegram-плагіна і reply-тула. Усе, що треба надіслати, — тільки "
        "скриптами: канонічні відправники з опису або `python3 skills/_shared/tg_send.py "
        "--chat <id> [--thread <id>] --text … | --video … | --photo … | --file …`. "
        "Слати лише туди, куди сказано в описі; нікому іншому не писати.\n"
        "4. Не змінюй задачі у Vikunja і не чіпай чужі файли.\n"
        "4а. Вкладення з опису шукай через media_recall / inbox. Якщо їх нема, а повідомленню "
        "менше 15 хв — вони ще качаються: зачекай 60 с і спробуй ще, до 5 разів, і лише тоді "
        "пиши RESULT: FAILED з точним переліком message_id, яких бракує.\n"
        "5. Працюй СИНХРОННО: жодних фонових команд, моніторів чи «чекаю на сповіщення» — "
        "довгий крок запускай прямо і чекай його завершення в цьому ж виклику.\n"
        "Довгі скрипти (кілька хвилин) запускай із великим timeout у Bash (наприклад 600000 мс): "
        "дефолтні дві хвилини обриваються, команда падає у фон, і на опитуванні ти втрачаєш "
        "стільки ж часу вдруге.\n"
        "6. Не роби --dry перед бойовим прогоном заради перевірки, якщо скрипт ідемпотентний: "
        "зайвий прохід коштує ті самі хвилини. Перевіряй по JSON, який друкує сам прогін.\n"
        "7. Останнім рядком відповіді напиши: RESULT: <що зроблено, скільки, куди>. "
        "Якщо не вдалось — RESULT: FAILED: <причина одним реченням>. Відповідь без RESULT "
        "вважається провалом, і задача піде на повтор.\n"
    )


def probe_quota(wcfg, env):
    """Крихітний запит тим самим токеном/моделлю, що й задачі. True — квота є."""
    home = wcfg["home"]
    e = dict(os.environ)
    e.update(env)
    e["HOME"] = home
    e.pop("CLAUDECODE", None)
    e.pop("CLAUDE_CODE_ENTRYPOINT", None)
    cmd = [wcfg.get("claude_bin") or claude_bin(), "-p",
           "Reply with the single word OK", "--dangerously-skip-permissions",
           "--output-format", "json", "--max-turns", "1"]
    if wcfg.get("model"):
        cmd += ["--model", wcfg["model"]]
    try:
        p = subprocess.run(cmd, cwd=home, env=e, capture_output=True, text=True, timeout=120)
    except Exception:
        return False
    blob = (p.stdout or "") + " " + (p.stderr or "")
    return p.returncode == 0 and not LIMIT_RE.search(blob)


def sync_credentials(home):
    """Підтягнути свіжі креденшели агента у HOME виконавця перед кожним запуском.

    🔴 Без цього виконавець живе з копією, знятою в день створення: якщо агента перелогінили
    на інший акаунт (або CLI оновив токен), виконавці далі ходили б зі старим токеном і
    отримували б «You've hit your weekly limit» на кожній задачі, хоч квота вже є.

    Джерело правди — файл АГЕНТА; копіюємо тільки якщо вміст інший.
    """
    src = os.path.join(AGENT_DIR, ".claude", ".credentials.json")
    dst = os.path.join(home, ".claude", ".credentials.json")
    try:
        if not os.path.exists(src):
            return False
        a = open(src, "rb").read()
        b = open(dst, "rb").read() if os.path.exists(dst) else b""
        if a == b:
            return False
        tmp = dst + ".tmp"
        with open(tmp, "wb") as f:
            f.write(a)
        os.chmod(tmp, 0o600)
        os.replace(tmp, dst)
        return True
    except OSError:
        return False


def _kill_group(p):
    """Зупинити `claude -p` разом з усім, що він запустив (скрипти, ffmpeg…)."""
    import signal
    for sig, wait in ((signal.SIGTERM, 10), (signal.SIGKILL, 5)):
        try:
            os.killpg(os.getpgid(p.pid), sig)
        except (OSError, ProcessLookupError):
            return
        try:
            p.wait(timeout=wait)
            return
        except subprocess.TimeoutExpired:
            continue


def _run_stoppable(cmd, home, env, timeout_s, should_stop, poll_s=None):
    """Як subprocess.run, але раз на poll_s питає should_stop(): задачу скасували — зупиняємось.

    → (rc, stdout, stderr, why), why ∈ {None, "timeout", "cancel"}.
    """
    poll_s = poll_s or CANCEL_POLL_S
    p = subprocess.Popen(cmd, cwd=home, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, start_new_session=True)
    t0 = time.time()
    while True:
        try:
            out, err = p.communicate(timeout=poll_s)
            return p.returncode, out or "", err or "", None
        except subprocess.TimeoutExpired:
            pass
        except BaseException:
            _kill_group(p)          # SIGTERM виконавцю (SystemExit) — claude -p не лишаємо сиротою
            raise
        why = None
        if time.time() - t0 >= timeout_s:
            why = "timeout"
        else:
            try:
                why = "cancel" if should_stop() else None
            except Exception:
                why = None          # Vikunja не відповіла — це не скасування
        if why:
            _kill_group(p)
            try:
                out, err = p.communicate(timeout=15)
            except Exception:
                out, err = "", ""
            return (124 if why == "timeout" else 130), out or "", err or "", why


def transcript_result(home, sid):
    """Останній текст асистента з рядком RESULT у транскрипті сесії `sid` ("" — нема).

    `--output-format json` віддає лише ОСТАННЄ повідомлення. Буває, що RESULT уже написано, але
    модель розбудило запізніле сповіщення її ж Monitor, і останнім стало «Task already complete —
    final RESULT already reported above.» Раннер бачив би «без рядка RESULT» і слав хибний ⛔.
    """
    for path in glob.glob(os.path.join(home, ".claude", "projects", "*", f"{sid}.jsonl")):
        last = ""
        try:
            for line in open(path, encoding="utf-8"):
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("type") != "assistant":
                    continue
                for b in (r.get("message") or {}).get("content") or []:
                    if isinstance(b, dict) and b.get("type") == "text" and "RESULT:" in (b.get("text") or ""):
                        last = b["text"]
        except OSError:
            continue
        if last:
            return last
    return ""


# Браузер виконавця. agent-browser тримає Chrome у фоновому демоні, який переживає свій прогін, а
# `.agent-browser` у HOME виконавців — симлінк на агентів, тож усі ділили б сесію «default»: новий
# демон перезаписував би сокет старого, і той ставав би сиротою, якої ніхто не закриє (Chrome
# днями тримає гігабайти памʼяті). Тому: своя сесія на виконавця, автозакриття після простою і
# `close` після кожної задачі.
BROWSER_IDLE_MS = "600000"


def _browser_env(name, e):
    e.setdefault("AGENT_BROWSER_SESSION", f"worker-{name}")
    e.setdefault("AGENT_BROWSER_IDLE_TIMEOUT_MS", BROWSER_IDLE_MS)
    return e


def close_browser(name, home, e):
    """Закрити Chrome своєї сесії після задачі (нема agent-browser чи браузера — нічого не робить)."""
    exe = shutil.which("agent-browser", path=e.get("PATH"))
    if not exe:
        return
    try:
        subprocess.run([exe, "close"], cwd=home, env=e, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, timeout=30)
    except Exception as ex:
        log(name, f"agent-browser close: {ex!r}")


def run_claude(name, wcfg, prompt, env, should_stop=None):
    home = wcfg["home"]
    e = dict(os.environ)
    e.update(env)
    e["HOME"] = home
    e.pop("CLAUDECODE", None)
    e.pop("CLAUDE_CODE_ENTRYPOINT", None)
    _browser_env(name, e)
    try:
        return _run_claude(name, wcfg, prompt, e, home, should_stop)
    finally:
        close_browser(name, home, e)


def _run_claude(name, wcfg, prompt, e, home, should_stop):
    cmd = [wcfg.get("claude_bin") or claude_bin(), "-p", prompt,
           "--dangerously-skip-permissions", "--output-format", "json",
           "--max-turns", str(wcfg.get("max_turns", 80))]
    if wcfg.get("model"):
        cmd += ["--model", wcfg["model"]]
    timeout_s = int(wcfg.get("timeout", 2700))
    t0 = time.time()
    timed_out = cancelled = False
    if should_stop is not None:
        rc, out, err, why = _run_stoppable(cmd, home, e, timeout_s, should_stop)
        timed_out, cancelled = why == "timeout", why == "cancel"
        if timed_out:
            err = err or "таймаут"
    else:
        try:
            p = subprocess.run(cmd, cwd=home, env=e, capture_output=True, text=True,
                               timeout=timeout_s)
            rc, out, err = p.returncode, p.stdout or "", p.stderr or ""
        except subprocess.TimeoutExpired as ex:
            timed_out = True
            rc, out, err = 124, (ex.stdout or b"").decode(errors="replace") if isinstance(ex.stdout, bytes) else (ex.stdout or ""), "таймаут"
    secs = round(time.time() - t0)
    if cancelled:
        return {"rc": rc, "secs": secs, "cost": None, "turns": None,
                "summary": "RESULT: CANCELLED: задачу скасовано (done або лейбл cancel) — прогін зупинено",
                "stderr": (err or "")[-800:], "limited": False, "too_big": False, "reset_at": None,
                "failed": False, "cancelled": True}
    result, cost, turns, sid = "", None, None, None
    try:
        j = json.loads(out)
        result = j.get("result") or ""
        cost = j.get("total_cost_usd")
        turns = j.get("num_turns")
        sid = j.get("session_id")
    except Exception:
        result = out[-3000:]
    m = re.search(r"RESULT:.*$", result, re.S)
    if m is None and sid and not cancelled:
        earlier = transcript_result(home, sid)      # RESULT був раніше, останнім стало інше
        if earlier:
            result = earlier
            m = re.search(r"RESULT:.*$", result, re.S)
    summary = (m.group(0) if m else result[-600:]).strip()
    blob = (result or "") + " " + (err or "")
    limited = bool(LIMIT_RE.search(blob))
    # Без рядка RESULT — це не «зроблено», а обірваний прогін: наприклад, відповідь «Waiting for
    # sender to progress via Monitor notifications.» (модель повісила фоновий монітор і вийшла).
    no_result = m is None and not limited
    # Обрив по стелі ходів — окрема причина: виглядає як «без рядка RESULT», і агент міг би
    # списати це на ліміт підписки. Назва причини має вести до ліку: більший бюджет ходів або
    # менша задача.
    cap = int(wcfg.get("max_turns", 80))
    # Таймаут заходу — та сама «задача завелика», лише інша стеля: `--output-format json` до
    # кінця не друкує нічого, тож причини не видно, а друга спроба наосліп зʼїла б ще стільки ж
    # черги. Розбита на частини така задача проходить значно швидше.
    too_big = False
    if timed_out and not limited:
        summary = (f"RESULT: FAILED: ТАЙМАУТ ЗАХОДУ ({secs} з {timeout_s} с) — задача завелика для "
                   f"одного заходу: розбий її на частини (по ≤ 5 елементів) або підніми timeout у "
                   f"data/workers.json.")
        too_big = True
    elif no_result and turns is not None and turns >= cap:
        summary = (f"RESULT: FAILED: ВИЧЕРПАНО ЛІМІТ ХОДІВ ({turns} з {cap}) — задача завелика "
                   f"для одного заходу: розбий її на частини або підніми max_turns у data/workers.json. "
                   f"Обірвано на: " + summary[-200:])
        too_big = True
    elif no_result:
        summary = "RESULT: FAILED: без рядка RESULT — " + summary[-300:]
    return {"rc": rc, "secs": secs, "cost": cost, "turns": turns, "summary": summary[:1500],
            "stderr": err[-800:], "limited": limited, "too_big": too_big,
            "reset_at": parse_reset(blob, os.environ.get("AGENT_TIMEZONE") or "UTC") if limited else None,
            "failed": rc != 0 or no_result or summary.startswith("RESULT: FAILED")}


# ── одна задача ─────────────────────────────────────────────────────────────────

def load_state(name):
    try:
        return json.load(open(os.path.join(STATE_DIR, f"{name}.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(name, st):
    os.makedirs(STATE_DIR, exist_ok=True)
    tmp = os.path.join(STATE_DIR, f"{name}.json.tmp")
    json.dump(st, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(tmp, os.path.join(STATE_DIR, f"{name}.json"))


def _with_claims(fn):
    """fn(claims) -> (result, changed) під flock — читають і пишуть усі виконавці агента."""
    os.makedirs(STATE_DIR, exist_ok=True)
    path = os.path.join(STATE_DIR, "claims.json")
    with open(os.path.join(STATE_DIR, "claims.lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        try:
            try:
                claims = json.load(open(path, encoding="utf-8"))
            except (OSError, ValueError):
                claims = {}
            out, changed = fn(claims)
            if changed:
                tmp = path + ".tmp"
                json.dump(claims, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
                os.replace(tmp, path)
            return out
        finally:
            fcntl.flock(lk, fcntl.LOCK_UN)


def _held_by_other(claims, tid, name):
    c = claims.get(str(tid))
    if not isinstance(c, dict) or c.get("worker") == name:
        return False
    at = parse_iso(c.get("at"))
    return bool(at and now_utc() - at < datetime.timedelta(seconds=CLAIM_TTL_S))


def claim(tid, name):
    """True — задача тепер наша; False — її вже виконує інший виконавець."""
    def f(claims):
        if _held_by_other(claims, tid, name):
            return False, False
        claims[str(tid)] = {"worker": name, "at": iso(now_utc())}
        return True, True
    return _with_claims(f)


def release(tid, name):
    def f(claims):
        c = claims.get(str(tid))
        if isinstance(c, dict) and c.get("worker") == name:
            claims.pop(str(tid))
            return None, True
        return None, False
    _with_claims(f)


def claimed_by_other(tid, name):
    return _with_claims(lambda claims: (_held_by_other(claims, tid, name), False))


def task_cancelled(vik, tid):
    """Задачу закрили (done) або дали їй лейбл `cancel`, поки виконавець працює."""
    t = vik.req("GET", f"/tasks/{tid}") or {}
    return bool(t.get("done")) or has_label(t, CANCEL_LABEL)


def alert_chat(cfg, env):
    """Кому слати алерти: `alert_chat` з конфігу, інакше власник агента (TELEGRAM_OWNER_ID)."""
    return cfg.get("alert_chat") or env.get("TELEGRAM_OWNER_ID") or os.environ.get("TELEGRAM_OWNER_ID", "")


def tg_alert(env, chat, text):
    tok = env.get("TELEGRAM_BOT_TOKEN")
    if not tok or not chat:
        return
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{tok}/sendMessage",
                               data=urllib.parse.urlencode({"chat_id": chat, "text": text[:3900]}).encode(),
                               timeout=30).read()
    except Exception:
        pass


def handle(name, cfg, wcfg, vik, env, task):
    tid = str(task["id"])
    if not claim(tid, name):
        log(name, f"#{tid}: її вже виконує інший виконавець — пропускаю")
        return
    try:
        _handle_claimed(name, cfg, wcfg, vik, env, task)
    finally:
        release(tid, name)


def _handle_claimed(name, cfg, wcfg, vik, env, task):
    st = load_state(name)
    tid = str(task["id"])
    repeat, lost = recurrence_of(st, task)
    if lost:
        log(name, f"#{tid}: ⚠ повтор задачі зник (repeat_after=0, було {repeat} с) — найчастіше її правили "
                  f"через MCP task_update. Лишаю повторюваною й поверну повтор після прогону")
    rec = st.get(tid) or {"attempts": 0}
    before_attempts = int(rec.get("attempts") or 0)
    rec["attempts"] = before_attempts + 1
    rec["started"] = iso(now_utc())
    st[tid] = rec
    save_state(name, st)
    if sync_credentials(wcfg["home"]):
        log(name, "креденшели агента оновились — підтягнув свіжі у свій HOME")
    log(name, f"#{tid} «{task.get('title', '')[:60]}» — спроба {rec['attempts']}, запускаю claude -p")
    res = run_claude(name, wcfg, build_prompt(name, wcfg, task), env,
                     should_stop=lambda: task_cancelled(vik, task["id"]))
    rec.update(finished=iso(now_utc()), rc=res["rc"], secs=res["secs"], cost=res["cost"],
               turns=res["turns"], summary=res["summary"])
    save_state(name, st)
    log(name, f"#{tid} rc={res['rc']} · {res['secs']}s · turns={res['turns']} · ${res['cost']} · {res['summary'][:500]}")

    if res.get("cancelled"):
        # Скасування — рішення людини, не збій: без повтору, без «⛔ не впорався», без алерту.
        try:
            fresh = vik.req("GET", f"/tasks/{task['id']}") or task
            if not fresh.get("done"):
                vik.update(fresh, done=True, description=(fresh.get("description") or "")
                           + f"\n\n--- виконавець «{name}» {rec['finished']}: ⏹ скасовано, прогін зупинено")
        except Exception as e:
            log(name, f"#{tid}: не зміг позначити скасовану задачу: {e!r}")
        st.pop(tid, None)
        save_state(name, st)
        log(name, f"#{tid}: скасовано — зупинив прогін, повтору не буде")
        return

    if res["limited"]:
        # Квота підписки скінчилась. Задачу НЕ чіпаємо (ні due, ні лейбли), спробу не
        # зараховуємо — вона не була роботою. Ставимо виконавця на паузу до скидання:
        # черга сама забере цю ж задачу, коли квота повернеться.
        until = res["reset_at"] or (now_utc() + datetime.timedelta(minutes=LIMIT_FALLBACK_MIN))
        rec["attempts"] = before_attempts
        rec.update(finished=iso(now_utc()), limited=True, summary=res["summary"])
        st[tid] = rec
        pause = st.get("_pause") if isinstance(st.get("_pause"), dict) else {}
        first = pause.get("until") != iso(until)
        # Відмова одразу після вдалої перевірки = крихти квоти: перевіряємо рідше.
        probe_min = int(st.get("_probe_min") or LIMIT_PROBE_MIN)
        if st.get("_probe_passed_at"):
            probe_min = min(probe_min * 2, LIMIT_PROBE_MAX_MIN)
        st["_probe_min"] = probe_min
        st.pop("_probe_passed_at", None)
        st["_pause"] = {"until": iso(until), "reason": res["summary"][:200],
                        "probed": iso(now_utc()), "probe_min": probe_min}
        save_state(name, st)
        log(name, f"#{tid}: ЛІМІТ ПІДПИСКИ — спроба не зарахована, пауза до {iso(until)} "
                  f"({res['summary'][:90]})")
        # Пауза на ліміті самолікується: після зміни акаунта sync_credentials підтягне свіжий
        # токен, а після скидання ліміту черга забере задачі. Спамити цим власника нема
        # сенсу — лишається лог і квитанція. "always" вмикає гучний режим.
        if first and cfg.get("alert_policy", "escalate") == "always":
            tg_alert(env, alert_chat(cfg, env),
                     f"⏸ {LABEL} · виконавець «{name}» на паузі до {iso(until)} — ліміт підписки.\n"
                     f"{res['summary'][:500]}\nЗадачі не втрачені: черга забере їх після скидання.")
        return

    recurring = repeat > 0
    note = (f"\n\n--- виконавець «{name}» {rec['finished']}: "
            f"{'✅' if not res['failed'] else '⛔'} {res['summary'][:900]}")
    try:
        fresh = vik.req("GET", f"/tasks/{task['id']}")
    except Exception:
        fresh = task
    if recurring and not int(fresh.get("repeat_after") or 0):
        fresh = dict(fresh, repeat_after=repeat)          # next_due() і update() беруть крок звідси
    if not res["failed"]:
        # Справжня задача пройшла — крихти квоти позаду, інтервал перевірки базовий.
        st.pop("_probe_min", None)
        st.pop("_probe_passed_at", None)
        if recurring:
            vik.update(fresh, due_date=next_due(fresh), done=False,
                       repeat_after=int(fresh.get("repeat_after") or 86400), repeat_mode=0)
        else:
            vik.update(fresh, description=(fresh.get("description") or "") + note, done=True)
        st.pop(tid, None)
        save_state(name, st)
        return
    _on_failure(name, cfg, vik, env, task, fresh, st, rec, res, before_attempts, recurring, note)


def _on_failure(name, cfg, vik, env, task, fresh, st, rec, res, before_attempts, recurring, note):
    """Збій заходу: повтор, «вкладення ще не готове» або передача агентові (needs_attention + задача сесії).

    Окрема функція: той самий шлях проходить і обірваний прогін (recover_interrupted) — інакше
    задача мовчки висіла б із «початою» спробою."""
    tid = str(task["id"])
    # збій
    created = parse_iso((task.get("created") or "")[:19] + "Z") if task.get("created") else None
    # НЕ називай це `fresh`: це ім'я вище тримає саму задачу з Vikunja (інакше кожен остаточний
    # збій упаде нижче на `fresh.get`).
    just_created = bool(created and now_utc() - created < datetime.timedelta(minutes=MEDIA_GRACE_MIN))
    if just_created and MEDIA_NOT_READY_RE.search(res["summary"] or ""):
        rec["attempts"] = before_attempts
        rec.update(finished=iso(now_utc()), summary=res["summary"],
                   retry_after=iso(now_utc() + datetime.timedelta(minutes=MEDIA_RETRY_MIN)))
        st[tid] = rec
        save_state(name, st)
        log(name, f"#{tid}: вкладення ще не в архіві (задачі {int((now_utc() - created).total_seconds() // 60)} хв) "
                  f"— спроба не зарахована, повтор через {MEDIA_RETRY_MIN} хв")
        return
    if res.get("too_big") and rec["attempts"] < MAX_ATTEMPTS:
        # Завелика для одного заходу (таймаут чи стеля ходів): друга ідентична спроба
        # гарантовано повторить першу і ще раз зʼїсть чергу. Одразу агентові: він розіб'є
        # задачу на частини.
        log(name, f"#{tid}: завелика для одного заходу — без другої спроби, одразу агентові")
        rec["attempts"] = MAX_ATTEMPTS
    if rec["attempts"] >= MAX_ATTEMPTS or recurring:
        if recurring:
            # Погодинна задача не має блокувати наступну годину — переставляємо due, кричимо.
            vik.update(fresh, due_date=next_due(fresh), done=False,
                       repeat_after=int(fresh.get("repeat_after") or 86400), repeat_mode=0)
        else:
            vik.update(fresh, description=(fresh.get("description") or "") + note)
            vik.add_label(task["id"], NEEDS_ATTENTION)
        # Людина, яка чекає на результат, не має чекати мовчки: діалогова сесія отримує
        # одноразову задачу (без лейбла worker:) — будилка доставить її як звичайне нагадування.
        descr = task_text(fresh.get("description"))
        m = re.search(r"chat_id\D{0,3}(-?\d{6,})", descr)
        who = f"chat_id {m.group(1)}" if m else "адресат у описі задачі"
        try:
            vik.req("PUT", f"/projects/{vik.project}/tasks", {
                "title": f"⛔ Виконавець «{name}» не впорався з #{tid} «{task.get('title', '')[:50]}»",
                "description": (f"Фоновий виконавець «{name}» не зміг виконати задачу #{tid}. "
                                f"Причина: {res['summary'][:600] or 'невідома'}.\n\n"
                                f"Що зробити: або зроби це сам зараз, або поясни людині ({who}) чесно, що не "
                                f"вийшло і чому — вона чекає на відповідь. Повний опис задачі — task_get #{tid}; "
                                f"лог — logs/worker-{name}.log."),
                "due_date": iso(now_utc()), "project_id": int(vik.project)})
            handed = True
        except Exception as e:
            handed = False
            log(name, f"не зміг поставити задачу сесії: {e!r}")
        # Повідомлення власнику — це НЕ робота, це визнання, що агент не впорався сам.
        # Тому пишемо власнику в Telegram лише коли (а) задачу агентові створити не вдалось
        # (інакше про збій не знає ніхто), або (б) ця сама задача валиться вже вдруге — перший
        # захід агент мав і він не допоміг. Політика в data/workers.json: "escalate" (типово),
        # "always", "never".
        hand = st.get("_handoffs") if isinstance(st.get("_handoffs"), dict) else {}
        hand[tid] = int(hand.get(tid) or 0) + 1
        st["_handoffs"] = hand
        policy = cfg.get("alert_policy", "escalate")
        to_dev = (policy == "always") or (not handed) or (policy == "escalate" and hand[tid] >= 2)
        if to_dev:
            tg_alert(env, alert_chat(cfg, env),
                     f"⛔ {LABEL} · виконавець «{name}» не впорався з #{tid} «{task.get('title', '')[:60]}» "
                     f"(спроба {rec['attempts']}, rc={res['rc']}, {res['secs']}s, захід {hand[tid]})"
                     + ("" if handed else " · ЗАДАЧУ АГЕНТУ СТВОРИТИ НЕ ВДАЛОСЬ")
                     + f"{chr(10)}{res['summary'][:800]}{chr(10)}{res['stderr'][:300]}")
        log(name, f"#{tid}: збій передано агентові (захід {hand[tid]}), власнику в Telegram: "
                  + ("так" if to_dev else "ні"))
        st.pop(tid, None) if recurring else None
        save_state(name, st)
    else:
        log(name, f"#{tid}: збій, повторю на наступному проході")


INTERRUPTED_SUMMARY = ("RESULT: FAILED: прогін обірвано посередині — виконавця перезапустили (найчастіше "
                       "на машині скінчилась пам'ять). Частину роботи могли вже "
                       "надіслати — звір із чатом і доробляй лише решту.")


REP_MEMORY = "_rep"             # у файлі стану: {id задачі: repeat_after, який бачили при запуску}


def recurrence_of(st, task):
    """(repeat_after, втрачено?) — повтор задачі з памʼяттю про те, яким він був.

    Буває, що агент править опис щоденної задачі через MCP `task_update` (vikunja-mcp 0.1.0 шле
    title/description/done/due_date/priority/percent_done, а Vikunja `POST /tasks/{id}` — ЗАМІНА,
    тож `repeat_after` стає 0). Наступний прогін виконавець прийняв би за разову задачу, дописав
    «✅» і закрив її — регулярна робота тихо зупинилась би. Тому кожен запуск запамʼятовує `repeat_after > 0`; відкрита задача, чий повтор зник, а памʼять
    каже, що він був, лишається повторюваною (і повертає повтор при перестановці due).
    Зупиняють задачу через `skills/vikunja/close_task.py` (done) або лейбл `cancel` — не обнуленням
    `repeat_after`: закриту (done) задачу памʼять забуває (forget_closed_recurrence)."""
    rep = int(task.get("repeat_after") or 0)
    mem = st.get(REP_MEMORY) if isinstance(st.get(REP_MEMORY), dict) else {}
    tid = str(task.get("id"))
    if rep > 0:
        if mem.get(tid) != rep:
            mem[tid] = rep
            st[REP_MEMORY] = mem
        return rep, False
    was = int(mem.get(tid) or 0)
    return (was, True) if was > 0 else (0, False)


def forget_closed_recurrence(st, tasks):
    """Закриту людиною (done) задачу з памʼяті прибираємо: воскрешати її повтором ми не вправі."""
    mem = st.get(REP_MEMORY) if isinstance(st.get(REP_MEMORY), dict) else {}
    gone = [tid for tid in mem if any(str(t.get("id")) == tid and t.get("done") for t in tasks)]
    for tid in gone:
        mem.pop(tid, None)
    return bool(gone)


def _interrupted(rec):
    """Спробу почато (started), але не завершено: процес виконавця зупинили посеред задачі."""
    if not isinstance(rec, dict) or not rec.get("started"):
        return False
    return (rec.get("finished") or "") < rec["started"]


def recover_interrupted(name, cfg, vik, env, assist=False, tasks=None):
    """Після старту: прогони, які обірвала смерть процесу, проходять звичайний шлях збою.

    Без цього захоплення в claims.json лишалось би на 2 год (інший виконавець задачу не брав), а
    спроба — «початою» без кінця: виконавець задачу більше не брав би, агентові її не передавав,
    лейбла не ставив. Тому:
    - захоплення знімається одразу;
    - помічник (`assist`, напр. writer2) обірвану задачу віддає основному виконавцю черги і сам
      її більше не бере;
    - основний виконавець — як при збої: повтор за INTERRUPT_RETRY_MIN хв, після MAX_ATTEMPTS —
      агентові (needs_attention + задача сесії «⛔ не впорався»).
    → список id, які відновлено."""
    st = load_state(name)
    bad = [tid for tid, rec in st.items() if not str(tid).startswith("_") and _interrupted(rec)]
    if not bad:
        return []
    byid = {str(t.get("id")): t for t in (tasks if tasks is not None else vik.tasks())}
    for tid in bad:
        rec = st[tid]
        release(tid, name)
        task = byid.get(tid)
        if task is None:
            try:
                task = vik.req("GET", f"/tasks/{tid}")
            except Exception:
                task = None
        if not task or task.get("done"):
            st.pop(tid, None)
            save_state(name, st)
            log(name, f"#{tid}: обірваний прогін, але задача вже закрита — прибрав зі стану")
            continue
        rec.update(finished=iso(now_utc()), rc=None, interrupted=True, summary=INTERRUPTED_SUMMARY)
        st[tid] = rec
        started = parse_iso(rec.get("started"))
        stale = bool(started and now_utc() - started > datetime.timedelta(hours=INTERRUPT_STALE_H))
        if stale or has_label(task, NEEDS_ATTENTION) or has_label(task, CANCEL_LABEL):
            # Уже в людей / скасована / обрив давній:
            # лише закриваємо запис, без повтору й без нової «⛔ не впорався» про давню задачу.
            save_state(name, st)
            log(name, f"#{tid}: давній обірваний прогін (або задача вже в людей) — лише закрив запис")
            continue
        attempts = int(rec.get("attempts") or 1)
        repeat, lost = recurrence_of(st, task)
        recurring = repeat > 0
        if lost:
            task = dict(task, repeat_after=repeat)
        note = f"\n\n--- виконавець «{name}» {rec['finished']}: ⛔ {INTERRUPTED_SUMMARY}"
        if assist or (attempts < MAX_ATTEMPTS and not recurring):
            # Задача йде далі (іншому виконавцю чи на повтор) — наступний прогін має знати,
            # що частину вже могли надіслати.
            try:
                vik.update(task, description=(task.get("description") or "") + note)
            except Exception as e:
                log(name, f"#{tid}: не зміг дописати нотатку про обрив: {e!r}")
        if assist:
            rec["attempts"] = MAX_ATTEMPTS          # сам більше не беру
            save_state(name, st)
            log(name, f"#{tid}: мій прогін обірвано (перезапуск виконавця) — захоплення знято, "
                      f"задачу віддаю основному виконавцю черги, сам її більше не беру")
            continue
        if attempts < MAX_ATTEMPTS and not recurring:
            rec["retry_after"] = iso(now_utc() + datetime.timedelta(minutes=INTERRUPT_RETRY_MIN))
            save_state(name, st)
            log(name, f"#{tid}: прогін обірвано (перезапуск виконавця) — захоплення знято, "
                      f"повтор за {INTERRUPT_RETRY_MIN} хв")
            continue
        res = {"rc": None, "secs": None, "summary": INTERRUPTED_SUMMARY, "stderr": "", "too_big": False}
        _on_failure(name, cfg, vik, env, task, task, st, rec, res, attempts - 1, recurring, note)
    return bad


def _sigterm(signum, frame):
    # systemd stop/restart (зокрема OOMPolicy=stop) шле SIGTERM: перетворюємо на SystemExit, щоб
    # спрацювали finally — release() захоплення і _kill_group() для claude -p.
    raise SystemExit(128 + signum)


def queue_order(t):
    """Спершу priority (Vikunja 0–5, «терміново» = 4–5), далі due: інакше «терміново» стояло б
    у черзі за всім, бо порядок був би лише за due."""
    try:
        prio = int(t.get("priority") or 0)
    except (TypeError, ValueError):
        prio = 0
    return (-prio, t.get("due_date") or "")


def pick(vik, label, st, only_task=None, tasks=None, me=None):
    for t in sorted(vik.tasks() if tasks is None else tasks, key=queue_order):
        if t.get("done"):
            continue
        if only_task and str(t["id"]) != str(only_task):
            continue
        if not only_task and not has_label(t, label):
            continue
        if has_label(t, NEEDS_ATTENTION) or has_label(t, CANCEL_LABEL):
            continue
        if not only_task and not is_due(t):
            continue
        rec = st.get(str(t["id"])) if isinstance(st.get(str(t["id"])), dict) else {}
        if rec.get("attempts", 0) >= MAX_ATTEMPTS and not only_task:
            continue
        if not only_task and rec.get("retry_after", "") > iso(now_utc()):
            continue
        if me and claimed_by_other(t["id"], me):
            continue
        return t
    return None


def assist_allowed(tasks, own_label, acfg):
    """Можна взяти чужу задачу, лише якщо вона гарантовано скінчиться до нашої власної:
    до найближчої своєї задачі більше, ніж таймаут чужої + запас. Поки власна задача йде
    щогодини — допомоги нема, у решту часу вільний виконавець допомагає."""
    gap = datetime.timedelta(seconds=int(acfg.get("timeout", 2700)), minutes=ASSIST_MARGIN_MIN)
    for t in tasks:
        if t.get("done") or not has_label(t, own_label):
            continue
        try:
            due = datetime.datetime.fromisoformat((t.get("due_date") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if due.year < 2000:
            return False                # «без строку» = своя задача вже на черзі
        if due.tzinfo is None:
            due = due.replace(tzinfo=datetime.timezone.utc)
        if due - now_utc() < gap:
            return False
    return True


def main():
    ap = argparse.ArgumentParser(description="Фоновий виконавець задач (claude -p)")
    ap.add_argument("name", help="імʼя виконавця з data/workers.json")
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--task", default=None, help="виконати саме цю задачу, ігноруючи due/лейбл")
    a = ap.parse_args()
    cfg = json.load(open(CONFIG, encoding="utf-8"))
    wcfg = cfg["workers"][a.name]
    env = env_file()
    vik = Vik(env)
    os.makedirs(STATE_DIR, exist_ok=True)
    lock = open(os.path.join(STATE_DIR, f"{a.name}.lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(f"⏳ виконавець «{a.name}» уже працює")
    label = f"worker:{a.name}"
    log(a.name, f"старт · лейбл {label} · HOME {wcfg['home']}")
    if not (a.once or a.task):
        import signal
        signal.signal(signal.SIGTERM, _sigterm)
        try:
            recover_interrupted(a.name, cfg, vik, env)
            assist = wcfg.get("assist") if isinstance(wcfg.get("assist"), dict) else {}
            if assist.get("as") in cfg["workers"]:
                recover_interrupted(assist["as"], cfg, vik, env, assist=True)
        except Exception as e:
            log(a.name, f"відновлення обірваних прогонів не вдалось: {e!r}")
    while True:
        try:
            fresh = env_file()
            tok_changed = (fresh.get("CLAUDE_CODE_OAUTH_TOKEN")
                           != env.get("CLAUDE_CODE_OAUTH_TOKEN"))
            if tok_changed:
                log(a.name, "токен підписки у .env змінився — перечитав")
            env = fresh
            st = load_state(a.name)
            pause = st.get("_pause") if isinstance(st.get("_pause"), dict) else None
            if pause and pause.get("until", "") > iso(now_utc()):
                if a.once or a.task:
                    log(a.name, f"пауза до {pause['until']} (ліміт підписки) — нічого не беру")
                    break
                lifted = ""
                switched = tok_changed or sync_credentials(wcfg["home"])
                if switched:
                    # Самого факту зміни акаунта мало: пауза, знята наосліп, знову впаде в ліміт.
                    # Новий акаунт підтверджуємо пробою.
                    if probe_quota(wcfg, env):
                        lifted = "акаунт змінився, квота на новому є"
                    else:
                        pause["probed"] = iso(now_utc())
                        st["_pause"] = pause
                        save_state(a.name, st)
                        log(a.name, "пауза: акаунт змінився, але квоти ще немає")
                else:
                    last = parse_iso(pause.get("probed")) or datetime.datetime(1970, 1, 1, tzinfo=datetime.timezone.utc)
                    due_at = last + datetime.timedelta(minutes=int(pause.get("probe_min") or LIMIT_PROBE_MIN))
                    if now_utc() >= due_at:
                        if probe_quota(wcfg, env):
                            lifted = "перевірочний запит пройшов — квота є"
                        else:
                            pause["probed"] = iso(now_utc())
                            st["_pause"] = pause
                            save_state(a.name, st)
                            log(a.name, f"пауза: перевірка квоти не пройшла, наступна через "
                                        f"{pause.get('probe_min') or LIMIT_PROBE_MIN} хв")
                if not lifted:
                    time.sleep(min(POLL_SEC * 4, 120))
                    continue
                log(a.name, f"пауза знята достроково: {lifted}")
                st.pop("_pause", None)
                st["_probe_passed_at"] = iso(now_utc())
                save_state(a.name, st)
            elif pause:
                log(a.name, f"пауза знята ({pause.get('until')}) — повертаюсь до черги")
                st.pop("_pause", None)
                st.pop("_probe_min", None)
                save_state(a.name, st)
            tasks = vik.tasks()
            if forget_closed_recurrence(st, tasks):
                save_state(a.name, st)
            task = pick(vik, label, st, a.task, tasks=tasks, me=a.name)
            if task:
                handle(a.name, cfg, wcfg, vik, env, task)
            elif not a.task and isinstance(wcfg.get("assist"), dict):
                # Своєї роботи нема — допомагаємо чужій черзі як окремий логічний виконавець
                # (`as`: свій HOME з роллю, свій стан і лог), щоб не мішати ролі й стани.
                assist = wcfg["assist"]
                aname = assist.get("as")
                acfg = cfg["workers"].get(aname) if aname else None
                ast = load_state(aname) if acfg else {}
                apause = ast.get("_pause") if isinstance(ast.get("_pause"), dict) else {}
                if apause.get("until", "") > iso(now_utc()):
                    acfg = None                 # помічник упирався у ліміт — не смикаємо щопівхвилини
                if acfg and assist.get("label") and assist_allowed(tasks, label, acfg):
                    atask = pick(vik, assist["label"], ast, tasks=tasks, me=aname)
                    if atask:
                        log(a.name, f"своїх задач нема — допомагаю черзі {assist['label']}: "
                                    f"#{atask['id']} як «{aname}»")
                        handle(aname, cfg, acfg, vik, env, atask)
        except Exception as e:
            log(a.name, f"помилка циклу: {e!r}")
        if a.once or a.task:
            break
        time.sleep(POLL_SEC)


if __name__ == "__main__":
    main()

