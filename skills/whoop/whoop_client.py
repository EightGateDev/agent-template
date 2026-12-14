#!/usr/bin/env python3
"""WHOOP API client. Fetching data is what drives token refresh.

Refreshes are flock-guarded and re-read tokens after acquiring the lock, so this
path and the systemd-timer refresher never race on WHOOP's single-use rotating
refresh_token. The refresh itself is delegated to whoop_token_refresh, which is
the only implementation that survives a rotation lost to a Cloudflare 502 — see
_hardened_refresh below.
"""
import json
import os
import subprocess
import tempfile
import urllib.parse
from datetime import datetime, timezone, timedelta
from pathlib import Path

try:
    import fcntl
except ImportError:  # non-POSIX dev box: keep the module importable for tests
    fcntl = None

BASE = "https://api.prod.whoop.com/developer/v2"
TOKEN_URL = "https://api.prod.whoop.com/oauth/oauth2/token"
CONF_DIR = Path.home() / ".config" / "whoop"
CREDS_FILE = CONF_DIR / "credentials.json"
TOKENS_FILE = CONF_DIR / "tokens.json"
LOCK_FILE = CONF_DIR / "refresh.lock"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"


class NotAuthenticatedError(RuntimeError):
    pass


def _atomic_write(path: Path, text: str, mode: int = 0o600) -> None:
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


def _curl_get(url: str, token: str) -> dict:
    result = subprocess.run(
        ["curl", "-s", "-w", "\n%{http_code}",
         "-H", f"Authorization: Bearer {token}", "-H", f"User-Agent: {UA}", url],
        capture_output=True, text=True,
    )
    *body_lines, status_line = result.stdout.strip().splitlines()
    body = "\n".join(body_lines)
    status = int(status_line) if status_line.isdigit() else 0
    if not body:
        raise RuntimeError(f"empty_response:{status}")
    data = json.loads(body)
    if isinstance(data, dict) and data.get("error"):
        raise RuntimeError(f"api_error:{status}:{data}")
    return data


def _curl_post(url: str, payload: dict) -> dict:
    args = ["curl", "-s", "-X", "POST", url,
            "-H", "Content-Type: application/x-www-form-urlencoded",
            "-H", f"User-Agent: {UA}"]
    for k, v in payload.items():
        args += ["--data-urlencode", f"{k}={v}"]
    result = subprocess.run(args, capture_output=True, text=True)
    return json.loads(result.stdout)


def _hardened_refresh(on_demand: bool = True) -> bool:
    """Run the one refresh implementation that survives a lost rotation.

    The refresher ships next to this file; a copy under ~/agent/scripts is also accepted,
    so look in both rather than assuming a layout.
    """
    import importlib.util

    for candidate in (Path(__file__).resolve().parent / "whoop_token_refresh.py",
                      Path.home() / "agent" / "scripts" / "whoop_token_refresh.py"):
        if not candidate.exists():
            continue
        spec = importlib.util.spec_from_file_location("whoop_token_refresh", candidate)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return bool(module.refresh(on_demand=on_demand))
    raise RuntimeError(
        "whoop_token_refresh.py not found next to whoop_client.py or in ~/agent/scripts — "
        "refusing to refresh without lost-rotation recovery"
    )


class WhoopClient:
    def __init__(self):
        if not TOKENS_FILE.exists():
            raise NotAuthenticatedError(
                "WHOOP tokens not found. Run: ~/.claude/skills/whoop/whoop_auth.py login"
            )
        self._tokens = json.loads(TOKENS_FILE.read_text())
        self._creds = json.loads(CREDS_FILE.read_text()) if CREDS_FILE.exists() else {}

    def _expired(self) -> bool:
        try:
            exp = datetime.fromisoformat(self._tokens["expires_at"])
            return datetime.now(timezone.utc) >= exp - timedelta(seconds=60)
        except Exception:
            return True

    def _refresh(self) -> None:
        """Refresh through the hardened refresher — never with our own grant.

        This used to POST the refresh grant inline, with no timeout, no retry, no
        spare promotion, and json.loads straight onto the body. A Cloudflare 502
        therefore raised ValueError here while the rotation had already happened
        server-side: the grant was burned with none of the recovery the timer path
        has. That was survivable only because the timer did nearly every refresh.
        Now that refreshes happen on demand, this IS the main path, so it delegates.
        """
        if not self._creds or not self._tokens.get("refresh_token"):
            raise NotAuthenticatedError(
                "No refresh token. Run: ~/.claude/skills/whoop/whoop_auth.py login-url"
            )
        CONF_DIR.mkdir(parents=True, exist_ok=True)
        lock_fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)  # serialize with the timer refresher
            # A concurrent refresher may have just rotated the token — re-read from
            # disk and skip the network call if the token is now valid.
            try:
                self._tokens = json.loads(TOKENS_FILE.read_text())
            except Exception:
                pass
            if not self._expired():
                return
            ok = _hardened_refresh(on_demand=True)
            try:
                self._tokens = json.loads(TOKENS_FILE.read_text())
            except Exception:
                self._tokens = {}
            if not ok and self._expired():
                raise RuntimeError(
                    "WHOOP refresh failed — see ~/agent/logs/whoop_refresh.log. If the "
                    "grant is dead the owner must re-authorize: whoop_auth.py login-url"
                )
        finally:
            if fcntl is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def _get(self, path: str, params: dict | None = None) -> dict:
        if self._expired():
            self._refresh()
        url = f"{BASE}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            return _curl_get(url, self._tokens["access_token"])
        except RuntimeError as e:
            # Retry once on 401 — handles edge case where token expired between check and call
            if ":401:" in str(e) or "empty_response:401" in str(e):
                self._refresh()
                return _curl_get(url, self._tokens["access_token"])
            raise

    def recovery(self, limit: int = 1) -> list:
        return self._get("/recovery", {"limit": limit}).get("records", [])

    def sleep(self, limit: int = 1) -> list:
        return self._get("/activity/sleep", {"limit": limit}).get("records", [])

    def cycle(self, limit: int = 1) -> list:
        return self._get("/cycle", {"limit": limit}).get("records", [])

    def workouts(self, limit: int = 5) -> list:
        return self._get("/activity/workout", {"limit": limit}).get("records", [])
