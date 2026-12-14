#!/usr/bin/env python3
"""Higgsfield — video and image generation on the OWNER's own Higgsfield account.

The agent drives Higgsfield's official CLI (`higgsfield`, github.com/higgsfield-ai/cli, MIT).
Every generation spends the owner's own Higgsfield credits.

Why the CLI and not the hosted MCP (mcp.higgsfield.ai): Claude Code's OAuth to that MCP fails
RFC 9207 issuer validation (higgsfield-ai/cli#68 — the facade forwards Clerk's `iss`), and its
device-code flow is issued only to named partner clients. The CLI is what Higgsfield itself
installs for Claude Code, takes local files as inputs (a photo or a clip from Telegram goes
straight in) and refreshes its own token.

Login across two Telegram turns — the owner never sees a terminal. `auth-begin` starts
`higgsfield auth login` detached and prints the sign-in link the CLI prepared. The owner signs
in; Higgsfield sends the browser to http://localhost:<port>/callback, which fails on the
owner's device — they copy that address back, and `auth-complete` replays it to the CLI still
waiting on this box. The same two-turn shape as meta_ads.

  status                             STATE=NOT_INSTALLED|NEEDS_AUTH|AUTH_PENDING|CONNECTED
  install [--force]                  pinned CLI -> <agent>/.local/bin/higgsfield (SHA-256 checked;
                                     every other command installs it on first use)
  auth-begin                         the sign-in link for the owner
  auth-complete "<address>"          finish the login from the address the owner pasted back
  disconnect                         sign out on this box
  workspace [<id>]                   list billing workspaces / select one
  models [--video|--image|--audio]   model list;  params <model> — its flags
  workflows                          workflow list;  workflow-params <name>
  cost <model>|workflow <name> [flags...]
  make <model>|workflow <name> [flags...] [--yes] [--timeout 20m]
                                     price check -> generate -> wait -> download to ~/files/higgsfield/
  get <job_id>                       rejoin a job that outlived `make` (wait + download)
  spent [--days 30]                  credits spent through the agent + current balance

Security: the address the owner pastes carries a ONE-TIME code. It is forwarded to the local
CLI and never printed or logged. `auth token` output (the access token) is never printed.
"""
import hashlib
import html
import io
import json
import os
import platform
import re
import signal
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

VERSION = "1.1.26"
# From the npm package @higgsfield/cli@1.1.26 (checksums.json) — the same archives it verifies
# on `npm i -g`; linux_amd64 re-checked against the GitHub release on 2026-09-29.
SHA256 = {
    "linux_amd64": "5d666fae70c99b7388690191a649d1487962250ed50820e079edfd1ffac7bf5b",
    "linux_arm64": "d73f3a4adf66a39b392ff31a1f94e0cb8971e9688f24c4248fe55cefb9c69485",
}
RELEASE = "https://github.com/higgsfield-ai/cli/releases/download/v{v}/hf_{v}_{plat}.tar.gz"

# skills/higgsfield/handler.py -> the agent dir. HOME for the CLI is pinned to it, so the login
# lands in one place whether the agent or an operator (`sudo -u`, HOME=/home/<user>) runs this.
AGENT_DIR = Path(__file__).resolve().parents[2]
BIN = AGENT_DIR / ".local" / "bin" / "higgsfield"
STATE_DIR = AGENT_DIR / ".local" / "state" / "higgsfield-skill"
LOGIN = STATE_DIR / "login.json"
LOGIN_LOG = STATE_DIR / "login.log"
LEDGER = STATE_DIR / "ledger.jsonl"
OUT_DIR = AGENT_DIR / "files" / "higgsfield"

# `higgsfield auth login` gives up by itself after exactly 5 minutes («Authorization timed out»,
# rc 2 — measured 29.09 on 1.1.26). A link sent while the owner is away is dead before they see it,
# so the link goes out only once the owner is ready to open it (SETUP.md, step 1).
LOGIN_TTL = 300
KEEP_DAYS = 14                   # downloaded results; the owner's Higgsfield library keeps them too
TG_LIMIT = 49 * 1024 * 1024      # Bot API upload ceiling is 50 MB


