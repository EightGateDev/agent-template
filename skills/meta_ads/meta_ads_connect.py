#!/usr/bin/env python3
"""
Meta Ads MCP — connect the user's Facebook/Instagram ad account to this agent via the
OFFICIAL Meta Ads MCP connector (https://mcp.facebook.com/ads).

The official connector authenticates with interactive Meta Business OAuth — there is NO token
to paste (Meta: "no tokens to copy or rotate"). The end user talks to this agent ONLY through
Telegram, never a terminal, so this script lets the AGENT orchestrate the OAuth across two
Telegram turns:

  wire [--read-only|--read-write]
                        — register the meta-ads MCP server + allow-rule (idempotent, once)
  auth-begin            — start OAuth, print the Facebook authorization URL (agent -> Telegram)
  auth-complete <url>   — finish OAuth from the callback URL the owner pasted back in Telegram
  status                — STATE= (NOT_WIRED|NEEDS_AUTH|AUTH_PENDING|CONNECTED) and MODE=
  disconnect            — remove the server + allow/deny rules

How auth bridges two turns: `claude mcp login` is interactive (prints the URL, then waits for
the pasted callback URL in the SAME process). We hold that process alive between the two
Telegram turns inside a detached tmux session ("meta_ads_oauth"): auth-begin starts the login
there and scrapes the URL; auth-complete sends the callback URL into the session and scrapes
the result. tmux is always present (agents run in it) — no extra dependency.

Read-only mode (`wire --read-only`): for a user who wants to SEE the ads (spend, results,
campaign state) and never have the agent touch them. Three independent layers, so no single
one has to hold: (1) the owner picks the **Read** tier on Meta's consent screen (the server
then never issues write tools); (2) Claude Code `permissions.deny` rules for every write
tool of the connector — deny rules hold in bypass-permissions mode too, and a denied tool is
removed from the model's context, so the agent cannot even see them; (3) the persona reads
`MODE=read` from `status` and does not offer changes. `wire` without a flag keeps whatever
mode is already set; `--read-write` lifts the deny rules again (re-auth with the Read-Write
tier is then needed for writes to actually work).

Security: the callback URL carries a ONE-TIME OAuth code — this script never logs it (error
tails are URL-redacted), and the persona must never echo it. After auth-complete, RESTART the
agent so Claude Code loads the authorized server. See SETUP.md.
"""
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
SETTINGS_FILE = HOME / ".claude" / "settings.json"
CREDENTIALS_FILE = HOME / ".claude" / ".credentials.json"
MCP_AUTH_CACHE = HOME / ".claude" / "mcp-needs-auth-cache.json"
SERVER_NAME = "meta-ads"
SERVER_URL = "https://mcp.facebook.com/ads"
ALLOW_PREFIX = f"mcp__{SERVER_NAME}__*"
TMUX_SESSION = "meta_ads_oauth"

# Every WRITE tool of the official connector, as Claude Code deny rules. Verified against the
# live `tools/list` of mcp.facebook.com/ads (96 tools at the time of writing): the families below cover
# each create/update/delete/activate/boost/upload tool and nothing that only reads. Deny rules
# take tool-name globs (trailing `*`), so a future `ads_create_<new>` is caught by the family;
# the exact names are the ones whose family prefix would also swallow a read tool.
READ_ONLY_DENY = [f"mcp__{SERVER_NAME}__{t}" for t in (
    # campaigns / ad sets / ads / creatives / audiences / local images
    "ads_create_*", "ads_update_*", "ads_delete_*", "ads_activate_*", "ads_boost_*",
    "ads_creative_*", "ads_finalize_*",
    # catalogs, product feeds, product sets
    "ads_catalog_create*", "ads_catalog_update_*", "ads_catalog_delete_*",
    "ads_catalog_product_*",
    "ads_catalog_event_source_connect", "ads_catalog_event_source_disconnect",
    # experiments (the `*_get_test` / `list_tests` / `check_eligibility` siblings only read)
    "ads_experiment_abtest_create_test", "ads_experiment_abtest_update_test",
    "ads_experiment_lift_create_test",
    # pixel / dataset event config (the `*_read` siblings only read)
    "ads_pixel_event_create", "ads_pixel_event_update", "ads_pixel_event_delete",
    "ads_pixel_parameter_create", "ads_pixel_parameter_update", "ads_pixel_parameter_delete",
)]
DONE_RE = re.compile(r"__META_LOGIN_DONE_(\d+)__")
URL_RE = re.compile(r"https?://[^\s'\"]+")  # http too: the loopback callback URL is http://localhost


