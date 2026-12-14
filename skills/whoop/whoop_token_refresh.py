#!/usr/bin/env python3
"""
Periodic WHOOP access-token refresher. Run from a systemd timer (every ~30 min),
NOT from a Claude session — the token lasts 1h and WHOOP's own docs recommend
refreshing regularly from a background job.

Hardening (the failure this fixes):
  * scope=offline on the refresh grant — WHOOP refresh tokens are SINGLE-USE and
    ROTATE; without scope=offline no new refresh_token is returned, the old one is
    consumed, and the next refresh dies.
  * flock singleton — two concurrent refreshers would each rotate the token and
    desync the chain. If the lock is held, skip silently.
  * atomic write — never leave a half-written tokens.json.
  * persist the ROTATED refresh_token every time.

ESCALATION: a grant can die on WHOOP's side and a refresher that fails ~46×/day in
total silence leaves the owner to notice first. So we message the owner after ALERT_AFTER consecutive
unrecoverable failures — EXACTLY ONE message per outage, never a daily nag. The
alert flag only clears on a SUCCESSFUL refresh. Transient errors never alert.

LOST ROTATION (the real root cause, established by experiment)
------------------------------------------------------------
Losing WHOOP access is not an expiry and not a punishment.

What actually happens: we POST the refresh grant, WHOOP rotates successfully —
old token spent, new token issued — and then the *response* dies on the way back
(`api.prod.whoop.com` sits behind Cloudflare, which answers with a bare
`error code: 502` when the origin gives it nothing usable). The new refresh token
is lost with that response. The grant stays perfectly alive on WHOOP's side; we
simply no longer hold the only key to it, so every later attempt with the stale
token correctly returns 400 forever.

Measured against WHOOP (two fresh grants, full cf-ray log):
  * replaying a just-spent refresh token 0.3 s after rotation -> HTTP 400
  * the legitimate new token still worked 0.9 s later          -> HTTP 200
  * two grants for the same user+client coexist and are fully isolated
So WHOOP does NOT revoke the chain on reuse. Two consequences drive this file:

  1. Retrying with the same token is SAFE. We now retry IMMEDIATELY (seconds,
     in-run) instead of waiting for the next timer tick 30 min later. That
     rescues the common case where the edge never reached the origin at all.
  2. The retry is also a clean discriminator. If the retry comes back as a real
     OAuth error, the rotation DID happen and its response was lost — the token
     is unrecoverable, and no amount of retrying will ever bring it back.

  3. Because grants are independent, a SPARE grant is a genuine cure: when the
     primary key is lost we promote the spare automatically and the owner never
     clicks anything. That is the only mechanism that actually stops the
     "re-authorize again, please" treadmill.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone, timedelta
from pathlib import Path

try:
    import fcntl
except ImportError:  # non-POSIX dev box: keep the module importable for tests
    fcntl = None

CONF_DIR = Path.home() / ".config" / "whoop"
CREDS_FILE = CONF_DIR / "credentials.json"
TOKENS_FILE = CONF_DIR / "tokens.json"
SPARE_FILE = CONF_DIR / "tokens_spare.json"      # cold standby grant
LOCK_FILE = CONF_DIR / "refresh.lock"
STATE_FILE = CONF_DIR / "refresh_state.json"
LOST_FILE = CONF_DIR / "rotation_lost.json"      # forensic record of a lost rotation
REAUTH_FILE = CONF_DIR / "reauth_pending"        # written by whoop_auth.py login-url
REAUTH_GRACE_MIN = 45  # how long a human gets to finish before we alert anyway
TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
# HOME is the agent dir ($AGENT_DIR), so the default is $AGENT_DIR/logs; the systemd unit
# sets WHOOP_LOG_FILE explicitly.
LOG_FILE = Path(os.environ.get("WHOOP_LOG_FILE")
                or Path.home() / "logs" / "whoop_refresh.log")
UA = "whoop-refresher/2"

# Keep in sync with whoop_auth.py — this script must stay self-contained because
# systemd runs it outside the agent's skill environment.
AUTH_URL = "https://api.prod.whoop.com/oauth/oauth2/auth"
REDIRECT_URI = "http://localhost:8765/callback"
SCOPES = "offline read:recovery read:sleep read:workout read:cycles read:body_measurement read:profile"

ALERT_AFTER = 3       # consecutive unrecoverable failures before telling the owner (once)

# Rotation is the risk, so we only pay it for a reason. Measured in practice, about 2.5% of
# rotations end with a lost grant (a 502 eats the response, WHOOP has no grace
# period). Refreshing hourly to keep a token warm meant 24 rotations a day to serve
# 2 briefings — a dead grant every ~1.7 days. Data fetches now refresh on demand and
# the timer only steps in once the chain has been unused this long, so that an
# unused chain is not first exercised at briefing time.
KEEPALIVE_AFTER_H = 12
# Transport budget. WHOOP's own community thread documents the
# token endpoint answering in 7-18s during origin instability, well past the 5s and
# 20s clients that reported lockouts. Cutting a slow-but-successful rotation loses
# the new token exactly like a 502 does — except we did it to ourselves. So: let
# curl bound its own time (it exits cleanly and flushes what it received), and keep
# the subprocess timeout strictly above it as a backstop for a wedged curl.
MAX_TIME = 60           # curl --max-time: whole request
CONNECT_TIMEOUT = 10    # curl --connect-timeout: TCP/TLS only
REQUEST_TIMEOUT = MAX_TIME + 15  # backstop; MUST stay > MAX_TIME or curl dies mid-write
RETRY_BACKOFF = (2, 5)  # in-run retries after an ambiguous answer; safe, see module docstring

# Rotate the spare occasionally so it cannot go stale from disuse. WHOOP documents
# no inactivity expiry for refresh tokens, so this is insurance, not a known need —
# keep it rare, because every rotation is itself a chance to lose a response.
SPARE_KEEPALIVE_HOURS = int(os.environ.get("WHOOP_SPARE_KEEPALIVE_HOURS", "24"))

# Outcomes of a refresh attempt chain.
OK = "ok"
LOST_ROTATION = "lost_rotation"  # rotation happened, its response was lost — key gone
DEAD_GRANT = "dead_grant"        # token rejected outright
BAD_CLIENT = "bad_client"        # client_id/secret rejected — app-level problem
TRANSIENT = "transient"          # never reached a verdict — retry next tick


def log(msg: str) -> None:
    LOG_FILE.parent.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    line = f"[{ts}] {msg}\n"
    with open(LOG_FILE, "a") as f:
        f.write(line)
    print(line, end="")


def classify(data) -> str:
    """See whoop_auth.classify_token_error — duplicated to keep this standalone.

    WHOOP answers a stale refresh_token with `invalid_request`, identical to its
    answer for a malformed request. Our request shape is fixed and tested (it
    matches WHOOP's documented payload exactly), so here it always means the
    stored token is no longer the current one.
    """
    if not data or not isinstance(data, dict):
        return TRANSIENT
    err = (data.get("error") or "").strip().lower()
    if err in ("invalid_client", "unauthorized_client"):
        return BAD_CLIENT
    if err in ("invalid_request", "invalid_grant", "invalid_scope"):
        return DEAD_GRANT
    return TRANSIENT


def load_tokens(path: Path = None) -> dict:
    path = path or TOKENS_FILE
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2))
        os.chmod(STATE_FILE, 0o600)
    except OSError:
        pass


def _telegram_conf() -> tuple:
    """Bot token + the chat to alert. Returns an empty chat when none is configured.

    The destination is WHOOP_ALERT_CHAT_ID when set (e.g. a separate admin chat),
    otherwise the first TELEGRAM_OWNER_ID — the agent's owner is the person who has
    to click the re-auth link. With neither, nothing is sent (the state is still on
    disk: `whoop_auth.py status`).
    """
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "")
    chat = os.environ.get("WHOOP_ALERT_CHAT_ID", "")
    owner = os.environ.get("TELEGRAM_OWNER_ID", "")
    if not token or not chat:
        for env_path in (Path.home() / ".claude" / "channels" / "telegram" / ".env",
                         Path.home() / ".env"):
            if not env_path.exists():
                continue
            try:
                for raw in env_path.read_text().splitlines():
                    if "=" not in raw or raw.lstrip().startswith("#"):
                        continue
                    k, v = raw.split("=", 1)
                    k, v = k.strip(), v.strip().strip('"').strip("'")
                    if k == "TELEGRAM_BOT_TOKEN" and not token:
                        token = v
                    elif k == "WHOOP_ALERT_CHAT_ID" and not chat:
                        chat = v
                    elif k == "TELEGRAM_OWNER_ID" and not owner:
                        owner = v
            except OSError:
                continue
            if token and chat:
                break
    return token, (chat or owner).split(",")[0].strip()


def build_auth_url() -> str:
    import secrets
    creds = json.loads(CREDS_FILE.read_text())
    return AUTH_URL + "?" + urllib.parse.urlencode({
        "response_type": "code",
        "client_id": creds["client_id"],
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "state": secrets.token_hex(16),
    }, quote_via=urllib.parse.quote)


def _send_telegram(text: str) -> bool:
    token, chat = _telegram_conf()
    if not token or not chat:
        log("ALERT: cannot notify owner — no telegram bot token / chat id found")
        return False
    try:
        req = urllib.request.Request(
            f"https://api.telegram.org/bot{token}/sendMessage",
            data=urllib.parse.urlencode({
                "chat_id": chat,
                "text": text,
                "disable_web_page_preview": "true",
            }).encode(),
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            return bool(json.loads(resp.read()).get("ok", False))
    except Exception as exc:  # noqa: BLE001 — alerting must never crash the refresher
        log(f"ALERT: telegram send failed — {exc}")
        return False


def send_alert(state: str) -> bool:
    """Escalate. Only reached when there is no spare grant left to promote.

    Returns True for "this is handled", which is not the same as "a message was
    sent". With no alert chat configured nothing can be sent from here — we say so
    once and stop, rather than re-deciding every 30 minutes forever.
    """
    if not _telegram_conf()[1]:
        log(f"NOTE: whoop/{state} — nothing sent from here. No alert chat is "
            f"configured (WHOOP_ALERT_CHAT_ID / TELEGRAM_OWNER_ID); see `whoop_auth.py status`.")
        return True
    if state == BAD_CLIENT:
        text = ("⚠️ WHOOP: мій доступ відпав, і схоже проблема з самим застосунком "
                "(client_id/secret більше не приймаються). Перевір, будь ласка, свій "
                "застосунок на developer.whoop.com — можливо його видалено або "
                "перевипущено секрет.")
    else:
        try:
            url = build_auth_url()
        except Exception as exc:  # noqa: BLE001
            log(f"ALERT: cannot build auth URL — {exc}")
            return False
        text = ("⚠️ WHOOP відключився — потрібен один клік, щоб відновити доступ.\n\n"
                "Твій застосунок і креди цілі, НОВИЙ створювати НЕ треба. Відкрий лінк "
                "і підтверди доступ:\n\n"
                f"{url}\n\n"
                "Після підтвердження браузер перекине на localhost:8765/callback?code=… — "
                "сторінка не завантажиться, це нормально. Скопіюй ПОВНИЙ URL з адресного "
                "рядка і надішли мені сюди.")
    ok = _send_telegram(text)
    log(f"ALERT sent to owner (state={state})" if ok
        else f"ALERT NOT SENT (state={state}) — telegram refused it")
    return ok


def notify_spare_used() -> None:
    """Record that the spare was consumed.

    The point of the spare is that nobody is interrupted mid-incident: from the
    owner's side nothing happened, and a loud alert would manufacture an outage they
    never experienced. The signal that matters — "no spare left" — is logged, and sent
    as a quiet housekeeping note when an alert chat is available, so it can be topped up.
    """
    log("NOTICE: spare grant consumed — no standby left. Top up with "
        "`whoop_auth.py login-url --verify` + `exchange '<url>' --spare`. "
        "Do NOT bother the owner about it mid-incident.")
    if _telegram_conf()[1]:
        try:
            url = build_auth_url()
        except Exception:  # noqa: BLE001
            url = ""
        text = ("ℹ️ WHOOP: агент автоматично перейшов на резервний доступ. Нічого не зламалось, "
                "але резерву більше НЕМА — наступна втрата ротації обірве доступ.")
        if url:
            text += f"\n\nПоповнити резерв (лінк для власника акаунта WHOOP):\n{url}"
        log(f"NOTICE spare promoted, owner notified: ok={_send_telegram(text)}")


def reauth_in_progress() -> bool:
    """True while someone is already walking the owner through a re-auth.

    `login-url` drops the marker; a successful auth removes it. Without this the
    timer alerts in parallel with the fix — the owner gets the
    "WHOOP відключився" message minutes before the re-auth actually lands and
    keeps chasing a problem that is already solved. The grace window bounds it,
    so an abandoned attempt still escalates eventually.
    """
    try:
        started = datetime.fromisoformat(REAUTH_FILE.read_text().strip())
    except (OSError, ValueError):
        return False
    return datetime.now(timezone.utc) - started < timedelta(minutes=REAUTH_GRACE_MIN)


def note_failure(state: str) -> None:
    """Track the streak and tell the owner ONCE per outage.

    `alerted` is only cleared by a successful refresh (clear_failures), so the
    owner gets one message per outage — never a repeat while the grant stays dead.
    """
    st = load_state()
    streak = int(st.get("consecutive_failures", 0)) + 1 if st.get("last_state") == state else 1
    st["consecutive_failures"] = streak
    st["last_state"] = state
    st["last_failure"] = datetime.now(timezone.utc).isoformat()

    if state != TRANSIENT and streak >= ALERT_AFTER and not st.get("alerted"):
        if reauth_in_progress():
            log("ALERT suppressed — re-auth already in progress (login-url was run)")
        elif send_alert(state):
            st["alerted"] = True
            st["alerted_at"] = datetime.now(timezone.utc).isoformat()
    save_state(st)


def clear_failures() -> None:
    """A successful refresh ends the outage — and re-arms the one-shot alert."""
    for f in (STATE_FILE, REAUTH_FILE):
        try:
            f.unlink()
        except (FileNotFoundError, OSError):
            pass


def record_lost_rotation(meta: dict) -> None:
    """Write down that a rotation was confirmed lost, with the evidence.

    Without this the agent invents a story: it names a time of failure taken from
    the only visually distinct line out of a wall of identical errors, while the
    real loss was hours earlier.
    """
    try:
        LOST_FILE.write_text(json.dumps(
            {"lost_at": datetime.now(timezone.utc).isoformat(), **meta}, indent=2))
        os.chmod(LOST_FILE, 0o600)
    except OSError:
        pass


def save_tokens_atomic(data: dict, existing_refresh: str, path: Path = None) -> dict:
    """Persist a rotation. This is the single most important write in the file —
    a rotation we fail to store is a rotation lost forever."""
    path = path or TOKENS_FILE
    expires_in = data.get("expires_in", 3600)
    out = {
        "access_token": data["access_token"],
        "refresh_token": data.get("refresh_token") or existing_refresh,
        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat(),
    }
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(CONF_DIR), prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(out, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return out


def _post(payload: dict) -> tuple:
    """POST to the token endpoint. Returns (status, body, cf_ray).

    Captures the HTTP status and cf-ray on purpose. A past incident was
    logged as a bare `error code: 502` body with no status and no ray id, which
    made it impossible to tell a Cloudflare edge failure from an OAuth rejection,
    or to ask WHOOP support which request had actually been processed.
    `status` is 0 when curl never got a response at all.
    """
    hdr_fd, hdr_path = tempfile.mkstemp(prefix=".whoop-h.")
    body_fd, body_path = tempfile.mkstemp(prefix=".whoop-b.")
    os.close(hdr_fd)
    os.close(body_fd)
    args = ["curl", "-s", "-D", hdr_path, "-o", body_path, "-w", "%{http_code}",
            "--connect-timeout", str(CONNECT_TIMEOUT), "--max-time", str(MAX_TIME),
            "-X", "POST", TOKEN_URL,
            "-H", "Content-Type: application/x-www-form-urlencoded",
            "-H", f"User-Agent: {UA}"]
    for k, v in payload.items():
        args += ["--data-urlencode", f"{k}={v}"]

    def _harvest():
        """Read whatever curl managed to write, however it ended.

        A rotation that reached this disk is ours; abandoning it because the
        process was killed would lose the token for good. A truncated body simply
        fails to parse upstream and is treated as ambiguous, which is correct.
        """
        try:
            body = Path(body_path).read_text(errors="replace")
        except OSError:
            body = ""
        cf_ray = ""
        try:
            for line in Path(hdr_path).read_text(errors="replace").splitlines():
                if line.lower().startswith("cf-ray:"):
                    cf_ray = line.split(":", 1)[1].strip()
        except OSError:
            pass
        return body, cf_ray

    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=REQUEST_TIMEOUT)
        status = int((result.stdout or "0").strip() or 0)
        body, cf_ray = _harvest()
        return status, body, cf_ray
    except subprocess.TimeoutExpired:
        # The backstop fired, so curl was killed rather than exiting on --max-time.
        # It may still have written a complete response first.
        body, cf_ray = _harvest()
        return 0, body, cf_ray
    finally:
        for p in (hdr_path, body_path):
            try:
                os.unlink(p)
            except OSError:
                pass


def _attempt(refresh_token: str, creds: dict) -> tuple:
    """One refresh attempt. Returns (verdict, data, meta).

    verdict is 'ok' | 'oauth_error' | 'ambiguous'. 'ambiguous' means we never
    learned what WHOOP did — no JSON came back, or the edge answered for it — so
    the stored token may or may not have just been spent.
    """
    status, body, cf_ray = _post({
        "grant_type": "refresh_token",
        "refresh_token": refresh_token,
        "client_id": creds["client_id"],
        "client_secret": creds["client_secret"],
        "scope": "offline",  # REQUIRED so WHOOP returns a rotated refresh_token
    })
    meta = {"http_status": status, "cf_ray": cf_ray, "body": body[:200]}
    if not body.strip():
        return "ambiguous", None, {**meta, "why": "empty response" if status else "timeout"}
    try:
        data = json.loads(body)
    except ValueError:
        # Not JSON at all -> this did not come from the OAuth server. Cloudflare
        # sits in front of api.prod.whoop.com and answers `error code: 5xx` in
        # plain text when the origin gives it nothing usable.
        return "ambiguous", None, {**meta, "why": f"non-JSON body ({body.strip()[:60]!r})"}
    if "error" in data:
        return "oauth_error", data, meta
    if "access_token" not in data:
        return "ambiguous", None, {**meta, "why": "JSON without access_token"}
    return "ok", data, meta


def refresh_chain(refresh_token: str, creds: dict, label: str = "token",
                  already_failing: bool = False) -> tuple:
    """Refresh, retrying immediately after an ambiguous answer. Returns (outcome, data).

    Retrying with the same token is safe (see module docstring — measured, not
    assumed), so the only question the retry answers is *what happened*:
      retry succeeds            -> the origin never processed the first request
      retry -> OAuth rejection  -> the rotation happened and its response was lost

    `already_failing` guards the second inference. Once a token is stale, an
    ambiguous answer followed by a rejection looks EXACTLY like a fresh loss —
    That false positive happens when a 502 lands hours into an
    outage, and it rewrote rotation_lost.json with the wrong moment. Which is the
    one thing that file exists to prevent. So a token we already know is dead
    cannot be "lost" again.
    """
    saw_ambiguous = None
    for attempt in range(len(RETRY_BACKOFF) + 1):
        verdict, data, meta = _attempt(refresh_token, creds)
        if verdict == "ok":
            if saw_ambiguous:
                log(f"OK: {label} recovered on in-run retry #{attempt} — the lost "
                    f"answer never reached WHOOP (first try: {saw_ambiguous['why']})")
            return OK, data
        if verdict == "oauth_error":
            state = classify(data)
            if saw_ambiguous and state == DEAD_GRANT and already_failing:
                log(f"ERROR: {label} refresh failed [{state}] — a 502 landed mid-outage "
                    f"(cf-ray={saw_ambiguous['cf_ray'] or '-'}); this token was already "
                    f"unusable, so nothing new was lost")
                return state, None
            if saw_ambiguous and state == DEAD_GRANT:
                # The decisive case. The first attempt DID rotate; we lost the new
                # token with its response, so this chain can never be used again.
                log(f"LOST ROTATION on {label}: WHOOP rotated but the answer was lost "
                    f"(http={saw_ambiguous['http_status']} cf-ray={saw_ambiguous['cf_ray'] or '-'} "
                    f"{saw_ambiguous['why']}). The grant is still alive on WHOOP's side — "
                    f"we no longer hold its current refresh token.")
                record_lost_rotation({"label": label, **saw_ambiguous})
                return LOST_ROTATION, None
            log(f"ERROR: {label} refresh failed [{state}] — {data.get('error')}: "
                f"{data.get('error_description', '')[:80]} | http={meta['http_status']} "
                f"cf-ray={meta['cf_ray'] or '-'}")
            return state, None
        # ambiguous
        saw_ambiguous = meta
        if attempt < len(RETRY_BACKOFF):
            wait = RETRY_BACKOFF[attempt]
            log(f"WARN: {label} got no verdict from WHOOP ({meta['why']}, "
                f"http={meta['http_status']} cf-ray={meta['cf_ray'] or '-'}) — "
                f"retrying in {wait}s")
            time.sleep(wait)
    log(f"ERROR: {label} — WHOOP never returned a verdict after "
        f"{len(RETRY_BACKOFF) + 1} tries; token state unknown, will retry next tick")
    return TRANSIENT, None


def promote_spare() -> bool:
    """Swap the cold standby grant in as primary.

    Grants for the same user+client are independent chains — verified against
    WHOOP: two coexist, and burning one leaves the other untouched.
    That is what makes this recovery possible without the owner clicking anything.
    """
    spare = load_tokens(SPARE_FILE)
    if not spare.get("refresh_token"):
        return False
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    os.replace(SPARE_FILE, TOKENS_FILE)
    log("RECOVERY: promoted the spare grant to primary — no owner action needed")
    return True


def _spare_needs_keepalive() -> bool:
    if SPARE_KEEPALIVE_HOURS <= 0 or not SPARE_FILE.exists():
        return False
    age_h = (time.time() - SPARE_FILE.stat().st_mtime) / 3600
    return age_h >= SPARE_KEEPALIVE_HOURS


def keepalive_spare(creds: dict) -> None:
    """Exercise the standby grant occasionally so it cannot rot from disuse.

    Deliberately rare: every rotation is itself a chance to lose a response, so a
    spare touched hourly would be no safer than the primary.
    """
    spare = load_tokens(SPARE_FILE)
    if not spare.get("refresh_token"):
        return
    outcome, data = refresh_chain(spare["refresh_token"], creds, label="spare")
    if outcome == OK:
        save_tokens_atomic(data, spare["refresh_token"], path=SPARE_FILE)
        log("OK: spare grant exercised and still healthy")
    else:
        log(f"WARN: spare grant is no longer usable [{outcome}] — ask the owner to "
            f"re-arm it when convenient")
        try:
            SPARE_FILE.unlink()
        except OSError:
            pass


def _token_age_h(tokens: dict) -> float:
    """Hours since this token was issued. WHOOP tokens last an hour, so the issue
    time is expires_at minus that; no extra state to keep in sync."""
    try:
        exp = datetime.fromisoformat(tokens.get("expires_at", ""))
    except ValueError:
        return float("inf")
    return (datetime.now(timezone.utc) - (exp - timedelta(hours=1))).total_seconds() / 3600


def refresh(on_demand: bool = False) -> bool:
    """Bring the access token up to date.

    on_demand=True means a caller needs a token right now (a data fetch), so an
    expired token is always refreshed. From the timer (on_demand=False) an expired
    token is left alone unless the chain has been idle for KEEPALIVE_AFTER_H —
    rotating it early buys nothing and risks the grant.
    """
    if not CREDS_FILE.exists():
        log("SKIP: no credentials.json — WHOOP not configured yet")
        return True  # not an error before onboarding
    tokens = load_tokens()
    if not tokens:
        log("SKIP: no tokens yet — not authenticated (run whoop_auth.py login-url)")
        return True  # expected before the owner connects WHOOP
    refresh_token = tokens.get("refresh_token", "")
    if not refresh_token:
        log("ERROR: tokens present but no refresh_token — re-auth needed "
            "(whoop_auth.py login-url) — NOT a new WHOOP app")
        note_failure(DEAD_GRANT)
        return False

    expires_at = tokens.get("expires_at", "")
    if expires_at:
        try:
            exp = datetime.fromisoformat(expires_at)
            remaining = (exp - datetime.now(timezone.utc)).total_seconds()
            if remaining > 600:
                if _spare_needs_keepalive():
                    keepalive_spare(json.loads(CREDS_FILE.read_text()))
                log(f"OK: token still valid for {int(remaining // 60)} min — skip refresh")
                return True
        except ValueError:
            pass

    # Expired. From the timer that is not by itself a reason to rotate: whoever
    # actually needs data will refresh on demand, and an unused hour costs nothing.
    if not on_demand:
        idle_h = _token_age_h(tokens)
        if idle_h < KEEPALIVE_AFTER_H:
            if _spare_needs_keepalive():
                keepalive_spare(json.loads(CREDS_FILE.read_text()))
            log(f"OK: token expired {int(idle_h * 60) - 60} min ago but unused — leaving it; "
                f"the next data fetch refreshes on demand (keepalive at {KEEPALIVE_AFTER_H}h)")
            return True
        log(f"KEEPALIVE: chain unused for {idle_h:.1f}h — one rotation to keep it warm")

    creds = json.loads(CREDS_FILE.read_text())
    # A token we already reported dead cannot be freshly "lost" by the next 502.
    already_failing = load_state().get("last_state") == DEAD_GRANT
    outcome, data = refresh_chain(refresh_token, creds, label="primary",
                                  already_failing=already_failing)

    if outcome in (LOST_ROTATION, DEAD_GRANT) and promote_spare():
        # Recover in the same run so the agent is never left without a live token.
        promoted = load_tokens()
        outcome, data = refresh_chain(promoted["refresh_token"], creds, label="promoted spare")
        if outcome == OK:
            save_tokens_atomic(data, promoted["refresh_token"])
            clear_failures()
            log(f"OK: recovered on the spare grant, expires {data.get('expires_in')}s from now")
            notify_spare_used()
            return True
        log(f"ERROR: the spare grant did not work either [{outcome}] — owner must re-authorize")

    if outcome != OK:
        note_failure(DEAD_GRANT if outcome == LOST_ROTATION else outcome)
        return False

    out = save_tokens_atomic(data, refresh_token)
    clear_failures()
    rotated = bool(data.get("refresh_token")) and data.get("refresh_token") != refresh_token
    log(f"OK: token refreshed, expires {out['expires_at']} "
        f"(refresh_token {'rotated' if rotated else 'unchanged'})")
    if _spare_needs_keepalive():
        keepalive_spare(creds)
    return True


def main() -> int:
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        return 0 if refresh() else 1
    lock_fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        log("OK: another refresh in progress — skip (lock held)")
        return 0
    try:
        return 0 if refresh() else 1
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


if __name__ == "__main__":
    sys.exit(main())
