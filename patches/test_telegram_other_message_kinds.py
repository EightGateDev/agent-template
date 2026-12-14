"""Message kinds without a plugin handler reach the agent instead of vanishing.

A checklist / poll / location / contact / forwarded story matched no bot.on('message:…') handler, so it
was written to inbox.jsonl only. Every text here is synthetic.
"""
import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("tg_other_kinds", os.path.join(_HERE, "telegram_plugin.py"))
tg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tg)

SERVER = (
    "bot.on('message:video_note', async ctx => {\n"
    "  await handleInbound(ctx, '(video note)', undefined)\n"
    "})\n"
    "\n"
    "bot.on('message:sticker', async ctx => {\n"
    "  const sticker = ctx.message.sticker\n"
    "  await handleInbound(ctx, `(sticker)`, undefined, {\n"
    "    kind: 'sticker',\n"
    "  })\n"
    "})\n"
    "\n"
    "type AttachmentMeta = {\n"
    "  kind: string\n"
    "}\n"
)


def _write(tmp_path, text):
    p = tmp_path / "server.ts"
    p.write_text(text, encoding="utf-8")
    return str(p)


def test_catch_all_goes_right_after_the_sticker_handler_once(tmp_path):
    path = _write(tmp_path, SERVER)
    assert tg.patch_other_message_kinds(path) is True
    src = open(path, encoding="utf-8").read()
    sticker_end = src.index("    kind: 'sticker',\n  })\n})\n") + len("    kind: 'sticker',\n  })\n})\n")
    catch_all = src.index("bot.on('message', async ctx => {")
    assert sticker_end < catch_all < src.index("type AttachmentMeta")
    assert src.count(tg.OTHER_KINDS_MARKER) == 1
    for kind in ("m.checklist", "m.poll", "m.location", "m.contact", "m.story", "m.venue"):
        assert kind in src
    assert tg.patch_other_message_kinds(path) is False          # idempotent
    assert open(path, encoding="utf-8").read() == src


def test_unknown_plugin_shape_is_left_alone(tmp_path):
    shape = SERVER.replace("bot.on('message:sticker'", "bot.on('message:stickers'")
    path = _write(tmp_path, shape)
    assert tg.patch_other_message_kinds(path) is False
    assert open(path, encoding="utf-8").read() == shape