def _setting(name: str, default: str) -> str:
    """Process env first, then the agent's .env (not every launcher exports it)."""
    if os.environ.get(name):
        return os.environ[name]
    try:
        m = re.search(rf"^{name}=(.*)$", (AGENT_DIR / ".env").read_text(errors="replace"), re.M)
    except OSError:
        m = None
    return m.group(1).strip().strip("\"'") if m and m.group(1).strip() else default


CONFIRM_ABOVE = float(_setting("HIGGSFIELD_CONFIRM_ABOVE", "10"))

MEDIA_FLAGS = {"--image", "--video", "--audio", "--image-references", "--video-references",
               "--audio-references", "--start-image", "--end-image", "--sketch", "--mask"}
MEDIA_EXT = (".mp4", ".mov", ".webm", ".m4v", ".png", ".jpg", ".jpeg", ".webp", ".gif",
             ".glb", ".mp3", ".wav", ".m4a", ".ogg", ".flac")
# Where a finished job keeps its output. Anything else in the job object may be an INPUT
# (uploaded references come back under params/medias) — those must not be re-downloaded.
RESULT_KEYS = ("result_url", "result_urls", "results", "result", "outputs", "output")
INPUT_KEYS = {"params", "input", "inputs", "medias", "media", "media_input", "references",
              "image_references", "video_references", "audio_references"}
URL_KEYS = {"result_url", "result_urls", "url", "urls", "raw_url", "download_url"}
# A finished video often carries a poster frame next to it: one deliverable, not two.
SIDE_KEY_PARTS = ("thumb", "preview", "poster", "cover", "blur", "placeholder")
FAILED = {"failed", "nsfw", "ip_detected", "canceled", "cancelled", "error"}
DONE = {"completed", "done", "succeeded", "success"}
UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")


# ── pure helpers (tested) ─────────────────────────────────────────────────────────────────────

def authorize_url(sign_in_html: str) -> str | None:
    """The Clerk authorize URL from the sign-in page `higgsfield auth login` writes."""
    m = re.search(r'url=(https://[^"\'>\s]+)', sign_in_html) or \
        re.search(r'href="(https://[^"]+)"', sign_in_html)
    if not m:
        return None
    url = html.unescape(m.group(1))
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https" or not parsed.path.endswith("/authorize"):
        return None
    q = urllib.parse.parse_qs(parsed.query)
    if not q.get("redirect_uri") or not q.get("state"):
        return None
    return url


def login_target(url: str) -> tuple[int, str]:
    """(loopback port, state) the CLI is waiting on, read off its own authorize URL."""
    q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    redirect = urllib.parse.urlparse(q["redirect_uri"][0])
    return redirect.port or 80, q["state"][0]


def callback_params(text: str) -> dict | None:
    """Query params of the callback address the owner pasted (whole URL or just its query)."""
    text = (text or "").strip()
    m = re.search(r"https?://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d+)?/callback\?([^\s\"'<>]+)",
                  text)
    query = m.group(1) if m else None
    if query is None:
        m = re.search(r"(?:^|[\s?&])((?:[\w.-]+=[^&\s]*&)*(?:code|error)=[^&\s]*(?:&[\w.-]+=[^&\s]*)*)",
                      text)
        query = m.group(1) if m else None
    if not query:
        return None
    params = urllib.parse.parse_qs(query, keep_blank_values=True)
    if "code" not in params and "error" not in params:
        return None
    return params


