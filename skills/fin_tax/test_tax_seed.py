"""fin_tax — посів у Vikunja проти заглушки замість живого сервера.

План перевіряє ідемпотентність вручну («третій прогін дає created: []»), тобто ніколи в CI.
Тут той самий сценарій офлайн: справжній HTTP, справжній `urllib`, підроблений лише Vikunja.
"""
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import tax


class _State:
    def __init__(self):
        self.tasks = []          # [{"id": int, "title": str, ...}]
        self.labels = []         # [{"id": int, "title": str}]
        self.attached = []       # [(task_id, label_id)]
        self.pages_served = 0


def _handler(state, page_size):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _send(self, payload):
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if "/tasks" in self.path:
                page = 1
                if "page=" in self.path:
                    page = int(self.path.split("page=")[1].split("&")[0])
                state.pages_served = max(state.pages_served, page)
                start = (page - 1) * page_size
                return self._send(state.tasks[start:start + page_size])
            if "/labels" in self.path:
                return self._send(state.labels)
            return self._send([])

        def do_PUT(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or "{}")
            if self.path.endswith("/labels") and self.path.startswith("/api/v1/tasks/"):
                task_id = int(self.path.split("/")[4])
                state.attached.append((task_id, body["label_id"]))
                return self._send(body)
            if self.path == "/api/v1/labels":
                label = {"id": len(state.labels) + 100, "title": body["title"]}
                state.labels.append(label)
                return self._send(label)
            if "/tasks" in self.path:
                task = {"id": len(state.tasks) + 1, **body}
                state.tasks.append(task)
                return self._send(task)
            return self._send({})

        def log_message(self, *args):     # тиша в pytest
            pass

    return Handler


@pytest.fixture
def vikunja():
    state = _State()
    server = HTTPServer(("127.0.0.1", 0), _handler(state, page_size=50))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    env = {"VIKUNJA_URL": f"http://127.0.0.1:{server.server_port}",
           "VIKUNJA_API_TOKEN": "tk_test", "VIKUNJA_PROJECT_ID": "1"}
    yield env, state
    server.shutdown()
    server.server_close()


def _seed(env, group=2, dry_run=False):
    rows = tax.deadlines(2026, group)
    return tax.seed_vikunja(env, rows, {t: "опис" for t in map(tax.seed_title, rows)},
                            dry_run=dry_run)


def test_a_dry_run_touches_nothing(vikunja):
    env, state = vikunja
    result = _seed(env, dry_run=True)
    assert len(result["created"]) == 6 and result["dry_run"] is True
    assert state.tasks == []


def test_reseeding_creates_nothing_the_second_time(vikunja):
    env, state = vikunja
    first = _seed(env)
    assert len(first["created"]) == 6 and first["skipped"] == []
    assert len(state.tasks) == 6

    second = _seed(env)
    assert second["created"] == [] and len(second["skipped"]) == 6
    assert len(state.tasks) == 6           # нічого не подвоїлось


def test_the_monthly_task_gets_its_recurrence_label(vikunja):
    env, state = vikunja
    _seed(env)
    assert [lb["title"] for lb in state.labels] == ["rep:day-17"]
    monthly = [t for t in state.tasks if "щомісяця" in t["title"]]
    assert len(monthly) == 1
    assert state.attached == [(monthly[0]["id"], state.labels[0]["id"])]
    # решта — дискретні, без повтору
    assert all(t["repeat_after"] == 0 for t in state.tasks if t["id"] != monthly[0]["id"])


def test_an_existing_label_is_reused_not_duplicated(vikunja):
    env, state = vikunja
    state.labels.append({"id": 7, "title": "rep:day-17"})
    _seed(env)
    assert len(state.labels) == 1
    assert state.attached[0][1] == 7


def test_idempotency_survives_a_project_bigger_than_one_page(vikunja):
    """Непагінований GET побачив би лише перші 50 і посіяв другий комплект нагадувань."""
    env, state = vikunja
    _seed(env)
    for i in range(60):
        state.tasks.insert(i, {"id": 1000 + i, "title": f"стороння задача {i}"})

    second = _seed(env)
    assert second["created"] == [], second["created"]
    assert state.pages_served >= 2


def test_a_seed_stops_instead_of_duplicating_when_the_list_call_fails(vikunja):
    """401 на списку не можна прийняти за «проєкт порожній» — інакше буде дубль."""
    env, _ = vikunja
    env["VIKUNJA_URL"] = "http://127.0.0.1:1"      # нікуди не веде
    with pytest.raises(SystemExit) as exc:
        _seed(env)
    assert exc.value.code == 2
