#!/usr/bin/env python3
"""
WHOOP OAuth 2.0 token management.

Commands:
  login-url          — Print the auth URL only (NON-interactive; use over Telegram)
  exchange <url|code> [--spare]
                     — Finish OAuth from the callback URL (or bare code) the client
                       pasted. With --spare, store it as the STANDBY grant instead
                       of replacing the working one.
  login              — Interactive TTY variant of login-url + exchange
  refresh            — Force token refresh using stored refresh_token
  promote            — Manually swap the standby grant in as primary
  status [--probe]   — Show token validity; --probe also tests the refresh chain live

IMPORTANT — WHOOP refresh tokens are SINGLE-USE and ROTATE on every refresh.
You MUST send `scope=offline` on the refresh request to get a new refresh_token
back. Omit it and WHOOP returns only an access_token, the old refresh_token is
consumed, and the NEXT refresh fails. Writes are atomic + flock-guarded so a
concurrent refresher (the systemd timer) can't clobber the rotation chain.
Do NOT send redirect_uri on the refresh grant (it's invalid there).

STANDBY GRANT — why `--spare` exists (root cause, measured).
Access is normally lost not by expiry and not by revocation, but because a
rotation succeeded on WHOOP's side and its RESPONSE died in transit, taking the
only copy of the new refresh token with it. The grant stays alive; we just no
longer hold its key, and every later attempt returns 400 forever.
Verified against WHOOP: two grants for the same user+client COEXIST and are
fully ISOLATED (burning one leaves the other untouched). So a second grant kept
on standby is a real cure — when the primary key is lost the refresher promotes
the spare by itself and the owner is never asked to click mid-incident.
Ask for TWO approvals whenever you run the owner through OAuth: the second one
goes to `exchange '<url>' --spare`.

READ THIS BEFORE TELLING THE OWNER ANYTHING:
a DEAD grant and a MALFORMED request look IDENTICAL — both `invalid_request`.
Since this file's request shape is fixed and tested, `invalid_request` here always
means "the grant died on WHOOP's side, re-run OAuth". It NEVER means the WHOOP app
is broken. Only `invalid_client` points at the app/credentials. See
classify_token_error() and tests/test_whoop_auth.py.
"""
import json
import os
import subprocess
import sys
import tempfile
import urllib.parse
from datetime import datetime, timezone, timedelta
from pathlib import Path

try:
    import fcntl
except ImportError:  # non-POSIX dev box: pure helpers stay importable for tests
    fcntl = None

AUTH_URL = "https://api.prod.whoop.com/oauth/oauth2/auth"
TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
CONF_DIR = Path.home() / ".config" / "whoop"
CREDS_FILE = CONF_DIR / "credentials.json"
TOKENS_FILE = CONF_DIR / "tokens.json"
SPARE_FILE = CONF_DIR / "tokens_spare.json"  # standby grant, promoted automatically
LOCK_FILE = CONF_DIR / "refresh.lock"
REAUTH_FILE = CONF_DIR / "reauth_pending"  # set by login-url, muzzles the refresher's alert
REDIRECT_URI = "http://localhost:8765/callback"
# Kept in step with whoop_token_refresh.py — `refresh` here rotates the very same
# single-use token, so an impatient client loses it exactly as a 502 would.
MAX_TIME = 60
CONNECT_TIMEOUT = 10
REQUEST_TIMEOUT = MAX_TIME + 15  # backstop only; must stay above MAX_TIME
SCOPES = "offline read:recovery read:sleep read:workout read:cycles read:body_measurement read:profile"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

# --- auth states -------------------------------------------------------------
STATE_OK = "ok"                  # token valid
STATE_NO_CREDS = "no_creds"      # no credentials.json — client must create their app
STATE_NO_TOKENS = "no_tokens"    # creds present, never authorized
STATE_DEAD_GRANT = "dead_grant"  # creds fine, refresh chain dead — re-run OAuth ONLY
STATE_BAD_CLIENT = "bad_client"  # client_id/secret rejected — app-level problem
STATE_TRANSIENT = "transient"    # network / WHOOP hiccup — just retry