def parse_duration(value: str) -> int:
    """'20m' / '90s' / '1h' / '600' -> seconds."""
    m = re.fullmatch(r"\s*(\d+)\s*([smh]?)\s*", value or "")
    if not m:
        raise ValueError(f"bad duration: {value!r}")
    return int(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[m.group(2)]


def _loads(text: str):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        # Some commands print a status line before the JSON document.
        for opener in ("[", "{"):
            at = text.find(opener)
            if at > 0:
                try:
                    return json.loads(text[at:])
                except ValueError:
                    pass
    return None


def _number(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        m = re.fullmatch(r"\s*(\d+(?:[.,]\d+)?)\s*", value)
        if m:
            return float(m.group(1).replace(",", "."))
    if isinstance(value, dict):
        for key in ("available", "total", "amount", "value", "credits"):
            if key in value:
                n = _number(value[key])
                if n is not None:
                    return n
    return None


def _find(obj, names: tuple[str, ...]):
    """First value under any of `names` (case-insensitive), breadth-first."""
    queue = [obj]
    wanted = tuple(n.lower() for n in names)
    while queue:
        cur = queue.pop(0)
        if isinstance(cur, dict):
            lowered = {str(k).lower(): v for k, v in cur.items()}
            for n in wanted:
                if n in lowered and lowered[n] not in (None, ""):
                    return lowered[n]
            queue.extend(cur.values())
        elif isinstance(cur, list):
            queue.extend(cur)
    return None


def credits_from(output: str) -> float | None:
    """Credits in a `generate cost` / `account status` answer, JSON or text."""
    data = _loads(output)
    n = _number(data) if data is not None else None
    if n is None and data is not None:
        n = _number(_find(data, ("credits", "total_credits", "cost", "credit_cost", "total",
                                 "price", "amount", "balance", "available_credits")))
    if n is None:
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:credits?|кредит)", output or "", re.I)
        n = float(m.group(1).replace(",", ".")) if m else None
    return n


def account_from(output: str) -> dict:
    """{email, plan, credits} from `account status` (JSON, else the '<email> — <plan> plan, <N>
    credits' line)."""
    data = _loads(output)
    if data is not None:
        email = _find(data, ("email",))
        plan = _find(data, ("plan", "plan_name", "subscription", "tier"))
        if isinstance(plan, dict):
            plan = _find(plan, ("name", "title", "key"))
        credits = _number(_find(data, ("credits", "balance", "available_credits", "credits_balance")))
        return {"email": email, "plan": plan, "credits": credits}
    m = re.search(r"(\S+@\S+)\s+[—-]\s+(.+?)\s+plan,\s*([\d.,]+)\s+credits", output or "")
    if m:
        return {"email": m.group(1), "plan": m.group(2),
                "credits": float(m.group(3).replace(",", "."))}
    return {"email": None, "plan": None, "credits": credits_from(output)}


def _media_url(value) -> bool:
    if not isinstance(value, str) or not value.startswith("https://"):
        return False
    return urllib.parse.urlparse(value).path.lower().endswith(MEDIA_EXT)


def _urls_under(obj, skip_inputs: bool) -> list[str]:
    found: list[str] = []

    def walk(o, key=""):
        k = key.lower()
        if (skip_inputs and k in INPUT_KEYS) or any(p in k for p in SIDE_KEY_PARTS):
            return
        if isinstance(o, dict):
            for kk, v in o.items():
                walk(v, str(kk))
        elif isinstance(o, list):
            for v in o:
                walk(v, key)
        elif isinstance(o, str) and o.startswith("https://") and (k in URL_KEYS or _media_url(o)):
            if o not in found:
                found.append(o)
    walk(obj)
    return found


def jobs_from(output: str) -> list[dict]:
    """[{id, status, urls}] from `generate create --wait --json` / `generate wait --json`."""
    data = _loads(output)
    if data is None:
        urls = [u for u in re.findall(r"https://\S+", output or "") if _media_url(u.rstrip(").,"))]
        return [{"id": None, "status": "completed" if urls else "unknown",
                 "urls": [u.rstrip(").,") for u in urls]}] if (urls or output) else []
    items = data if isinstance(data, list) else [data]
    jobs = []
    for job in items:
        if not isinstance(job, dict):
            continue
        urls: list[str] = []
        for key in RESULT_KEYS:
            if key in job:
                urls += [u for u in _urls_under({key: job[key]}, skip_inputs=True) if u not in urls]
        if not urls:
            urls = _urls_under(job, skip_inputs=True)
        status = str(job.get("status") or ("completed" if urls else "unknown")).lower()
        if status in DONE:
            status = "completed"
        jobs.append({"id": job.get("id") or job.get("job_id"), "status": status, "urls": urls})
    return jobs


def media_paths(args: list[str]) -> list[tuple[int, str, bool]]:
    """(index, local path, inline) of every media flag value that is an existing file.
    inline: the value sits in the flag token itself (`--image=./a.png`)."""
    out = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok.startswith("--") and "=" in tok and tok.split("=", 1)[0] in MEDIA_FLAGS:
            value = tok.split("=", 1)[1]
            if Path(value).expanduser().is_file():
                out.append((i, value, True))
        elif tok in MEDIA_FLAGS and i + 1 < len(args):
            if Path(args[i + 1]).expanduser().is_file():
                out.append((i + 1, args[i + 1], False))
            i += 1
        i += 1
    return out


def outcome(jobs: list[dict], done: bool) -> str:
    if done:
        return "done"
    if jobs and all(j["status"] in FAILED for j in jobs):
        return "failed"
    return "partial"   # some finished, or still running past the wait — the credits are gone


def spent_summary(lines: list[str], days: int, now: datetime | None = None) -> dict:
    """Credits spent through the agent in the last `days`, total and per model."""
    now = now or datetime.now(timezone.utc)
    since = now - timedelta(days=days)
    total, runs, per_model = 0.0, 0, {}
    for line in lines:
        try:
            row = json.loads(line)
            ts = datetime.fromisoformat(row["ts"])
        except (ValueError, KeyError, TypeError):
            continue
        if ts < since or row.get("event") != "make" or row.get("outcome") not in ("done", "partial"):
            continue
        credits = row.get("credits") or 0
        total += credits
        runs += 1
        per_model[row.get("model", "?")] = per_model.get(row.get("model", "?"), 0) + credits
    return {"total": total, "runs": runs, "per_model": per_model}


def _redact(text: str) -> str:
    text = re.sub(r"(code|state|token|access_token|refresh_token)=[^&\s]+", r"\1=<redacted>",
                  text or "")
    return re.sub(r"eyJ[\w-]{10,}\.[\w-]{10,}\.[\w-]*", "<jwt>", text)


# ── the CLI ──────────────────────────────────────────────────────────────────────────────────

def _env() -> dict:
    env = dict(os.environ)
    env["HOME"] = str(AGENT_DIR)
    env.pop("XDG_CONFIG_HOME", None)
    env.setdefault("HIGGSFIELD_DISABLE_TELEMETRY", "1")
    env.setdefault("HIGGSFIELD_NO_UPDATE_CHECK", "1")
    env["NO_COLOR"] = "1"
    return env


def _platform() -> str:
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(
        platform.machine().lower())
    if sys.platform != "linux" or arch is None:
        raise SystemExit(f"[!] unsupported platform {sys.platform}/{platform.machine()}")
    return f"linux_{arch}"


def _installed_version(path: Path) -> str | None:
    try:
        r = subprocess.run([str(path), "version"], capture_output=True, text=True, timeout=20,
                           env=_env())
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"v?(\d+\.\d+\.\d+)", r.stdout + r.stderr)
    return m.group(1) if m else None


