#!/usr/bin/env python3
"""Durable occurrence receipts. Confirm only a real Telegram outbound after execution.

Тиха задача (контракт каже власнику не писати: докачка, пуші) закривається `--silent --note`:
повідомлення немає, тож нема і що звіряти з messages.db. Без цього тихий повторюваний запуск
ніколи не мав би квитанції і назавжди зависав на своєму слоті.
"""
import argparse
import hashlib
import json
import os
import sqlite3
import tempfile
import time
from pathlib import Path


def event_key(task, chat):
    return hashlib.sha256(json.dumps([str(task['id']), task.get('due_date', ''), str(chat)]).encode()).hexdigest()[:32]


def _path(root, key):
    if len(key) != 32 or any(c not in '0123456789abcdef' for c in key):
        raise ValueError('Invalid event key')
    return Path(root) / 'vikunja-data/receipts' / (key + '.json')


def read(root, key):
    try:
        return json.loads(_path(root, key).read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {}


def write(root, event):
    path = _path(root, event['key'])
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.receipt-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as out:
            json.dump(event, out, ensure_ascii=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def prepare(root, task, chat):
    key = event_key(task, chat)
    event = read(root, key)
    if not event:
        event = {'key': key, 'task_id': task['id'], 'due_date': task.get('due_date'),
                 'chat_id': str(chat), 'created_at': time.time(), 'status': 'prepared', 'attempts': 0}
        write(root, event)
    return event


def confirm(root, key, message_id):
    event = read(root, key)
    if not event:
        raise ValueError('Unknown reminder occurrence')
    dbpath = Path(root) / '.claude/channels/telegram/messages.db'
    with sqlite3.connect(dbpath.as_uri() + '?mode=ro', uri=True) as db:
        found = db.execute(
            "SELECT 1 FROM messages WHERE chat_id=? AND direction='out' AND message_id=? AND ts>=? LIMIT 1",
            (event['chat_id'], int(message_id), int(event['created_at'] * 1000))).fetchone()
    if not found:
        raise ValueError('No matching confirmed Telegram outbound for this occurrence')
    event.update(status='delivered', message_id=int(message_id), delivered_at=time.time())
    write(root, event)
    return event


def confirm_silent(root, key, note):
    """Occurrence done by contract WITHOUT a message to anyone. The note is the agent's own
    one-line outcome (what ran, what came out) — the only trace a silent run leaves."""
    event = read(root, key)
    if not event:
        raise ValueError('Unknown reminder occurrence')
    note = ' '.join((note or '').split())
    if not note:
        raise ValueError('--silent needs --note: one line with what ran and its result')
    event.update(status='delivered', silent=True, note=note[:500], delivered_at=time.time())
    write(root, event)
    return event


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--event', required=True)
    how = parser.add_mutually_exclusive_group(required=True)
    how.add_argument('--message-id', type=int)
    how.add_argument('--silent', action='store_true',
                     help='контракт задачі — нікому не писати; підсумок запуску в --note')
    parser.add_argument('--note', default='')
    args = parser.parse_args()
    root = Path(os.environ.get('AGENT_DIR') or Path(__file__).resolve().parents[2])
    if args.silent:
        print(json.dumps(confirm_silent(root, args.event, args.note), ensure_ascii=False))
    else:
        print(json.dumps(confirm(root, args.event, args.message_id)))
