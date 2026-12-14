"""Сесія в ліміті: воркер не палить спроби, шле назву сам і виконує пропущене після відновлення.

Будіння приходили вчасно, але сесія на кожне за секунду відповідала «You've hit your weekly/session
limit». Нагадування дійшли б із запізненням, а три відмови = три «спроби», після яких задачі не
виконались би ні вчасно, ні після відновлення сесії.

Тепер: відмова помилкою API — не спроба; поки відмова свіжа, будінь немає (HOLD), далі одне пробне
за тік; одноразовій воркер одразу шле назву ботом, але подію не закриває — після відновлення агент
отримує будіння із запискою «назву вже надіслано» і виконує дію з опису.
"""
import copy
import json
import os
import time
import types
from datetime import datetime, timezone

import pytest

import reminder_receipt as receipts
import reminder_worker as rw

CHAT = '42'


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.000Z')


class Worker:
    def __init__(self, tmp_path, monkeypatch):
        self.root = tmp_path
        self.clock = time.time()
        self.state, self.calls, self.logs, self.sent = {}, [], [], []
        self.send_ok = True
        monkeypatch.setattr(rw, 'time', types.SimpleNamespace(
            time=lambda: self.clock, strftime=time.strftime, gmtime=time.gmtime))
        monkeypatch.setattr(rw, 'AGENT_DIR', tmp_path)
        age = rw.slot_age
        monkeypatch.setattr(rw, 'slot_age', lambda due, now=None: age(
            due, now or datetime.fromtimestamp(self.clock, timezone.utc)))
        monkeypatch.setattr(rw, 'IS_CODEX', False)
        monkeypatch.setattr(rw, 'load_owners', lambda: [])
        monkeypatch.setattr(rw, 'consolidate_to_mon', lambda *a: None)
        monkeypatch.setattr(rw, 'fetch_all_tasks', lambda *a: copy.deepcopy(self.tasks))
        monkeypatch.setattr(rw, 'load_state', lambda: self.state)
        monkeypatch.setattr(rw, 'save_state', lambda s: self.state.update(s))
        monkeypatch.setattr(rw, 'session_ready', lambda *a: True)
        self.wake_at = []
        monkeypatch.setattr(rw, 'wake_session', lambda *a: self.wake_at.append(self.clock)
                            or self.calls.append(('wake', a[1])) or True)
        monkeypatch.setattr(rw, '_task_update', lambda *a, **kw: self.calls.append(('update', kw)))
        monkeypatch.setattr(rw, '_mark_reminded_label', lambda *a: self.calls.append(('label', a[1]['id'])))
        monkeypatch.setattr(rw, '_log', self.logs.append)
        monkeypatch.setattr(rw, '_json_req', self._req)
        self.tasks = [{'id': 3, 'title': 'Ski Arena: поговорити з власником', 'description': 'о 14:00',
                       'done': False, 'labels': [], 'repeat_after': 0,
                       'due_date': _iso(self.clock - 30), 'updated': _iso(self.clock - 3600)}]
        self.env = {'VIKUNJA_PROJECT_ID': '1', 'TELEGRAM_OWNER_ID': CHAT, 'AGENT_TIMEZONE': 'UTC',
                    'TELEGRAM_BOT_TOKEN': 'T'}
        self.jsonl = tmp_path / '.claude' / 'projects' / '-opt-x' / 's.jsonl'
        self.jsonl.parent.mkdir(parents=True)
        self.jsonl.write_text(json.dumps({'type': 'summary'}) + '\n')

    def _req(self, url, method='GET', body=None, headers=None):
        self.sent.append(body)
        return {'ok': True, 'result': {'message_id': 777}} if self.send_ok else None

    def answer(self, error=True, text="You've hit your session limit · resets 3:20pm (Europe/Kyiv)", at=None):
        entry = {'type': 'assistant', 'timestamp': _iso(at or self.clock + 1),
                 'message': {'content': [{'type': 'text', 'text': text}]}}
        if error:
            entry.update(isApiErrorMessage=True, apiErrorStatus=429)
        with self.jsonl.open('a') as fh:
            fh.write(json.dumps(entry) + '\n')
        ts = max(at or self.clock + 1, self.jsonl.stat().st_mtime)
        os.utime(self.jsonl, (ts, ts))         # годинник тесту йде вперед — mtime за ним

    def tick(self, seconds=60):
        self.clock += seconds
        rw.run(self.env)

    def wakes(self):
        return [c[1] for c in self.calls if c[0] == 'wake']

    def event(self):
        return receipts.read(self.root, receipts.event_key(self.tasks[0], CHAT))


@pytest.fixture
def w(tmp_path, monkeypatch):
    return Worker(tmp_path, monkeypatch)


def test_limit_refusal_sends_title_once_and_keeps_the_event_open(w):
    w.tick(0)                                  # будіння вчасно
    assert len(w.wakes()) == 1 and not w.sent
    w.answer(error=True)                       # сесія: «hit your session limit»
    w.tick()                                   # наступний тік — шлемо назву самі
    assert w.sent == [{'chat_id': CHAT, 'text': '⏰ Ski Arena: поговорити з власником'}]
    ev = w.event()
    assert ev['status'] == 'awaiting_delivery' and ev['fallback_mid'] == 777
    assert ev['attempts'] == 0 and ev['refused'] == 1     # відмова — не спроба
    assert ('label', 3) not in w.calls         # не виконано — не reminded
    assert len(w.wakes()) == 1                 # записку в сесію в ліміті не шлемо
    assert any(l.startswith('FALLBACK #3') and 'message_id 777' in l for l in w.logs)


