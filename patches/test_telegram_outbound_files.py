"""Files the agent sends, and Telegram Business files nobody woke it for, reach the log.

`reply` used to log only its text chunks: the files it sent after them never reached messages.db,
so the log showed nothing where the agent had sent collages and designs. In a Telegram Business chat
that does not wake the secretary (listen-only policy, the owner's own lines) a customer's photo
stayed a bare placeholder. Structural tests on the patch, behaviour tests on the helpers under bun.
"""
import json
import os
import shutil
import subprocess

import pytest

import telegram_plugin as tp

BUN = shutil.which("bun") or next(
    (p for p in (os.path.expanduser("~/.bun/bin/bun"),) if os.path.isfile(p)), None)
needs_bun = pytest.mark.skipif(BUN is None, reason="bun is not installed")

# The reply file loop as files-as-document and the secretary's album leave it.
LOOP = (
    "      case 'reply': {\n"
    + tp.BUSINESS_ALBUM + "\n"
    "          const input = new InputFile(f)\n"
    + tp.FILES_AS_DOC_SEND_NEW +
    "        }\n")


def _patch(tmp_path, src):
    p = tmp_path / "server.ts"
    p.write_text(src, encoding="utf-8")
    return tp.patch_outbound_files(str(p)), p.read_text(encoding="utf-8")


def test_every_send_in_the_file_loop_and_the_album_logs_its_file(tmp_path):
    changed, out = _patch(tmp_path, LOOP)
    assert changed
    assert out.count("_apOutFile(") == 3
    assert "_apOutFile(chat_id, sent.message_id, f, _apPhoto, botUsername)" in out
    assert "_apOutFile(chat_id, _apDoc.message_id, f, false, botUsername); continue }" in out
    assert "_apOutFile(chat_id, s.message_id, _apBzImgs[i + k], true, botUsername)" in out
    assert out.count("typeof _apOutFile === 'function'") == 3          # a box without the helper sends as before
    p = tmp_path / "server.ts"
    assert tp.patch_outbound_files(str(p)) is False                   # idempotent
    assert p.read_text(encoding="utf-8") == out


def test_an_album_that_arrives_later_is_hooked_on_the_next_run(tmp_path):
    no_album = LOOP.replace(tp.OUTBOUND_ALBUM_OLD, "")
    changed, out = _patch(tmp_path, no_album)
    assert changed and out.count("_apOutFile(") == 2
    changed, out = _patch(tmp_path, out.replace("      case 'reply': {\n", "      case 'reply': {\n" + tp.OUTBOUND_ALBUM_OLD))
    assert changed and out.count("_apOutFile(") == 3


def test_an_unknown_loop_is_left_alone(tmp_path):
    changed, out = _patch(tmp_path, LOOP.replace(tp.FILES_AS_DOC_SEND_NEW, tp.FILES_AS_DOC_SEND_OLD))
    assert changed is False and "_apOutFile" not in out


def test_the_secretary_archives_what_does_not_wake_it():
    block = tp.BUSINESS_HANDLERS
    assert "function _apBzArchive(" in block
    inbound = block[block.index("async function _apBzInbound("):]
    call = inbound.index("if (fromOwner || !conn?.is_enabled || !_apBzWakes(chatId)) _apBzArchive(chatId, m)")
    assert call < inbound.index("    if (fromOwner) {")                 # before the owner's lines return
    assert inbound.index("if (!edited) {") < call                       # an edit is not a new file


# -- behaviour under bun ------------------------------------------------------------------------
HEAD = r"""
const _rec: any = { rows: [], idx: [], stderr: [] }
function _apLogMsg(r: any) { _rec.rows.push(r) }
const _apDb: any = { run() {}, prepare() { return { run: (...a: any[]) => _rec.idx.push(a) } } }
process.stderr.write = ((s: string) => { _rec.stderr.push(String(s)); return true }) as any
"""


def _run(tmp_path, body):
    helpers = tp._V2_MEDIA_HELPERS
    p = tmp_path / "drive.ts"
    p.write_text(HEAD + helpers + "\n" + body + "\nawait new Promise(r => setTimeout(r, 200))\n"
                 "console.log(JSON.stringify(_rec))\nprocess.exit(0)\n", encoding="utf-8")
    r = subprocess.run([BUN, "run", str(p)], capture_output=True, text=True, encoding="utf-8",
                       timeout=90, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


@needs_bun
def test_a_sent_photo_and_a_sent_file_are_logged_and_indexed(tmp_path):
    (tmp_path / "collage.png").write_bytes(b"\x89PNG" + b"0" * 2000)
    (tmp_path / "price list.pdf").write_bytes(b"%PDF" + b"0" * 500)
    rec = _run(tmp_path, f"""
_apOutFile('123456', 501, {json.dumps(str(tmp_path / 'collage.png').replace(os.sep, '/'))}, true, 'mybot')
_apOutFile('123456', 502, {json.dumps(str(tmp_path / 'price list.pdf').replace(os.sep, '/'))}, false, '')
""")
    assert [(r["message_id"], r["direction"], r["text"]) for r in rec["rows"]] == [
        (501, "out", "(photo)"), (502, "out", "(document: price list.pdf)")]
    assert rec["rows"][1]["username"] == "bot"
    assert [a[0] for a in rec["idx"]] == ["photo", "document"]           # read_messages --media sees them


@needs_bun
def test_a_file_that_cannot_be_read_still_logs_the_row_and_does_not_throw(tmp_path):
    rec = _run(tmp_path, "_apOutFile('42', 8, '/nonexistent/x.png', true, 'bot')")
    assert [r["text"] for r in rec["rows"]] == ["(photo)"]
    assert [a[0] for a in rec["idx"]] == ["photo"]