def _claude() -> str:
    exe = shutil.which("claude")
    if not exe:
        print("[!] `claude` CLI not found in PATH.", file=sys.stderr)
        sys.exit(3)
    return exe


def _tmux() -> str:
    exe = shutil.which("tmux")
    if not exe:
        print("[!] `tmux` not found — required to bridge the interactive OAuth login.", file=sys.stderr)
        sys.exit(3)
    return exe


def _run(cmd, timeout=30):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _load_json(path):
    if path.exists():
        try:
            return json.loads(path.read_text())
        except Exception:
            return {}
    return {}


def _redact(text):
    """Strip every URL so a one-time OAuth code can never leak into an error tail."""
    return URL_RE.sub("https://...redacted...", text)


def _drop_auth_cache(quiet=False):
    """Drop Claude Code's "this MCP server needs authentication" cache.

    A registered-but-unauthorized HTTP server lands in that file WITHOUT an `id`, and on the
    next start Claude leaves the whole MCP/channel init pending — the CHANNEL PLUGINS never
    spawn. `wire` alone can take the Telegram bridge down: the cache may list telegram,
    instagram-dm and meta-ads with one timestamp, `bun server.ts` never starts, and
    deleting the file brings the poller back within seconds. It is only a cache —
    removing it makes the next start re-probe.
    """
    try:
        MCP_AUTH_CACHE.unlink()
        if not quiet:
            print("[+] cleared %s (a stale needs-auth entry stops the channel plugins)" % MCP_AUTH_CACHE)
    except FileNotFoundError:
        pass
    except OSError as e:
        print("[!] could not clear %s: %s" % (MCP_AUTH_CACHE, e), file=sys.stderr)


# ---- tmux helpers -----------------------------------------------------------

def _tmux_has_session():
    return _run([_tmux(), "has-session", "-t", TMUX_SESSION]).returncode == 0


def _tmux_kill():
    _run([_tmux(), "kill-session", "-t", TMUX_SESSION])


def _tmux_capture():
    return _run([_tmux(), "capture-pane", "-p", "-J", "-t", TMUX_SESSION]).stdout or ""


# ---- commands ---------------------------------------------------------------

def _read_only_mode(settings) -> bool:
    """The mode is not stored anywhere else: it IS the presence of the deny rules."""
    deny = settings.get("permissions", {}).get("deny", []) or []
    return all(rule in deny for rule in READ_ONLY_DENY)


def _set_read_only(settings, enabled: bool) -> None:
    perms = settings.setdefault("permissions", {})
    deny = [r for r in (perms.get("deny") or []) if r not in READ_ONLY_DENY]
    if enabled:
        deny.extend(READ_ONLY_DENY)
    if deny:
        perms["deny"] = deny
    else:
        perms.pop("deny", None)


def cmd_wire(mode=None):
    claude = _claude()
    # 1) register the server (idempotent: skip if already present)
    if _run([claude, "mcp", "get", SERVER_NAME]).returncode == 0:
        print("[=] MCP server '%s' already registered." % SERVER_NAME)
    else:
        r = _run([claude, "mcp", "add", "--transport", "http", "--scope", "user",
                  SERVER_NAME, SERVER_URL])
        if r.returncode != 0:
            print("[!] `claude mcp add` failed: %s" % (r.stderr.strip() or r.stdout.strip()),
                  file=sys.stderr)
            sys.exit(1)
        print("[+] Registered MCP server '%s' -> %s" % (SERVER_NAME, SERVER_URL))
    # 2) allow-rule + enable (bare mcp__* breaks load; enumerate this server)
    SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    settings = _load_json(SETTINGS_FILE)
    allow = settings.setdefault("permissions", {}).setdefault("allow", [])
    if ALLOW_PREFIX not in allow:
        allow.append(ALLOW_PREFIX)
    settings["enableAllProjectMcpServers"] = True
    # 3) mode. No flag = keep what is there: a re-run of `wire` on a read-only box must not
    #    quietly hand the agent its write tools back.
    if mode == "read":
        _set_read_only(settings, True)
    elif mode == "read-write":
        _set_read_only(settings, False)
    read_only = _read_only_mode(settings)
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2))
    print("[+] allow rule '%s' + enableAllProjectMcpServers set in %s" % (ALLOW_PREFIX, SETTINGS_FILE))
    if read_only:
        print("[+] READ-ONLY: %d deny rules hide every write tool of the connector "
              "(the owner must also pick the *Read* tier when authorizing)" % len(READ_ONLY_DENY))
    else:
        print("[i] mode: read-write (writes still need the owner's confirmation each time)")
    _drop_auth_cache()
    print("[i] Next: auth-begin  (then send the URL to the owner in Telegram).")