def test_session_in_limit_is_held_then_probed_without_burning_attempts(w):
    w.tick(0)
    w.answer(error=True)
    for _ in range(6 * 60):                    # 6 годин ліміту, відмова на кожну пробу
        n = len(w.wakes())
        w.tick()
        if len(w.wakes()) > n:
            w.answer(error=True)
    ev = w.event()
    assert ev['status'] == 'awaiting_delivery' and ev['attempts'] <= 1
    assert len(w.sent) == 1                    # назва — один раз
    gaps = [b - a for a, b in zip(w.wake_at, w.wake_at[1:])]
    assert len(gaps) >= 10 and min(gaps) >= rw.REFUSED_HOLD_SEC
    assert any(l.startswith('HOLD:') for l in w.logs)


def test_after_recovery_the_one_off_is_executed_with_a_note(w):
    w.tick(0)
    w.answer(error=True)
    for _ in range(40):
        w.tick()
        if w.wakes() and len(w.wakes()) > 1:
            break
    w.calls.clear()
    w.answer(error=False, text='Ліміт скинуто, працюю')    # сесія ожила
    for _ in range(11):
        w.tick()
    wakes = w.wakes()
    assert wakes, 'після відновлення задачу мають віддати агенту'
    assert 'уже отримав від бота' in wakes[-1] and '--silent' in wakes[-1]
    assert w.event()['status'] == 'awaiting_delivery'


def test_recurring_slot_missed_during_the_limit_is_caught_up(w):
    w.tasks[0].update(repeat_after=86400, title='ТТН 11:00')
    w.tick(0)
    w.answer(error=True)
    for _ in range(3 * 60):                    # 3 год ліміту, відмова на кожну пробу
        n = len(w.wakes())
        w.tick()
        if len(w.wakes()) > n:
            w.answer(error=True)
    assert not w.sent                          # повторювану назвою не заміняємо
    assert not any(c[0] == 'update' for c in w.calls)      # слот не пропущено
    w.answer(error=False, text='працюю')
    n = len(w.wakes())
    for _ in range(16):
        w.tick()
    assert len(w.wakes()) > n and 'ДОГОНКА' in w.wakes()[-1]
    assert not any(c[0] == 'update' for c in w.calls)


def test_recurring_slot_refused_past_the_window_rolls_forward(w):
    w.tasks[0].update(repeat_after=86400)
    w.tick(0)
    w.answer(error=True)
    for _ in range(13 * 60):
        n = len(w.wakes())
        w.tick()
        if len(w.wakes()) > n:
            w.answer(error=True)
        if any(c[0] == 'update' for c in w.calls):
            break
    assert any(c[0] == 'update' for c in w.calls)
    assert any(l.startswith('STALE REFUSED #3') for l in w.logs)
    assert w.event()['status'] == 'needs_attention'


def test_one_probe_per_tick_when_several_tasks_are_due(w):
    w.tasks.append(dict(w.tasks[0], id=4, title='друга'))
    w.answer(error=True, at=w.clock - rw.REFUSED_HOLD_SEC - 60)   # стара відмова, проба дозволена
    w.tick(0)
    assert len(w.wakes()) == 1


def test_session_that_answers_normally_is_left_alone(w):
    w.tick(0)
    w.answer(error=False, text='Дивлюсь задачу')
    for _ in range(5):
        w.tick()
    assert not w.sent and w.event()['status'] == 'awaiting_delivery'


def test_error_then_recovery_is_not_a_refusal(w):
    w.tick(0)
    w.answer(error=True)
    w.answer(error=False, text='ок', at=w.clock + 5)
    w.tick()
    assert not w.sent


def test_silent_session_waits_for_the_normal_rewake(w):
    w.tick(0)
    for _ in range(11):
        w.tick()
    assert not w.sent and len(w.wakes()) == 2   # друге будіння через 10 хв, як і було


def test_old_error_before_the_wake_does_not_count(w):
    w.answer(error=True, at=w.clock - 600)
    w.tick(0)
    w.tick()
    assert not w.sent


@pytest.mark.parametrize('off', ['off', '0', 'false'])
def test_switch_off(w, off):
    w.env['REMINDER_LIMIT_FALLBACK'] = off
    w.tick(0)
    w.answer(error=True)
    w.tick()
    assert not w.sent


def test_recurring_task_is_not_replaced_by_its_title(w):
    w.tasks[0]['repeat_after'] = 86400
    w.tick(0)
    w.answer(error=True)
    w.tick()
    assert not w.sent


def test_failed_send_keeps_the_event_open(w):
    w.send_ok = False
    w.tick(0)
    w.answer(error=True)
    w.tick()
    assert w.event()['status'] == 'awaiting_delivery'
    assert ('label', 3) not in w.calls
    assert any('пряме надсилання теж не вдалось' in l for l in w.logs)
    w.send_ok = True
    w.tick()
    assert w.event()['fallback_mid'] == 777 and w.event()['status'] == 'awaiting_delivery'


def test_token_from_channel_env_when_main_env_has_none(w):
    del w.env['TELEGRAM_BOT_TOKEN']
    tg = w.root / '.claude' / 'channels' / 'telegram'
    tg.mkdir(parents=True)
    (tg / '.env').write_text('AGENT_ID=x\nTELEGRAM_BOT_TOKEN="T2"\n')
    assert rw._bot_token(w.env) == 'T2'
