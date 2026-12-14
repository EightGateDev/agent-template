"""Bot API 10.2 rich messages reach the agent as text.

Message.rich_message has blocks and no `text`, so the catch-all passed only "cannot show: rich_message".
Every text here is synthetic.
"""
import importlib.util
import json
import os
import re
import shutil
import subprocess

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("tg_rich", os.path.join(_HERE, "telegram_plugin.py"))
tg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tg)

SERVER = (
    "bot.on('message:video_note', async ctx => {})\n"
    "bot.on('message:sticker', async ctx => {\n"
    "  const sticker = ctx.message.sticker\n"
    "  await handleInbound(ctx, `(sticker)`, undefined)\n"
    "})\n"
    "\n"
    "type AttachmentMeta = {\n"
    "  kind: string\n"
    "}\n"
)

RICH = {
    "blocks": [
        {"type": "heading", "size": 2, "text": "Регистрация"},
        {"type": "paragraph", "text": ["Откройте ", {"type": "bold", "text": "приложение"},
                                       " и ", {"type": "url", "text": "сайт", "url": "https://example.test"}]},
        {"type": "list", "items": [
            {"label": "1.", "blocks": [{"type": "paragraph", "text": "Нажмите Consumer"}]},
            {"label": "2.", "blocks": [{"type": "paragraph", "text": "Введите номер"}]},
            {"label": "", "has_checkbox": True, "is_checked": True,
             "blocks": [{"type": "paragraph", "text": "готово"}]},
        ]},
        {"type": "blockquote", "blocks": [{"type": "paragraph", "text": "важно"}]},
        {"type": "table", "cells": [[{"text": "A", "is_header": True}, {"text": "B"}]]},
        {"type": "photo", "photo": [{"file_id": "small"}, {"file_id": "BIG"}],
         "caption": {"text": "экран"}},
        {"type": "some_future_block", "text": "новое"},
    ]
}


def _patched(tmp_path):
    p = tmp_path / "server.ts"
    p.write_text(SERVER, encoding="utf-8")
    assert tg.patch_other_message_kinds(str(p)) is True
    return p


def test_inserted_once_after_catch_all_and_idempotent(tmp_path):
    p = _patched(tmp_path)
    assert tg.patch_rich_message(str(p)) is True
    src = p.read_text(encoding="utf-8")
    assert src.count(tg.RICH_MESSAGE_MARKER) == 1
    assert src.index("function _apRichMessageText") < src.index("function _apOtherKindText")
    body = src[src.index("function _apOtherKindText"):src.index("if (m.checklist)")]
    assert "if (m.rich_message) return _apRichMessageText(m.rich_message)" in body
    assert tg.patch_rich_message(str(p)) is False
    assert p.read_text(encoding="utf-8") == src


def test_without_catch_all_left_alone(tmp_path):
    p = tmp_path / "server.ts"
    p.write_text(SERVER, encoding="utf-8")
    assert tg.patch_rich_message(str(p)) is False
    assert p.read_text(encoding="utf-8") == SERVER


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_renders_blocks_as_text(tmp_path):
    p = _patched(tmp_path)
    tg.patch_rich_message(str(p))
    src = p.read_text(encoding="utf-8")
    js = src[src.index(tg.RICH_MESSAGE_MARKER):src.index("bot.on('message', async ctx")]
    js = re.sub(r"\)\: string \| undefined \{", ") {", js)
    js = re.sub(r"(\??): (any|string\[\]|string|number)(?![\w\[])", "", js)
    js += f"\nprocess.stdout.write(_apOtherKindText({{rich_message: {json.dumps(RICH)}}}))\n"
    js += "process.stdout.write('\\n===\\n' + _apOtherKindText({rich_message: {blocks: []}}))\n"
    (tmp_path / "t.js").write_text(js, encoding="utf-8")
    out = subprocess.run(["node", str(tmp_path / "t.js")], capture_output=True, text=True, check=True).stdout
    full, empty = out.split("\n===\n")
    assert full.startswith("(rich message)\n## Регистрация\nОткройте **приложение** и сайт (https://example.test)")
    assert "1. Нажмите Consumer\n2. Введите номер\n- [x] готово" in full
    assert "> важно" in full and "| A | B |" in full
    assert "(photo in the message → download_attachment file_id=BIG)\nэкран" in full
    assert "новое" in full
    assert "rich message without text" in empty
