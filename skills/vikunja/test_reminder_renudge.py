"""Повторне нагадування про застряглу одноразову задачу (REMINDER_RENUDGE_HOURS / REMINDER_RENUDGE_MAX).

Одноразова задача, що не отримала квитанції за MAX_ONEOFF_WAKES будінь, стає `needs_attention`, і далі
воркер лише пише PENDING (задачі без квитанції висять тижнями — потрібен повтор незакритих).
Повтор б'є саме по них, а НЕ по лейблу `reminded`: у шаблоні його ставить воркер після підтвердженої
квитанції, тобто він означає «виконано», і повтор за ним смикав би виконані задачі.

Повтор №n — окрема подія квитанції (ключ від due + «#renudge<n>»): агент підтверджує саме її, а її
підтверджена доставка закриває й оригінальну подію. Без REMINDER_RENUDGE_HOURS воркер не змінився.
"""
import copy
import json
import sqlite3
import time
import types
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest

import reminder_receipt as receipts
import reminder_worker as rw

CHAT = '42'
HOUR = 3600
DAY = 86400


def _iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def renudge_key(task, n, chat=CHAT):
    """Ключ квитанції повтору №n — за формулою з ТЗ, незалежно від хелперів воркера."""
    return receipts.event_key(dict(task, due_date=f"{task['due_date']}#renudge{n}"), chat)


class Worker:
    """Воркер на підробленому Vikunja: годинник, будіння, сесія й дзвінки до API — під контролем."""

    def __init__(self, tmp_path, monkeypatch):
        self.clock = time.time()
        self.state, self.calls, self.tasks, self.logs = {}, [], [], []
        self.wake_ok = True          # що повертає wake_session
        self.session_ok = True       # чи вільна сесія
        self.monkeypatch = monkeypatch
        # Годинник воркера (now = time.time()) — наш; решта `time` лишається справжнім.
        monkeypatch.setattr(rw, 'time', types.SimpleNamespace(
            time=lambda: self.clock, strftime=time.strftime, gmtime=time.gmtime))
        monkeypatch.setattr(rw, 'AGENT_DIR', tmp_path)
        monkeypatch.setattr(rw, 'IS_CODEX', False)
        monkeypatch.setattr(rw, 'load_owners', lambda: [])
        monkeypatch.setattr(rw, 'consolidate_to_mon', lambda *a: None)
        monkeypatch.setattr(rw, 'fetch_all_tasks', lambda *a: copy.deepcopy(self.tasks))
        monkeypatch.setattr(rw, 'load_state', lambda: self.state)
        monkeypatch.setattr(rw, 'save_state', lambda s: self.state.update(s))
        monkeypatch.setattr(rw, 'session_ready', lambda *a: self.session_ok)
        monkeypatch.setattr(rw, 'wake_session', lambda *a: self.calls.append(('wake', a)) or self.wake_ok)
        monkeypatch.setattr(rw, '_task_update', lambda *a, **kw: self.calls.append(('update', kw)))
        monkeypatch.setattr(rw, '_mark_reminded_label', lambda *a: self.calls.append(('label', a)))
        monkeypatch.setattr(rw, '_log', self.logs.append)
        # Одноразова задача: due три доби тому, остання зміна у Vikunja — дві доби тому.
        self.tasks.append({'id': 1, 'title': 'передати звіт', 'description': '', 'done': False,
                           'labels': [], 'repeat_after': 0,
                           'due_date': _iso(self.clock - 3 * DAY), 'updated': _iso(self.clock - 2 * DAY)})
        self.env = {'VIKUNJA_PROJECT_ID': '1', 'TELEGRAM_OWNER_ID': CHAT, 'AGENT_TIMEZONE': 'UTC'}

    @property
    def task(self):
        return self.tasks[0]

    def run(self):
        rw.run(self.env)

    def advance(self, hours):
        self.clock += hours * HOUR

    def kinds(self):
        return [c[0] for c in self.calls]

    @property
    def prompts(self):
        return [c[1][1] for c in self.calls if c[0] == 'wake']

    def stuck(self, status='needs_attention', chat=CHAT):
        """Оригінальна подія, яка вже здалась: 3 будіння без квитанції. Повертає її ключ."""
        event = receipts.prepare(rw.AGENT_DIR, self.task, chat)
        event.update(status=status, attempts=rw.MAX_ONEOFF_WAKES)
        receipts.write(rw.AGENT_DIR, event)
        return event['key']

    def receipt_files(self):
        return sorted(p.stem for p in (rw.AGENT_DIR / 'vikunja-data' / 'receipts').glob('*.json'))


