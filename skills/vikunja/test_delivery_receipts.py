import copy
import json
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
import reminder_worker as rw


@pytest.fixture
def worker(tmp_path, monkeypatch):
    state, calls, tasks = {}, [], []
    monkeypatch.setattr(rw, 'AGENT_DIR', tmp_path)
    monkeypatch.setattr(rw, 'IS_CODEX', False)
    monkeypatch.setattr(rw, 'load_owners', lambda: [])
    monkeypatch.setattr(rw, 'consolidate_to_mon', lambda *a: None)
    monkeypatch.setattr(rw, 'fetch_all_tasks', lambda *a: copy.deepcopy(tasks))
    monkeypatch.setattr(rw, 'load_state', lambda: state)
    monkeypatch.setattr(rw, 'save_state', lambda s: state.update(s))
    monkeypatch.setattr(rw, 'session_ready', lambda *a: True)
    monkeypatch.setattr(rw, 'wake_session', lambda *a: calls.append(('wake', a)) or True)
    monkeypatch.setattr(rw, '_task_update', lambda *a, **kw: calls.append(('update', kw)))
    monkeypatch.setattr(rw, '_mark_reminded_label', lambda *a: calls.append(('label', a)))
    monkeypatch.setattr(rw, '_log', lambda *a: None)
    tasks.append({'id': 1, 'title': 'report', 'description': '', 'done': False, 'labels': [],
                  'due_date': (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(), 'repeat_after': 86400})
    env = {'VIKUNJA_PROJECT_ID': '1', 'TELEGRAM_OWNER_ID': '42', 'AGENT_TIMEZONE': 'UTC'}
    return state, calls, tasks, env


def test_wake_does_not_advance_recurring(worker):
    state, calls, tasks, env = worker
    rw.run(env)
    assert any(c[0] == 'wake' for c in calls)
    assert not any(c[0] == 'update' for c in calls)


def test_cancelled_recurrence_stays_cancelled(worker):
    state, calls, tasks, env = worker
    state['1'] = {'rep': 86400}
    tasks[0].update(repeat_after=0, done=True)
    rw.run(env)
    assert calls == []


def test_exhausted_wakes_never_label_delivered(worker):
    state, calls, tasks, env = worker
    tasks[0]['repeat_after'] = 0
    for _ in range(4):
        state.setdefault('1', {})['last'] = 0
        rw.run(env)
    assert not any(c[0] == 'label' for c in calls)
    assert len([c for c in calls if c[0] == 'wake']) <= 3


def test_receipt_requires_real_outbound_in_correct_chat(tmp_path):
    import reminder_receipt as receipt
    event = receipt.prepare(tmp_path, {'id': 1, 'due_date': '2026-09-05T10:00:00Z'}, '42')
    dbpath = tmp_path / '.claude/channels/telegram/messages.db'
    dbpath.parent.mkdir(parents=True)
    with sqlite3.connect(dbpath) as db:
        db.execute('CREATE TABLE messages(chat_id TEXT, direction TEXT, message_id INTEGER, ts INTEGER)')
        db.execute('INSERT INTO messages VALUES (?, ?, ?, ?)', ('99', 'out', 7, int(event['created_at'] * 1000) + 1))
    with pytest.raises(ValueError):
        receipt.confirm(tmp_path, event['key'], 7)
    with sqlite3.connect(dbpath) as db:
        db.execute("UPDATE messages SET chat_id='42'")
    receipt.confirm(tmp_path, event['key'], 7)
    assert receipt.read(tmp_path, event['key'])['status'] == 'delivered'


def test_codex_delivery_retry_reuses_result(worker, monkeypatch):
    _, _, tasks, env = worker
    generated, prompts = [], []
    def generate(prompt, workspace):
        generated.append(1)
        prompts.append(prompt)
        return 'report completed'
    monkeypatch.setattr(rw, '_codex_formulate', generate)
    monkeypatch.setattr(rw, '_tg_send', lambda *a: False)
    monkeypatch.setattr(rw, '_mempalace_ingest', lambda *a: None)
    tasks[0]['description'] = 'Run python skills/report.py and return the result'
    assert not rw.deliver_codex(env, tasks[0], '42', '', True)
    monkeypatch.setattr(rw, '_tg_send', lambda *a: True)
    assert rw.deliver_codex(env, tasks[0], '42', '', True)
    assert len(generated) == 1
    assert 'коротко нагадай про неї' not in prompts[0]


def test_receipt_advances_without_another_wake(worker, monkeypatch):
    import reminder_receipt as receipt
    _, calls, tasks, env = worker
    event = receipt.prepare(rw.AGENT_DIR, tasks[0], '42')
    event['status'] = 'delivered'
    receipt.write(rw.AGENT_DIR, event)
    monkeypatch.setattr(rw, 'session_ready', lambda *a: False)
    rw.run(env)
    assert any(c[0] == 'update' for c in calls)
    assert not any(c[0] == 'wake' for c in calls)


def test_partial_send_only_retries_unsent_chunks(worker, monkeypatch):
    _, _, tasks, env = worker
    calls = []
    monkeypatch.setattr(rw, '_codex_formulate', lambda *a: 'x' * 4100)
    monkeypatch.setattr(rw, '_mempalace_ingest', lambda *a: None)
    def send(url, method, body):
        calls.append(body['text'])
        return {'ok': len(calls) != 2}
    monkeypatch.setattr(rw, '_json_req', send)
    env['TELEGRAM_BOT_TOKEN'] = 'fake-token'
    assert not rw.deliver_codex(env, tasks[0], '42', '', True)
    assert rw.deliver_codex(env, tasks[0], '42', '', True)
    assert list(map(len, calls)) == [4000, 100, 100]


def test_uncertain_codex_execution_is_not_replayed(worker, monkeypatch):
    _, _, tasks, env = worker
    calls = []
    monkeypatch.setattr(rw, '_codex_formulate', lambda *a: calls.append('execute') or '')
    assert not rw.deliver_codex(env, tasks[0], '42', '', True)
    assert not rw.deliver_codex(env, tasks[0], '42', '', True)
    assert calls == ['execute']


def test_done_recurring_task_is_not_reopened(worker):
    _, calls, tasks, env = worker
    tasks[0]['done'] = True
    rw.run(env)
    assert calls == []


def test_silent_receipt_closes_occurrence_without_a_message(tmp_path):
    """Тиха докачка нікому не пише — квитанція `--silent` закриває запуск без
    рядка в messages.db, але лише з підсумком."""
    import reminder_receipt as receipt
    event = receipt.prepare(tmp_path, {'id': 40, 'due_date': '2026-10-13T09:00:00Z'}, '42')
    with pytest.raises(ValueError):
        receipt.confirm_silent(tmp_path, event['key'], '  ')
    receipt.confirm_silent(tmp_path, event['key'], 'daily_counts: 12 items')
    done = receipt.read(tmp_path, event['key'])
    assert done['status'] == 'delivered' and done['silent'] and done['note']


def test_silent_receipt_advances_recurring(worker, monkeypatch):
    import reminder_receipt as receipt
    _, calls, tasks, env = worker
    event = receipt.prepare(rw.AGENT_DIR, tasks[0], '42')
    receipt.confirm_silent(rw.AGENT_DIR, event['key'], 'ok')
    rw.run(env)
    assert [c[0] for c in calls] == ['update']


def test_wake_prompt_offers_the_silent_receipt(worker):
    _, calls, _, env = worker
    rw.run(env)
    prompt = next(c[1][1] for c in calls if c[0] == 'wake')
    assert '--silent --note' in prompt


def test_stuck_recurring_occurrence_moves_to_next_slot(worker):
    """Повторювана подія needs_attention не тримає задачу на старому слоті вічно, але й не
    повторюється і не позначається виконаною."""
    import reminder_receipt as receipt
    _, calls, tasks, env = worker
    tasks[0].update(repeat_after=10800,
                    due_date=(datetime.now(timezone.utc) - timedelta(hours=2)).isoformat())
    event = receipt.prepare(rw.AGENT_DIR, tasks[0], '42')
    event['status'] = 'needs_attention'
    receipt.write(rw.AGENT_DIR, event)
    rw.run(env)
    assert [c[0] for c in calls] == ['update']
    assert receipt.read(rw.AGENT_DIR, event['key'])['status'] == 'needs_attention'


def test_fresh_stuck_occurrence_waits_and_logs_once(worker, monkeypatch):
    import reminder_receipt as receipt
    _, calls, tasks, env = worker
    said = []
    monkeypatch.setattr(rw, '_log', said.append)
    event = receipt.prepare(rw.AGENT_DIR, tasks[0], '42')
    event['status'] = 'needs_attention'
    receipt.write(rw.AGENT_DIR, event)
    rw.run(env)
    rw.run(env)
    assert calls == []
    assert len([s for s in said if 'PENDING' in s]) == 1


def test_stuck_one_off_is_never_moved(worker):
    import reminder_receipt as receipt
    _, calls, tasks, env = worker
    tasks[0].update(repeat_after=0,
                    due_date=(datetime.now(timezone.utc) - timedelta(days=1)).isoformat())
    event = receipt.prepare(rw.AGENT_DIR, tasks[0], '42')
    event['status'] = 'needs_attention'
    receipt.write(rw.AGENT_DIR, event)
    rw.run(env)
    assert calls == []


def test_catchup_label_delivers_a_missed_weekly_slot_late(worker):
    """Тижневий звіт пропустили (сесія зайнята з ранку) — з лейблом `catchup` він приходить
    пізніше з позначкою догонки, а не зникає під STALE SLOT. Due не чіпаємо до квитанції."""
    _, calls, tasks, env = worker
    tasks[0].update(repeat_after=7 * 86400, labels=[{'title': 'catchup'}],
                    due_date=(datetime.now(timezone.utc) - timedelta(hours=5)).isoformat())
    rw.run(env)
    wakes = [c for c in calls if c[0] == 'wake']
    assert len(wakes) == 1
    assert 'ДОГОНКА' in wakes[0][1][1]
    assert not any(c[0] == 'update' for c in calls)


def test_without_label_a_missed_slot_is_caught_up_within_the_default_window(worker):
    """Сесія годинами в ліміті — пропущений слот після відновлення приходить з
    позначкою догонки, а не зникає під STALE SLOT."""
    _, calls, tasks, env = worker
    tasks[0].update(repeat_after=7 * 86400,
                    due_date=(datetime.now(timezone.utc) - timedelta(hours=5)).isoformat())
    rw.run(env)
    wakes = [c for c in calls if c[0] == 'wake']
    assert len(wakes) == 1 and 'ДОГОНКА' in wakes[0][1][1]
    assert not any(c[0] == 'update' for c in calls)


@pytest.mark.parametrize('rep, hours, labels', [
    (7 * 86400, 13, []),                       # поза 12 год
    (86400, 13, []),                           # щоденна: вікно — пів періоду
    (7 * 86400, 5, [{'title': 'nocatchup'}]),  # явна відмова від догонки
    (7 * 86400, 5, [{'title': 'timer'}]),      # виконує таймер, не сесія
])
def test_stale_slot_is_skipped_outside_the_catchup_window(worker, rep, hours, labels):
    _, calls, tasks, env = worker
    tasks[0].update(repeat_after=rep, labels=labels,
                    due_date=(datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat())
    rw.run(env)
    assert [c[0] for c in calls] == ['update']


def test_catchup_older_than_a_week_is_skipped(worker):
    _, calls, tasks, env = worker
    tasks[0].update(repeat_after=7 * 86400, labels=[{'title': 'catchup'}],
                    due_date=(datetime.now(timezone.utc) - timedelta(days=8)).isoformat())
    rw.run(env)
    assert [c[0] for c in calls] == ['update']


def test_catchup_receipt_moves_the_task_to_a_future_slot_once(worker):
    """Після підтвердженої догонки наступний due — у майбутньому, тож другої догонки за ті самі
    пропущені тижні не буде."""
    import reminder_receipt as receipt
    _, calls, tasks, env = worker
    tasks[0].update(repeat_after=7 * 86400, labels=[{'title': 'catchup'}],
                    due_date=(datetime.now(timezone.utc) - timedelta(days=3)).isoformat())
    rw.run(env)
    event = receipt.read(rw.AGENT_DIR, receipt.event_key(tasks[0], '42'))
    event['status'] = 'delivered'
    receipt.write(rw.AGENT_DIR, event)
    calls.clear()
    rw.run(env)
    ups = [c[1] for c in calls if c[0] == 'update']
    assert len(ups) == 1
    assert datetime.fromisoformat(ups[0]['due_date'].replace('Z', '+00:00')) > datetime.now(timezone.utc)
