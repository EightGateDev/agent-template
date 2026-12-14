import unittest
from unittest import mock

import tabs

TABS = [{"sheetId": 0, "title": "Шаблон", "index": 0}, {"sheetId": 7, "title": "А1", "index": 1}]


class PlanTest(unittest.TestCase):
    def test_copies_go_right_after_source_in_order(self):
        src, reqs, skipped = tabs.plan_duplicates(TABS, "Шаблон", ["А2", "А3"])
        self.assertEqual(src["sheetId"], 0)
        self.assertEqual([r["duplicateSheet"]["insertSheetIndex"] for r in reqs], [1, 2])
        self.assertEqual([r["duplicateSheet"]["newSheetName"] for r in reqs], ["А2", "А3"])
        self.assertTrue(all(r["duplicateSheet"]["sourceSheetId"] == 0 for r in reqs))

    def test_existing_and_repeated_names_skipped(self):
        _, reqs, skipped = tabs.plan_duplicates(TABS, "шаблон ", ["А1", "А2", "А2"])
        self.assertEqual(len(reqs), 1)
        self.assertEqual(skipped, ["А1", "А2"])

    def test_missing_source(self):
        with self.assertRaises(tabs.SheetsError) as e:
            tabs.plan_duplicates(TABS, "Нема", ["А2"])
        self.assertEqual(e.exception.code, 3)


class DuplicateTest(unittest.TestCase):
    def test_one_batch_call_and_account_fallback(self):
        calls = []

        def fake_call(method, url, at, body=None):
            calls.append((method, at, body))
            if method == "GET":
                if at == "tok-a":
                    raise tabs.SheetsError("Sheets API 403: no", 4)
                return {"sheets": [{"properties": t} for t in TABS]}
            return {"replies": [{"duplicateSheet": {"properties": {"title": r["duplicateSheet"]["newSheetName"]}}}
                                for r in body["requests"]]}

        with mock.patch.object(tabs, "accounts", return_value=["a@example.com", "b@example.com"]), \
             mock.patch.object(tabs, "access_token", side_effect=lambda a: "tok-" + a[0]), \
             mock.patch.object(tabs, "_call", side_effect=fake_call):
            rc = tabs.main(["duplicate", "SID", "--from", "Шаблон", "--names", "А2, А3,А1"])
        self.assertEqual(rc, 0)
        posts = [c for c in calls if c[0] == "POST"]
        self.assertEqual(len(posts), 1)
        self.assertEqual(posts[0][1], "tok-b")
        self.assertEqual(len(posts[0][2]["requests"]), 2)

    def test_dry_run_does_not_post(self):
        with mock.patch.object(tabs, "open_sheet", return_value=("a@example.com", "t", TABS)), \
             mock.patch.object(tabs, "_call") as call:
            self.assertEqual(tabs.main(["duplicate", "SID", "--from", "Шаблон", "--names", "А2", "--dry-run"]), 0)
        call.assert_not_called()

    def test_bad_name_rejected(self):
        self.assertEqual(tabs.main(["duplicate", "SID", "--from", "Шаблон", "--names", "А/2"]), 3)


if __name__ == "__main__":
    unittest.main()


class QuotaTest(unittest.TestCase):
    """Власник таблиці поза квотою → Sheets 403 «caller does not have permission» на запис."""

    def _about(self, usage, limit):
        resp = mock.MagicMock()
        resp.__enter__.return_value.read.return_value = (
            '{"storageQuota": {"usage": "%d", "limit": "%d"}}' % (usage, limit)).encode()
        return resp

    def test_over_quota_note(self):
        with mock.patch.object(tabs.urllib.request, "urlopen", return_value=self._about(272 * 1024 ** 3, 15 * 1024 ** 3)):
            note = tabs.quota_note("t")
        self.assertIn("поза квотою", note)
        self.assertIn("272.0 ГБ з 15.0 ГБ", note)

    def test_no_note_when_space_left_or_unlimited_or_error(self):
        with mock.patch.object(tabs.urllib.request, "urlopen", return_value=self._about(5, 15)):
            self.assertEqual(tabs.quota_note("t"), "")
        with mock.patch.object(tabs.urllib.request, "urlopen", return_value=self._about(5, 0)):
            self.assertEqual(tabs.quota_note("t"), "")
        with mock.patch.object(tabs.urllib.request, "urlopen", side_effect=OSError("net")):
            self.assertEqual(tabs.quota_note("t"), "")

    def test_check_write_reports_each_account(self):
        def fake_call(method, url, at, body=None):
            if method == "GET":
                return {"properties": {"title": "Рілс"}}
            if at == "tok-r":
                raise tabs.SheetsError("Sheets API 403: insufficient scopes", 4)
            self.assertEqual(body["requests"][0]["updateSpreadsheetProperties"]["properties"]["title"], "Рілс")
            return {}

        with mock.patch.object(tabs, "accounts", return_value=["r@example.com", "o@example.com"]), \
             mock.patch.object(tabs, "access_token", side_effect=lambda a: "tok-" + a[0]), \
             mock.patch.object(tabs, "_call", side_effect=fake_call):
            self.assertEqual(tabs.main(["check-write", "SID"]), 0)

        with mock.patch.object(tabs, "accounts", return_value=["r@example.com"]), \
             mock.patch.object(tabs, "access_token", side_effect=lambda a: "tok-" + a[0]), \
             mock.patch.object(tabs, "_call", side_effect=fake_call):
            self.assertEqual(tabs.main(["check-write", "SID"]), 4)