def classify_token_error(data) -> str:
    """Map a WHOOP token-endpoint error body to an auth state.

    WHOOP (Ory Hydra) answers an unknown/expired/revoked refresh_token with
    `invalid_request` and a generic "…or is otherwise malformed" hint that also
    mentions redirect_uri — all of it misleading. Verified against controls:
    garbage token and missing token produce the SAME body, while a wrong secret
    produces `invalid_client`. Anything we don't recognise is treated as
    transient so a network blip never triggers a re-auth nag at the client.
    """
    if not data or not isinstance(data, dict):
        return STATE_TRANSIENT
    err = (data.get("error") or "").strip().lower()
    if err in ("invalid_client", "unauthorized_client"):
        return STATE_BAD_CLIENT
    if err in ("invalid_request", "invalid_grant", "invalid_scope"):
        return STATE_DEAD_GRANT
    return STATE_TRANSIENT


def remedy_for(state: str) -> str:
    """One-line operator instruction per state. Only bad_client mentions the portal."""
    return {
        STATE_OK: "nothing to do — token is valid",
        STATE_NO_CREDS: "client has no WHOOP app yet — see SETUP.md step 1 (developer.whoop.com)",
        STATE_NO_TOKENS: "credentials present, never authorized — run: whoop_auth.py login-url",
        STATE_DEAD_GRANT: ("grant expired/revoked on WHOOP's side. The app and credentials are FINE — "
                           "do NOT ask for a new app. Run: whoop_auth.py login-url, send the link, "
                           "then: whoop_auth.py exchange <callback-url>"),
        STATE_BAD_CLIENT: ("client_id/client_secret rejected — app deleted or creds wrong. "
                           "Ask the client to re-check the app at developer.whoop.com"),
        STATE_TRANSIENT: "network/WHOOP hiccup — retry on the next timer tick, tell the client nothing",
    }.get(state, "unknown state")


def explain_callback_error(callback: str):
    """Explain an OAuth callback that came back with ?error=… — or None if it's fine.

    The failure this exists for: the auth link got mangled between
    the terminal and the browser and `offline` arrived as `offl$ne`. WHOOP's hint
    reads "the Client is not allowed to request scope \"offl$ne\"", which the
    agent paraphrased as "add the offline scope to your app" — for an app that
    already had it. So: compare the scope WHOOP names against what we actually
    sent. Not in our list → the LINK is corrupt. In our list → the app really is
    missing it, and only then is the portal the right answer.
    """
    query = urllib.parse.urlparse(callback.strip()).query or ""
    params = urllib.parse.parse_qs(query)
    err = (params.get("error") or [""])[0]
    if not err:
        return None
    hint = (params.get("error_hint") or [""])[0]

    if err == "access_denied":
        return "Власник відхилив доступ у вікні WHOOP. Згенеруй лінк заново і попроси натиснути Approve."
    if err == "invalid_scope":
        import re
        m = re.search(r'scope\s+"([^"]+)"', hint)
        named = m.group(1) if m else ""
        if named and named not in SCOPES.split():
            return (f'ЛІНК ПОБИВСЯ при копіюванні. WHOOP отримав scope "{named}", '
                    f"а ми такого НЕ надсилали — у нашому запиті його немає. "
                    f"Застосунок НІ ПРИ ЧОМУ, нічого в ньому міняти не треба. "
                    f"Перегенеруй лінк (`login-url --verify`) і передай його ОДНИМ шматком — "
                    f"не копіюй з термінала, де він переноситься на кілька рядків.")
        return (f'WHOOP каже, що застосунку не дозволено scope "{named or "?"}" — і ми його '
                f"справді запитуємо. Це рідкісний випадок, коли застосунку реально бракує "
                f"дозволу: попроси власника увімкнути його на developer.whoop.com.")
    if err == "invalid_client":
        return ("client_id не впізнано — застосунок видалено або креди не ті. "
                "Перевір застосунок на developer.whoop.com.")
    if err == "invalid_state":
        return "Лінк неповний (state обрізаний) — перегенеруй через `login-url --verify`."
    desc = (params.get("error_description") or [""])[0]
    return f"WHOOP повернув {err}: {desc or hint or '(без опису)'}"


