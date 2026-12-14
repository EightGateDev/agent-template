"""forward-meta: a forwarded message must not read as the forwarder's own words."""
import telegram_plugin as tp

SRC = "const meta = {\n  ts: new Date((ctx.message?.date ?? 0) * 1000).toISOString(),\n  user: 'x',\n}\n"


def test_forward_meta_is_inserted_once(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC, encoding="utf-8")
    assert tp.patch_forward_meta(str(f)) is True
    out = f.read_text(encoding="utf-8")
    assert out.count(tp.FORWARD_MARKER) == 1
    assert "forward_origin" in out and "forwarded_from: _who" in out
    assert tp.patch_forward_meta(str(f)) is False          # idempotent
    assert f.read_text(encoding="utf-8") == out


def test_missing_anchor_changes_nothing(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text("const meta = {}\n", encoding="utf-8")
    assert tp.patch_forward_meta(str(f)) is False
    assert f.read_text(encoding="utf-8") == "const meta = {}\n"


def test_an_already_patched_server_is_found_by_its_ctx_msg_line(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC.replace("ctx.message?.date", "ctx.msg?.date"), encoding="utf-8")
    assert tp.patch_forward_meta(str(f)) is True
    assert f.read_text(encoding="utf-8").count(tp.FORWARD_MARKER) == 1


def test_the_live_box_spelling_is_found_too(tmp_path):
    f = tmp_path / "server.ts"
    f.write_text(SRC.replace("(ctx.message?.date", "((ctx.msg as any)?.date"), encoding="utf-8")
    assert tp.patch_forward_meta(str(f)) is True
    assert f.read_text(encoding="utf-8").count(tp.FORWARD_MARKER) == 1
