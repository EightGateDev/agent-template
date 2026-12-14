#!/usr/bin/env python3
"""
Absolute-guard daemon — a PERSISTENT, warm Claude Code session (logged in with a
`claude setup-token` token, no API key) that judges outbound replies against the agent's absolute rules.

Optional and DORMANT by default: nothing starts it unless you enable the guard service and
provide guard/guard.env (see systemd/{{AGENT_NAME}}-guard.service.tmpl). Without a running daemon
the reply hook (hooks/absolute_guard.py) fails open and sends the original reply.

Why a daemon: the reply hook (`absolute_guard.py`) is short-lived and cannot hold a
warm model session. This daemon keeps ONE `claude` process alive in stream-json mode
so every check gets an INSTANT answer (~2s warm, no per-reply spinup). The hook talks
to it over a unix socket.

Flow per check:
  hook --unix-socket--> {"rules","draft"}  -> daemon
  daemon builds a guard prompt, sends it to the warm claude session, reads the verdict
  daemon --> {"action":"PASS"} | {"action":"REWRITE","text": "..."} --> hook

Auth via CLAUDE_CODE_OAUTH_TOKEN (a `claude setup-token` token); ANTHROPIC_API_KEY
is explicitly cleared so the guard never bills the API. Model via GUARD_MODEL
(default: claude-sonnet-5-5).

Warmth: the session is spun up with a throwaway "warm" turn so the first REAL check is fast.
It runs in a LEAN HOME (no plugins/MCP) so spawn/reset is ~5s, not ~15s.

Context hygiene: the warm session accumulates a little context per check, so the
process is RESET (killed + respawned) every RESET_EVERY checks and on any error. Resets are rare.
During the brief respawn the socket is unavailable → the hook fail-opens (sends the original), so
there is never a DELAY on a reply — only a rare un-guarded reply. If the guard model itself misbehaves, the hook simply can't parse it and the original goes out.

Env:
  GUARD_SOCK        unix socket path              (default: <dir>/guard.sock)
  GUARD_MODEL       claude --model value          (default: claude-sonnet-5-5)
  GUARD_HOME        HOME for the claude subprocess (default: <dir>/lhome ; lean, no plugins)
  GUARD_RESET_EVERY checks before a context reset  (default: 100)
  GUARD_READ_TIMEOUT seconds to wait for a verdict (default: 20)
  GUARD_WARM_TIMEOUT seconds to wait for spawn/init(default: 90)
  CLAUDE_CODE_OAUTH_TOKEN  token from `claude setup-token` (REQUIRED) — provided via systemd EnvironmentFile
"""
import os
import sys
import json
import time
import socket
import select
import signal
import threading
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
SOCK_PATH = os.environ.get("GUARD_SOCK") or os.path.join(HERE, "guard.sock")
MODEL = os.environ.get("GUARD_MODEL", "claude-sonnet-5-5")
GUARD_HOME = os.environ.get("GUARD_HOME") or os.path.join(HERE, "lhome")
RESET_EVERY = int(os.environ.get("GUARD_RESET_EVERY", "100"))
READ_TIMEOUT = float(os.environ.get("GUARD_READ_TIMEOUT", "20"))
WARM_TIMEOUT = float(os.environ.get("GUARD_WARM_TIMEOUT", "90"))
MIN_SPAWN_INTERVAL = 5.0  # backoff so a persistent error can't spin the respawn loop

GUARD_SYSTEM = (
    "You are an output-compliance GUARD. You receive a set of ABSOLUTE RULES and a DRAFT "
    "message an assistant is about to send to a person. Evaluate ONLY the draft shown in the "
    "current message (ignore any earlier drafts in this conversation). Check the draft against "
    "every rule. If it violates any rule, produce a corrected version with MINIMAL changes — fix "
    "only what violates; preserve the meaning, the language and the tone; keep everything else "
    "word-for-word. If it complies with all rules, do not change it.\n"
    "Reply with EXACTLY one line of JSON and NOTHING else (no prose, no code fences):\n"
    '  {"action":"PASS"}                                    if the draft already complies\n'
    '  {"action":"REWRITE","text":"<corrected message>"}    if you changed it'
)