@pytest.fixture
def w(tmp_path, monkeypatch):
    return Worker(tmp_path, monkeypatch)


def _outbound(root, key, message_id, ts_ms):
    """Рядок «агент справді відповів» у messages.db, як його бачить reminder_receipt.confirm."""
    dbpath = root / '.claude/channels/telegram/messages.db'
    dbpath.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(dbpath)) as db:
        db.execute('CREATE TABLE IF NOT EXISTS messages(chat_id TEXT, direction TEXT, message_id INTEGER, ts INTEGER)')
        db.execute('INSERT INTO messages VALUES (?, ?, ?, ?)',
                   (receipts.read(root, key)['chat_id'], 'out', message_id, ts_ms))
        db.commit()


# ── вимкнено: воркер як був ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize('hours', [None, '', '0', '-1', 'abc', 'nan'])
def test_no_usable_hours_setting_means_nothing_new_ever_happens(w, hours):
    if hours is not None:
        w.env['REMINDER_RENUDGE_HOURS'] = hours
    key = w.stuck()
    for _ in range(4):
        w.advance(100)
        w.run()
    assert w.calls == []
    assert w.receipt_files() == [key]
    assert 'renudges' not in w.state['1']


def test_without_env_the_one_off_lifecycle_is_exactly_the_old_one(w):
    """3 будіння → одне «no delivery receipt» → одне «outcome requires review» → тиша хоч і через
    1500 год. Жодних нових викликів API, будінь, квитанцій чи ключів у стані."""
    for _ in range(3):
        w.run()
        w.advance(0.2)
    w.run()                                     # 4-й тік: спроби вичерпано
    for _ in range(3):
        w.advance(500)
        w.run()
    assert w.kinds() == ['wake', 'wake', 'wake']
    assert len([l for l in w.logs if 'no delivery receipt after 3 wakes' in l]) == 1
    assert len([l for l in w.logs if 'outcome requires review' in l]) == 1
    assert not any('re-woke' in l or 'ПОВТОРН' in l for l in w.logs + w.prompts)
    assert set(w.state['1']) == {'rep', 'last', 'status', 'pending_logged'}
    assert len(w.receipt_files()) == 1


# ── увімкнено: що саме й коли ─────────────────────────────────────────────────────────────────