def install(force: bool = False) -> Path:
    if BIN.exists() and not force and _installed_version(BIN) == VERSION:
        return BIN
    plat = _platform()
    url = RELEASE.format(v=VERSION, plat=plat)
    with urllib.request.urlopen(url, timeout=180) as r:
        blob = r.read()
    digest = hashlib.sha256(blob).hexdigest()
    if digest != SHA256[plat]:
        raise SystemExit(f"[!] checksum mismatch for {url} ({digest}) — refusing to install")
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tf:
        member = tf.getmember("hf")
        if not member.isfile():
            raise SystemExit("[!] release archive has no regular `hf` file")
        data = tf.extractfile(member).read()
    BIN.parent.mkdir(parents=True, exist_ok=True)
    tmp = BIN.with_name(BIN.name + ".tmp")
    tmp.write_bytes(data)
    tmp.chmod(0o755)
    tmp.replace(BIN)
    return BIN


def _bin() -> Path:
    if BIN.exists():
        return BIN
    print(f"[i] installing Higgsfield CLI {VERSION} ...", file=sys.stderr)
    return install()


def _cli(args: list[str], timeout: int = 120, as_json: bool = True) -> tuple[int, str, str]:
    cmd = [str(_bin())] + list(args) + (["--json"] if as_json else [])
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=_env(),
                           cwd=str(AGENT_DIR), stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired as e:
        return 124, e.stdout or "", f"timeout after {timeout}s"
    return r.returncode, r.stdout, r.stderr


def _authed() -> bool:
    # `auth token` prints the access token (and refreshes it when due): never let it out.
    code, _, _ = _cli(["auth", "token"], timeout=60, as_json=False)
    return code == 0


