"""Instagram Direct handover — the Python side .

A manager answering a customer from the account pauses the agent in that dialog
(channel/handover.ts). Here: the owner's CLI and send_dm, which must honour the same pause and
note what the agent sends so its own echo is never taken for a manager.
"""
import importlib
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parent


class Handover(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home})
        self.env.start()
        Path(self.home, ".env").write_text("INSTAGRAM_ACCESS_TOKEN=t\nINSTAGRAM_USER_ID=17841\n", encoding="utf-8")
        sys.path.insert(0, str(SKILL))
        for name in [m for m in sys.modules if m in ("utils", "platforms", "dm_pause")
                     or m.startswith(("utils.", "platforms."))]:
            del sys.modules[name]
        self.ho = importlib.import_module("utils.handover")
        self.cli = importlib.import_module("dm_pause")

    def tearDown(self):
        sys.path.remove(str(SKILL))
        self.env.stop()

    def _run(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = self.cli.main(list(argv))
        return rc, out.getvalue()

    def _manager_paused(self, chat="555", hours=24):
        now = datetime.now(timezone.utc)
        self.ho.save_paused({chat: {
            "since": self.ho.iso(now), "until": self.ho.iso(now + timedelta(hours=hours)), "by": "manager",
            "last_human": self.ho.iso(now),
            "context": [{"who": "manager", "text": "Це Оля, менеджер", "ts": self.ho.iso(now)},
                        {"who": "client", "text": "А доставка скільки?", "ts": self.ho.iso(now)}],
        }})

    def test_status_names_a_dialog_the_manager_took(self):
        self.assertIn("Жоден діалог", self._run("status")[1])
        self._manager_paused()
        out = self._run("status")[1]
        self.assertIn("⏸ 555 — на паузі (менеджер)", out)
        self.assertIn("повідомлень клієнта без тебе: 1", out)

    def test_owner_pause_without_hours_holds_until_resumed(self):
        self._run("pause", "777")
        entry = self.ho.load_paused()["777"]
        self.assertEqual((entry["by"], entry["until"]), ("owner", None))
        far = datetime.now(timezone.utc) + timedelta(days=365)
        self.assertIsNotNone(self.ho.active_pause(self.ho.load_paused(), "777", far))

    def test_resume_hands_back_with_what_was_said(self):
        self._manager_paused()
        rc, out = self._run("resume", "555")
        self.assertEqual(rc, 0)
        self.assertIn("▶ Діалог 555 знову твій", out)
        self.assertIn("менеджер: Це Оля, менеджер", out)
        self.assertIn("клієнт: А доставка скільки?", out)
        self.assertNotIn("555", self.ho.load_paused())
        self.assertIn("не на паузі", self._run("resume", "555")[1])

    def test_send_dm_refuses_a_paused_dialog_and_sends_nothing(self):
        self._manager_paused()
        ig = importlib.import_module("platforms.instagram")
        with mock.patch.object(ig, "_graph", side_effect=AssertionError("must not send")):
            with self.assertRaises(ig.APIError) as err:
                ig.send_dm("555", "Ціна 450 грн")
        self.assertIn("Менеджер сам веде цей діалог (555)", str(err.exception))
        self.assertIn("dm_pause.py resume 555", str(err.exception))

    def test_send_dm_notes_the_message_before_and_after_sending(self):
        ig = importlib.import_module("platforms.instagram")
        seen = []

        def graph(token, path, method, data):
            seen.append(self.ho.sent_path().read_text(encoding="utf-8").count("\n"))
            return {"message_id": "mid-9"}

        with mock.patch.object(ig, "_graph", side_effect=graph):
            ig.send_dm("556", "Доброго дня!")
        rows = [json.loads(l) for l in self.ho.sent_path().read_text(encoding="utf-8").splitlines()]
        self.assertEqual(seen, [1])  # noted before Meta even answered
        self.assertEqual([(r["mid"], r["to"], r["text"]) for r in rows],
                         [("", "556", "Доброго дня!"), ("mid-9", "556", "Доброго дня!")])

    def test_reads_the_channel_files_as_javascript_writes_them(self):
        self.ho.save_paused({"555": {"since": "2026-10-08T12:00:00.000Z", "until": "2099-01-01T00:00:00.000Z",
                                     "by": "manager", "context": []}})
        self.assertIsNotNone(self.ho.active_pause(self.ho.load_paused(), "555"))
        self.assertEqual(self.ho.iso(datetime(2026, 10, 8, 12, 0, tzinfo=timezone.utc)), "2026-10-08T12:00:00.000Z")


if __name__ == "__main__":
    unittest.main()
