"""User-visible regressions of the context / reply hooks."""
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import context_injector as ci
import ctx_common as cc
import ctx_slot
import promise_guard as pg
import reply_guard as rg


def test_soul_tail_survives_real_slots(tmp_path, monkeypatch):
    (tmp_path / 'SOUL.md').write_text('identity\n' + 'x' * 11000 + '\nTAIL', encoding='utf8')
    monkeypatch.setattr(ci, 'PERSONA_DIR', tmp_path)
    chunks = cc.chunk_text(ctx_slot.persona_section('hello'))
    assert 'TAIL' in ''.join(cc.slot_output(chunks, i, 6) for i in range(6))


def test_topic_excerpt_has_full_file_pointer(tmp_path, monkeypatch):
    (tmp_path / 'project.md').write_text('project ' * 400, encoding='utf8')
    monkeypatch.setattr(ci, 'PERSONA_DIR', tmp_path)
    assert 'persona/project.md' in ci.persona_memory_block('project')


def test_followup_not_routed_to_terminal():
    result = '\n'.join(ci.core_parts('СИСТЕМА-ФОЛОУАП: напиши власнику'))
    assert ci.terminal_instruction() not in result


@pytest.mark.parametrize('name,inp', [
    ('mcp__vikunja__task_get', {'id': 1}),
    ('mcp__vikunja__task_create', {'title': 'no date'}),
    ('Bash', {'command': 'python skills/vikunja/vikunja_cli.py list'}),
])
def test_read_or_undated_task_not_alarm(name, inp):
    entries = [({'message': {'role': 'assistant', 'content': [
        {'type': 'tool_use', 'id': 'a', 'name': name, 'input': inp}]}}, '')]
    assert pg.scan_turn(entries)[1] is False


@pytest.mark.parametrize('chat,text', [('42', 'Дивлюся'), ('42', 'Checking ' + 'the requested sources ' * 20), ('99', 'Ось готовий звіт')])
def test_ack_or_wrong_chat_does_not_mask_terminal_final(tmp_path, monkeypatch, capsys, chat, text):
    entries = [
        {'message': {'role': 'user', 'content': '<channel chat_id="42">зроби звіт</channel>'}},
        {'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'ack',
            'name': 'mcp__telegram__reply', 'input': {'chat_id': chat, 'text': text}}]}},
        {'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'ack', 'content': 'sent (id: 1)'}]}},
        {'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': 'Результат аналізу. ' * 30}]}},
    ]
    path = tmp_path / 'session.jsonl'
    path.write_text('\n'.join(json.dumps(e) for e in entries), encoding='utf8')
    monkeypatch.setattr(rg, '_STATE_FILE', str(tmp_path / 'reply_guard_state.json'))
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'transcript_path': str(path)})))
    rg.main()
    assert json.loads(capsys.readouterr().out)['decision'] == 'block'


@pytest.mark.parametrize('text', ['Готово.', 'Результат аналізу. ' * 30])
def test_confirmed_final_is_not_sent_twice(tmp_path, monkeypatch, capsys, text):
    entries = [
        {'message': {'role': 'user', 'content': '<channel chat_id="42">звіт</channel>'}},
        {'message': {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'final',
            'name': 'mcp__telegram__reply', 'input': {'chat_id': '42', 'text': text}}]}},
        {'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'final', 'content': 'sent (id: 2)'}]}},
        {'message': {'role': 'assistant', 'content': [{'type': 'text', 'text': text}]}},
    ]
    path = tmp_path / 'session.jsonl'
    path.write_text('\n'.join(json.dumps(e) for e in entries), encoding='utf8')
    monkeypatch.setattr(rg, '_STATE_FILE', str(tmp_path / 'reply_guard_state.json'))
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'transcript_path': str(path)})))
    rg.main()
    assert json.loads(capsys.readouterr().out) == {}