def _account() -> tuple[dict | None, str]:
    code, out, err = _cli(["account", "status"], timeout=60)
    if code != 0:
        return None, (err or out).strip()
    return account_from(out), ""


def _balance() -> float | None:
    acct, _ = _account()
    return acct.get("credits") if acct else None


def _ensure_workspace() -> str:
    """'' when account status works; otherwise select the only workspace, or explain."""
    acct, err = _account()
    if acct is not None or "workspace" not in err.lower():
        return err
    code, out, _ = _cli(["workspace", "list"], timeout=60)
    data = _loads(out) if code == 0 else None
    items = data if isinstance(data, list) else (_find(data, ("workspaces", "items", "data")) or [])
    ids = [w.get("id") for w in items if isinstance(w, dict) and w.get("id")]
    if len(ids) == 1:
        _cli(["workspace", "set", ids[0]], timeout=60, as_json=False)
        acct, err = _account()
        return err if acct is None else ""
    return ("NEEDS_WORKSPACE — у власника кілька робочих просторів Higgsfield; спитай, з якого "
            "списувати кредити, і виконай: handler.py workspace <id>\n" + (out or err))


# ── login across two Telegram turns ──────────────────────────────────────────────────────────

def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _pending() -> dict | None:
    try:
        info = json.loads(LOGIN.read_text())
    except (OSError, ValueError):
        return None
    if not _alive(int(info.get("pid", 0))) or time.time() - info.get("started", 0) > LOGIN_TTL:
        return None
    return info


def _stop_pending() -> None:
    try:
        info = json.loads(LOGIN.read_text())
        os.killpg(int(info["pid"]), signal.SIGTERM)
    except (OSError, ValueError, KeyError, AttributeError):   # AttributeError: no killpg off Linux
        pass
    LOGIN.unlink(missing_ok=True)
    _cleanup_login_pages()


def cmd_auth_begin() -> int:
    b = _bin()
    if _authed():
        acct, err = _account()
        print("STATE=CONNECTED")
        print("[=] Higgsfield уже підключено" + (f": {acct.get('email')}" if acct else ""))
        return 0
    _stop_pending()
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    with open(LOGIN_LOG, "w") as log:
        proc = subprocess.Popen(["timeout", str(LOGIN_TTL + 60), str(b), "auth", "login"],
                                stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                env=_env(), cwd=str(AGENT_DIR), start_new_session=True)
    url, page = None, None
    deadline = time.time() + 30
    while time.time() < deadline and url is None:
        m = re.search(r"file://(\S+?sign-in\.html)", LOGIN_LOG.read_text(errors="replace"))
        if m and Path(m.group(1)).is_file():
            page = Path(m.group(1))
            url = authorize_url(page.read_text(errors="replace"))
        if url is None:
            if proc.poll() is not None:
                break
            time.sleep(0.5)
    if url is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except OSError:
            pass
        tail = _redact(LOGIN_LOG.read_text(errors="replace")[-800:])
        print("[!] Не вдалося отримати посилання для входу.\n--- login (tail) ---\n" + tail,
              file=sys.stderr)
        return 1
    port, state = login_target(url)
    LOGIN.write_text(json.dumps({"pid": proc.pid, "port": port, "state": state,
                                 "started": time.time()}))
    LOGIN.chmod(0o600)
    # The CLI writes its sign-in page into HOME (= the agent dir) for a browser that is not
    # here; the link is read, the page is litter.
    _cleanup_login_pages()
    print("STATE=AUTH_PENDING")
    print(f"LINK={url}")
    print(f"[i] Посилання живе {LOGIN_TTL // 60} хвилин (так у самого Higgsfield) — надішли його "
          "власнику зараз разом із текстом «Крок 1» із skills/higgsfield/SETUP.md.")
    return 0


