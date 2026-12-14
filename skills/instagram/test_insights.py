"""Instagram statistics (platforms/insights.py).

The owner filled monthly tables from screenshots; the connection had no insights scope and no tool.
"""
import importlib
import json
import os
import sys
import tempfile
import unittest
import urllib.parse
from datetime import date
from pathlib import Path
from unittest import mock

SKILL = Path(__file__).resolve().parent
ENV = {"INSTAGRAM_ACCESS_TOKEN": "dummy", "INSTAGRAM_USER_ID": "4242", "META_APP_ID": "1",
       "META_REDIRECT_URI": "https://localhost.example/callback", "AGENT_TIMEZONE": "Europe/Kyiv"}


class _Resp:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data


def _fake_graph(calls, refuse=(), no_permission=False):
    def get(url, params=None, timeout=None):
        calls.append((url, dict(params or {})))
        path = urllib.parse.urlsplit(url).path
        metric = (params or {}).get("metric", "")
        if no_permission and path.endswith("/insights"):
            return _Resp({"error": {"message": "(#10) Application does not have permission for this action",
                                    "code": 10}})
        if path.endswith("/insights") and metric in refuse:
            return _Resp({"error": {"message": f"(#100) metric[0] must be one of …, got {metric}", "code": 100}})
        if path.endswith("/4242"):
            return _Resp({"username": "brand2brides", "followers_count": 5120, "follows_count": 300,
                          "media_count": 812})
        if path.endswith("/media"):
            return _Resp({"data": [{"id": "m1", "caption": "Trunk show", "media_type": "VIDEO",
                                    "media_product_type": "REELS", "timestamp": "2026-11-28T10:00:00+0000"}]})
        if path.endswith("/m1/insights"):
            if "," in metric:
                return _Resp({"error": {"message": "(#100) metric saved not supported", "code": 100}})
            return _Resp({"data": [{"name": metric, "period": "lifetime", "values": [{"value": 7}]}]})
        if path.endswith("/insights"):
            total = {"value": 100}
            if params.get("breakdown") == "follow_type":
                total = {"value": 0, "breakdowns": [{"dimension_keys": ["follow_type"], "results": [
                    {"dimension_values": ["FOLLOWER"], "value": 40},
                    {"dimension_values": ["NON_FOLLOWER"], "value": 12}]}]}
            return _Resp({"data": [{"name": metric, "period": "day", "total_value": total}]})
        return _Resp({"error": {"message": f"unexpected {path}", "code": 1}})
    return get


class Insights(unittest.TestCase):
    def setUp(self):
        self.home = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"HOME": self.home, "USERPROFILE": self.home})
        self.env.start()
        Path(self.home, ".env").write_text("".join(f"{k}={v}\n" for k, v in ENV.items()), encoding="utf-8")
        sys.path.insert(0, str(SKILL))
        for name in [m for m in sys.modules if m in ("utils", "platforms") or m.startswith(("utils.", "platforms."))]:
            del sys.modules[name]
        self.ig = importlib.import_module("platforms.instagram")
        self.ins = importlib.import_module("platforms.insights")

    def tearDown(self):
        sys.path.remove(str(SKILL))
        self.env.stop()

    def test_auth_url_asks_for_insights_and_can_skip_it(self):
        scope = lambda u: urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["scope"][0].split(",")
        self.assertIn("instagram_business_manage_insights", scope(self.ig.get_auth_url()))
        self.assertIn("instagram_business_manage_messages", scope(self.ig.get_auth_url()))
        self.assertNotIn("instagram_business_manage_insights", scope(self.ig.get_auth_url(insights=False)))

    def test_window_defaults_and_limit(self):
        today = date(2026, 11, 30)
        self.assertEqual(self.ins.window(today=today), (date(2026, 10, 31), date(2026, 11, 29)))
        self.assertEqual(self.ins.window("2026-11-01", "2026-11-30", today=date(2026, 12, 1)),
                         (date(2026, 11, 1), date(2026, 11, 30)))
        with self.assertRaises(ValueError) as e:
            self.ins.window("2026-10-01", "2026-10-31", today=today)
        self.assertIn("30", str(e.exception))

    def test_account_insights_reads_each_metric_and_keeps_refused_ones_apart(self):
        calls = []
        with mock.patch.object(self.ig.requests, "get", side_effect=_fake_graph(calls, refuse=("replies",))):
            out = json.loads(self.ins.account_insights("2026-11-01", "2026-11-29", as_json=True))
        self.assertEqual(out["username"], "brand2brides")
        self.assertEqual(out["followers_count"], 5120)
        by = {m["metric"]: m for m in out["metrics"]}
        self.assertEqual(by["reach"]["value"], 100)
        self.assertEqual(by["follows_and_unfollows"]["breakdown"], {"FOLLOWER": 40, "NON_FOLLOWER": 12})
        self.assertEqual([m["metric"] for m in out["unavailable"]], ["replies"])
        ins_calls = [p for u, p in calls if u.endswith("/insights")]
        self.assertTrue(all(u.startswith("https://graph.instagram.com/v26.0/") for u, _ in calls))
        self.assertTrue(all(p["metric_type"] == "total_value" and p["period"] == "day" for p in ins_calls))
        # since 01.11 00:00 Kyiv … until 30.11 00:00 Kyiv (29.11 included)
        self.assertEqual(ins_calls[0]["since"], 1793484000)  # 31.10 22:00 UTC
        self.assertEqual(ins_calls[0]["until"] - ins_calls[0]["since"], 29 * 86400)

    def test_text_reply_is_readable(self):
        with mock.patch.object(self.ig.requests, "get", side_effect=_fake_graph([])):
            out = self.ins.account_insights("2026-11-01", "2026-11-29")
        self.assertIn("@brand2brides · 01.11.2026–29.11.2026", out)
        self.assertIn("Підписники зараз: 5120", out)
        self.assertIn("Підписки / відписки: 0 (підписались 40, відписались 12)", out)

    def test_token_without_insights_scope_says_reconnect(self):
        with mock.patch.object(self.ig.requests, "get", side_effect=_fake_graph([], no_permission=True)):
            with self.assertRaises(self.ig.APIError) as e:
                self.ins.account_insights()
        self.assertIn("instagram_get_auth_url", str(e.exception))

    def test_media_insights_falls_back_to_one_metric_at_a_time(self):
        calls = []
        with mock.patch.object(self.ig.requests, "get", side_effect=_fake_graph(calls)):
            out = json.loads(self.ins.media_insights(limit=5, as_json=True))
        self.assertEqual(out[0]["id"], "m1")
        self.assertEqual(out[0]["metrics"]["reach"], 7)
        self.assertEqual(set(out[0]["metrics"]), set(self.ins.MEDIA_METRICS))


if __name__ == "__main__":
    unittest.main()
