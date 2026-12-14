"""Local (non-proxy) code exchange subscribes the account to messages AND comments.

Only `messages` was subscribed, so comments under posts never reached the agent.
If Meta refuses the pair, the messages subscription must still be made.
"""
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parent


class _Resp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class SubscribeFields(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home})
        self.env.start()
        Path(self.home, ".env").write_text(
            "META_APP_ID=1234567890\nMETA_APP_SECRET=s\n"
            "META_REDIRECT_URI=https://localhost.example/callback\n", encoding="utf-8")
        sys.path.insert(0, str(SKILL))
        for name in [m for m in sys.modules if m in ("utils", "platforms") or m.startswith(("utils.", "platforms."))]:
            del sys.modules[name]

    def tearDown(self):
        sys.path.remove(str(SKILL))
        self.env.stop()

    def _asked(self, subscribe_replies):
        mod = importlib.import_module("platforms.instagram")
        replies = list(subscribe_replies)
        asked = []

        def post(url, **kw):
            if url.endswith("/subscribed_apps"):
                asked.append(kw["params"]["subscribed_fields"])
                return _Resp(replies.pop(0))
            return _Resp({"access_token": "short", "user_id": 1})

        graph = {"/access_token": {"access_token": "long", "expires_in": 5184000},
                 "/me": {"user_id": "17841400000000001", "username": "my.shop"}}
        with mock.patch.object(mod.requests, "post", side_effect=post), \
                mock.patch.object(mod, "_graph", side_effect=lambda token, path, *a, **k: graph[path]):
            mod.exchange_code("abc")
        return asked

    def test_messages_and_comments(self):
        self.assertEqual(self._asked([{"success": True}]), ["messages,comments"])

    def test_messages_survive_a_refused_pair(self):
        self.assertEqual(self._asked([{"error": {"message": "(#200)"}}, {"success": True}]),
                         ["messages,comments", "messages"])


if __name__ == "__main__":
    unittest.main()
