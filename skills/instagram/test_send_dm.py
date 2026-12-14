"""instagram_send_dm: a picture in Direct, and Meta's refusals said so the agent knows what helps.

A picture in Direct (a price list, a mockup) and Meta's refusals, said so that the agent knows whether
retrying can help (100/2534037 "not the thread owner" is a Meta setting, not a bug).
"""
import importlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parent


class SendDm(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home})
        self.env.start()
        sys.path.insert(0, str(SKILL))
        for name in [m for m in sys.modules if m in ("utils", "platforms")
                     or m.startswith(("utils.", "platforms."))]:
            del sys.modules[name]
        self.ig = importlib.import_module("platforms.instagram")
        self.ho = importlib.import_module("utils.handover")
        # credentials are not the point here; any non-empty value lets send_dm reach _graph
        self.creds = mock.patch.object(self.ig, "require", return_value="17841")
        self.creds.start()

    def tearDown(self):
        self.creds.stop()
        sys.path.remove(str(SKILL))
        self.env.stop()

    def _sent(self):
        return [json.loads(l) for l in self.ho.sent_path().read_text(encoding="utf-8").splitlines()]

    def test_text_then_picture_as_two_messages(self):
        bodies = []

        def graph(token, path, method, data):
            bodies.append(data)
            return {"message_id": f"mid-{len(bodies)}"}

        with mock.patch.object(self.ig, "_graph", side_effect=graph), \
                mock.patch.object(self.ig, "to_public_url", return_value="https://cdn/price.jpg") as up:
            out = self.ig.send_dm("556", "Ось наші ціни 👇", image_path="/tmp/price.jpg")
        up.assert_called_once_with(image_path="/tmp/price.jpg")
        self.assertEqual([b["message"] for b in bodies], [
            {"text": "Ось наші ціни 👇"},
            {"attachment": {"type": "image", "payload": {"url": "https://cdn/price.jpg"}}},
        ])
        self.assertEqual({b["recipient"]["id"] for b in bodies}, {"556"})
        self.assertIn("mid-1", out)
        self.assertIn("mid-2", out)
        # the picture's echo has no text — it can only be recognised by its mid
        self.assertIn(("mid-2", "556"), [(r["mid"], r["to"]) for r in self._sent()])

    def test_picture_by_url_alone(self):
        with mock.patch.object(self.ig, "_graph", return_value={"message_id": "m"}) as g, \
                mock.patch.object(self.ig, "to_public_url", side_effect=AssertionError("no upload")):
            self.ig.send_dm("556", image_url="https://x/p.png")
        self.assertEqual(g.call_args.args[3]["message"]["attachment"]["payload"]["url"], "https://x/p.png")

    def test_a_paused_dialog_is_refused_unless_a_script_asks_past_it(self):
        # an agent's own greeting / cold-push script calls send_dm(..., ignore_pause=True); the tool never does.
        until = "2999-01-01T00:00:00+00:00"
        self.ho.save_paused({"556": {"since": until, "until": until, "by": "manager", "context": []}})
        with mock.patch.object(self.ig, "_graph", side_effect=AssertionError("must not send")):
            with self.assertRaises(self.ig.APIError):
                self.ig.send_dm("556", "Вітаю!")
        with mock.patch.object(self.ig, "_graph", return_value={"message_id": "m"}):
            self.assertIn("m", self.ig.send_dm("556", "Вітаю!", ignore_pause=True))

    def _agent_gate(self, body):
        agent = Path(tempfile.mkdtemp())
        (agent / "skills" / "custom").mkdir(parents=True)
        (agent / "skills" / "custom" / "outbound_gate.py").write_text(body, encoding="utf-8")
        return mock.patch.dict(os.environ, {"AGENT_DIR": str(agent)})

    def test_agent_outbound_gate_refuses_before_anything_is_sent(self):
        # A service header or a hand-made sum must not reach a customer; the agent's
        # own rule sits in send_dm, so no script and no tool can route around it.
        gate = "def check(rid, text):\n    return 'службовий рядок' if '<<<' in text else None\n"
        with self._agent_gate(gate), \
                mock.patch.object(self.ig, "_graph", side_effect=AssertionError("must not send")):
            with self.assertRaises(self.ig.APIError) as e:
                self.ig.send_dm("556", "<<<\nЯк скажете 😉", ignore_pause=True)
        self.assertIn("службовий рядок", str(e.exception))
        with self._agent_gate(gate), mock.patch.object(self.ig, "_graph", return_value={"message_id": "m"}):
            self.assertIn("m", self.ig.send_dm("556", "Як скажете 😉"))

    def test_broken_agent_gate_does_not_stop_sales(self):
        with self._agent_gate("def check(rid, text):\n    raise RuntimeError('bug')\n"), \
                mock.patch.object(self.ig, "_graph", return_value={"message_id": "m"}):
            self.assertIn("m", self.ig.send_dm("556", "Вітаю!"))

    def test_no_agent_gate_means_no_check(self):
        with mock.patch.dict(os.environ, {"AGENT_DIR": tempfile.mkdtemp()}), \
                mock.patch.object(self.ig, "_graph", return_value={"message_id": "m"}):
            self.assertIn("m", self.ig.send_dm("556", "<<< будь-що"))

    def test_nothing_to_send_is_refused(self):
        with mock.patch.object(self.ig, "_graph", side_effect=AssertionError("must not send")):
            with self.assertRaises(ValueError):
                self.ig.send_dm("556")

    def test_thread_owner_refusal_names_the_owner_setting(self):
        err = {"message": "The action is invalid since it's not the thread owner.", "code": 100,
               "error_subcode": 2534037}
        with mock.patch.object(self.ig, "_graph", return_value={"error": err}):
            with self.assertRaises(self.ig.APIError) as e:
                self.ig.send_dm("3644", "Тест")
        self.assertIn("інший застосунок", str(e.exception))
        self.assertIn("Повтор не допоможе", str(e.exception))
        self.assertIn("2534037", str(e.exception))

    def test_24h_window(self):
        msg = self.ig.dm_error({"message": "outside of allowed window", "code": 10, "error_subcode": 2534022})
        self.assertIn("24", msg)
        self.assertIn("Не повторюй", msg)


if __name__ == "__main__":
    unittest.main()
