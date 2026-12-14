#!/usr/bin/env python3
"""stick_scene — анімовані схеми й сценки з чоловічками (stick-scene) відео в Telegram.

    python3 skills/stick_scene/handler.py render <story.json> --chat <chat_id> [--reply-to <id>] [--text "підпис"] [--voice] [--lang uk]
    python3 skills/stick_scene/handler.py render <story.json> --no-send          # лише файл
    python3 skills/stick_scene/handler.py check  <story.json>                    # швидка перевірка без відео
    python3 skills/stick_scene/handler.py sheet  <story.json>                    # контактний лист PNG — подивись перед відправкою
    python3 skills/stick_scene/handler.py new-scene <id>                         # заготовка вільної сценки
    python3 skills/stick_scene/handler.py motion <scene.js> --id <id>            # перевірка рухів вільної сценки
    python3 skills/stick_scene/handler.py doctor                                 # чи стоїть рендер на цьому сервері

Відповіді (перший рядок — для тебе):
    STICK_VIDEO_SENT message_id=…   — відео в чаті, про доставку можна казати
    STICK_VIDEO_READY <файл>        — файл готовий (--no-send)
    STICK_STORY_INVALID …           — виправ опис за пунктами і запусти ще раз (код 3)
    STICK_VIDEO_FAILED: …           — НІЧОГО не надіслано (код 1)

Рендер: playwright + headless Chromium у STICK_RENDER_HOME
(за замовчуванням <AGENT_DIR>/.stick-render, ставить install_runtime.sh), ffmpeg і node із PATH.
Посібник — skills/stick_scene/SKILL.md.
"""
import argparse
import datetime as dt
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent
AGENT_DIR = Path(os.environ.get("STICK_AGENT_DIR") or SKILL_DIR.parent.parent)
DATA_DIR = AGENT_DIR / "data" / "stick_scene"
RT = Path(os.environ.get("STICK_RENDER_HOME") or (AGENT_DIR / ".stick-render"))
LOCK_DIR = Path(tempfile.gettempdir()) / "stick_scene_render"
SLOTS = int(os.environ.get("STICK_RENDER_SLOTS") or 2)
KEEP_DAYS = 7

FORMS = {"flow", "cycle", "tree", "compare", "timeline", "funnel"}
PRESENTERS = {"person", "robot", "none"}
MAX_BEATS = 4
SAY_MAX = 400
VOICE_MAX = 1500


# ---------------------------------------------------------------- story
def resolve_scene(p):
    path = Path(str(p))
    for cand in ([path] if path.is_absolute() else [Path.cwd() / path, AGENT_DIR / path, DATA_DIR / "scenes" / path]):
        if cand.is_file():
            return cand.resolve()
    return None


def normalize(raw):
    """(story, errors). Accepts the shorthand {"form": …, "items": …} for a single scheme."""
    if not isinstance(raw, dict):
        return None, ["історія має бути JSON-обʼєктом"]
    errors = []
    story = {"title": str(raw.get("title") or "").strip(), "presenter": raw.get("presenter") or "none"}
    if story["presenter"] not in PRESENTERS:
        errors.append("presenter: person, robot або none")
    if len(story["title"]) > 70:
        errors.append("title: до 70 символів — заголовок має читатись з телефона")
    beats = raw.get("beats")
    if beats is None and raw.get("form"):
        beats = [{"scheme": {k: v for k, v in raw.items() if k not in ("title", "presenter", "beats")}}]
    if not isinstance(beats, list) or not beats:
        errors.append("beats: потрібна хоча б одна сцена — scheme (схема) або scene (вільна сценка)")
        story["beats"] = []
        return story, errors
    if len(beats) > MAX_BEATS:
        errors.append(f"beats: не більше {MAX_BEATS} сцен в одному ролику — розбий на два ролики")
    out = []
    for bi, b in enumerate(beats):
        where = f"сцена {bi + 1}: " if len(beats) > 1 else ""
        if not isinstance(b, dict):
            errors.append(where + "має бути обʼєктом")
            continue
        if "scheme" in b:
            sc = b["scheme"]
            if not isinstance(sc, dict) or sc.get("form") not in FORMS:
                errors.append(where + "scheme.form — одне з: " + ", ".join(sorted(FORMS)))
                continue
            out.append({"scheme": sc})
        elif "scene" in b:
            p = resolve_scene(b["scene"])
            if not p:
                errors.append(where + f"файлу сценки {b['scene']} немає (шлях від домашньої теки агента)")
            if not b.get("id"):
                errors.append(where + "потрібен id — той самий, що SCENES['<id>'] у файлі сценки")
            out.append({"scene": str(p) if p else str(b["scene"]), "id": b.get("id"),
                        "caption": str(b.get("caption") or ""), "say": str(b.get("say") or "")})
        else:
            errors.append(where + "потрібно scheme або scene")
    story["beats"] = out
    return story, errors


