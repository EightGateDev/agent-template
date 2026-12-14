#!/usr/bin/env python3
"""Поставити/зняти systemd-таймери під задачі з data/scheduled_tasks.json.

Один юніт на задачу: `<slug>-task-<назва>.service` + `.timer`, рівно за зразком
`<slug>-vikunja-reminder.*` (Type=oneshot, User=<користувач агента>, EnvironmentFile=.env).
Юніти пишуться через sudo. Ідемпотентно: увімкнені задачі — таймер стоїть і активний,
вимкнені — таймера нема. `--dry` показує, що зробив би.

    python3 skills/scheduled/install_timers.py --dry
    python3 skills/scheduled/install_timers.py --apply
    python3 skills/scheduled/install_timers.py --apply --only stock-daily,promote
    python3 skills/scheduled/install_timers.py --verify     # OK / NO <що не так> — для плану запуску
"""
import argparse
import json
import os
import pwd
import subprocess
import sys

AGENT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SLUG = os.path.basename(AGENT_DIR)
CONFIG = os.path.join(AGENT_DIR, "data", "scheduled_tasks.json")
UNIT_DIR = "/etc/systemd/system"
RUNNER = os.path.join(AGENT_DIR, "skills", "scheduled", "run_task.py")


def user_exists(name):
    try:
        pwd.getpwnam(name)
        return True
    except KeyError:
        return False


def agent_user():
    """Від кого живе агент: змінна AGENT_USER (.env), далі власник теки агента, далі basename(HOME),
    далі поточний користувач — і лише той, хто справді є в системі. basename(HOME) без перевірки
    дав би User=<slug> там, де HOME=/opt/<slug>, а такого користувача немає: жоден таймер не
    стартував би, а `list-timers` показував би їх поставленими."""
    names = [os.environ.get("AGENT_USER", "").strip()]
    try:
        names.append(pwd.getpwuid(os.stat(AGENT_DIR).st_uid).pw_name)
    except (KeyError, OSError):
        pass
    names.append(os.path.basename(os.path.expanduser("~")))
    for name in names:
        if name and name != "root" and user_exists(name):
            return name
    return pwd.getpwuid(os.getuid()).pw_name


AGENT_USER = agent_user()


def unit_names(name):
    base = f"{SLUG}-task-{name}"
    return base + ".service", base + ".timer"


def service_text(name, task):
    return f"""[Unit]
Description={SLUG} scheduled task «{name}» — {task.get('title', '')}
After=network-online.target

[Service]
Type=oneshot
User={AGENT_USER}
Group={AGENT_USER}
WorkingDirectory={AGENT_DIR}
Environment=AGENT_DIR={AGENT_DIR}
Environment=HOME={AGENT_DIR}
EnvironmentFile={AGENT_DIR}/.env
ExecStart=/usr/bin/python3 {RUNNER} {name}
TimeoutStartSec=3h
"""


def timer_text(name, task):
    cal = "\n".join(f"OnCalendar={c}" for c in task["calendar"])
    return f"""[Unit]
Description={SLUG} timer «{name}» — {task.get('title', '')}

[Timer]
{cal}
AccuracySec=30s
Persistent={'true' if task.get('persistent') else 'false'}
Unit={unit_names(name)[0]}

[Install]
WantedBy=timers.target
"""


def sudo(cmd, dry):
    if dry:
        print("   $", " ".join(cmd))
        return ""
    return subprocess.run(["sudo", "-n"] + cmd, capture_output=True, text=True).stdout


def write_unit(path, text, dry):
    if dry:
        print(f"   → {path}")
        return
    p = subprocess.run(["sudo", "-n", "tee", path], input=text, capture_output=True, text=True)
    if p.returncode:
        sys.exit(f"⛔ не записав {path}: {p.stderr}")


def _systemctl(*args):
    return subprocess.run(["systemctl", *args], capture_output=True, text=True).stdout.strip()


def verify(cfg):
    """Кожна увімкнена задача: таймер активний, а користувач її сервісу є в системі. `list-timers`
    цього не покаже — таймер із неіснуючим User= там стоїть як живий, падає лише сервіс."""
    bad = []
    for name, task in cfg["tasks"].items():
        if not (task.get("enabled") and task.get("calendar")):
            continue
        svc, tmr = unit_names(name)
        state = _systemctl("is-active", tmr)
        user = _systemctl("show", "-p", "User", "--value", svc)
        if state != "active":
            bad.append(f"{name}: таймер {state or 'немає'}")
        elif not user or not user_exists(user):
            bad.append(f"{name}: User={user or '?'} немає в системі")
    print("OK" if not bad else "NO " + "; ".join(bad))
    return 0 if not bad else 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--dry", action="store_true")
    ap.add_argument("--verify", action="store_true", help="OK, якщо всі увімкнені задачі стоять і запустяться")
    ap.add_argument("--only", default=None, help="назви через кому")
    ap.add_argument("--catchup", action="store_true",
                    help="дозволити запуск навздогін, якщо новий час сьогодні вже минув (типово — ні)")
    a = ap.parse_args()
    cfg = json.load(open(CONFIG, encoding="utf-8"))
    if a.verify:
        sys.exit(verify(cfg))
    dry = not a.apply
    only = [x.strip() for x in (a.only or "").split(",") if x.strip()]
    print(f"Користувач юнітів: {AGENT_USER}")
    changed = False
    for name, task in cfg["tasks"].items():
        if only and name not in only:
            continue
        svc, tmr = unit_names(name)
        exists = os.path.exists(os.path.join(UNIT_DIR, tmr))
        if task.get("enabled") and task.get("calendar"):
            print(f"● {name}: {' | '.join(task['calendar'])}{' (оновлюю)' if exists else ' (ставлю)'}")
            write_unit(os.path.join(UNIT_DIR, svc), service_text(name, task), dry)
            write_unit(os.path.join(UNIT_DIR, tmr), timer_text(name, task), dry)
            changed = True
        elif exists:
            print(f"○ {name}: вимкнено в конфігу — знімаю таймер")
            sudo(["systemctl", "disable", "--now", tmr], dry)
            sudo(["rm", "-f", os.path.join(UNIT_DIR, svc), os.path.join(UNIT_DIR, tmr)], dry)
            changed = True
        else:
            print(f"○ {name}: вимкнено, таймера нема — нічого")
    if changed:
        sudo(["systemctl", "daemon-reload"], dry)
        for name, task in cfg["tasks"].items():
            if only and name not in only:
                continue
            if task.get("enabled") and task.get("calendar"):
                svc, tmr = unit_names(name)
                # Persistent=true + новий час, що СЬОГОДНІ вже минув = systemd вважає запуск
                # пропущеним і стартує сервіс одразу (можна ненавмисно вдруге розіслати звіт).
                # Штамп «останнього спрацювання» = зараз каже systemd, що нічого не пропущено;
                # сьогоднішній запуск за старим розкладом уже був, а новий час настане завтра.
                if task.get("persistent") and not a.catchup:
                    sudo(["mkdir", "-p", "/var/lib/systemd/timers"], dry)
                    sudo(["touch", f"/var/lib/systemd/timers/stamp-{tmr}"], dry)
                sudo(["systemctl", "enable", "--now", tmr], dry)
    if not dry:
        out = subprocess.run(["systemctl", "list-timers", "--all", "--no-pager"],
                             capture_output=True, text=True).stdout
        print("\n".join(ln for ln in out.split("\n") if f"{SLUG}-task-" in ln) or "(таймерів задач немає)")
    else:
        print("\n⚠ сухий прогін — нічого не змінено. Додай --apply.")


if __name__ == "__main__":
    main()
