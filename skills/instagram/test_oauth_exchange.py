"""OAuth code exchange (local flow, the user's own Meta / Threads app): the code is cut out of whatever
the owner pasted, redirect_uri is the one get_auth_url() used, and a dead connection is not announced
as connected."""
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parent
REDIRECT = "https://localhost.example/callback"


class _Resp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


class Exchange(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home})
        self.env.start()
        Path(self.home, ".env").write_text(
            "META_APP_ID=1\nMETA_APP_SECRET=fake-secret\n"
            f"META_REDIRECT_URI={REDIRECT}\n"
            "THREADS_APP_ID=2\nTHREADS_APP_SECRET=fake-secret\n"
            f"THREADS_REDIRECT_URI={REDIRECT}\n",
            encoding="utf-8")
        sys.path.insert(0, str(SKILL))
        for name in [m for m in sys.modules if m in ("utils", "platforms") or m.startswith(("utils.", "platforms."))]:
            del sys.modules[name]

    def tearDown(self):
        sys.path.remove(str(SKILL))
        self.env.stop()

    def _sent(self, module, pasted=" abc "):
        mod = importlib.import_module(f"platforms.{module}")
        reply = _Resp({"access_token": "a", "user_id": 1, "username": "u", "success": True})
        me = _Resp({"user_id": "1", "id": "1", "username": "u"})
        with mock.patch.object(mod.requests, "post", return_value=reply) as post, \
                mock.patch.object(mod.requests, "get", return_value=me):
            mod.exchange_code(pasted)
        return post.call_args_list[0].kwargs["data"]

    def test_instagram_sends_its_own_redirect(self):
        sent = self._sent("instagram")
        self.assertEqual((sent["code"], sent["redirect_uri"]), ("abc", REDIRECT))

    def test_instagram_takes_the_whole_address_the_owner_pasted(self):
        # Instagram appends `#_` to the redirect; it is not part of the code.
        for pasted in (f"{REDIRECT}?code=abc#_",
                       "localhost.example/callback?state=%3Aagent&code=abc#_",
                       "abc#_", "code=abc"):
            with self.subTest(pasted=pasted):
                self.assertEqual(self._sent("instagram", pasted)["code"], "abc")

    def test_instagram_exchange_without_read_access_is_not_announced_as_connected(self):
        # Token issued, every read — 100 «Unsupported request - method type: get».
        mod = importlib.import_module("platforms.instagram")
        reply = _Resp({"access_token": "a", "user_id": "111", "username": "111"})
        denied = _Resp({"error": {"message": "Unsupported request - method type: get",
                                  "type": "IGApiException", "code": 100}})
        with mock.patch.object(mod.requests, "post", return_value=reply), \
                mock.patch.object(mod.requests, "get", return_value=denied):
            out = mod.exchange_code("abc")
        self.assertNotIn("підключено!", out)
        self.assertIn("тестувальник", out)
        with mock.patch.object(mod.requests, "get", return_value=denied):
            with self.assertRaises(mod.APIError) as e:
                mod.get_my_media()
        self.assertIn("manage_access", str(e.exception))

    def test_threads_sends_its_own_redirect(self):
        sent = self._sent("threads")
        self.assertEqual((sent["code"], sent["redirect_uri"]), ("abc", REDIRECT))


if __name__ == "__main__":
    unittest.main()
