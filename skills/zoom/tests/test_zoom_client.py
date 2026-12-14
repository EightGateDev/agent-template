#!/usr/bin/env python3
"""Tests for the Zoom client.

What matters most here:

1. `probe` — the agent branches on STATE=. A 400/401 from the token endpoint is bad creds;
   creds without meeting:write are NOT bad creds (no_scope) — nothing to resend.
2. `connect` — the Client Secret never reaches stdout, dead creds are never stored, and the
   file lands with mode 600.
"""
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import zoom_client  # noqa: E402
from zoom_client import ZoomError, build_create_body, cmd_connect, probe  # noqa: E402

SECRET = "placeholder" + "-for-test"
CREDS = {"account_id": "acc1", "client_id": "cid1", "client_secret": SECRET, "user": ""}


class Stdin(io.StringIO):
    def isatty(self):
        return False


class ZoomTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.creds_file = self.home / ".config" / "zoom" / "credentials.json"
        self.patches = [
            mock.patch.object(zoom_client, "CREDS_FILE", self.creds_file),
            mock.patch.object(Path, "home", return_value=self.home),
            mock.patch.dict(os.environ, {}, clear=True),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.tmp.cleanup()

    def test_no_creds(self):
        self.assertEqual(probe()[0], "no_creds")

    def test_bad_creds(self):
        with mock.patch.object(zoom_client, "fetch_token", side_effect=ZoomError(401, "invalid_client")):
            self.assertEqual(probe(CREDS)[0], "bad_creds")

    def test_transient(self):
        with mock.patch.object(zoom_client, "fetch_token", side_effect=ZoomError(0, "network")):
            self.assertEqual(probe(CREDS)[0], "transient")

    def test_no_scope(self):
        tok = {"access_token": "t", "scope": "user:read:admin"}
        with mock.patch.object(zoom_client, "fetch_token", return_value=tok):
            self.assertEqual(probe(CREDS)[0], "no_scope")

    def test_ok_classic_and_granular_scopes(self):
        for scope in ("meeting:write:admin meeting:read:admin",
                      "meeting:write:meeting:admin meeting:read:list_meetings:admin"):
            with mock.patch.object(zoom_client, "fetch_token",
                                   return_value={"access_token": "t", "scope": scope}):
                self.assertEqual(probe(CREDS)[0], "ok", scope)

    def _connect(self, token_reply=None, error=None):
        kw = {"side_effect": error} if error else {"return_value": token_reply}
        out, err = io.StringIO(), io.StringIO()
        args = Namespace(account_id="acc1", client_id="cid1", user="")
        with mock.patch.object(zoom_client, "fetch_token", **kw), redirect_stdout(out), redirect_stderr(err):
            rc = cmd_connect(args, Stdin(SECRET + "\n"))
        return rc, out.getvalue() + err.getvalue()

    def test_connect_ok_saves_600_and_hides_secret(self):
        rc, text = self._connect({"access_token": "t", "scope": "meeting:write:admin"})
        self.assertEqual(rc, 0)
        self.assertIn("STATE=ok", text)
        self.assertNotIn(SECRET, text)
        self.assertEqual(stat.S_IMODE(self.creds_file.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.creds_file.read_text())["client_secret"], SECRET)
        self.assertEqual(zoom_client.load_creds()["account_id"], "acc1")

    def test_connect_bad_creds_not_saved(self):
        rc, text = self._connect(error=ZoomError(400, "invalid_client"))
        self.assertEqual(rc, 1)
        self.assertIn("STATE=bad_creds", text)
        self.assertIn("NOT saved", text)
        self.assertNotIn(SECRET, text)
        self.assertFalse(self.creds_file.exists())

    def test_connect_no_scope_still_saved(self):
        rc, text = self._connect({"access_token": "t", "scope": "user:read:admin"})
        self.assertEqual(rc, 1)
        self.assertIn("STATE=no_scope", text)
        self.assertTrue(self.creds_file.exists())

    def test_file_wins_over_env(self):
        self.creds_file.parent.mkdir(parents=True)
        self.creds_file.write_text(json.dumps(CREDS))
        with mock.patch.dict(os.environ, {"ZOOM_ACCOUNT_ID": "stale"}):
            self.assertEqual(zoom_client.load_creds()["account_id"], "acc1")

    def test_create_body_uses_agent_timezone(self):
        args = Namespace(topic="Вадим × Сергій", start="2026-10-20T15:00", duration=60, tz=None, agenda=None)
        with mock.patch.dict(os.environ, {"AGENT_TIMEZONE": "Europe/Kyiv"}):
            body = build_create_body(args)
        self.assertEqual(body["start_time"], "2026-10-20T15:00:00")
        self.assertEqual(body["timezone"], "Europe/Kyiv")
        self.assertEqual(body["duration"], 60)


if __name__ == "__main__":
    unittest.main()