def test_stuck_one_off_gets_a_renudge_under_a_new_event_key(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    origin = w.stuck()
    w.run()
    key1 = renudge_key(w.task, 1)
    assert w.kinds() == ['wake']
    prompt = w.prompts[0]
    assert prompt.startswith('СИСТЕМА-НАГАДУВАННЯ:')          # хуки впізнають тригер за початком
    assert 'ПОВТОРНЕ НАГАДУВАННЯ №1' in prompt
    assert f'--event {key1} --message-id' in prompt and f'--event {key1} --silent' in prompt
    assert origin not in prompt                               # ключ оригіналу агентові не даємо
    event = receipts.read(rw.AGENT_DIR, key1)
    assert (event['status'], event['attempts'], event['task_id'], event['chat_id']) == ('awaiting_delivery', 1, 1, CHAT)
    assert receipts.read(rw.AGENT_DIR, origin)['status'] == 'needs_attention'
    st = w.state['1']
    assert (st['renudges'], st['renudged_at'], st['renudge_key']) == (1, w.clock, origin)
    assert any('re-woke #1 (one-off, повторне №1)' in l for l in w.logs)


def test_renudge_prompt_keeps_the_contract_the_recipient_and_the_receipt_commands(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.task['description'] = '<p>Запусти python3 skills/report.py</p>'
    w.stuck()
    w.run()
    prompt = w.prompts[0]
    assert prompt.startswith('СИСТЕМА-НАГАДУВАННЯ: настав час задачі #1')
    assert 'Запусти python3 skills/report.py' in prompt
    assert prompt.index('--- кінець опису ---') < prompt.index('ПОВТОРНЕ НАГАДУВАННЯ')   # префікс стоїть у tail
    assert 'НЕ змінюй done, due_date або лейбли' in prompt
    assert 'chat_id=42' in prompt
    assert '--silent --note' in prompt


def test_renudge_goes_to_the_recipient_of_the_task_and_is_keyed_by_that_chat(w, monkeypatch):
    monkeypatch.setattr(rw, 'load_owners', lambda: [
        {'key': 'bob', 'chat_id': '137', 'name': 'Bob', 'primary': False}])
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.task['labels'] = [{'title': 'for:bob'}]
    w.stuck(chat='137')
    w.run()
    assert 'chat_id=137 (Bob)' in w.prompts[0]
    assert f'--event {renudge_key(w.task, 1, "137")} ' in w.prompts[0]


def test_no_second_renudge_before_the_interval_has_passed(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.stuck()
    w.run()
    assert len(w.prompts) == 1
    w.advance(5.9)
    w.run()
    assert len(w.prompts) == 1                               # 5.9 год від повтору — рано
    w.advance(0.2)
    w.run()
    assert len(w.prompts) == 2                               # 6.1 год — №2
    assert 'ПОВТОРНЕ НАГАДУВАННЯ №2' in w.prompts[1]
    assert f'--event {renudge_key(w.task, 2)} ' in w.prompts[1]


@pytest.mark.parametrize('limit, expected', [('1', 1), ('2', 2), ('3', 3), (None, 2), ('0', 0)])
def test_renudge_stops_at_the_limit(w, limit, expected):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    if limit is not None:
        w.env['REMINDER_RENUDGE_MAX'] = limit
    w.stuck()
    for _ in range(6):
        w.run()
        w.advance(7)
    keys = [p.split('--event ')[1].split()[0] for p in w.prompts]
    assert len(keys) == expected == len(set(keys))           # кожен повтор — своя подія
    assert w.state['1'].get('renudges', 0) == expected


def test_recent_movement_on_the_task_postpones_the_renudge(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.task['updated'] = _iso(w.clock - 1 * HOUR)             # агент щойно дописав опис
    w.stuck()
    w.run()
    assert w.calls == []
    w.advance(4.9)
    w.run()
    assert w.calls == []                                     # 5.9 год від руху
    w.advance(0.2)
    w.run()
    assert len(w.prompts) == 1


def test_full_lifecycle_three_wakes_then_pending_then_two_renudges_then_silence(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    for _ in range(3):
        w.run()
        w.advance(0.2)
    w.run()                                                  # PENDING
    assert len(w.prompts) == 3 and not any('ПОВТОРН' in p for p in w.prompts)
    w.advance(5)
    w.run()
    assert len(w.prompts) == 3                               # ~5.2 год від останнього будіння
    w.advance(1.5)
    w.run()
    assert len(w.prompts) == 4 and 'ПОВТОРНЕ НАГАДУВАННЯ №1' in w.prompts[3]
    w.advance(7)
    w.run()
    assert len(w.prompts) == 5 and 'ПОВТОРНЕ НАГАДУВАННЯ №2' in w.prompts[4]
    for _ in range(3):
        w.advance(100)
        w.run()
    assert len(w.prompts) == 5                               # ліміт 2 — далі спокій
    assert 'label' not in w.kinds() and 'update' not in w.kinds()


# ── підтверджений повтор закриває оригінал ────────────────────────────────────────────────────

@pytest.mark.parametrize('how', ['silent', 'message'])
def test_confirmed_renudge_closes_the_original_and_labels_the_task(w, how):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    origin = w.stuck()
    w.run()
    key1 = renudge_key(w.task, 1)
    if how == 'silent':
        receipts.confirm_silent(rw.AGENT_DIR, key1, 'зроблено, звіт передано')
    else:
        _outbound(rw.AGENT_DIR, key1, 7, int(receipts.read(rw.AGENT_DIR, key1)['created_at'] * 1000) + 1)
        receipts.confirm(rw.AGENT_DIR, key1, 7)
    w.calls.clear()
    w.run()
    assert w.kinds() == ['label']                            # `reminded` вішає звичайна гілка «delivered»
    closed = receipts.read(rw.AGENT_DIR, origin)
    assert (closed['status'], closed['closed_by']) == ('delivered', key1)
    assert w.state['1']['status'] == 'delivered'
    w.advance(100)
    w.run()
    assert 'wake' not in w.kinds()                           # і більше не будимо
    assert w.receipt_files() == sorted([origin, key1])


def test_an_older_message_does_not_confirm_a_renudge(w):
    """Нова подія має свій created_at: відповідь, надіслана ДО повтору, його не підтверджує."""
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.stuck()
    w.run()
    key1 = renudge_key(w.task, 1)
    created = int(receipts.read(rw.AGENT_DIR, key1)['created_at'] * 1000)
    _outbound(rw.AGENT_DIR, key1, 7, created - 5000)
    with pytest.raises(ValueError):
        receipts.confirm(rw.AGENT_DIR, key1, 7)
    _outbound(rw.AGENT_DIR, key1, 8, created + 1)
    receipts.confirm(rw.AGENT_DIR, key1, 8)
    assert receipts.read(rw.AGENT_DIR, key1)['status'] == 'delivered'


def test_late_confirmation_of_an_earlier_renudge_still_closes_the_original(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    origin = w.stuck()
    w.run()
    w.advance(7)
    w.run()
    assert len(w.prompts) == 2                               # №1 і №2 вже пішли
    key1 = renudge_key(w.task, 1)
    receipts.confirm_silent(rw.AGENT_DIR, key1, 'відповів на №1 із запізненням')
    w.calls.clear()
    w.run()
    assert w.kinds() == ['label']
    assert receipts.read(rw.AGENT_DIR, origin)['closed_by'] == key1


def test_unconfirmed_renudge_leaves_the_original_stuck(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    origin = w.stuck()
    w.run()
    w.advance(1)
    w.run()
    assert receipts.read(rw.AGENT_DIR, origin)['status'] == 'needs_attention'
    assert 'label' not in w.kinds()


# ── кого повтор не чіпає ──────────────────────────────────────────────────────────────────────

def test_a_delivered_reminded_one_off_is_never_renudged(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.task['labels'] = [{'title': 'reminded'}]
    key = w.stuck(status='delivered')
    for _ in range(3):
        w.advance(100)
        w.run()
    assert 'wake' not in w.kinds()
    assert w.receipt_files() == [key]
    assert 'renudges' not in w.state['1']


def test_reminded_label_means_done_even_when_the_event_is_stuck(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.task['labels'] = [{'title': 'reminded'}]
    key = w.stuck()
    w.run()
    w.advance(100)
    w.run()
    assert w.calls == []
    assert w.receipt_files() == [key]


def test_a_done_task_is_not_renudged(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.task['done'] = True
    w.stuck()
    w.run()
    assert w.calls == []


@pytest.mark.parametrize('kind, expected', [
    ('repeat', []),                          # свіжий слот: лише PENDING, як і було
    ('pattern', []),                         # rep:-лейбл (усі дні) — теж повторювана
    ('stale-repeat', ['update'] * 3),        # слот давно застарів: звичайний STALE PENDING, due переноситься
])
def test_recurring_tasks_are_never_renudged(w, kind, expected):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    if kind == 'repeat':
        w.task.update(repeat_after=DAY, due_date=_iso(time.time() - 60))
    elif kind == 'pattern':
        w.task.update(labels=[{'title': 'rep:1,2,3,4,5,6,7'}], due_date=_iso(time.time() - 60))
    else:
        w.task.update(repeat_after=DAY)
    key = w.stuck()
    for _ in range(3):
        w.advance(100)
        w.run()
    assert w.kinds() == expected
    assert w.receipt_files() == [key]
    assert 'renudges' not in w.state['1']


# ── ворота звичайного будіння діють і на повтор ───────────────────────────────────────────────

@pytest.mark.parametrize('label', ['worker:miro', 'timer'])
def test_worker_and_timer_labels_keep_the_renudge_away(w, label):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.task['labels'] = [{'title': label}]
    key = w.stuck()
    w.run()
    assert w.calls == []
    assert w.receipt_files() == [key]


def test_busy_session_defers_the_renudge_until_it_is_ready(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.stuck()
    w.session_ok = False
    w.run()
    assert w.calls == []
    assert any('not ready' in l for l in w.logs)
    assert w.state['1'].get('renudges') is None
    w.session_ok = True
    w.run()
    assert len(w.prompts) == 1


def test_debounce_still_applies_to_the_renudge(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '0.001'                # поріг повтору ≈ 4 с, щоб відсіяти лише debounce
    w.stuck()
    w.run()                                                  # перший повтор
    assert len(w.prompts) == 1
    w.advance(60 / HOUR)                                     # 60 с: поріг повтору (≈4 с) минув, debounce (10 хв) — ні
    w.run()
    assert len(w.prompts) == 1
    w.advance(700 / HOUR)                                    # >10 хв від останнього будіння
    w.run()
    assert len(w.prompts) == 2


def test_codex_has_no_renudge(w, monkeypatch):
    monkeypatch.setattr(rw, 'IS_CODEX', True)
    monkeypatch.setattr(rw, 'deliver_codex', lambda *a: w.calls.append(('codex', a)) or True)
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    key = w.stuck()
    w.run()
    w.advance(100)
    w.run()
    assert w.calls == []
    assert w.receipt_files() == [key]


# ── межі однієї події ─────────────────────────────────────────────────────────────────────────

def test_a_moved_due_is_a_new_event_and_counts_its_renudges_from_zero(w):
    w.env.update(REMINDER_RENUDGE_HOURS='6', REMINDER_RENUDGE_MAX='1')
    w.stuck()
    w.run()
    w.advance(7)
    w.run()
    assert len(w.prompts) == 1                               # ліміт 1 вичерпано
    w.task.update(due_date=_iso(time.time() - 2 * HOUR), updated=_iso(w.clock - 30 * HOUR))
    new_origin = w.stuck()                                   # нова подія застрягла теж
    w.run()
    assert len(w.prompts) == 2                               # вичерпаний ліміт старого due не глушить нове
    assert f'--event {renudge_key(w.task, 1)} ' in w.prompts[1]
    assert w.state['1']['renudge_key'] == new_origin and w.state['1']['renudges'] == 1


def test_a_failed_wake_does_not_use_up_the_renudge(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.wake_ok = False
    w.stuck()
    w.run()
    key1 = renudge_key(w.task, 1)
    assert len(w.prompts) == 1 and 'renudges' not in w.state['1']
    assert receipts.read(rw.AGENT_DIR, key1)['attempts'] == 1
    assert any('wake uncertain' in l for l in w.logs)
    w.wake_ok = True
    w.advance(0.2)
    w.run()
    assert len(w.prompts) == 1                               # від невдалої спроби минуло лише 0.2 год
    w.advance(6)
    w.run()
    assert len(w.prompts) == 2
    retry = w.prompts[1]                                     # та сама подія, режим «відновлення»
    assert f'відновлення події {key1}' in retry and 'ПОВТОРНЕ НАГАДУВАННЯ №1' in retry
    assert w.state['1']['renudges'] == 1


def test_three_failed_wakes_use_the_number_up_once_and_without_log_spam(w):
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    w.wake_ok = False
    w.stuck()
    for _ in range(3):
        w.run()
        w.advance(7)
    w.run()                                                  # attempts == 3 → номер витрачено
    assert w.state['1']['renudges'] == 1
    assert len([l for l in w.logs if 'повторне №1 витрачено' in l]) == 1
    for _ in range(5):
        w.run()
    assert len([l for l in w.logs if 'витрачено' in l]) == 1
    assert len(w.prompts) == 3                               # нових будінь нема
    w.wake_ok = True
    w.advance(7)
    w.run()
    assert 'ПОВТОРНЕ НАГАДУВАННЯ №2' in w.prompts[-1]


def test_a_confirmed_renudge_is_not_overwritten_after_a_failed_wake(w):
    """Будіння вважалось невдалим, але промпт дійшов і агент підтвердив повтор: квитанцію не
    перезаписуємо, вдруге не будимо, а оригінал закривається."""
    w.env['REMINDER_RENUDGE_HOURS'] = '6'
    origin = w.stuck()
    w.wake_ok = False
    w.run()
    key1 = renudge_key(w.task, 1)
    receipts.confirm_silent(rw.AGENT_DIR, key1, 'зроблено')
    w.advance(7)
    w.calls.clear()
    w.run()
    assert 'wake' not in w.kinds()
    assert receipts.read(rw.AGENT_DIR, key1)['status'] == 'delivered'
    w.run()
    assert w.kinds() == ['label']
    assert receipts.read(rw.AGENT_DIR, origin)['closed_by'] == key1


# ── _renudge_due напряму ──────────────────────────────────────────────────────────────────────

NOW = 1_000_000_000.0
ENV6 = {'REMINDER_RENUDGE_HOURS': '6'}


def test_renudge_due_counts_from_the_latest_movement():
    assert rw._renudge_due(ENV6, {'updated': _iso(NOW - 7 * HOUR)}, {}, NOW) == 1
    assert rw._renudge_due(ENV6, {'updated': _iso(NOW - 5 * HOUR)}, {}, NOW) == 0
    old = {'updated': _iso(NOW - 50 * HOUR)}
    assert rw._renudge_due(ENV6, old, {'last': NOW - 3 * HOUR}, NOW) == 0
    assert rw._renudge_due(ENV6, old, {'renudged_at': NOW - 3 * HOUR}, NOW) == 0
    assert rw._renudge_due(ENV6, old, {'renudges': 1, 'renudged_at': NOW - 7 * HOUR}, NOW) == 2
    assert rw._renudge_due(ENV6, old, {'renudges': 2, 'renudged_at': NOW - 7 * HOUR}, NOW) == 0


@pytest.mark.parametrize('updated', [
    None, '', 'не дата', '0001-01-01T00:00:00Z',            # Vikunja так віддає «порожню» дату
    '2001-09-01T00:00:00+00:00', '2001-09-01T00:00:00',     # NOW — 2001-09-09T01:46:40Z; це вісім діб тому
])
def test_renudge_due_reads_any_updated_value_without_crashing(updated):
    assert rw._renudge_due(ENV6, {'updated': updated}, {}, NOW) == 1


def test_renudge_due_reads_offsets_and_naive_dates_as_the_same_instant():
    inst = datetime.fromtimestamp(NOW - 5 * HOUR, timezone.utc)
    z = inst.strftime('%Y-%m-%dT%H:%M:%SZ')
    plus3 = inst.astimezone(timezone(timedelta(hours=3))).isoformat()
    naive = inst.strftime('%Y-%m-%dT%H:%M:%S')
    for updated in (z, plus3, naive):
        assert rw._renudge_due(ENV6, {'updated': updated}, {}, NOW) == 0     # 5 год < 6


@pytest.mark.parametrize('env', [
    {}, {'REMINDER_RENUDGE_HOURS': '0'}, {'REMINDER_RENUDGE_HOURS': '-2'}, {'REMINDER_RENUDGE_HOURS': 'x'},
    {'REMINDER_RENUDGE_HOURS': '6', 'REMINDER_RENUDGE_MAX': 'x'},
    {'REMINDER_RENUDGE_HOURS': '6', 'REMINDER_RENUDGE_MAX': '0'},
])
def test_renudge_due_is_off_for_missing_or_broken_settings(env):
    assert rw._renudge_due(env, {'updated': _iso(NOW - 99 * HOUR)}, {}, NOW) == 0


def test_defaults_are_off_and_two():
    assert rw.RENUDGE_HOURS_DEFAULT == 0.0 and rw.RENUDGE_MAX_DEFAULT == 2
