"""A photo that did not download is retried, and if it still is not here the agent gets its file_id.

The official photo handler tried getFile once; on an answer without file_path it returned undefined
without a word, and the photo reached the agent as a bare «(photo)» — no image_path and no file_id, so
download_attachment was not possible either. Structural tests on the patch, behaviour tests on the
download loop and the media call under bun.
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

HANDLER = (
    "bot.on('message:photo', async ctx => {\n"
    "  const caption = ctx.message.caption ?? '(photo)'\n"
    "  await handleInbound(ctx, caption, async () => {\n"
    "    // Largest size is last in the array.\n"
    "    const photos = ctx.message.photo\n"
    "    const best = photos[photos.length - 1]\n"
    + tp._PHOTO_DL_OLD +
    "  })\n"
    "})\n")


def _patch(tmp_path, src):
    p = tmp_path / "server.ts"
    p.write_text(src, encoding="utf-8")
    return tp.patch_photo_retry(str(p)), p.read_text(encoding="utf-8")


def test_the_photo_download_gets_a_second_try(tmp_path):
    changed, out = _patch(tmp_path, HANDLER)
    assert changed and tp.PHOTO_RETRY_MARKER in out
    assert "for (let _apTry = 1; _apTry <= 2; _apTry++)" in out
    assert "if (!file.file_path) return undefined" not in out          # no silent give-up
    changed, again = _patch(tmp_path, out)
    assert changed is False and again == out                            # idempotent


def test_an_unknown_handler_is_left_alone(tmp_path):
    src = HANDLER.replace("const res = await fetch(url)", "const res = await fetch(url, {})")
    changed, out = _patch(tmp_path, src)
    assert changed is False and out == src


def test_the_fallback_lives_inside_the_media_call_block():
    call = tp._V2_MEDIA_CALL
    fb = call.index("agent-platform: photo-fallback")
    assert call.index(tp._CALL_BEGIN) < fb < call.index("remember THAT a file came")   # before the index row
    assert "attachment={kind:'photo',file_id:_apPb.file_id" in call


# -- behaviour under bun ------------------------------------------------------------------------
def _bun(tmp_path, body):
    p = tmp_path / "drive.ts"
    p.write_text(body + "\nconsole.log(JSON.stringify(_rec))\nprocess.exit(0)\n", encoding="utf-8")
    r = subprocess.run([BUN, "run", str(p)], capture_output=True, text=True, encoding="utf-8",
                       timeout=90, cwd=str(tmp_path))
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def _download(tmp_path, answers, status=200):
    inbox = str(tmp_path / "inbox").replace(os.sep, "/")
    return _bun(tmp_path, f"""
import {{ join }} from 'path'
import {{ mkdirSync, writeFileSync }} from 'fs'
const _rec: any = {{ getFile: 0, fetch: 0, stderr: [] }}
const TOKEN = 'tok', INBOX_DIR = {json.dumps(inbox)}
const _answers: any[] = {json.dumps(answers)}
const ctx: any = {{ api: {{ getFile: async (id: string) => {{ const a = _answers[_rec.getFile++]; if (a === 'throw') throw new Error('network'); return a }} }} }}
const best = {{ file_id: 'FID', file_unique_id: 'UID' }}
;(globalThis as any).fetch = async () => {{ _rec.fetch++; return new Response('JPEG', {{ status: {status} }}) }}
process.stderr.write = ((s: string) => {{ _rec.stderr.push(String(s)); return true }}) as any
const dl = async (): Promise<string | undefined> => {{
{tp._PHOTO_DL_NEW}}}
_rec.path = await dl()
""")


@needs_bun
def test_no_file_path_then_a_file_path_downloads_on_the_second_try(tmp_path):
    rec = _download(tmp_path, [{"file_id": "FID"}, {"file_id": "FID", "file_path": "photos/file_1.jpg"}])
    assert rec["getFile"] == 2 and rec["fetch"] == 1
    assert rec["path"].endswith("-UID.jpg") and open(rec["path"], "rb").read() == b"JPEG"
    assert any("try 1/2" in s and "no file_path" in s for s in rec["stderr"])


@needs_bun
def test_two_failures_give_up_and_say_so(tmp_path):
    rec = _download(tmp_path, ["throw", {"file_id": "FID"}])
    assert rec["getFile"] == 2 and "path" not in rec
    assert [("try 1/2" in s, "try 2/2" in s) for s in rec["stderr"]] == [(True, False), (False, True)]


@needs_bun
def test_an_error_page_is_not_saved_as_the_photo(tmp_path):
    rec = _download(tmp_path, [{"file_path": "photos/a.jpg"}] * 2, status=404)
    assert "path" not in rec and rec["fetch"] == 2
    assert not (tmp_path / "inbox").exists() or not os.listdir(tmp_path / "inbox")


def _media_call(tmp_path, image_path, attachment, message):
    return _bun(tmp_path, f"""
const _rec: any = {{ idx: [], stderr: [] }}
function _apLogMedia(...a: any[]) {{ _rec.idx.push(a) }}
process.stderr.write = ((s: string) => {{ _rec.stderr.push(String(s)); return true }}) as any
function inbound(ctx: any, imagePath: string | undefined, attachment?: any) {{
  const chat_id = '123456', msgId = 4096
{tp._V2_MEDIA_CALL}
  return attachment
}}
_rec.attachment = inbound({{ message: {json.dumps(message)} }}, {json.dumps(image_path)}, {json.dumps(attachment)})
""")


@needs_bun
def test_a_photo_that_did_not_download_reaches_the_agent_as_an_attachment(tmp_path):
    msg = {"photo": [{"file_id": "small"}, {"file_id": "BIG", "file_size": 123456}]}
    rec = _media_call(tmp_path, None, None, msg)
    assert rec["attachment"] == {"kind": "photo", "file_id": "BIG", "size": 123456, "mime": "image/jpeg"}
    assert rec["idx"] == [["123456", 4096, "photo", None, None, "BIG"]]      # the id is kept
    assert any("ap:photo: 123456/4096" in s for s in rec["stderr"])


@needs_bun
def test_a_downloaded_photo_and_other_files_are_untouched(tmp_path):
    rec = _media_call(tmp_path, "/opt/x/inbox/telegram/1-U.jpg", None, {"photo": [{"file_id": "BIG"}]})
    assert rec["attachment"] is None and rec["idx"][0][3] == "/opt/x/inbox/telegram/1-U.jpg"
    doc = {"kind": "document", "file_id": "D", "name": "a.pdf"}
    rec = _media_call(tmp_path, None, doc, {"document": {"file_id": "D"}})
    assert rec["attachment"] == doc and rec["stderr"] == []