def cmd_auth_complete(pasted: str) -> int:
    info = _pending()
    if info is None:
        print("STATE=NEEDS_AUTH")
        print(f"[!] Немає активного входу (посилання живе {LOGIN_TTL // 60} хв, або агент "
              "перезапускався). Спитай власника, чи готовий увійти зараз, і тоді — auth-begin і "
              "НОВЕ посилання. Якщо він уже входив у Higgsfield у цьому браузері, другий раз — "
              "один клік.")
        return 2
    params = callback_params(pasted)
    if params is None:
        print("[!] У тексті немає адреси з code=… — попроси власника скопіювати ПОВНУ адресу "
              "сторінки, що відкрилась після входу (починається з http://localhost).")
        return 2
    if "error" in params:
        print(f"[!] Higgsfield не дав доступ: {params['error'][0]} — спитай власника, чи він "
              "підтвердив вхід, і надішли нове посилання (auth-begin).")
        return 2
    if params.get("state", [""])[0] != info["state"]:
        print("[!] Ця адреса від ІНШОГО (старішого) посилання. Попроси відкрити останнє "
              "надіслане посилання й прислати адресу саме після нього.")
        return 2
    query = urllib.parse.urlencode(params, doseq=True)
    delivered, why = False, ""
    for host in ("127.0.0.1", "[::1]", "localhost"):
        try:
            with urllib.request.urlopen(f"http://{host}:{info['port']}/callback?{query}",
                                        timeout=60) as r:
                delivered = 200 <= r.status < 400
            break
        except urllib.error.HTTPError as e:
            why = f"HTTP {e.code}"
            break
        except (urllib.error.URLError, OSError) as e:
            why = type(e).__name__
    for _ in range(60):
        if not _alive(int(info["pid"])):
            break
        time.sleep(0.5)
    if not _authed():
        tail = _redact(LOGIN_LOG.read_text(errors="replace")[-800:]) if LOGIN_LOG.exists() else ""
        _stop_pending()
        print("STATE=NEEDS_AUTH")
        print(f"[!] Вхід не завершився ({'доставлено' if delivered else why or 'не доставлено'}). "
              "Надішли власнику нове посилання (auth-begin).\n--- login (tail) ---\n" + tail)
        return 1
    _stop_pending()
    problem = _ensure_workspace()
    acct, _ = _account()
    print("STATE=CONNECTED")
    if acct:
        print(f"ACCOUNT={acct.get('email')} PLAN={acct.get('plan')} CREDITS={_fmt(acct.get('credits'))}")
    if problem:
        print(problem)
    return 0


def _cleanup_login_pages() -> None:
    for d in AGENT_DIR.glob("higgsfield-auth-*"):
        for f in d.glob("*"):
            f.unlink(missing_ok=True)
        try:
            d.rmdir()
        except OSError:
            pass


# ── generation ───────────────────────────────────────────────────────────────────────────────

def _fmt(n) -> str:
    if n is None:
        return "?"
    return str(int(n)) if float(n).is_integer() else f"{n:.2f}"


def _preupload(args: list[str]) -> list[str]:
    """Upload local media once, so `cost` and `create` do not each push the same file.

    Only a UUID-shaped id replaces the path (the media flags take «a UUID or a local path»);
    anything else keeps the path and the CLI uploads it itself — slower, never wrong.
    """
    args = list(args)
    for at, path, inline in media_paths(args):
        code, out, _ = _cli(["upload", "create", str(Path(path).expanduser())], timeout=600)
        upload_id = _find(_loads(out), ("id", "upload_id", "uuid")) if code == 0 else None
        if isinstance(upload_id, str) and UUID.fullmatch(upload_id):
            args[at] = f"{args[at].split('=', 1)[0]}={upload_id}" if inline else upload_id
    return args


def _job_command(args: list[str]) -> tuple[list[str], list[str], str]:
    if args[0] == "workflow":
        if len(args) < 2:
            raise SystemExit("usage: make workflow <name> [flags...]")
        return (["generate", "workflow"] + args[1:], ["generate", "cost", "workflow"] + args[1:],
                f"workflow:{args[1]}")
    return ["generate", "create"] + args, ["generate", "cost"] + args, args[0]


def _prompt_of(args: list[str]) -> str:
    for i, a in enumerate(args):
        if a == "--prompt" and i + 1 < len(args):
            return args[i + 1][:200]
        if a.startswith("--prompt="):
            return a.split("=", 1)[1][:200]
    return ""


