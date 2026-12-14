"""Offline tests for readai: a fake Read AI (register/token/MCP) behind handler.http, no network."""
import json
import stat
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import handler as h  # noqa: E402


class FakeReadAI:
    def __init__(self):
        self.refreshes = 0
        self.token_calls = []
        self.access = "AT1"

    def __call__(self, url, data=None, headers=None, form=False, timeout=60):
        if url == h.REGISTER_URL:
            assert data["redirect_uris"] == [h.REDIRECT]
            return 201, {}, json.dumps({"client_id": "cid-1"})
        if url == h.TOKEN_URL:
            self.token_calls.append(dict(data))
            if data["grant_type"] == "authorization_code":
                if data["code"] != "good-code":
                    return 400, {}, json.dumps({"error": "invalid_grant"})
                return 200, {}, json.dumps({"access_token": self.access, "refresh_token": "RT1",
                                            "expires_in": 3600})
            if data["grant_type"] == "refresh_token":
                self.refreshes += 1
                self.access = f"AT{self.refreshes + 1}"
                return 200, {}, json.dumps({"access_token": self.access, "refresh_token": f"RT{self.refreshes + 1}",
                                            "expires_in": 3600})
        if url == h.MCP_URL:
            if headers.get("Authorization") != "Bearer " + self.access:
                return 401, {}, "unauthorized"
            m = data["method"]
            if m == "notifications/initialized":
                return 202, {}, ""
            if m == "initialize":
                return 200, {"mcp-session-id": "s1", "content-type": "application/json"}, json.dumps(
                    {"jsonrpc": "2.0", "id": data["id"], "result": {"protocolVersion": "2025-06-18"}})
            assert headers.get("Mcp-Session-Id") == "s1"
            if m == "tools/list":
                body = json.dumps({"jsonrpc": "2.0", "id": data["id"],
                                   "result": {"tools": [{"name": "list_meetings", "description": "Meetings"},
                                                        {"name": "get_meeting", "description": "One"}]}})
                return 200, {"content-type": "text/event-stream"}, "event: message\ndata: " + body + "\n\n"
            if m == "tools/call":
                return 200, {"content-type": "application/json"}, json.dumps(
                    {"jsonrpc": "2.0", "id": data["id"],
                     "result": {"content": [{"type": "text", "text": "Meeting A summary"}]}})
        raise AssertionError(url)


def _setup():
    d = Path(tempfile.mkdtemp())
    h.STORE = d / ".config" / "readai"
    h.CREDS, h.PENDING, h.LOCK = h.STORE / "credentials.json", h.STORE / "pending.json", h.STORE / ".lock"
    fake = FakeReadAI()
    h.http = fake
    return fake


def _run(argv, capsys=None):
    import io
    import contextlib
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        rc = h.main(argv)
    out = buf.getvalue().strip()
    try:
        return rc, json.loads(out)
    except ValueError:
        return rc, out


def test_status_not_connected():
    _setup()
    rc, out = _run(["status"])
    assert rc == 3 and out["action"] == "connect" and out["state"] == "not_connected"


def test_connect_flow_and_call():
    _setup()
    rc, out = _run(["connect"])
    assert rc == 0
    q = urllib.parse.parse_qs(urllib.parse.urlparse(out["auth_url"]).query)
    assert q["client_id"] == ["cid-1"] and q["code_challenge_method"] == ["S256"]
    assert "mcp:execute" in q["scope"][0] and "offline_access" in q["scope"][0]
    state = q["state"][0]
    addr = f"{h.REDIRECT}?code=good-code&state={state}"
    rc, out = _run(["connect", "--code", addr])
    assert rc == 0 and out["connected"] and out["tools"] == 2 and out["refresh"]
    assert stat.S_IMODE(h.CREDS.stat().st_mode) == 0o600
    assert "AT1" not in json.dumps(out) and not h.PENDING.exists()
    rc, out = _run(["status"])
    assert rc == 0 and out["state"] == "ok"
    rc, out = _run(["call", "list_meetings", "{}"])
    assert rc == 0 and out == "Meeting A summary"


def test_wrong_state_and_bad_code():
    _setup()
    _run(["connect"])
    rc, out = _run(["connect", "--code", f"{h.REDIRECT}?code=good-code&state=other"])
    assert rc == 3 and "state" in out["error"]
    rc, out = _run(["connect", "--code", "bad-code"])
    assert rc == 3 and out["action"] == "connect" and not h.CREDS.exists()


def test_refresh_rotates_and_saves():
    fake = _setup()
    _run(["connect"])
    _run(["connect", "--code", "good-code"])
    tok = json.loads(h.CREDS.read_text())
    tok["obtained_at"] = time.time() - 7200
    h.CREDS.write_text(json.dumps(tok))
    rc, out = _run(["status"])
    assert rc == 0 and fake.refreshes == 1
    saved = json.loads(h.CREDS.read_text())
    assert saved["refresh_token"] == "RT2" and saved["access_token"] == "AT2"
    rc, _ = _run(["status"])
    assert fake.refreshes == 1


def test_expired_pending_link():
    _setup()
    _run(["connect"])
    p = json.loads(h.PENDING.read_text())
    p["at"] -= h.PENDING_TTL + 1
    h.PENDING.write_text(json.dumps(p))
    rc, out = _run(["connect", "--code", "good-code"])
    assert rc == 3 and "expired" in out["error"]


if __name__ == "__main__":
    n = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            n += 1
    print(f"{n} passed")
