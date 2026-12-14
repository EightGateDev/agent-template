"""instagram_get_messages — photos in a Direct dialog's HISTORY reach the agent.

The old call asked only for id,message,from,created_time: a photo came back as `[time] user: `.
"""
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parent
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 100


class FakeResp:
    def __init__(self, body: bytes, status=200, ctype="image/jpeg"):
        self.body, self.status_code = body, status
        self.headers = {"content-type": ctype, "content-length": str(len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def iter_content(self, n):
        yield self.body


class GetMessages(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home})
        self.env.start()
        Path(self.home, ".env").write_text(
            f"INSTAGRAM_ACCESS_TOKEN={'t' * 40}\nINSTAGRAM_USER_ID=17841\n", encoding="utf-8")
        sys.path.insert(0, str(SKILL))
        for name in [m for m in sys.modules
                     if m in ("utils", "platforms") or m.startswith(("utils.", "platforms."))]:
            del sys.modules[name]
        self.ig = importlib.import_module("platforms.instagram")
        self.calls = []

    def tearDown(self):
        sys.path.remove(str(SKILL))
        self.env.stop()

    def graph(self, reply):
        def fake(token, path, method="GET", data=None, base="v21"):
            self.calls.append(dict(data or {}))
            return reply(data or {})
        return mock.patch.object(self.ig, "_graph", side_effect=fake)

    def test_photo_in_history_is_saved_and_shown(self):
        page = {"data": [
            {"id": "m2", "created_time": "2026-10-09T11:09:00+0000", "from": {"username": "client"},
             "attachments": {"data": [{"image_data": {"url": "https://lookaside.fbsbx.com/ig?a=1"}}]}},
            {"id": "m1", "created_time": "2026-10-09T11:08:00+0000", "from": {"username": "client"},
             "message": "ціна?"},
        ], "paging": {"cursors": {"after": "CUR"}, "next": "https://graph.instagram.com/next"}}
        with self.graph(lambda d: page), \
                mock.patch.object(self.ig.requests, "get", return_value=FakeResp(JPEG)) as get:
            out = self.ig.get_messages("conv1")
        self.assertIn("attachments", self.calls[0]["fields"])
        line = next(l for l in out.splitlines() if "📷 фото:" in l)
        path = Path(line.split("📷 фото:")[1].strip())
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_bytes(), JPEG)
        self.assertTrue(str(path).startswith(self.home))
        self.assertNotIn(".claude", path.parts)            # a Read under .claude/ re-attaches CLAUDE.md
        self.assertLess(out.index("ціна?"), out.index("📷 фото:"))   # oldest first
        self.assertIn("after=CUR", out)
        # Second read of the same dialog does not fetch the photo again.
        with self.graph(lambda d: page), \
                mock.patch.object(self.ig.requests, "get", return_value=FakeResp(JPEG)) as get2:
            self.ig.get_messages("conv1")
        get2.assert_not_called()

    def test_unknown_field_steps_down_not_breaks(self):
        def reply(d):
            if "audio_data" in d["fields"]:
                return {"error": {"message": "(#100) Tried accessing nonexisting field (audio_data)"}}
            return {"data": [{"id": "m1", "created_time": "t", "from": {"username": "c"},
                              "shares": {"data": [{"link": "https://www.instagram.com/p/X/"}]}}]}
        with self.graph(reply):
            out = self.ig.get_messages("conv1", limit=5, after="OLD")
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[1]["after"], "OLD")
        self.assertEqual(self.calls[1]["limit"], 5)
        self.assertIn("🔗 поширений допис: https://www.instagram.com/p/X/", out)

    def test_failed_download_leaves_url_and_all_errors_raise(self):
        page = {"data": [{"id": "m1", "created_time": "t", "from": {"username": "c"},
                          "attachments": {"data": [{"image_data": {"url": "https://cdn/x"}}]}}]}
        with self.graph(lambda d: page), \
                mock.patch.object(self.ig.requests, "get", return_value=FakeResp(b"", status=403)):
            out = self.ig.get_messages("conv1")
        self.assertIn("📷 фото (не завантажилось): https://cdn/x", out)
        with self.graph(lambda d: {"error": {"message": "Invalid OAuth access token"}}):
            with self.assertRaises(self.ig.APIError):
                self.ig.get_messages("conv1")


if __name__ == "__main__":
    unittest.main()
