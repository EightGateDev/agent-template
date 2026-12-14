"""dm_stats — the Direct counter who wrote per local day, new vs returning."""
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import date
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

SKILL = Path(__file__).resolve().parent
KYIV = ZoneInfo("Europe/Kyiv")
US = "17841"


def page(rows, after=None):
    out = {"data": rows}
    if after:
        out["paging"] = {"cursors": {"after": after}, "next": f"https://graph.instagram.com/next?after={after}"}
    return out


class FakeGraph:
    """Serves /me, /{US}/conversations (paged by `after`) and /{conv}/messages; records calls."""

    def __init__(self, convs: dict, msgs: dict, me=None):
        self.convs, self.msgs, self.calls = convs, msgs, []
        self.me = me or {"user_id": US, "id": "app-scoped-1", "username": "my.shop"}

    def __call__(self, token, path, method="GET", data=None, base="v21"):
        data = data or {}
        self.calls.append((path, data.get("after")))
        if path == "/me":
            return self.me
        if path == f"/{US}/conversations":
            return self.convs[data.get("after")]
        conv = path.strip("/").split("/")[0]
        return self.msgs[conv][data.get("after")]


class DmStats(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home,
                                                "AGENT_TIMEZONE": "Europe/Kyiv"})
        self.env.start()
        Path(self.home, ".env").write_text(
            f"INSTAGRAM_ACCESS_TOKEN={'t' * 40}\nINSTAGRAM_USER_ID={US}\n", encoding="utf-8")
        sys.path.insert(0, str(SKILL))
        for name in [m for m in sys.modules
                     if m in ("utils", "platforms", "dm_stats") or m.startswith(("utils.", "platforms."))]:
            del sys.modules[name]
        self.mod = importlib.import_module("dm_stats")

    def tearDown(self):
        sys.path.remove(str(SKILL))
        self.env.stop()

    def run_collect(self, fake, days):
        with mock.patch.object(self.mod.ig, "_graph", fake):
            return self.mod.collect("t" * 40, US, days, KYIV)

    def test_one_day_new_returning_and_our_own_replies(self):
        # 07.10 in Kyiv = 06.10 21:00Z … 07.10 21:00Z
        fake = FakeGraph(
            convs={
                None: page([{"id": "c1", "updated_time": "2026-10-07T10:00:00+0000"},
                            {"id": "c2", "updated_time": "2026-10-07T09:30:00+0000"}], after="p2"),
                "p2": page([{"id": "c3", "updated_time": "2026-10-07T08:00:00+0000"},
                            {"id": "c4", "updated_time": "2026-10-06T20:00:00+0000"}], after="p3"),
                "p3": page([{"id": "c5", "updated_time": "2026-10-01T08:00:00+0000"}], after="p4"),
            },
            msgs={
                # A: a brand-new conversation today (our reply on top is not a visitor)
                "c1": {None: page([
                    {"id": "m3", "created_time": "2026-10-07T10:00:00+0000", "from": {"id": US, "username": "my.shop"}},
                    {"id": "m2", "created_time": "2026-10-07T09:00:00+0000", "from": {"id": "A", "username": "anna"}},
                    {"id": "m1", "created_time": "2026-10-07T08:00:00+0000", "from": {"id": "A", "username": "anna"}},
                ])},
                # B: wrote today, but the conversation goes back to 05.10 → returning
                "c2": {None: page([
                    {"id": "m5", "created_time": "2026-10-07T09:30:00+0000", "from": {"id": "B"}},
                ], after="x"), "x": page([
                    {"id": "m4", "created_time": "2026-10-05T12:00:00+0000", "from": {"id": "B"}},
                ], after="y")},
                # Only the business wrote (matched by username even with another id)
                "c3": {None: page([
                    {"id": "m6", "created_time": "2026-10-07T08:00:00+0000", "from": {"id": "other-id", "username": "my.shop"}},
                ])},
                # 23:00 Kyiv on 06.10 — the day before
                "c4": {None: page([
                    {"id": "m7", "created_time": "2026-10-06T20:00:00+0000", "from": {"id": "C"}},
                ])},
            },
        )
        result = self.run_collect(fake, [date(2026, 10, 7)])
        self.assertEqual(result["days"], [{"date": "2026-10-07", "people": 2, "new": 1, "returning": 1}])
        self.assertFalse(result["truncated"])
        # page p3 has only old conversations → paging stops there, p4 is never asked for
        self.assertNotIn((f"/{US}/conversations", "p4"), fake.calls)
        # c2 paging stopped at the first page that reached past the window start
        self.assertNotIn(("/c2/messages", "y"), fake.calls)
        self.assertEqual(self.mod.render(result), "07.10: написали 2 людини (нових 1, повторно 1)")

    def test_two_days_new_then_returning(self):
        fake = FakeGraph(
            convs={None: page([{"id": "c1", "updated_time": "2026-10-07T07:00:00+0000"}])},
            msgs={"c1": {None: page([
                {"id": "m2", "created_time": "2026-10-07T07:00:00+0000", "from": {"id": "D"}},
                {"id": "m1", "created_time": "2026-10-06T07:00:00+0000", "from": {"id": "D"}},
            ])}},
        )
        result = self.run_collect(fake, [date(2026, 10, 6), date(2026, 10, 7)])
        self.assertEqual(result["days"], [
            {"date": "2026-10-06", "people": 1, "new": 1, "returning": 0},
            {"date": "2026-10-07", "people": 1, "new": 0, "returning": 1},
        ])
        self.assertEqual(result["total_unique"], 1)
        self.assertEqual(self.mod.render(result).splitlines()[-1], "Разом за 2 дн.: 1 людина (унікальних)")

    def test_quiet_day_and_plurals(self):
        fake = FakeGraph(convs={None: page([])}, msgs={})
        result = self.run_collect(fake, [date(2026, 10, 7)])
        self.assertEqual(self.mod.render(result), "07.10: у Direct ніхто не писав")
        self.assertEqual([self.mod._people(n) for n in (1, 2, 5, 11, 12, 21, 22, 25, 111)],
                         ["1 людина", "2 людини", "5 людей", "11 людей", "12 людей", "21 людина",
                          "22 людини", "25 людей", "111 людей"])

    def test_not_connected_says_so(self):
        Path(self.home, ".env").write_text("INSTAGRAM_ACCESS_TOKEN=\nINSTAGRAM_USER_ID=\n", encoding="utf-8")
        out = io.StringIO()
        with redirect_stdout(out):
            rc = self.mod.main(["--date", "2026-10-07"])
        self.assertEqual(rc, 2)
        self.assertIn("Instagram не підключено", out.getvalue())

    def test_json_and_api_error(self):
        fake = FakeGraph(convs={None: page([])}, msgs={})
        out = io.StringIO()
        with mock.patch.object(self.mod.ig, "_graph", fake), redirect_stdout(out):
            rc = self.mod.main(["--date", "2026-10-07", "--json"])
        self.assertEqual(rc, 0)
        data = json.loads(out.getvalue())
        self.assertEqual(data["days"], [{"date": "2026-10-07", "people": 0, "new": 0, "returning": 0}])
        self.assertEqual(data["timezone"], "Europe/Kyiv")

        def broken(*_a, **_k):
            return {"error": {"message": "Invalid OAuth access token", "code": 190}}
        out = io.StringIO()
        with mock.patch.object(self.mod.ig, "_graph", broken), redirect_stdout(out):
            rc = self.mod.main(["--date", "2026-10-07"])
        self.assertEqual(rc, 1)
        self.assertIn("Invalid OAuth access token", out.getvalue())

    def test_window(self):
        args = self.mod.argparse.Namespace(date=None, days=3)
        self.assertEqual(self.mod.window(args, KYIV, today=date(2026, 10, 7)),
                         [date(2026, 10, 5), date(2026, 10, 6), date(2026, 10, 7)])
        args = self.mod.argparse.Namespace(date="2026-10-01", days=None)
        self.assertEqual(self.mod.window(args, KYIV), [date(2026, 10, 1)])


if __name__ == "__main__":
    unittest.main()
