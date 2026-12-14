#!/usr/bin/env python3
"""Регулярна задача БЕЗ моделі — запуск скриптів за розкладом systemd-таймером.

Навіщо: якщо регулярні звіти запускає САМА сесія агента (через нагадування), то зайнята
чатом сесія змушує нагадування чекати, а кожен запуск читає сотні тисяч токенів історії
розмови заради одного рядка `python3 … --send`. Детерміновану задачу краще віддати таймеру,
а сесію лишити на діалог.

Що робить один запуск:
  1. бере задачу з `data/scheduled_tasks.json` (кроки, очікування, політика алертів);
  2. flock на задачу — два запуски одночасно неможливі;
  3. виконує кроки по черзі (HOME=каталог агента, cwd теж), пише лог
     `logs/scheduled/<назва>-<дата>.log` і квитанцію `data/scheduled_receipts.json`;
  4. успіх = кожен крок rc==0 (коди з `warn_rc` задачі — «пройшло, але є зауваження», не збій)
     і, якщо задано `expect_sent`, у виводі є `"sent": true`;
  5. збій → повідомлення власнику в Telegram (`TELEGRAM_OWNER_ID`, див. `alert_policy`) і,
     якщо задано `vikunja_project`, одноразова задача агенту «розберись».

    python3 skills/scheduled/run_task.py daily-report
    python3 skills/scheduled/run_task.py selftest-fail --dry-alerts     # алерти лише друкує
    python3 skills/scheduled/run_task.py --list
"""
import argparse
import datetime
import fcntl
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
CONFIG = os.path.join(AGENT_DIR, "data", "scheduled_tasks.json")
RECEIPTS = os.path.join(AGENT_DIR, "data", "scheduled_receipts.json")
LOG_DIR = os.path.join(AGENT_DIR, "logs", "scheduled")
LOCK_DIR = os.path.join(AGENT_DIR, "data", "scheduled")
LABEL = os.path.basename(AGENT_DIR)
STEP_TIMEOUT = 2400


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


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_config():
    with open(CONFIG, encoding="utf-8") as f:
        return json.load(f)


def write_receipt(name, rec):
    try:
        data = json.load(open(RECEIPTS, encoding="utf-8"))
    except (OSError, ValueError):
        data = {}
    data[name] = rec
    os.makedirs(os.path.dirname(RECEIPTS), exist_ok=True)
    tmp = RECEIPTS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, RECEIPTS)


def tg_send(token, chat_id, text):
    if not token or not chat_id:
        return False
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text[:3900]}).encode()
    try:
        with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                                    data=data, timeout=30) as r:
            return bool(json.loads(r.read()).get("ok"))
    except Exception:
        return False


