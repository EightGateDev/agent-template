"""Offline tests for gmail_purge: a fake Gmail behind handler.http, no gog, no network."""
import json
import sys
import urllib.parse
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
import handler as h  # noqa: E402


class FakeGmail:
    def __init__(self, trash, inbox=(), scope=h.SCOPE_FULL):
        self.trash, self.inbox, self.scope = list(trash), list(inbox), scope
        self.batches = []

    def __call__(self, method, url, *, data=None, headers=None, timeout=60):
        u = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(u.query)
        if url.startswith(h.TOKENINFO_URL):
            return 200, json.dumps({"scope": self.scope}).encode()
        path = u.path.split("/users/me/")[-1]
        if path == "labels/TRASH":
            return 200, json.dumps({"messagesTotal": len(self.trash)}).encode()
        if path == "messages" and method == "GET":
            pool = self.trash if q.get("labelIds") == ["TRASH"] else self.trash + self.inbox
            if q.get("q"):
                pool = [m for m in pool if q["q"][0] in m]
            start = int(q.get("pageToken", ["0"])[0])
            size = int(q["maxResults"][0])
            page = pool[start:start + size]
            d = {"messages": [{"id": m} for m in page]}
            if start + size < len(pool):
                d["nextPageToken"] = str(start + size)
            return 200, json.dumps(d).encode()
        if path.startswith("messages/") and method == "GET":
            mid = path.split("/")[1]
            return 200, json.dumps({"labelIds": ["TRASH"] if mid in self.trash else ["INBOX"],
                                    "payload": {"headers": [{"name": "Subject", "value": mid}]}}).encode()
        if path == "messages/batchDelete":
            if "mail.google.com" not in self.scope:
                return 403, b'{"error":{"message":"Request had insufficient authentication scopes.",' \
                            b'"errors":[{"reason":"insufficientPermissions"}]}}'
            ids = json.loads(data)["ids"]
            assert len(ids) <= h.BATCH
            self.batches.append(ids)
            self.trash = [m for m in self.trash if m not in ids]
            return 204, b""
        raise AssertionError(url)


@pytest.fixture
def fake(monkeypatch):
    def make(**kw):
        g = FakeGmail(**kw)
        monkeypatch.setattr(h, "http", g)
        monkeypatch.setattr(h, "access_token", lambda account: "tok")
        return g
    return make


def run(capsys, *argv):
    code = h.main(["purge", "--account", "a@x", *argv]) if argv[0] != "status" else h.main([*argv, "--account", "a@x"])
    return code, json.loads(capsys.readouterr().out)


def test_dry_run_deletes_nothing(fake, capsys):
    g = fake(trash=[f"promo{i}" for i in range(7)])
    code, out = run(capsys, "--query", "promo")
    assert code == 0 and out["matched"] == 7 and len(out["samples"]) == 3
    assert all(s["in_trash"] for s in out["samples"]) and g.batches == []


def test_apply_deletes_only_trash(fake, capsys):
    g = fake(trash=["promo1", "promo2", "keep1"], inbox=["promo-inbox"])
    code, out = run(capsys, "--query", "promo", "--apply")
    assert code == 0 and out["deleted"] == 2
    assert g.trash == ["keep1"] and g.inbox == ["promo-inbox"]


def test_batches_of_1000_and_paging(fake, capsys):
    g = fake(trash=[f"m{i}" for i in range(2600)])
    code, out = run(capsys, "--all", "--apply")
    assert code == 0 and out["deleted"] == 2600 and [len(b) for b in g.batches] == [1000, 1000, 600]


def test_max_limits(fake, capsys):
    g = fake(trash=[f"m{i}" for i in range(1200)])
    code, out = run(capsys, "--all", "--max", "50", "--apply")
    assert out["deleted"] == 50 and len(g.trash) == 1150


def test_needs_query_or_all(fake, capsys):
    fake(trash=["m"])
    assert h.main(["purge", "--account", "a@x", "--apply"]) == 2


def test_missing_scope_asks_connect(fake, capsys):
    fake(trash=["m"], scope="https://www.googleapis.com/auth/gmail.modify")
    code, out = run(capsys, "--all", "--apply")
    assert code == 3 and out["action"] == "connect"


def test_status(fake, capsys):
    fake(trash=["a", "b"])
    code, out = run(capsys, "status")
    assert code == 0 and out["trash_total"] == 2


def test_restore_account_client(tmp_path, monkeypatch):
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps({"keyring_backend": "file", "account_clients": {"a@x": "gmail_purge"}}))
    monkeypatch.setattr(h, "gog_config_path", lambda: cfg)
    h.restore_account_client("a@x", None)
    assert json.loads(cfg.read_text()) == {"keyring_backend": "file"}