def narration(story):
    """[(segment key, text)] — what the voice says: say, else caption, else the item's own text."""
    out = []
    for bi, b in enumerate(story["beats"]):
        if "scheme" in b:
            sc = b["scheme"]
            intro = sc.get("intro") or {}
            t = str(intro.get("say") or intro.get("caption") or "").strip()
            if t:
                out.append((f"b{bi}:intro", t))
            for i, it in enumerate(sc.get("items") or []):
                it = it if isinstance(it, dict) else {}
                t = str(it.get("say") or it.get("caption") or it.get("text") or "").strip()
                if t:
                    out.append((f"b{bi}:s{i}", t))
            end = sc.get("end") or {}
            t = str(end.get("say") or end.get("caption") or "").strip()
            if t:
                out.append((f"b{bi}:end", t))
        else:
            t = str(b.get("say") or b.get("caption") or "").strip()
            if t:
                out.append((f"b{bi}:scene", t))
    return out


def voice_errors(items):
    errors = [f"{k}: озвучка {len(t)} символів — скороти до {SAY_MAX}" for k, t in items if len(t) > SAY_MAX]
    total = sum(len(t) for _, t in items)
    if total > VOICE_MAX:
        errors.append(f"озвучка разом {total} символів — скороти до {VOICE_MAX} (це ~90 секунд)")
    return errors


def audio_filter(starts):
    parts = [f"[{i + 1}:a]adelay=delays={int(round(s * 1000))}:all=1[a{i}]" for i, s in enumerate(starts)]
    mix = "".join(f"[a{i}]" for i in range(len(starts))) + f"amix=inputs={len(starts)}:normalize=0:dropout_transition=0,apad[aout]"
    return ";".join(parts + [mix])


def last_json(out):
    for line in reversed((out or "").splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                return json.loads(line)
            except ValueError:
                continue
    return None


# ---------------------------------------------------------------- housekeeping
def prune(days=KEEP_DAYS):
    renders = DATA_DIR / "renders"
    if not renders.is_dir():
        return
    cutoff = time.time() - days * 86400
    for d in renders.iterdir():
        try:
            if d.is_dir() and d.stat().st_mtime < cutoff:
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


class Slot:
    def __init__(self, fd):
        self.fd = fd

    def close(self):
        if self.fd is None:
            return
        try:
            _unlock(self.fd)
        finally:
            os.close(self.fd)
            self.fd = None


def _try_lock(fd):
    try:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except ImportError:
        import msvcrt
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    except OSError:
        return False


def _unlock(fd):
    try:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_UN)
    except ImportError:
        import msvcrt
        try:
            os.lseek(fd, 0, 0)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass


def acquire_slot(timeout=240):
    """One of SLOTS render slots shared by every render on this machine: a headless Chrome is ~250 MB."""
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(LOCK_DIR, 0o1777)
    except OSError:
        pass
    deadline = time.time() + timeout
    while True:
        for i in range(SLOTS):
            path = LOCK_DIR / f"slot{i}.lock"
            try:
                fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o666)
            except PermissionError:
                fd = os.open(path, os.O_RDONLY)
            try:
                os.fchmod(fd, 0o666)
            except (AttributeError, OSError):
                pass
            if _try_lock(fd):
                return Slot(fd)
            os.close(fd)
        if time.time() >= deadline:
            return None
        time.sleep(0.25)


# ---------------------------------------------------------------- the node renderer
def node_env():
    env = dict(os.environ)
    env["NODE_PATH"] = str(RT / "node_modules")
    env["PLAYWRIGHT_BROWSERS_PATH"] = str(RT / "browsers")
    return env


def run_node(script, args, timeout=480):
    node = shutil.which("node") or "/usr/bin/node"
    try:
        r = subprocess.run([node, str(script), *map(str, args)], capture_output=True, text=True, encoding="utf-8",
                           env=node_env(), timeout=timeout, cwd=str(SKILL_DIR))
    except subprocess.TimeoutExpired:
        return 1, {"ok": False, "errors": [f"рендер не вклався в {timeout} с"]}, ""
    except FileNotFoundError:
        return 1, {"ok": False, "errors": ["немає node на сервері"]}, ""
    res = last_json(r.stdout) or {"ok": False, "errors": [(r.stderr or r.stdout or "renderer gave no answer").strip()[-500:]]}
    return r.returncode, res, r.stdout