def log(msg):
    sys.stderr.write("[guard] %s\n" % msg)
    sys.stderr.flush()


def build_content(rules, draft):
    return (
        GUARD_SYSTEM
        + "\n\n=== ABSOLUTE RULES ===\n" + rules.strip()
        + "\n\n=== DRAFT (evaluate only this) ===\n" + draft
    )


class WarmClaude:
    """Owns one warm `claude` stream-json subprocess. Not thread-safe; callers hold the lock."""

    def __init__(self):
        self.proc = None
        self.count = 0
        self._last_spawn = 0.0

    def _ensure_home(self):
        d = os.path.join(GUARD_HOME, ".claude")
        os.makedirs(d, exist_ok=True)
        sp = os.path.join(d, "settings.json")
        if not os.path.exists(sp):
            try:
                with open(sp, "w") as f:
                    json.dump({"enabledPlugins": {}, "skipDangerousModePermissionPrompt": True}, f)
            except Exception:
                pass

    def _spawn(self):
        # backoff: never respawn faster than MIN_SPAWN_INTERVAL (guards against error spin-loop)
        wait = MIN_SPAWN_INTERVAL - (time.time() - self._last_spawn)
        if wait > 0:
            time.sleep(wait)
        self._last_spawn = time.time()
        env = dict(os.environ)
        env.pop("ANTHROPIC_API_KEY", None)  # login token only — never bill the API
        env["HOME"] = GUARD_HOME
        self._ensure_home()
        cmd = ["claude", "-p", "--input-format", "stream-json",
               "--output-format", "stream-json", "--verbose", "--model", MODEL]
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1, env=env, cwd=GUARD_HOME,
        )
        # Warm it: a throwaway turn forces claude to finish init and start flushing; discard reply.
        self._send({"type": "user", "message": {"role": "user", "content": "reply with: ready"}})
        try:
            _, is_err, rl = self._read_result(deadline=time.time() + WARM_TIMEOUT)
            if is_err:
                log("warm turn errored%s" % (" (rate-limited)" if rl else ""))
        except Exception as e:
            log("warm turn failed: %s" % e)
        self.count = 0
        log("warm session ready (model=%s, home=%s)" % (MODEL, GUARD_HOME))

    def ensure(self):
        if self.proc is None or self.proc.poll() is not None:
            self._spawn()

    def reset(self):
        self.kill()
        self._spawn()

    def kill(self):
        if self.proc is not None:
            try:
                self.proc.kill()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=5)
            except Exception:
                pass
            self.proc = None

    def _readline(self, deadline):
        while True:
            remaining = deadline - time.time()
            if remaining <= 0:
                return None
            r, _, _ = select.select([self.proc.stdout], [], [], remaining)
            if not r:
                return None
            line = self.proc.stdout.readline()
            if line == "":  # EOF
                return None
            if line.strip():
                return line

    def _send(self, msg):
        self.proc.stdin.write(json.dumps(msg) + "\n")
        self.proc.stdin.flush()

    def _read_result(self, deadline):
        """Read events until the terminal result event. Returns (text, is_error, rate_limited).
        Raises on timeout/EOF."""
        rate_limited = False
        while True:
            line = self._readline(deadline)
            if line is None:
                raise TimeoutError("read timeout/EOF")
            try:
                ev = json.loads(line)
            except Exception:
                continue
            t = ev.get("type")
            if t == "rate_limit_event":
                if (ev.get("rate_limit_info") or {}).get("status") == "rejected":
                    rate_limited = True
            elif t == "result":
                is_err = bool(ev.get("is_error")) or ev.get("subtype") != "success"
                return (ev.get("result") or "", is_err, rate_limited)

    def check(self, rules, draft):
        """Run one guard check. Returns {"action":"PASS"} | {"action":"REWRITE","text":...}.
        Fail-open (PASS) on any trouble → the original reply goes out unchanged."""
        self.ensure()
        try:
            self._send({"type": "user", "message": {"role": "user", "content": build_content(rules, draft)}})
            answer, is_err, rl = self._read_result(deadline=time.time() + READ_TIMEOUT)
        except Exception as e:
            log("check I/O failed (%s) — resetting" % e)
            self.reset()
            return {"action": "PASS"}
        if is_err:
            log("check errored%s — resetting" % (" (rate-limited: account out of quota)" if rl else ""))
            self.reset()
            return {"action": "PASS"}
        self.count += 1
        verdict = self._parse(answer)
        log("check#%d %s (draft_len=%d)" % (self.count, verdict["action"], len(draft)))
        if self.count >= RESET_EVERY:
            log("reset after %d checks (context hygiene)" % self.count)
            self.reset()
        return verdict

    @staticmethod
    def _parse(answer):
        """Extract the guard's JSON verdict. Fail-open (PASS) on anything odd."""
        if not answer or not isinstance(answer, str):
            return {"action": "PASS"}
        s = answer.strip()
        if s.startswith("```"):
            s = s.strip("`")
            nl = s.find("\n")
            if nl != -1:
                s = s[nl + 1:]
        obj = None
        try:
            obj = json.loads(s)
        except Exception:
            i, j = s.find("{"), s.rfind("}")
            if i != -1 and j != -1 and j > i:
                try:
                    obj = json.loads(s[i:j + 1])
                except Exception:
                    obj = None
        if not isinstance(obj, dict):
            return {"action": "PASS"}
        if (obj.get("action") or "").upper() == "REWRITE":
            txt = obj.get("text")
            if isinstance(txt, str) and txt.strip():
                return {"action": "REWRITE", "text": txt}
        return {"action": "PASS"}


