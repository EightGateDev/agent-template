"""reply `entities` given as a JSON string were dropped without a word.

The agent hid a Google sign-in link under «Відкрити посилання» with a text_link entity. The tool call
carried `entities` as a JSON string, entities-io kept only real arrays, so the message went out as
plain text — the words without the link — and the tool still answered «sent». Now a string is parsed,
and anything that is not an array of entities fails the call loudly instead of sending plain text.

Every text here is synthetic: this file ships with the archive.
"""
import importlib.util
import inspect
import json
import os
import shutil
import subprocess

import pytest

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location("tg_entities_json", os.path.join(_HERE, "telegram_plugin.py"))
tg = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(tg)

NODE = shutil.which("node") or shutil.which("bun")


def _patched(tmp_path, src):
    path = tmp_path / "server.ts"
    path.write_text(src, encoding="utf-8")
    first = tg.patch_entities_json(str(path))
    second = tg.patch_entities_json(str(path))
    return first, second, path.read_text(encoding="utf-8")


def test_the_live_entities_line_is_swapped_once(tmp_path):
    src = "      case 'reply': {\n" + tg.ENTITIES_JSON_OLD + "\n        const x = 1\n"
    first, second, out = _patched(tmp_path, src)
    assert (first, second) == (True, False)
    assert tg.ENTITIES_JSON_OLD not in out and tg.ENTITIES_JSON_NEW in out
    assert out.endswith("        const x = 1\n")


def test_a_plugin_without_entities_io_is_left_alone(tmp_path):
    first, _, out = _patched(tmp_path, "      case 'reply': {\n")
    assert first is False and out == "      case 'reply': {\n"


def test_the_patch_chain_runs_it_after_entities_io():
    body = inspect.getsource(tg._patch_candidate)
    assert body.index("patch_entities_io(server_path)") < body.index("patch_entities_json(server_path)")


@pytest.mark.skipif(NODE is None, reason="neither node nor bun is installed")
def test_a_json_string_becomes_entities_and_garbage_fails_the_call():
    fn = tg.ENTITIES_JSON_NEW.split("const entities = ", 1)[1].rsplit("(args.entities)", 1)[0]
    js = ("const f = " + fn + ";\n"
          "const t = (v) => { try { return f(v) ?? null } catch (e) { return 'threw' } };\n"
          "console.log(JSON.stringify([t([{type:'bold',offset:0,length:1}]), "
          "t('[{\"type\":\"text_link\",\"offset\":0,\"length\":3,\"url\":\"https://x.example\"}]'), "
          "t(undefined), t(null), t('not json'), t('{}')]))\n")
    out = subprocess.run([NODE, "-e", js], capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout) == [
        [{"type": "bold", "offset": 0, "length": 1}],
        [{"type": "text_link", "offset": 0, "length": 3, "url": "https://x.example"}],
        None, None, "threw", "threw"]