class WhoopAuthError(RuntimeError):
    def __init__(self, state: str, payload):
        self.state = state
        self.payload = payload
        super().__init__(f"{state}: {payload}")


def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
    """Write atomically (tmp + os.replace) so a concurrent reader/writer never
    sees a half-written tokens file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix="." + path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def load_creds() -> dict:
    if not CREDS_FILE.exists():
        print(f"[-] {CREDS_FILE} не знайдено. STATE={STATE_NO_CREDS}", file=sys.stderr)
        print(f"    {remedy_for(STATE_NO_CREDS)}", file=sys.stderr)
        sys.exit(1)
    return json.loads(CREDS_FILE.read_text())


def save_tokens(data: dict, path: Path = None) -> None:
    path = path or TOKENS_FILE
    expires_in = data.get("expires_in", 3600)
    existing = json.loads(path.read_text()) if path.exists() else {}
    out = {
        "access_token": data["access_token"],
        # Persist the rotated refresh_token; fall back to the old one only if WHOOP
        # returned none (shouldn't happen when scope includes "offline").
        "refresh_token": data.get("refresh_token") or existing.get("refresh_token", ""),
        "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=expires_in)).isoformat(),
    }
    _atomic_write(path, json.dumps(out, indent=2))
    if path != TOKENS_FILE:
        return  # arming the standby grant is not an outage-ending event
    # A successful auth ends the outage: clear the failure streak the refresher
    # tracks and the "someone is fixing this" marker.
    for stale in (CONF_DIR / "refresh_state.json", CONF_DIR / "rotation_lost.json"):
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
    clear_reauth_pending()


def load_tokens(path: Path = None) -> dict:
    path = path or TOKENS_FILE
    return json.loads(path.read_text()) if path.exists() else {}


def _curl_post(payload: dict) -> dict:
    args = ["curl", "-s", "-X", "POST", TOKEN_URL,
            "--connect-timeout", str(CONNECT_TIMEOUT), "--max-time", str(MAX_TIME),
            "-H", "Content-Type: application/x-www-form-urlencoded",
            "-H", f"User-Agent: {UA}"]
    for k, v in payload.items():
        args += ["--data-urlencode", f"{k}={v}"]
    result = subprocess.run(args, capture_output=True, text=True, timeout=REQUEST_TIMEOUT)
    try:
        data = json.loads(result.stdout)
    except (ValueError, TypeError):
        raise WhoopAuthError(STATE_TRANSIENT, f"non-JSON response: {result.stdout[:200]!r}")
    if "error" in data:
        raise WhoopAuthError(classify_token_error(data), data)
    return data


def mark_reauth_pending() -> None:
    """Tell the refresher a human is already on it, so it stops alerting.

    Without this the timer keeps escalating while someone is mid-fix: the alert can
    reach the owner minutes before the re-auth lands, and they keep chasing a
    problem that no longer exists.
    """
    try:
        CONF_DIR.mkdir(parents=True, exist_ok=True)
        REAUTH_FILE.write_text(datetime.now(timezone.utc).isoformat())
    except OSError:
        pass


def clear_reauth_pending() -> None:
    try:
        REAUTH_FILE.unlink()
    except (FileNotFoundError, OSError):
        pass


def build_auth_url(client_id: str) -> str:
    import secrets
    params = {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
        "state": secrets.token_hex(16),
    }
    return AUTH_URL + "?" + urllib.parse.urlencode(params, quote_via=urllib.parse.quote)


def extract_code(callback: str) -> str:
    """Accept a full callback URL or a bare code — clients paste both."""
    callback = callback.strip().strip('"').strip("'")
    if "?" not in callback and "code=" not in callback:
        return callback  # bare code
    problem = explain_callback_error(callback)
    if problem:
        print(f"[-] {problem}", file=sys.stderr)
        sys.exit(1)
    query = urllib.parse.urlparse(callback).query or callback.split("?", 1)[-1]
    params = urllib.parse.parse_qs(query)
    if "code" not in params:
        print("[-] Код не знайдено в URL. Схоже лінк скопіювали не повністю — "
              "перегенеруй через `login-url --verify`.", file=sys.stderr)
        sys.exit(1)
    return params["code"][0]


def verify_auth_url(url: str) -> tuple:
    """Ask WHOOP whether it accepts this exact URL, before a human ever opens it.

    Accepted → 302 to .../idp/login. Rejected → 302 to .../fallbacks/error.
    Catches a corrupted link at the source instead of after the client clicks it.
    """
    result = subprocess.run(
        ["curl", "-s", "-o", os.devnull, "-w", "%{redirect_url}", "-A", UA, url],
        capture_output=True, text=True, timeout=30)
    loc = (result.stdout or "").strip()
    if "/idp/login" in loc:
        return True, "WHOOP приймає цей лінк"
    if not loc:
        return False, "немає відповіді від WHOOP (мережа) — спробуй ще раз"
    problem = explain_callback_error(loc) or f"WHOOP відхилив лінк: {loc[:200]}"
    return False, problem


def exchange_code(code: str, spare: bool = False) -> None:
    creds = load_creds()
    token_data = _curl_post({
        "grant_type": "authorization_code",
        "code": code,
        "client_id": creds["client_id"],
        "client_secret": creds["client_secret"],
        "redirect_uri": REDIRECT_URI,
    })
    target = SPARE_FILE if spare else TOKENS_FILE
    save_tokens(token_data, path=target)
    has_refresh = bool(token_data.get("refresh_token"))
    kind = "Резервний доступ" if spare else "Авторизація"
    print(f"[+] {kind} успішн{'ий' if spare else 'а'}. Токени у {target}")
    print(f"    refresh_token: {'є' if has_refresh else 'ВІДСУТНІЙ (offline scope не підтримано)'}")
    if not spare and not SPARE_FILE.exists():
        print("[i] Резервного доступу НЕМА. Попроси власника підтвердити ще раз і збережи "
              "другий callback через `exchange '<url>' --spare` — тоді наступна поломка "
              "полагодиться сама, без його участі.")


def promote_spare() -> bool:
    """Swap the standby grant in as primary (the refresher does this on its own)."""
    if not SPARE_FILE.exists() or not load_tokens(SPARE_FILE).get("refresh_token"):
        return False
    os.replace(SPARE_FILE, TOKENS_FILE)
    for stale in (CONF_DIR / "refresh_state.json", CONF_DIR / "rotation_lost.json"):
        try:
            stale.unlink()
        except FileNotFoundError:
            pass
    clear_reauth_pending()
    return True


def cmd_login_url() -> None:
    """Non-interactive: print the URL and stop. The agent sends this over Telegram."""
    creds = load_creds()
    url = build_auth_url(creds["client_id"])
    if "--verify" in sys.argv[2:]:
        ok, msg = verify_auth_url(url)
        if not ok:
            print(f"[-] {msg}", file=sys.stderr)
            sys.exit(1)
        print(f"[+] {msg}")
    mark_reauth_pending()
    print(url)
    print()
    print("[i] Надішли лінк власнику ОДНИМ шматком (краще в Telegram, де він клікабельний).")
    print("[i] ⚠ НЕ проси копіювати лінк з термінала — там він переноситься на кілька рядків "
          "і ламається; побитий лінк дає error=invalid_scope, і це НЕ проблема застосунку.")
    print("[i] Після апруву браузер піде на http://localhost:8765/callback?code=… "
          "(сторінка не завантажиться — це нормально).")
    print("[i] Візьми повний URL з адресного рядка і запусти: whoop_auth.py exchange '<URL>'")


def cmd_exchange() -> None:
    args = [a for a in sys.argv[2:] if a != "--spare"]
    if not args:
        print("usage: whoop_auth.py exchange '<callback-url-or-code>' [--spare]", file=sys.stderr)
        sys.exit(2)
    exchange_code(extract_code(args[0]), spare="--spare" in sys.argv[2:])


def cmd_promote() -> None:
    if not promote_spare():
        print("[-] Резервного доступу немає — нічого підіймати. "
              "Треба переавторизація: whoop_auth.py login-url", file=sys.stderr)
        sys.exit(1)
    print("[+] Резервний доступ піднято як основний. Резерв тепер порожній — "
          "попроси власника відновити його одним кліком.")


def cmd_login() -> None:
    """Interactive variant — only usable from a real TTY."""
    creds = load_creds()
    print("[>] Відкрий у браузері:")
    print(f"\n    {build_auth_url(creds['client_id'])}\n")
    print("[*] Після авторизації скопіюй повний callback-URL і встав нижче:")
    exchange_code(extract_code(input("Callback URL: ")))


def _locked(fn):
    """Run fn() holding the shared refresh lock (WHOOP rotates single-use tokens)."""
    CONF_DIR.mkdir(parents=True, exist_ok=True)
    if fcntl is None:
        return fn()
    lock_fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX)
        return fn()
    finally:
        fcntl.flock(lock_fd, fcntl.LOCK_UN)
        os.close(lock_fd)


def do_refresh() -> dict:
    """Refresh under lock. Raises WhoopAuthError with a classified .state."""
    creds = load_creds()

    def _go():
        tokens = load_tokens()  # re-read inside the lock: another refresher may have rotated
        if not tokens.get("refresh_token"):
            raise WhoopAuthError(STATE_NO_TOKENS, "no refresh_token stored")
        data = _curl_post({
            "grant_type": "refresh_token",
            "refresh_token": tokens["refresh_token"],
            "client_id": creds["client_id"],
            "client_secret": creds["client_secret"],
            "scope": "offline",  # REQUIRED — else no rotated refresh_token comes back
        })
        save_tokens(data)
        return data

    return _locked(_go)


def cmd_refresh() -> None:
    try:
        do_refresh()
    except WhoopAuthError as e:
        print(f"[-] refresh failed. STATE={e.state}", file=sys.stderr)
        print(f"    {remedy_for(e.state)}", file=sys.stderr)
        sys.exit(1)
    print("[+] Токени оновлено.")


def cmd_status() -> None:
    """Report a single unambiguous STATE= line the agent can branch on."""
    probe = "--probe" in sys.argv[2:]
    if not CREDS_FILE.exists():
        print(f"STATE={STATE_NO_CREDS}\n{remedy_for(STATE_NO_CREDS)}")
        return
    tokens = load_tokens()
    if not tokens or not tokens.get("refresh_token"):
        print(f"STATE={STATE_NO_TOKENS}\n{remedy_for(STATE_NO_TOKENS)}")
        return

    expires = tokens.get("expires_at", "?")
    print(f"access_token:  ...{tokens['access_token'][-8:]}")
    print(f"expires_at:    {expires}")
    print(f"spare grant:   {'armed' if load_tokens(SPARE_FILE).get('refresh_token') else 'NONE'}")
    lost = CONF_DIR / "rotation_lost.json"
    if lost.exists():
        try:
            rec = json.loads(lost.read_text())
            print(f"last lost rotation: {rec.get('lost_at')} "
                  f"(http={rec.get('http_status')} cf-ray={rec.get('cf_ray') or '-'})")
        except (OSError, ValueError):
            pass
    secs = None
    try:
        secs = int((datetime.fromisoformat(expires) - datetime.now(timezone.utc)).total_seconds())
    except Exception:
        pass

    if secs is not None and secs > 0 and not probe:
        print(f"STATE={STATE_OK} (дійсний ще {secs // 60} хв)")
        return

    if not probe:
        # Expired access token is not itself a problem — the refresh chain decides.
        print(f"[i] access_token протух; перевіряю refresh-ланцюг…")
    try:
        do_refresh()
    except WhoopAuthError as e:
        print(f"STATE={e.state}\n{remedy_for(e.state)}")
        sys.exit(1)
    print(f"STATE={STATE_OK} (refresh-ланцюг живий)")


def main() -> None:
    cmds = {
        "login": cmd_login,
        "login-url": cmd_login_url,
        "exchange": cmd_exchange,
        "refresh": cmd_refresh,
        "promote": cmd_promote,
        "status": cmd_status,
    }
    if len(sys.argv) < 2 or sys.argv[1] not in cmds:
        print("usage: whoop_auth.py {login-url|exchange <url> [--spare]|login|refresh|"
              "promote|status [--probe]}", file=sys.stderr)
        sys.exit(2)
    cmds[sys.argv[1]]()


if __name__ == "__main__":
    main()