_warm = WarmClaude()
_lock = threading.Lock()


def handle(conn):
    try:
        conn.settimeout(READ_TIMEOUT + WARM_TIMEOUT + 10)
        buf = b""
        while b"\n" not in buf:
            chunk = conn.recv(65536)
            if not chunk:
                break
            buf += chunk
            if len(buf) > 5_000_000:
                break
        if not buf:
            return
        req = json.loads(buf.split(b"\n", 1)[0].decode("utf-8", "ignore"))
        rules = req.get("rules") or ""
        draft = req.get("draft") or ""
        if not draft.strip() or not rules.strip():
            conn.sendall(b'{"action":"PASS"}\n')
            return
        with _lock:
            verdict = _warm.check(rules, draft)
        conn.sendall((json.dumps(verdict) + "\n").encode("utf-8"))
    except Exception as e:
        log("handle error: %s" % e)
        try:
            conn.sendall(b'{"action":"PASS"}\n')  # fail-open
        except Exception:
            pass
    finally:
        try:
            conn.close()
        except Exception:
            pass


def main():
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):
        log("FATAL: CLAUDE_CODE_OAUTH_TOKEN not set — refusing to start")
        sys.exit(1)

    if os.path.exists(SOCK_PATH):
        try:
            os.unlink(SOCK_PATH)
        except Exception:
            pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(SOCK_PATH)
    os.chmod(SOCK_PATH, 0o660)
    srv.listen(16)
    log("listening on %s" % SOCK_PATH)

    def _shutdown(*_):
        log("shutting down")
        _warm.kill()
        try:
            os.unlink(SOCK_PATH)
        except Exception:
            pass
        sys.exit(0)

    signal.signal(signal.SIGTERM, _shutdown)
    signal.signal(signal.SIGINT, _shutdown)

    # Pre-warm so the first real reply is instant.
    try:
        with _lock:
            _warm.ensure()
    except Exception as e:
        log("pre-warm failed (will retry on first check): %s" % e)

    while True:
        try:
            conn, _ = srv.accept()
        except Exception as e:
            log("accept error: %s" % e)
            time.sleep(0.2)
            continue
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    main()