def _download(url: str, stem: str) -> Path | None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    ext = Path(urllib.parse.urlparse(url).path).suffix.lower()
    try:
        with urllib.request.urlopen(url, timeout=300) as r:
            if not ext:
                ctype = (r.headers.get("Content-Type") or "").split(";")[0]
                ext = {"video/mp4": ".mp4", "image/png": ".png", "image/jpeg": ".jpg",
                       "image/webp": ".webp", "audio/mpeg": ".mp3", "audio/wav": ".wav",
                       "model/gltf-binary": ".glb"}.get(ctype, ".bin")
            path = OUT_DIR / f"{stem}{ext}"
            with open(path, "wb") as f:
                while chunk := r.read(1 << 20):
                    f.write(chunk)
        return path
    except (urllib.error.URLError, OSError) as e:
        print(f"[!] не вдалося завантажити результат ({type(e).__name__}) — надішли посилання",
              file=sys.stderr)
        return None


def _prune_old() -> None:
    if not OUT_DIR.is_dir():
        return
    cutoff = time.time() - KEEP_DAYS * 86400
    for f in OUT_DIR.iterdir():
        if f.is_file() and f.stat().st_mtime < cutoff:
            f.unlink(missing_ok=True)


def _ledger(row: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    row = {"ts": datetime.now(timezone.utc).isoformat(timespec="seconds"), **row}
    with open(LEDGER, "a", encoding="utf-8") as f:
        f.write(json.dumps(row, ensure_ascii=False) + "\n")


def _deliver(jobs: list[dict], label: str) -> tuple[list[str], bool]:
    """Download every result; print FILE=/URL= lines. Returns (files, all_done)."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    safe = re.sub(r"[^\w.-]+", "_", label)[:40]
    files, done = [], bool(jobs)
    n = 0
    for job in jobs:
        jid = job["id"] or label
        if job["status"] in FAILED:
            done = False
            print(f"FAILED status={job['status']} job={jid}")
            continue
        if job["status"] not in DONE or not job["urls"]:
            done = False
            print(f"PENDING status={job['status']} job={jid} — пізніше: handler.py get {jid}")
            continue
        for url in job["urls"]:
            n += 1
            path = _download(url, f"{stamp}-{safe}-{n}")
            print(f"URL={url}")
            if path:
                size = path.stat().st_size
                files.append(str(path))
                print(f"FILE={path} ({size / 1048576:.1f} MB)")
                if size > TG_LIMIT:
                    print("TOO_BIG_FOR_TELEGRAM=1 — надішли власнику посилання URL= замість файлу")
    return files, done


def cmd_cost(args: list[str]) -> int:
    if not args:
        print("usage: cost <model>|workflow <name> [flags...]")
        return 2
    _, cost_cmd, _ = _job_command(_preupload(args))
    code, out, err = _cli(cost_cmd, timeout=600)
    if code != 0:
        print(f"[!] {(err or out).strip()}")
        return 1
    print(f"CREDITS={_fmt(credits_from(out))}")
    print(f"BALANCE={_fmt(_balance())}")
    return 0


def cmd_make(args: list[str]) -> int:
    args = list(args)
    yes = "--yes" in args
    args = [a for a in args if a != "--yes"]
    wait = "20m"
    if "--timeout" in args:
        i = args.index("--timeout")
        wait = args[i + 1] if i + 1 < len(args) else wait
        del args[i:i + 2]
    wait_s = parse_duration(wait)
    if not args:
        print("usage: make <model>|workflow <name> [flags...] [--yes] [--timeout 20m]")
        return 2
    if not _authed():
        print("STATE=NEEDS_AUTH — спершу підключи акаунт власника (SETUP.md)")
        return 2
    _prune_old()
    args = _preupload(args)
    create_cmd, cost_cmd, label = _job_command(args)

    code, out, err = _cli(cost_cmd, timeout=600)
    if code != 0:
        print(f"[!] {(err or out).strip()}")
        return 1
    credits = credits_from(out)
    before = _balance()
    if credits is not None and before is not None and credits > before:
        print(f"NOT_ENOUGH_CREDITS need={_fmt(credits)} have={_fmt(before)}")
        return 4
    if not yes and (credits is None or credits > CONFIRM_ABOVE):
        print(f"NEEDS_CONFIRMATION credits={_fmt(credits)} balance={_fmt(before)}")
        print("[i] Назви власнику ціну в кредитах і залишок; після його «так» повтори ту саму "
              "команду з --yes.")
        return 3

    code, out, err = _cli(create_cmd + ["--wait", "--wait-timeout", wait], timeout=wait_s + 180)
    jobs = jobs_from(out)
    if code != 0 and not jobs:
        _ledger({"event": "make", "model": label, "credits": credits, "outcome": "error",
                 "prompt": _prompt_of(args)})
        print(f"[!] {(err or out).strip()[-1500:]}")
        return 1
    files, done = _deliver(jobs, label)
    after = _balance()
    _ledger({"event": "make", "model": label, "credits": credits,
             "outcome": outcome(jobs, done), "balance_before": before, "balance_after": after,
             "jobs": [j["id"] for j in jobs], "files": files, "prompt": _prompt_of(args)})
    print(f"CREDITS={_fmt(credits)} BALANCE={_fmt(after)}")
    return 0 if done else 5


def cmd_get(job_id: str) -> int:
    code, out, err = _cli(["generate", "wait", job_id], timeout=1500)
    jobs = jobs_from(out)
    if code != 0 and not jobs:
        print(f"[!] {(err or out).strip()[-1500:]}")
        return 1
    files, done = _deliver(jobs, job_id[:8])
    _ledger({"event": "get", "jobs": [job_id], "files": files, "outcome": "done" if done else "partial"})
    return 0 if done else 5


def cmd_spent(days: int) -> int:
    lines = LEDGER.read_text(encoding="utf-8").splitlines() if LEDGER.exists() else []
    s = spent_summary(lines, days)
    print(f"SPENT_{days}D={_fmt(s['total'])} RUNS={s['runs']}  (через агента, за оцінкою перед запуском)")
    for model, credits in sorted(s["per_model"].items(), key=lambda kv: -kv[1]):
        print(f"  {model}: {_fmt(credits)}")
    print(f"BALANCE={_fmt(_balance())}")
    return 0


def cmd_status() -> int:
    try:
        _bin()
    except (SystemExit, OSError, urllib.error.URLError) as e:
        print("STATE=NOT_INSTALLED")
        print(f"[!] {e}")
        return 1
    if not _authed():
        print("STATE=AUTH_PENDING" if _pending() else "STATE=NEEDS_AUTH")
        return 0
    acct, err = _account()
    if acct is None and "workspace" in err.lower():
        err = _ensure_workspace()
        acct, _ = _account()
    print("STATE=CONNECTED")
    if acct:
        print(f"ACCOUNT={acct.get('email')} PLAN={acct.get('plan')} CREDITS={_fmt(acct.get('credits'))}")
    if err:
        print(err)
    print(f"CONFIRM_ABOVE={_fmt(CONFIRM_ABOVE)}")
    return 0


def _passthrough(args: list[str]) -> int:
    code, out, err = _cli(args, timeout=120, as_json=False)
    print((out or err).rstrip())
    return code


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    cmd, rest = argv[0], argv[1:]
    if cmd == "status":
        return cmd_status()
    if cmd == "install":
        path = install(force="--force" in rest)
        print(f"[+] {path} — v{_installed_version(path)}")
        return 0
    if cmd == "auth-begin":
        return cmd_auth_begin()
    if cmd == "auth-complete":
        if not rest:
            print('usage: auth-complete "<address the owner pasted>"')
            return 2
        return cmd_auth_complete(" ".join(rest))
    if cmd == "disconnect":
        _stop_pending()
        code, out, err = _cli(["auth", "logout"], timeout=60, as_json=False)
        print("STATE=NEEDS_AUTH" if code == 0 else f"[!] {(err or out).strip()}")
        return code
    if cmd == "workspace":
        return _passthrough(["workspace", "set", rest[0]] if rest else ["workspace", "list"])
    if cmd == "models":
        return _passthrough(["model", "list"] + rest)
    if cmd == "params":
        return _passthrough(["model", "get"] + rest)
    if cmd == "workflows":
        return _passthrough(["workflow", "list"])
    if cmd == "workflow-params":
        return _passthrough(["workflow", "get"] + rest)
    if cmd == "cost":
        return cmd_cost(rest)
    if cmd == "make":
        return cmd_make(rest)
    if cmd == "get":
        if not rest:
            print("usage: get <job_id>")
            return 2
        return cmd_get(rest[0])
    if cmd == "spent":
        days = int(rest[rest.index("--days") + 1]) if "--days" in rest else 30
        return cmd_spent(days)
    print(f"unknown command: {cmd}\n\n{__doc__}")
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