def cmd_auth_begin(wait=75):
    claude = _claude()
    tmux = _tmux()
    if _run([claude, "mcp", "get", SERVER_NAME]).returncode != 0:
        print("[!] Server not registered — run `wire` first.", file=sys.stderr)
        sys.exit(1)
    # fresh detached session holding the interactive login
    _tmux_kill()
    r = _run([tmux, "new-session", "-d", "-s", TMUX_SESSION, "-x", "500", "-y", "50"])
    if r.returncode != 0:
        print("[!] tmux new-session failed: %s" % r.stderr.strip(), file=sys.stderr)
        sys.exit(1)
    # Force HOME: the tmux server may have a different HOME than this process (e.g. the agent's
    # session runs with HOME=<install_dir> but the tmux server was started with the unix user's
    # /home/<user>). claude resolves its config (where `wire` registered the server) from HOME,
    # so a mismatch makes `mcp login` report "No MCP server named meta-ads". Pin it explicitly.
    login_cmd = "HOME=%s %s mcp login %s --no-browser; echo __META_LOGIN_DONE_$?__" % (HOME, claude, SERVER_NAME)
    _run([tmux, "send-keys", "-t", TMUX_SESSION, login_cmd, "Enter"])
    deadline = time.time() + wait
    seen_url = None
    done_code = None
    last_pane = ""

    def _auth_url(text):
        for mm in URL_RE.finditer(text):
            u = mm.group(0).rstrip(").,'\"")
            if u != SERVER_URL and ("facebook.com" in u or "oauth" in u.lower() or "authorize" in u.lower()):
                return u
        return None

    while time.time() < deadline:
        time.sleep(2)
        last_pane = _tmux_capture()
        seen_url = _auth_url(last_pane)
        if seen_url:
            break
        dm = DONE_RE.search(last_pane)
        if dm:
            done_code = int(dm.group(1))
            break
    if not seen_url and done_code is None:
        # timed out without a recognized auth URL — last resort: first non-server URL seen
        rest = [mm.group(0).rstrip(").,'\"") for mm in URL_RE.finditer(last_pane)
                if mm.group(0).rstrip(").,'\"") != SERVER_URL]
        seen_url = rest[0] if rest else None
    if seen_url:
        # stdout = ONLY the URL, so the agent can forward it verbatim to Telegram
        print(seen_url)
        return
    tail = _redact(_tmux_capture()[-800:])
    _tmux_kill()
    if done_code == 0:
        print("[=] meta-ads is already authorized — no link needed. Restart the agent if you just connected.")
        return
    print("[!] Could not obtain the Meta authorization URL.\n--- login output (tail, redacted) ---\n" + tail,
          file=sys.stderr)
    sys.exit(1)


def cmd_auth_complete(callback_url, wait=60):
    tmux = _tmux()
    if not _tmux_has_session():
        print("[!] No pending auth session — run `auth-begin` first.", file=sys.stderr)
        sys.exit(1)
    # feed the callback URL into the waiting login prompt (literal text, then Enter)
    _run([tmux, "send-keys", "-t", TMUX_SESSION, "-l", callback_url])
    _run([tmux, "send-keys", "-t", TMUX_SESSION, "Enter"])
    deadline = time.time() + wait
    code = None
    while time.time() < deadline:
        time.sleep(2)
        m = DONE_RE.search(_tmux_capture())
        if m:
            code = int(m.group(1))
            break
    tail = _redact(_tmux_capture()[-600:])
    _tmux_kill()
    if code == 0:
        _drop_auth_cache()
        print("[+] Meta Ads connected (OAuth complete).")
        print("[!] RESTART the agent so Claude Code loads the authorized server, then verify by "
              "asking it for the ad accounts.")
    elif code is None:
        print("[!] Auth did not complete in time.\n--- tail (redacted) ---\n" + tail, file=sys.stderr)
        sys.exit(1)
    else:
        print("[!] Login failed (exit %d).\n--- tail (redacted) ---\n%s" % (code, tail), file=sys.stderr)
        sys.exit(1)