def vikunja_task(env, project_id, title, description):
    """Одноразова задача агенту, due = зараз. Повертає id або None."""
    url = (env.get("VIKUNJA_URL") or "").rstrip("/")
    tok = env.get("VIKUNJA_API_TOKEN") or env.get("VIKUNJA_TOKEN")
    if not url or not tok or not project_id:
        return None
    body = {"title": title, "description": description, "due_date": now_iso(),
            "project_id": int(project_id)}
    req = urllib.request.Request(f"{url}/api/v1/projects/{project_id}/tasks",
                                 data=json.dumps(body).encode(), method="PUT",
                                 headers={"Authorization": f"Bearer {tok}",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r).get("id")
    except Exception:
        return None


def run(name, cfg, log, dry_alerts):
    task = cfg["tasks"][name]
    env = dict(os.environ)
    env["HOME"] = AGENT_DIR
    env.setdefault("AGENT_DIR", AGENT_DIR)
    fe = env_file()
    for k, v in fe.items():
        env.setdefault(k, v)
    started = now_iso()
    try:
        prev = json.load(io.open(RECEIPTS, encoding="utf-8")).get(name) or {}
    except Exception:
        prev = {}
    steps_out, ok, warn = [], True, []
    warn_rc = set(task.get("warn_rc") or [])
    for i, step in enumerate(task["steps"], 1):
        cmd = [sys.executable if step[0] == "python3" else step[0]] + list(step[1:])
        log.write(f"\n[{now_iso()}] крок {i}/{len(task['steps'])}: {' '.join(step)}\n")
        log.flush()
        t0 = time.time()
        try:
            # `step_timeout` задачі — для кроку, що свідомо довго чекає (типово 40 хв на крок).
            p = subprocess.run(cmd, cwd=AGENT_DIR, env=env, capture_output=True, text=True,
                               timeout=task.get("step_timeout", STEP_TIMEOUT))
            rc, out = p.returncode, (p.stdout or "") + (p.stderr or "")
        except subprocess.TimeoutExpired as e:
            # Частковий вивід TimeoutExpired — BYTES навіть із text=True. Склеювання з str валило б
            # сам раннер: ні rc, ні квитанції, ні алерту — тихий збій.
            part = b"".join(x if isinstance(x, bytes) else (x or "").encode() for x in (e.stdout, e.stderr))
            rc, out = 124, part.decode(errors="replace") + "\n[таймаут кроку]"
        except Exception as e:
            rc, out = 127, f"[не запустилось: {e}]"
        if isinstance(out, bytes):
            out = out.decode(errors="replace")
        sent = bool(re.search(r'"sent":\s*true', out))
        log.write(out[-20000:] + f"\n[{now_iso()}] rc={rc} · {time.time() - t0:.0f}s · sent={sent}\n")
        log.flush()
        steps_out.append({"cmd": " ".join(step), "rc": rc, "sent": sent, "secs": round(time.time() - t0)})
        if rc in warn_rc:
            warn.append(f"крок {i} rc={rc}")
            continue
        if rc != 0:
            ok = False
            steps_out[-1]["tail"] = "\n".join(out.strip().split("\n")[-12:])
            break
    if ok and task.get("expect_sent") and not any(s["sent"] for s in steps_out):
        ok = False
        steps_out[-1]["tail"] = "у виводі немає \"sent\": true — повідомлення не пішло"
    rec = {"title": task.get("title", name), "started": started, "finished": now_iso(),
           "ok": ok, "warn": warn, "steps": steps_out, "vikunja": task.get("vikunja")}
    write_receipt(name, rec)

    if ok:
        return rec
    tok = fe.get("TELEGRAM_BOT_TOKEN")
    owner = cfg.get("alert_chat") or fe.get("TELEGRAM_OWNER_ID") or os.environ.get("TELEGRAM_OWNER_ID", "")
    bad = steps_out[-1]
    text = (f"⛔ {LABEL} · таймер «{name}» ({task.get('title', name)}) впав\n"
            f"{bad['cmd']} → rc={bad['rc']}\n{bad.get('tail', '')[-1200:]}\n"
            f"лог: logs/scheduled/{name}-{started[:10]}.log")
    descr = (f"Таймер «{name}» ({task.get('title', name)}) о {started} завершився зі збоєм: "
             f"`{bad['cmd']}` → rc={bad['rc']}.\n\nХвіст виводу:\n```\n{bad.get('tail', '')[-1500:]}\n```\n"
             f"Повний лог: `logs/scheduled/{name}-{started[:10]}.log`. Квитанція: "
             f"`data/scheduled_receipts.json` → «{name}».\n\n"
             "Що зробити: прочитати лог і зрозуміти причину. НЕ повторювати крок із `--send` "
             "наосліп — спершу перевір у квитанції, чи попередні кроки вже щось надіслали. "
             "Якщо причина зовнішня (мережа, ліміт запитів API) — запусти ту саму команду ще "
             "раз рівно один раз. Якщо причина в коді — не правь наосліп, а розкажи власнику, "
             "що саме впало і чому.")
    title = f"⛔ Таймер «{name}» впав — розберись"
    if dry_alerts:
        print("--- [dry-alerts] Telegram →", owner or "(TELEGRAM_OWNER_ID не задано)", "\n" + text)
        print("--- [dry-alerts] Vikunja →", cfg.get("vikunja_project"), "|", title, "\n" + descr[:600])
        return rec
    # Політика в data/scheduled_tasks.json:
    #   "escalate" (типово) — власнику в Telegram лише повторний збій поспіль, або коли
    #                         задачу агенту створити не вдалось (нікому розбиратись);
    #   "always" — кожен збій; "never" — мовчки, лише квитанція й задача агенту.
    # Задача у Vikunja (якщо налаштована) іде агентові завжди: він і має лагодити свою регулярку.
    rec["alert_task"] = vikunja_task(fe, cfg.get("vikunja_project"), title, descr)
    policy = cfg.get("alert_policy", "escalate")
    repeat = bool(prev and prev.get("ok") is False)
    notify = (policy == "always") or (policy == "escalate" and repeat)
    if not rec["alert_task"] and policy != "never":
        notify = True          # задача агенту не створилась (або Vikunja вимкнено) — повідом власника
        if cfg.get("vikunja_project"):
            text = "(задача агенту НЕ створилась)" + chr(10) + text
    rec["alert_tg"] = tg_send(tok, owner, text) if notify else False
    rec["alert_to"] = "owner+agent" if notify and rec["alert_task"] else ("owner" if notify else "agent")
    write_receipt(name, rec)
    return rec


def main():
    ap = argparse.ArgumentParser(description="Регулярна задача за таймером")
    ap.add_argument("name", nargs="?")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--dry-alerts", action="store_true", help="алерти лише друкувати, не слати")
    a = ap.parse_args()
    cfg = load_config()
    if a.list or not a.name:
        for n, t in cfg["tasks"].items():
            cal = " | ".join(t.get("calendar") or []) or "-"
            print(f"{'●' if t.get('enabled') else '○'} {n:<16} {cal:<50} {t.get('title', '')}")
        return
    if a.name not in cfg["tasks"]:
        sys.exit(f"⛔ немає задачі «{a.name}» у {CONFIG}")
    os.makedirs(LOG_DIR, exist_ok=True)
    os.makedirs(LOCK_DIR, exist_ok=True)
    lock = open(os.path.join(LOCK_DIR, a.name + ".lock"), "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print(f"⏳ «{a.name}» ще виконується — другий запуск не починаю")
        sys.exit(0)
    day = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d")
    with open(os.path.join(LOG_DIR, f"{a.name}-{day}.log"), "a", encoding="utf-8") as log:
        log.write(f"\n===== {now_iso()} · {a.name} =====\n")
        rec = run(a.name, cfg, log, a.dry_alerts)
        log.write(f"[{now_iso()}] підсумок: {'OK' if rec['ok'] else 'ЗБІЙ'}"
                  f"{' · ' + ', '.join(rec['warn']) if rec['warn'] else ''}\n")
    print(f"{'✅' if rec['ok'] else '⛔'} {a.name}: "
          + ", ".join(f"{s['cmd'].split('/')[-1].split(' ')[0]} rc={s['rc']}" for s in rec["steps"])
          + (f" · {', '.join(rec['warn'])}" if rec["warn"] else ""))
    # Код виходу юніта відповідає не на питання «чи все пройшло», а на «чи є кому це
    # розгрібати». Збій, який уже став задачею агентові, юніт НЕ валить: інакше systemd
    # тримає unit=failed до наступного запуску. Правда про збій нікуди не дівається:
    # квитанція (`ok: false`), лог і задача агенту; а якщо та сама регулярка впаде вдруге
    # поспіль, run_task сам напише власнику. Юніт падає там, де це справді сигнал: задачу
    # агентові створити не вдалось або run_task взагалі не стартував.
    handled = bool(rec.get("alert_task") or rec.get("alert_tg"))
    sys.exit(0 if (rec["ok"] or handled) else 1)


if __name__ == "__main__":
    main()

