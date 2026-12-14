"""Задача без терміну не нагадує.

Vikunja віддає «без дати» як `0001-01-01T00:00:00Z`, і is_due() читав це як «прострочено» — задача,
створена без дати, будила сесію одразу після створення.
"""
from datetime import datetime, timedelta, timezone

import pytest

import reminder_worker as rw
from test_reminder_renudge import HOUR, Worker, _iso  # noqa: F401  (фікстура нижче)


@pytest.fixture
def w(tmp_path, monkeypatch):
    return Worker(tmp_path, monkeypatch)


@pytest.mark.parametrize('due', ['', None, '0001-01-01T00:00:00Z', '0001-01-01T00:00:00+00:00', 'не дата'])
def test_no_due_is_neither_a_due_nor_due(due):
    assert rw.has_due(due or '') is False
    assert rw.is_due(due or '') is False


def test_a_real_past_due_is_still_due():
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M:%SZ')
    assert rw.has_due(past) and rw.is_due(past)


@pytest.mark.parametrize('rep', [0, 86400])
def test_task_without_due_never_wakes_the_session(w, rep):
    w.task.update(due_date='0001-01-01T00:00:00Z', repeat_after=rep, updated=_iso(w.clock))
    for _ in range(3):
        w.run()
        w.advance(1)
    assert w.calls == []
    assert w.receipt_files() == []


def test_consolidation_moves_open_tasks_without_due(monkeypatch):
    """Перенос із зайвого проєкту: задача без дати теж «ще попереду», а не прострочена — інакше
    вона лишалась в архівованому проєкті й зникала з виду."""
    posts = []

    def fake(env, method, path, body=None):
        if path == '/user':
            return {'settings': {'default_project_id': 1}}
        if path == '/projects':
            return [{'id': 1}, {'id': 2, 'title': 'other'}]
        posts.append((path, body))
        return {}
    monkeypatch.setattr(rw, 'vikunja', fake)
    monkeypatch.setattr(rw, 'fetch_all_tasks', lambda env, pid: [
        {'id': 7, 'done': False, 'due_date': '0001-01-01T00:00:00Z'},
        {'id': 8, 'done': False, 'due_date': _iso(datetime.now(timezone.utc).timestamp() - 3 * HOUR)},
    ])
    monkeypatch.setattr(rw, '_log', lambda *a: None)
    rw.consolidate_to_mon({}, 1)
    moved = [p for p, b in posts if p.startswith('/tasks/')]
    assert moved == ['/tasks/7']
