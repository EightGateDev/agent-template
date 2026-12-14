"""stick_scene handler: story normalisation, narration keys, audio mix, housekeeping.

    python -m pytest skills/stick_scene/tests -q

The render test runs only where the renderer is installed (STICK_RENDER_HOME with playwright).
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent
SKILL = HERE.parent


@pytest.fixture()
def H(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("stick_handler", SKILL / "handler.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    monkeypatch.setattr(mod, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(mod, "DATA_DIR", tmp_path / "data" / "stick_scene")
    return mod


FLOW = {"form": "flow", "items": [{"text": "Крок 1"}, {"text": "Крок 2", "say": "Потім другий"}]}


def test_shorthand_scheme_becomes_one_beat(H):
    story, errors = H.normalize(dict(FLOW, title="Як це працює", presenter="robot"))
    assert errors == []
    assert story["title"] == "Як це працює"
    assert story["presenter"] == "robot"
    assert story["beats"][0]["scheme"]["form"] == "flow"
    assert "title" not in story["beats"][0]["scheme"]


def test_scene_path_resolves_against_agent_home(H, tmp_path):
    scene = tmp_path / "data" / "stick_scene" / "scenes" / "door.js"
    scene.parent.mkdir(parents=True)
    scene.write_text("// scene", encoding="utf-8")
    story, errors = H.normalize({"beats": [{"scene": "data/stick_scene/scenes/door.js", "id": "door", "caption": "Двері"}]})
    assert errors == []
    assert story["beats"][0]["scene"] == str(scene)


def test_missing_scene_file_and_id_are_errors(H):
    _, errors = H.normalize({"beats": [{"scene": "nope.js"}]})
    text = " ".join(errors)
    assert "nope.js" in text and "id" in text


def test_beats_limit_and_unknown_presenter(H):
    _, errors = H.normalize({"presenter": "cat", "beats": [{"scheme": FLOW}] * 5})
    text = " ".join(errors)
    assert "presenter" in text and "4" in text


def test_narration_uses_say_then_caption_then_text(H):
    story, _ = H.normalize({
        "beats": [
            {"scheme": {"form": "flow", "intro": {"caption": "Вступ"}, "end": {"say": "Кінець"},
                        "items": [{"text": "А"}, {"text": "Б", "caption": "Про Б"}, {"text": "В", "say": "Голос В"}]}},
            {"scene": __file__, "id": "x", "caption": "Сценка"},
        ]
    })
    keys = dict(H.narration(story))
    assert keys == {"b0:intro": "Вступ", "b0:s0": "А", "b0:s1": "Про Б", "b0:s2": "Голос В", "b0:end": "Кінець", "b1:scene": "Сценка"}


def test_voice_text_has_a_ceiling(H):
    long = "слово " * 300
    story, _ = H.normalize({"form": "flow", "items": [{"text": "А", "say": long}, {"text": "Б"}]})
    errors = H.voice_errors(H.narration(story))
    assert errors and "скороти" in errors[0]


def test_audio_mix_delays_each_clip_to_its_segment(H):
    f = H.audio_filter([1.1, 3.25])
    assert "[1:a]adelay=delays=1100:all=1[a0]" in f
    assert "[2:a]adelay=delays=3250:all=1[a1]" in f
    assert f.endswith("[a0][a1]amix=inputs=2:normalize=0:dropout_transition=0,apad[aout]")


def test_prune_removes_only_old_render_dirs(H, tmp_path):
    renders = tmp_path / "data" / "stick_scene" / "renders"
    old, new = renders / "old", renders / "new"
    old.mkdir(parents=True)
    new.mkdir()
    (old / "video.mp4").write_bytes(b"x")
    past = time.time() - 9 * 86400
    os.utime(old, (past, past))
    scenes = tmp_path / "data" / "stick_scene" / "scenes"
    scenes.mkdir()
    (scenes / "keep.js").write_text("//", encoding="utf-8")
    os.utime(scenes / "keep.js", (past, past))
    H.prune(days=7)
    assert not old.exists() and new.exists() and (scenes / "keep.js").exists()


def test_last_json_line_is_the_renderer_verdict(H):
    out = "noise\n{\"ok\": false, \"errors\": [\"пункт 2: задовгий\"]}\n"
    assert H.last_json(out) == {"ok": False, "errors": ["пункт 2: задовгий"]}
    assert H.last_json("nothing") is None


def test_render_without_chat_or_no_send_is_refused(H, tmp_path, capsys):
    p = tmp_path / "s.json"
    p.write_text(json.dumps(FLOW, ensure_ascii=False), encoding="utf-8")
    code = H.main(["render", str(p)])
    assert code == 2
    assert "--chat" in capsys.readouterr().out


def test_invalid_story_prints_fixes_and_exit_3(H, tmp_path, capsys):
    p = tmp_path / "s.json"
    p.write_text(json.dumps({"beats": []}), encoding="utf-8")
    code = H.main(["check", str(p)])
    assert code == 3
    assert "STICK_STORY_INVALID" in capsys.readouterr().out


def test_render_slots_share_the_machine(H, tmp_path, monkeypatch):
    monkeypatch.setattr(H, "LOCK_DIR", tmp_path / "locks")
    a = H.acquire_slot(timeout=1)
    b = H.acquire_slot(timeout=1)
    assert a and b
    assert H.acquire_slot(timeout=0.3) is None
    a.close()
    c = H.acquire_slot(timeout=1)
    assert c
    b.close()
    c.close()


RT = Path(os.environ.get("STICK_RENDER_HOME", str(SKILL.parent.parent / ".stick-render")))


@pytest.mark.skipif(not (RT / "node_modules" / "playwright").exists() or not shutil.which("ffmpeg"), reason="renderer is not installed here")
def test_real_render_produces_a_playable_square_video(tmp_path):
    story = tmp_path / "story.json"
    story.write_text(json.dumps(dict(FLOW, title="Тест"), ensure_ascii=False), encoding="utf-8")
    env = dict(os.environ, STICK_AGENT_DIR=str(tmp_path))
    r = subprocess.run([sys.executable, str(SKILL / "handler.py"), "render", str(story), "--no-send"],
                       capture_output=True, text=True, env=env, timeout=240)
    assert r.returncode == 0, r.stdout + r.stderr
    line = [x for x in r.stdout.splitlines() if x.startswith("STICK_VIDEO_READY")][0]
    video = line.split()[1]
    probe = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=width,height,pix_fmt:format=duration",
                            "-of", "json", video], capture_output=True, text=True)
    info = json.loads(probe.stdout)
    st = info["streams"][0]
    assert (st["width"], st["height"], st["pix_fmt"]) == (720, 720, "yuv420p")
    assert float(info["format"]["duration"]) > 5


def test_a_data_dir_the_agent_cannot_write_falls_back_to_temp(H, tmp_path, monkeypatch):
    locked = tmp_path / "locked" / "stick_scene"
    monkeypatch.setattr(H, "DATA_DIR", locked)
    real_mkdir = Path.mkdir

    def mkdir(self, *a, **k):
        if str(self).startswith(str(tmp_path / "locked")):
            raise PermissionError(13, "Permission denied")
        return real_mkdir(self, *a, **k)

    monkeypatch.setattr(Path, "mkdir", mkdir)
    d = H.work_dir("s")
    assert d.is_dir() and not str(d).startswith(str(locked))