def render_mjs(args, timeout=480):
    return run_node(SKILL_DIR / "engine" / "render.mjs", args, timeout)


# ---------------------------------------------------------------- voice
def _dotenv(key):
    try:
        for line in (AGENT_DIR / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith(key + "="):
                return line.split("=", 1)[1].strip().strip('"').strip("'")
    except OSError:
        pass
    return ""


def voice_module():
    if not os.environ.get("ELEVENLABS_API_KEY"):
        key = _dotenv("ELEVENLABS_API_KEY")
        if key:
            os.environ["ELEVENLABS_API_KEY"] = key
    path = AGENT_DIR / "skills" / "tg_voice_output" / "handler.py"
    if not path.is_file():
        raise RuntimeError("немає скіла tg_voice_output — голосу в цього агента нема")
    spec = importlib.util.spec_from_file_location("tg_voice_output_for_stick", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    if not getattr(mod, "ELEVEN_KEY", ""):
        raise RuntimeError("ElevenLabs не налаштований")
    return mod


def probe_duration(path):
    r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                       capture_output=True, text=True)
    return float((r.stdout or "0").strip() or 0)


def synthesize(items, work, lang=None):
    mod = voice_module()
    pron = getattr(mod, "_apply_pronunciation", lambda t: t)
    clips, chars_total = {}, 0
    for key, text in items:
        voice, _ = mod._pick_voice(text, lang)
        audio, chars, used = mod._tts_with_fallback(pron(text), voice)
        chars_total += int(chars or 0)
        p = work / (re.sub(r"[^a-z0-9]+", "_", key) + ".mp3")
        p.write_bytes(audio)
        clips[key] = (p, probe_duration(p))
    return clips, chars_total


def mux(silent, clips, segments, out):
    starts = {s["key"]: s["t0"] for s in segments}
    keys = [k for k in clips if k in starts]
    if not keys:
        return silent
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(silent)]
    for k in keys:
        cmd += ["-i", str(clips[k][0])]
    cmd += ["-filter_complex", audio_filter([starts[k] + 0.15 for k in keys]), "-map", "0:v", "-map", "[aout]",
            "-c:v", "copy", "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart", str(out)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("ffmpeg (звук): " + (r.stderr or "").strip()[-300:])
    return out


# ---------------------------------------------------------------- telegram
def send(chat, path, voice, caption=None, reply_to=None, thread=None):
    tg = AGENT_DIR / "skills" / "_shared" / "tg_send.py"
    if not tg.is_file():
        return {"ok": False, "error": ["немає skills/_shared/tg_send.py"]}
    cmd = [sys.executable, str(tg), "--chat", str(chat), "--video" if voice else "--animation", str(path)]
    if caption:
        cmd += ["--caption", caption]
    if reply_to:
        cmd += ["--reply-to", str(reply_to)]
    if thread:
        cmd += ["--thread", str(thread)]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", cwd=str(AGENT_DIR), timeout=300)
    return last_json(r.stdout) or {"ok": False, "error": [(r.stderr or r.stdout or "").strip()[-300:]]}


# ---------------------------------------------------------------- commands
def invalid(errors):
    print("STICK_STORY_INVALID — виправ опис і запусти ще раз:")
    for e in errors:
        print(f"• {e}")
    return 3


def load_story(p):
    try:
        raw = json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return None, [f"не читається JSON {p}: {e}"]
    return normalize(raw)


def work_dir(tag):
    """A fresh render folder. If data/ is not writable, the work goes to a private temp folder instead of failing."""
    global DATA_DIR
    name = f"{dt.datetime.now():%Y%m%d-%H%M%S}-{tag}-{uuid.uuid4().hex[:4]}"
    try:
        d = DATA_DIR / "renders" / name
        d.mkdir(parents=True, exist_ok=True)
    except PermissionError:
        DATA_DIR = Path(tempfile.gettempdir()) / f"stick_scene_{os.getuid() if hasattr(os, 'getuid') else 'u'}"
        d = DATA_DIR / "renders" / name
        d.mkdir(parents=True, exist_ok=True)
    return d


def cmd_render(a):
    if not a.chat and not a.no_send:
        print("STICK_VIDEO_FAILED: потрібен --chat <chat_id> (куди надіслати) або --no-send")
        return 2
    story, errors = load_story(a.story)
    if errors:
        return invalid(errors)
    narr = narration(story) if a.voice else []
    if a.voice:
        if not narr:
            return invalid(["для --voice потрібні say або caption (що казати на кожному кроці)"])
        ve = voice_errors(narr)
        if ve:
            return invalid(ve)
    prune()
    work = work_dir("v" if a.voice else "s")
    story_p = work / "story.json"
    story_p.write_text(json.dumps(story, ensure_ascii=False, indent=1), encoding="utf-8")
    t0 = time.time()
    slot = acquire_slot()
    if not slot:
        print("STICK_VIDEO_FAILED: рендер зайнятий іншими рендерами понад 4 хв — спробуй ще раз за хвилину")
        return 1
    chars = 0
    try:
        clips = {}
        if a.voice:
            try:
                clips, chars = synthesize(narr, work, a.lang)
            except Exception as e:
                print(f"STICK_VIDEO_FAILED: озвучка не вдалась ({str(e)[:200]}) — можна без --voice")
                return 1
        narr_p = work / "narr.json"
        narr_p.write_text(json.dumps({k: d for k, (_, d) in clips.items()}), encoding="utf-8")
        silent, tl = work / "silent.mp4", work / "timeline.json"
        code, res, _ = render_mjs(["--story", story_p, "--narr", narr_p, "--out", silent, "--timeline", tl])
        if code == 3:
            return invalid(res.get("errors") or ["рендер не прийняв опис"])
        if not res.get("ok"):
            msg = "; ".join(res.get("errors") or ["рендер не вдався"])[:500]
            print("STICK_VIDEO_FAILED: " + msg)
            return 1
        timeline = json.loads(tl.read_text(encoding="utf-8"))
        final = silent
        if clips:
            try:
                final = mux(silent, clips, timeline["segments"], work / "video.mp4")
            except Exception as e:
                print(f"STICK_VIDEO_FAILED: {str(e)[:300]}")
                return 1
        elif silent.exists():
            final = silent.rename(work / "video.mp4")
    finally:
        slot.close()
    seconds = float(timeline.get("total") or 0)
    row = {"mode": "voice" if a.voice else "silent", "beats": len(story["beats"]),
           "forms": [b["scheme"]["form"] if "scheme" in b else "scene" for b in story["beats"]],
           "seconds": round(seconds, 1), "render_s": round(time.time() - t0, 1),
           "bytes": final.stat().st_size, "voice_chars": chars, "chat": a.chat or None}
    if a.no_send:
        print(f"STICK_VIDEO_READY {final} seconds={seconds:.1f}")
        return 0
    r = send(a.chat, final, bool(a.voice), a.text, a.reply_to, a.thread)
    if r.get("ok"):
        mid = (r.get("message_id") or [None])[0]
        print(f"STICK_VIDEO_SENT message_id={mid} seconds={seconds:.1f}" + (" (вже було надіслано)" if r.get("dedup") else ""))
        return 0
    print(f"STICK_VIDEO_FAILED: Telegram не прийняв відео ({'; '.join(map(str, r.get('error') or []))[:300]}) — файл лишився: {final}")
    return 1


def cmd_check(a):
    story, errors = load_story(a.story)
    if errors:
        return invalid(errors)
    tmp = work_dir("check")
    p = tmp / "story.json"
    p.write_text(json.dumps(story, ensure_ascii=False), encoding="utf-8")
    code, res, _ = render_mjs(["--story", p, "--check"], timeout=120)
    shutil.rmtree(tmp, ignore_errors=True)
    if code == 3:
        return invalid(res.get("errors") or [])
    if not res.get("ok"):
        print("STICK_VIDEO_FAILED: " + "; ".join(res.get("errors") or ["перевірка не вдалась"])[:500])
        return 1
    print(f"STICK_STORY_OK seconds={float(res.get('total') or 0):.1f} (без голосу)")
    return 0


def cmd_sheet(a):
    story, errors = load_story(a.story)
    if errors:
        return invalid(errors)
    work = work_dir("sheet")
    p = work / "story.json"
    p.write_text(json.dumps(story, ensure_ascii=False), encoding="utf-8")
    slot = acquire_slot()
    if not slot:
        print("STICK_VIDEO_FAILED: рендер зайнятий — спробуй за хвилину")
        return 1
    try:
        code, res, _ = render_mjs(["--story", p, "--sheet", work / "sheet.png"], timeout=180)
    finally:
        slot.close()
    if code == 3:
        return invalid(res.get("errors") or [])
    if not res.get("ok"):
        print("STICK_VIDEO_FAILED: " + "; ".join(res.get("errors") or ["лист не вдався"])[:500])
        return 1
    print(f"STICK_SHEET {res['sheet']}")
    print("Відкрий PNG (Read) і перевір кожен кадр: нічого не обрізано, текст у блоках, ніщо не закриває голову.")
    return 0


def cmd_new_scene(a):
    sid = re.sub(r"[^a-z0-9-]+", "-", a.id.lower()).strip("-")
    if not sid:
        print("потрібен id латиницею, напр. refund-desk")
        return 2
    dst = DATA_DIR / "scenes" / f"{sid}.js"
    if dst.exists():
        print(f"вже є: {dst}")
        return 0
    dst.parent.mkdir(parents=True, exist_ok=True)
    src = (SKILL_DIR / "vendor" / "templates" / "scene.js").read_text(encoding="utf-8")
    dst.write_text(src.replace("<id>", sid), encoding="utf-8")
    print(f"STICK_SCENE_FILE {dst}")
    print(f"Далі: прочитай skills/stick_scene/vendor/references/craft.md, напиши сценку, потім sheet і motion.")
    print("Історія для рендера: " + json.dumps({"beats": [{"scene": str(dst), "id": sid, "caption": "…"}]}, ensure_ascii=False))
    return 0


def cmd_motion(a):
    p = resolve_scene(a.scene)
    if not p:
        print(f"файлу {a.scene} немає")
        return 2
    node = shutil.which("node") or "/usr/bin/node"
    r = subprocess.run([node, str(SKILL_DIR / "vendor" / "scripts" / "motion.mjs"), "--scene", a.id, "--src", str(p)],
                       capture_output=True, text=True, encoding="utf-8", env=node_env(), timeout=240)
    print((r.stdout or "").strip() or (r.stderr or "").strip()[-800:])
    return r.returncode


def cmd_doctor(a):
    ok = True
    node = shutil.which("node")
    print(f"node: {node or 'НЕМАЄ'}")
    ok &= bool(node)
    print(f"ffmpeg: {shutil.which('ffmpeg') or 'НЕМАЄ'}")
    ok &= bool(shutil.which("ffmpeg"))
    pw = RT / "node_modules" / "playwright"
    print(f"playwright: {'є' if pw.exists() else 'НЕМАЄ'} ({RT})")
    ok &= pw.exists()
    print(f"tg_send: {'є' if (AGENT_DIR / 'skills' / '_shared' / 'tg_send.py').is_file() else 'НЕМАЄ'}")
    if ok:
        tmp = work_dir("doctor")
        p = tmp / "story.json"
        p.write_text(json.dumps({"beats": [{"scheme": {"form": "flow", "items": [{"text": "Так"}, {"text": "Працює"}]}}]}), encoding="utf-8")
        code, res, _ = render_mjs(["--story", p, "--check"], timeout=120)
        shutil.rmtree(tmp, ignore_errors=True)
        print(f"браузер: {'працює' if res.get('ok') else 'НЕ працює — ' + '; '.join(res.get('errors') or [])[:300]}")
        ok &= bool(res.get("ok"))
    print("STICK_DOCTOR_OK" if ok else "STICK_DOCTOR_FAIL")
    return 0 if ok else 1


def main(argv=None):
    ap = argparse.ArgumentParser(prog="stick_scene", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("story")
    r.add_argument("--chat")
    r.add_argument("--reply-to")
    r.add_argument("--thread")
    r.add_argument("--text", help="підпис під відео в Telegram")
    r.add_argument("--voice", action="store_true", help="озвучити голосом агента (лише коли просять або для довгого пояснення)")
    r.add_argument("--lang", help="мова голосу, якщо не та, що в тексті")
    r.add_argument("--no-send", action="store_true")
    for name in ("check", "sheet"):
        sub.add_parser(name).add_argument("story")
    m = sub.add_parser("motion")
    m.add_argument("scene")
    m.add_argument("--id", required=True)
    n = sub.add_parser("new-scene")
    n.add_argument("id")
    sub.add_parser("doctor")
    a = ap.parse_args(argv)
    return {"render": cmd_render, "check": cmd_check, "sheet": cmd_sheet, "motion": cmd_motion,
            "new-scene": cmd_new_scene, "doctor": cmd_doctor}[a.cmd](a)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    sys.exit(main())
