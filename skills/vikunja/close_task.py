#!/usr/bin/env python3
"""Закрити задачу НАЗАВЖДИ: `python3 skills/vikunja/close_task.py <id> [<id>…]`.

Для повторюваної задачі `done` — це «виконано ЦЕЙ раз»: Vikunja переносить дедлайн на наступний
період, і задача спрацює знову. Коли власник каже «закрий / прибери / більше не нагадуй», спершу
знімаємо повтор (repeat_after=0), потім ставимо done — тоді він тримається. Задачу не видаляємо:
вона лишається в історії як виконана. Справжню регулярну задачу, яка має йти далі, так НЕ закривай.

    close_task.py 12            закрити #12
    close_task.py 12 --check    лише показати стан, нічого не міняти

Без цього нагадування, позначене виконаним після події, щотижня поверталось би: агент не мав би
способу його прибрати.
"""
from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

AGENT_DIR = Path(os.environ.get("AGENT_DIR") or Path(__file__).resolve().parents[2])


def load_env() -> dict:
    env: dict = {}
    f = AGENT_DIR / ".env"
    if f.exists():
        for line in f.read_text(encoding="utf-8", errors="replace").splitlines():
            s = line.strip()
            if "=" in s and not s.startswith("#"):
                k, v = s.split("=", 1)
                env[k.strip()] = v.strip().strip('"\'')
    return {**os.environ, **env}


def _req(env: dict, method: str, path: str, body=None, token: str = ""):
    base = env.get("VIKUNJA_URL", "").rstrip("/")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(base + "/api/v1" + path, method=method, headers=headers,
                                 data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def get_token(env: dict) -> str:
    """Свіжий JWT логіном; інакше довгий `VIKUNJA_API_TOKEN` (як reminder_worker)."""
    if env.get("VIKUNJA_USERNAME") and env.get("VIKUNJA_PASSWORD"):
        try:
            r = _req(env, "POST", "/login", {"username": env["VIKUNJA_USERNAME"],
                                             "password": env["VIKUNJA_PASSWORD"]})
            if r.get("token"):
                return r["token"]
        except Exception:
            pass
    return env.get("VIKUNJA_API_TOKEN") or env.get("VIKUNJA_TOKEN", "")


def is_closed(task: dict) -> bool:
    return bool(task.get("done")) and not (task.get("repeat_after") or 0)


def describe(task: dict) -> str:
    rep = task.get("repeat_after") or 0
    return (f"#{task.get('id')} «{(task.get('title') or '')[:70]}» done={bool(task.get('done'))} "
            f"repeat_after={rep} due={task.get('due_date') or '—'}")


def _update(env, token, task, **changes):
    body = dict(task)                    # POST /tasks/{id} = ЗАМІНА: шлемо задачу цілком, інакше
    body.pop("labels", None)             # зітре опис; лейбли мають свій ендпоінт і лишаються
    body.update(changes)
    return _req(env, "POST", f"/tasks/{task['id']}", body, token)


def close(env: dict, token: str, tid: str, check: bool = False) -> tuple[bool, str]:
    task = _req(env, "GET", f"/tasks/{tid}", token=token)
    if check:
        return is_closed(task), describe(task)
    if is_closed(task):
        return True, "вже закрита: " + describe(task)
    # 1) зняти повтор, 2) done. Одним запитом не можна: Vikunja дивиться на СТАРИЙ repeat_after і
    # замість done знову переносить дедлайн.
    if task.get("repeat_after") or task.get("repeat_mode"):
        task = _update(env, token, task, repeat_after=0, repeat_mode=0)
    task = _update(env, token, task, done=True)
    task = _req(env, "GET", f"/tasks/{tid}", token=token)    # перевіряємо тим, що збережено
    ok = is_closed(task)
    return ok, ("закрита назавжди: " if ok else "НЕ закрилась, перевір руками: ") + describe(task)


def main(argv: list[str]) -> int:
    check = "--check" in argv
    ids = [a.lstrip("#") for a in argv if not a.startswith("--")]
    if not ids or not all(i.isdigit() for i in ids):
        print(__doc__)
        return 2
    env = load_env()
    if not env.get("VIKUNJA_URL"):
        print("VIKUNJA_URL не задано — список задач не підключено")
        return 1
    token = get_token(env)
    rc = 0
    for tid in ids:
        try:
            ok, msg = close(env, token, tid, check)
        except Exception as e:           # 404 / мережа — кажемо про конкретну задачу й ідемо далі
            ok, msg = False, f"#{tid}: помилка {e}"
        print(msg)
        rc = rc if ok or check else 1
    return rc


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