def _authorized() -> bool:
    """Claude Code keeps the connector's OAuth token under `mcpOAuth` in .credentials.json,
    keyed by server name (+ a hash). No network call: a stale-but-refreshable token still
    counts as connected, and that is what the persona needs to know."""
    creds = _load_json(CREDENTIALS_FILE)
    oauth = creds.get("mcpOAuth") or {}
    # A mere `claude mcp get` probe already writes an entry here — discovery state, a
    # dynamically registered clientId and an EMPTY accessToken. Only a
    # non-empty token means the owner went through the consent screen.
    return any((k == SERVER_NAME or k.startswith(SERVER_NAME + "|")) and (v or {}).get("accessToken")
               for k, v in oauth.items())


def cmd_status():
    claude = _claude()
    get = _run([claude, "mcp", "get", SERVER_NAME])
    registered = get.returncode == 0
    settings = _load_json(SETTINGS_FILE)
    has_allow = ALLOW_PREFIX in settings.get("permissions", {}).get("allow", [])
    pending = _tmux_has_session()
    authorized = registered and _authorized()
    if not registered:
        state = "NOT_WIRED"
    elif pending:
        state = "AUTH_PENDING"
    elif authorized:
        state = "CONNECTED"
    else:
        state = "NEEDS_AUTH"
    # The two lines the persona branches on — keep them first and machine-readable.
    print("STATE=%s" % state)
    print("MODE=%s" % ("read" if _read_only_mode(settings) else "read-write"))
    print("server '%s' registered: %s" % (SERVER_NAME, "yes" if registered else "no"))
    print("allow rule %s: %s" % (ALLOW_PREFIX, "yes" if has_allow else "no"))
    print("authorized (OAuth token stored): %s" % ("yes" if authorized else "no"))
    print("auth in progress (tmux): %s" % ("yes" if pending else "no"))
    if registered and get.stdout.strip():
        print("--- claude mcp get ---\n" + _redact(get.stdout.strip()))
    print("NOTE: a freshly-connected server needs a RESTART to load; verify by asking the agent for ad accounts.")
    # The `claude mcp get` probe above re-creates the needs-auth cache for an unauthorized
    # server — the very file that can hang the channel plugins. Status must not leave
    # that landmine behind.
    if not authorized:
        _drop_auth_cache(quiet=True)


def cmd_disconnect():
    claude = _claude()
    _run([claude, "mcp", "remove", SERVER_NAME])
    settings = _load_json(SETTINGS_FILE)
    allow = settings.get("permissions", {}).get("allow", [])
    if ALLOW_PREFIX in allow:
        allow.remove(ALLOW_PREFIX)
    _set_read_only(settings, False)
    SETTINGS_FILE.write_text(json.dumps(settings, indent=2))
    _tmux_kill()
    _drop_auth_cache()
    print("[+] Removed '%s' MCP server + allow/deny rules. Restart the agent." % SERVER_NAME)


USAGE = ("usage: meta_ads_connect.py {wire [--read-only|--read-write]|auth-begin|"
         "auth-complete <callback_url>|status|disconnect}")


def main():
    if len(sys.argv) < 2:
        print(USAGE, file=sys.stderr)
        sys.exit(2)
    cmd = sys.argv[1]
    if cmd == "wire":
        flags = set(sys.argv[2:])
        unknown = flags - {"--read-only", "--read-write"}
        if unknown or flags == {"--read-only", "--read-write"}:
            print(USAGE, file=sys.stderr)
            sys.exit(2)
        cmd_wire("read" if "--read-only" in flags else "read-write" if "--read-write" in flags else None)
    elif cmd == "auth-begin":
        cmd_auth_begin()
    elif cmd == "auth-complete":
        if len(sys.argv) < 3:
            print("usage: meta_ads_connect.py auth-complete <callback_url>", file=sys.stderr)
            sys.exit(2)
        cmd_auth_complete(sys.argv[2])
    elif cmd == "status":
        cmd_status()
    elif cmd == "disconnect":
        cmd_disconnect()
    else:
        print(USAGE, file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
