"""TELEGRAM_MD_BOLD: **bold** in a plain reply becomes a bold entity instead of being stripped.

The chain runs on the same trimmed 0.0.7 fixture as test_telegram_md_parse_mode; the JS tests execute the patched
helper and the patched send line under bun (or node). Every text here is synthetic: this file ships with the archive.
"""
import json
import re

import test_telegram_md_parse_mode as base
from test_telegram_md_parse_mode import _fn, _fresh, _run_js, _send_line, _write, needs_js, tg


def _decl(src):
    (line,) = [l for l in src.splitlines() if "const _apB = " in l]
    return re.search(r"const _apB = (.+?)  //", line).group(1)


def _opts_line(src):
    (line,) = [l for l in src.splitlines() if "_apB.entities" in l]
    return line


def _send(tmp_path, cases):
    """[[text, entities or null], ...] that sendMessage gets; a case is (text, flag, parse_mode, entities, chunks)."""
    src = _fresh(tmp_path / "fresh").read_text(encoding="utf-8")
    send = re.search(r"sendMessage\(chat_id, (.+), \{  //", _send_line(src)).group(1)
    code = "\n".join([
        _fn(src, "_apStripMd"),
        _fn(src, "_apMdV2"),
        _fn(src, "_apMdEnt"),
        "function _go(chunks, i, parseMode, entities, _AP_MD_BOLD) {",
        "  const _apB = " + _decl(src),
        "  return [" + send + ", _apB && _apB.entities.length ? _apB.entities : (entities && !parseMode && chunks.length === 1 ? entities : null)]",
        "}",
        "const _cases = " + json.dumps(cases, ensure_ascii=False),
        "console.log(JSON.stringify(_cases.map(([t, flag, pm, ent, n]) => _go(Array(n).fill(t), 0, pm, ent, flag))))",
    ])
    if not base.BUN:
        code = code.replace("(s: string): { text: string, entities: { type: 'bold', offset: number, length: number }[] }", "(s)")
        code = code.replace("const entities: { type: 'bold', offset: number, length: number }[] = []", "const entities = []")
        code = code.replace("m.index!", "m.index")
    return _run_js(tmp_path, code)


def _b(offset, length):
    return [{"type": "bold", "offset": offset, "length": length}]


@needs_js
def test_bold_becomes_an_entity_and_the_rest_is_stripped_as_before(tmp_path):
    out = _send(tmp_path, [
        ["**Сніданок** 🍳\nОмлет", True, None, None, 1],
        ["🍳 **Сніданок**", True, None, None, 1],                    # 🍳 is two UTF-16 units
        ["  \n**Білок** 113 г і **ккал** 2070", True, None, None, 1],  # Telegram trims: offsets after the trim
        ["# План\n*курсив* і __так__ і ** один", True, None, None, 1],
        ["** Не жирний **", True, None, None, 1],
        ["Без розмітки.", True, None, None, 1],
    ])
    assert out == [
        ["Сніданок 🍳\nОмлет", _b(0, 8)],
        ["🍳 Сніданок", _b(3, 8)],
        ["Білок 113 г і ккал 2070", _b(0, 5) + _b(14, 4)],
        ["План\nкурсив і так і  один", None],
        [" Не жирний ", None],
        ["Без розмітки.", None],
    ]


@needs_js
def test_without_the_flag_markdownv2_and_own_entities_are_exactly_as_before(tmp_path):
    ent = [{"type": "italic", "offset": 0, "length": 2}]
    out = _send(tmp_path, [
        ["**Жирний** текст", False, None, None, 1],          # no flag → stripped, as on every other agent
        ["**Жирний** текст", True, "MarkdownV2", None, 1],   # markdownv2 → _apMdV2
        ["**Жирний** текст", True, None, ent, 1],            # the agent's own entities win
        ["**Жирний** текст", True, None, ent, 2],            # entities on 2 chunks are dropped → md-bold
    ])
    assert out == [
        ["Жирний текст", None],
        ["*Жирний* текст", None],
        ["**Жирний** текст", ent],
        ["Жирний текст", _b(0, 6)],
    ]


def test_the_chain_ships_the_helper_and_both_call_sites_once(tmp_path):
    src = _fresh(tmp_path).read_text(encoding="utf-8")
    assert src.count("function _apMdEnt(") == 1
    assert src.count("process.env.TELEGRAM_MD_BOLD === '1'") == 1
    assert "_apB ? _apB.text : " in _send_line(src)
    assert "{ entities: _apB.entities }" in _opts_line(src)


def test_running_it_again_changes_nothing(tmp_path):
    p = _fresh(tmp_path)
    before = p.read_text(encoding="utf-8")
    assert tg.patch_md_bold(str(p)) is False
    assert p.read_text(encoding="utf-8") == before


def test_without_its_anchors_it_warns_and_writes_nothing(tmp_path, capsys):
    p = _write(tmp_path, base.FIXTURE)
    before = p.read_text(encoding="utf-8")
    assert tg.patch_md_bold(str(p)) is False
    assert p.read_text(encoding="utf-8") == before
    assert "md-bold: anchors missing" in capsys.readouterr().err


def test_the_helper_regex_has_no_lookbehind():
    assert "(?<" not in tg.MD_BOLD_FUNC


def test_main_ships_it_on_top_of_md_parse_mode(tmp_path, monkeypatch):
    p = _write(tmp_path, base.FIXTURE)
    monkeypatch.setattr(tg, "ensure_access_json", lambda: None)
    monkeypatch.setattr(tg.glob, "glob", lambda *a, **k: [str(p)])
    tg.main()
    src = p.read_text(encoding="utf-8")
    assert "function _apMdEnt(" in src and "function _apMdV2(" in src
    assert "parseMode ? _apMdV2(chunks[i])" in _send_line(src)
    assert "_apB ? _apB.text : " in _send_line(src)


def test_the_inserted_code_has_no_template_placeholders():
    for block in (tg.MD_BOLD_FUNC, tg.MD_BOLD_SEND_NEW, tg.MD_BOLD_OPTS_NEW):
        assert re.search(r"\{\{[A-Z_]+\}\}", block) is None
