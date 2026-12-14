"""reply passes a file on as the file.

A user sent a 17 MB PNG as a file; `reply` pushed it through sendPhoto, Telegram refused it
("too big for a photo"), the caption had already gone out, and the agent re-sent the text and then
shrank the picture with ffmpeg. Structural tests: the patch is all-or-nothing and idempotent.
Behaviour tests run the patched file loop under bun against a stub bot.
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

# The vendor shapes the patch anchors on, as the other patches leave them (secretary v2 included).
FIXTURE = "\n".join([
    "const mcp = new Server({ name: 'telegram' }, { instructions: [",
    "      'reply accepts file paths (files: [\"/abs/path.png\"]) for attachments. Use react to add emoji"
    " reactions, and edit_message for interim progress updates.',",
    "      '',",
    "].join('NL') })",
    "        properties: {",
    "          chat_id: { type: 'string' },",
    "          files: {",
    "            type: 'array',",
    "            items: { type: 'string' },",
    "            description: 'Absolute file paths to attach. Images send as photos (inline preview); other types"
    " as documents. Max 50MB each.',",
    "          },",
    "          format: {",
    "            type: 'string',",
    "          },",
    "        },",
    "      case 'reply': {",
    "        let _apBzFiles = files",
    "        if (_apBz) {",
    "          const _apBzImgs = files.filter(f => PHOTO_EXTS.has(extname(f).toLowerCase()))",
    "        }",
    "        for (const f of _apBzFiles) {",
    "          const ext = extname(f).toLowerCase()",
    "          const input = new InputFile(f)",
    "          const opts = {  // agent-platform: thread-id",
    "          }",
    tp.FILES_AS_DOC_SEND_OLD.rstrip("\n"),
    "        }",
    "",
])


def _patch(tmp_path, src):
    p = tmp_path / "server.ts"
    p.write_text(src, encoding="utf-8")
    changed = tp.patch_files_as_document(str(p))
    return changed, p.read_text(encoding="utf-8")


def test_patch_adds_the_flag_the_loop_and_the_instruction_once(tmp_path):
    changed, out = _patch(tmp_path, FIXTURE)
    assert changed
    props = out[out.index("properties: {"):out.index("      case 'reply'")]
    assert props.index("files: {") < props.index("as_document: {") < props.index("format: {")
    assert "sendPhoto(chat_id, input, opts)\n            sentIds" not in out      # the old branch is gone
    assert "args.as_document !== true && statSync(f).size <= 10 * 1024 * 1024" in out
    assert "already delivered" in out and "do NOT send that text again" in out
    assert "Pass a file on as the file" in out
    assert "if (_apBz && args.as_document !== true) {" in out                    # v2 album learns the flag
    p = tmp_path / "server.ts"
    assert tp.patch_files_as_document(str(p)) is False                           # idempotent
    assert p.read_text(encoding="utf-8") == out


def test_a_box_without_the_secretary_still_gets_the_flag(tmp_path):
    plain = FIXTURE.replace("        if (_apBz) {\n", "        if (false) {\n")
    changed, out = _patch(tmp_path, plain)
    assert changed and "as_document: {" in out and "if (false) {" in out


@pytest.mark.parametrize("anchor", [
    "'reply accepts file paths",
    "items: { type: 'string' },",
    "const sent = await bot.api.sendPhoto(chat_id, input, opts)",
])
def test_missing_anchor_leaves_the_plugin_untouched(tmp_path, anchor):
    broken = FIXTURE.replace(anchor, "/* moved upstream */", 1)
    changed, out = _patch(tmp_path, broken)
    assert changed is False and out == broken


def test_fresh_secretary_album_already_knows_the_flag_and_does_not_mask_the_patch():
    assert "args.as_document !== true" in tp.BUSINESS_ALBUM
    assert tp.FILES_AS_DOC_MARKER not in tp.BUSINESS_ALBUM     # else the marker check would skip the patch


def test_runs_after_the_business_secretary():
    import inspect
    order = inspect.getsource(tp._patch_candidate)
    assert order.index("patch_business_secretary(") < order.index("patch_files_as_document(")


# ── behaviour under bun ──────────────────────────────────────────────────────

HARNESS = r"""
import { statSync } from 'fs'
import { extname } from 'path'
const PHOTO_EXTS = new Set(['.jpg', '.jpeg', '.png', '.gif', '.webp'])
class InputFile { constructor(public path: string) {} }
const calls: any[] = []
let next = 100
const failPhoto = process.env.T_FAIL_PHOTO || ''
const failDoc = process.env.T_FAIL_DOC || ''
const bot: any = { api: {
  sendPhoto: async (_c: string, input: any) => {
    calls.push(['photo', input.path])
    if (failPhoto) throw new Error(failPhoto)
    return { message_id: next++ }
  },
  sendDocument: async (_c: string, input: any) => {
    calls.push(['document', input.path])
    if (failDoc) throw new Error(failDoc)
    return { message_id: next++ }
  },
} }
const args: any = JSON.parse(process.env.T_ARGS!)
const files: string[] = args.files
const chat_id = '1'
const sentIds: number[] = [7]          // the text already went out as message 7
let error = ''
try {
  for (const f of files) {
    const ext = extname(f).toLowerCase()
    const input = new InputFile(f)
    const opts = {}
//LOOP//
  }
} catch (e: any) { error = String(e.message) }
console.log(JSON.stringify({ calls, sentIds, error }))
"""


def _run(tmp_path, files, as_document=None, fail_photo="", fail_doc=""):
    script = tmp_path / "loop.ts"
    script.write_text(HARNESS.replace("//LOOP//", tp.FILES_AS_DOC_SEND_NEW), encoding="utf-8")
    args = {"files": [str(f) for f in files]}
    if as_document is not None:
        args["as_document"] = as_document
    env = {**os.environ, "T_ARGS": json.dumps(args), "T_FAIL_PHOTO": fail_photo, "T_FAIL_DOC": fail_doc}
    r = subprocess.run([BUN, "run", str(script)], capture_output=True, text=True, encoding="utf-8",
                       env=env, timeout=60)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout.strip().splitlines()[-1])


def _png(tmp_path, name, size):
    p = tmp_path / name
    with open(p, "wb") as f:
        f.truncate(size)
    return p


@needs_bun
def test_a_small_image_is_still_a_photo_unless_the_original_is_asked_for(tmp_path):
    small = _png(tmp_path, "a.png", 2000)
    assert [c[0] for c in _run(tmp_path, [small])["calls"]] == ["photo"]
    assert [c[0] for c in _run(tmp_path, [small], as_document=True)["calls"]] == ["document"]


@needs_bun
def test_an_image_over_the_photo_cap_goes_as_the_file(tmp_path):
    """A 17 467 531 bytes file."""
    big = _png(tmp_path, "collage.png", 17467531)
    out = _run(tmp_path, [big])
    assert out["calls"] == [["document", str(big)]] and out["error"] == ""


@needs_bun
def test_an_image_telegram_refuses_as_a_photo_is_retried_as_a_document(tmp_path):
    tall = _png(tmp_path, "tall.png", 5000)
    out = _run(tmp_path, [tall], fail_photo="Bad Request: PHOTO_INVALID_DIMENSIONS")
    assert [c[0] for c in out["calls"]] == ["photo", "document"] and out["error"] == ""
    assert out["sentIds"] == [7, 100]          # the refused photo got no id; the document did


@needs_bun
def test_a_failed_file_says_the_text_already_went_out(tmp_path):
    doc = _png(tmp_path, "a.pdf", 100)
    out = _run(tmp_path, [doc], fail_doc="Network request failed")
    assert "already delivered: 1 message(s) (ids: 7)" in out["error"]
    assert "do NOT send that text again" in out["error"] and "Network request failed" in out["error"]
