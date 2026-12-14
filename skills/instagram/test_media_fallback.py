"""A local picture -> public URL: catbox.moe, retried after short pauses; a clear error when it refuses."""
import importlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parent


class Resp:
    def __init__(self, text):
        self.text = text


class MediaUpload(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home})
        self.env.start()
        self.sleep = mock.patch("time.sleep")
        self.slept = self.sleep.start()
        sys.path.insert(0, str(SKILL))
        for name in [m for m in sys.modules if m == "utils" or m.startswith("utils.")]:
            del sys.modules[name]
        self.media = importlib.import_module("utils.media")
        self.img = Path(self.home) / "photo.jpg"
        self.img.write_bytes(b"\xff\xd8picture")

    def tearDown(self):
        sys.path.remove(str(SKILL))
        self.sleep.stop()
        self.env.stop()

    def test_first_try_returns_the_url(self):
        with mock.patch.object(self.media.requests, "post", return_value=Resp("https://files.catbox.moe/a.jpg\n")):
            self.assertEqual(self.media.upload_to_cdn(str(self.img)), "https://files.catbox.moe/a.jpg")
        self.slept.assert_not_called()

    def test_retries_after_a_refusal(self):
        replies = [Resp("Invalid uploader"), Resp("https://files.catbox.moe/b.jpg")]
        with mock.patch.object(self.media.requests, "post", side_effect=replies) as post:
            self.assertEqual(self.media.upload_to_cdn(str(self.img)), "https://files.catbox.moe/b.jpg")
        self.assertEqual(post.call_count, 2)
        self.slept.assert_called_once_with(self.media.HOSTING_RETRY_PAUSES[0])

    def test_gives_up_with_a_hosting_error_not_a_meta_one(self):
        with mock.patch.object(self.media.requests, "post", return_value=Resp("Invalid uploader")) as post:
            with self.assertRaises(ValueError) as cm:
                self.media.upload_to_cdn(str(self.img))
        self.assertEqual(post.call_count, 1 + len(self.media.HOSTING_RETRY_PAUSES))
        self.assertIn("NOT a Meta permission problem", str(cm.exception))
        self.assertIn("image_url", str(cm.exception))

    def test_network_errors_are_retried_too(self):
        err = self.media.requests.ConnectionError("down")
        replies = [err, Resp("https://files.catbox.moe/c.jpg")]
        with mock.patch.object(self.media.requests, "post", side_effect=replies):
            self.assertEqual(self.media.upload_to_cdn(str(self.img)), "https://files.catbox.moe/c.jpg")


if __name__ == "__main__":
    unittest.main()
