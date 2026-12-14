import unittest
from unittest import mock

import storage

GB = 1024 ** 3


def rep(usage, limit, drive, trash=0, files=(), trashed=()):
    return {"account": "a@example.com",
            "quota": {"usage": str(usage), "limit": str(limit) if limit else None,
                      "usageInDrive": str(drive), "usageInDriveTrash": str(trash)},
            "files": list(files), "trash": list(trashed)}


class RenderTest(unittest.TestCase):
    def test_full_quota_flagged_with_next_step(self):
        out = storage.render(rep(15 * GB, 15 * GB, 9 * GB, 2 * GB,
                                 [{"id": "x1", "name": "video.mp4", "quotaBytesUsed": str(4 * GB),
                                   "modifiedTime": "2026-09-01T10:00:00Z"}]))
        self.assertIn("МІСЦЯ НЕМАЄ", out)
        self.assertIn("Gmail і Фото: 6.0 ГБ", out)
        self.assertIn("4.0 ГБ  2026-09-01  video.mp4  [x1]", out)
        self.assertIn("Що далі", out)

    def test_plenty_of_space_no_alarm(self):
        out = storage.render(rep(1 * GB, 15 * GB, 1 * GB))
        self.assertNotIn("МІСЦЯ НЕМАЄ", out)
        self.assertNotIn("Що далі", out)

    def test_unlimited_account(self):
        self.assertIn("ліміту немає", storage.render(rep(3 * GB, 0, 3 * GB)))


class QueryTest(unittest.TestCase):
    def test_biggest_asks_owned_sorted_and_drops_zero_size(self):
        files = [{"id": "a", "quotaBytesUsed": "10"}, {"id": "b", "quotaBytesUsed": "0"}]
        with mock.patch.object(storage, "_get", return_value={"files": files}) as g:
            got = storage.biggest("tok", trashed=True, top=5)
        params = g.call_args[0][2]
        self.assertIn("'me' in owners and trashed=true", params["q"])
        self.assertEqual(params["orderBy"], "quotaBytesUsed desc")
        self.assertEqual([f["id"] for f in got], ["a"])


if __name__ == "__main__":
    unittest.main()
