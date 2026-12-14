#!/usr/bin/env python3
"""Tests for the refresher's failure-escalation logic.

Why this exists: a refresher that fails ~46 times a day for a
week and tells nobody. Silence is the bug being fixed — but it must escalate only
on failures the owner can actually act on, and at most once a day.
"""
import importlib
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _load_module_with_home(home: Path):
    """Import whoop_token_refresh with HOME pointed at a scratch dir."""
    import os
    os.environ["HOME"] = str(home)
    os.environ["USERPROFILE"] = str(home)
    mod = importlib.import_module("whoop_token_refresh")
    return importlib.reload(mod)


class RefresherTestCase(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        (self.home / ".config" / "whoop").mkdir(parents=True)
        self.mod = _load_module_with_home(self.home)
        self.sent = []
        self.mod.send_alert = lambda state: (self.sent.append(state), True)[1]

    def tearDown(self):
        self._tmp.cleanup()

    def state(self) -> dict:
        return json.loads(self.mod.STATE_FILE.read_text())


class TestClassifyMatchesAuthModule(RefresherTestCase):
    def test_dead_grant_and_bad_client_and_transient(self):
        self.assertEqual(self.mod.classify({"error": "invalid_request"}), "dead_grant")
        self.assertEqual(self.mod.classify({"error": "invalid_grant"}), "dead_grant")
        self.assertEqual(self.mod.classify({"error": "invalid_client"}), "bad_client")
        self.assertEqual(self.mod.classify({"error": "server_error"}), "transient")
        self.assertEqual(self.mod.classify(None), "transient")

    def test_agrees_with_whoop_auth(self):
        import whoop_auth
        for err in ("invalid_request", "invalid_grant", "invalid_client", "server_error"):
            self.assertEqual(
                self.mod.classify({"error": err}),
                whoop_auth.classify_token_error({"error": err}),
                msg=f"classifiers diverged on {err}",
            )


class TestEscalation(RefresherTestCase):
    def test_no_alert_before_threshold(self):
        for _ in range(self.mod.ALERT_AFTER - 1):
            self.mod.note_failure("dead_grant")
        self.assertEqual(self.sent, [])
        self.assertEqual(self.state()["consecutive_failures"], self.mod.ALERT_AFTER - 1)

    def test_alerts_once_at_threshold(self):
        for _ in range(self.mod.ALERT_AFTER):
            self.mod.note_failure("dead_grant")
        self.assertEqual(self.sent, ["dead_grant"])

    def test_transient_never_alerts_even_when_persistent(self):
        """A week of network blips must not nag the client."""
        for _ in range(50):
            self.mod.note_failure("transient")
        self.assertEqual(self.sent, [])

    def test_exactly_one_alert_per_outage(self):
        """The refresh keeps failing every 30 min until the owner acts — a repeat
        would mean weeks of daily nagging. One message, then silence."""
        for _ in range(self.mod.ALERT_AFTER + 400):  # ~a week of timer ticks
            self.mod.note_failure("dead_grant")
        self.assertEqual(self.sent, ["dead_grant"], "nagged the owner more than once")

    def test_no_repeat_even_when_failure_kind_flaps(self):
        """dead_grant → transient → dead_grant resets the streak but must not re-alert."""
        for _ in range(self.mod.ALERT_AFTER):
            self.mod.note_failure("dead_grant")
        for _ in range(5):
            self.mod.note_failure("transient")
        for _ in range(self.mod.ALERT_AFTER):
            self.mod.note_failure("dead_grant")
        self.assertEqual(self.sent, ["dead_grant"])

    def test_alert_rearms_only_after_a_successful_refresh(self):
        """Next outage must be reported — the flag lives and dies with the outage."""
        for _ in range(self.mod.ALERT_AFTER):
            self.mod.note_failure("dead_grant")
        self.mod.clear_failures()  # grant restored
        for _ in range(self.mod.ALERT_AFTER):
            self.mod.note_failure("dead_grant")
        self.assertEqual(self.sent, ["dead_grant", "dead_grant"])

    def test_failed_send_does_not_consume_the_one_shot(self):
        """Telegram down must not silently swallow the only alert we ever send."""
        self.mod.send_alert = lambda state: False
        for _ in range(self.mod.ALERT_AFTER):
            self.mod.note_failure("dead_grant")
        self.assertNotIn("alerted", self.state())
        self.mod.send_alert = lambda state: (self.sent.append(state), True)[1]
        self.mod.note_failure("dead_grant")
        self.assertEqual(self.sent, ["dead_grant"])

    def test_streak_resets_when_failure_kind_changes(self):
        for _ in range(self.mod.ALERT_AFTER - 1):
            self.mod.note_failure("dead_grant")
        self.mod.note_failure("transient")
        self.assertEqual(self.state()["consecutive_failures"], 1)
        self.assertEqual(self.sent, [])

    def test_success_clears_the_streak(self):
        for _ in range(self.mod.ALERT_AFTER - 1):
            self.mod.note_failure("dead_grant")
        self.mod.clear_failures()
        self.assertFalse(self.mod.STATE_FILE.exists())


class TestReauthSuppression(RefresherTestCase):
    """The alert can reach the owner minutes before the re-auth lands,
    so they keep chasing a problem that is already fixed. While a human is mid-fix
    the timer must stay quiet — but not forever, or an abandoned attempt hides a
    real outage."""

    def _mark(self, minutes_ago=0):
        from datetime import datetime, timezone, timedelta
        ts = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        self.mod.REAUTH_FILE.write_text(ts.isoformat())

    def test_no_alert_while_reauth_is_in_progress(self):
        self._mark()
        for _ in range(self.mod.ALERT_AFTER + 5):
            self.mod.note_failure("dead_grant")
        self.assertEqual(self.sent, [])

    def test_alert_resumes_after_the_grace_window(self):
        self._mark(minutes_ago=self.mod.REAUTH_GRACE_MIN + 1)
        for _ in range(self.mod.ALERT_AFTER):
            self.mod.note_failure("dead_grant")
        self.assertEqual(self.sent, ["dead_grant"])

    def test_no_marker_means_normal_behaviour(self):
        self.assertFalse(self.mod.reauth_in_progress())
        for _ in range(self.mod.ALERT_AFTER):
            self.mod.note_failure("dead_grant")
        self.assertEqual(self.sent, ["dead_grant"])

    def test_corrupt_marker_does_not_wedge_the_alert(self):
        self.mod.REAUTH_FILE.write_text("not-a-timestamp")
        self.assertFalse(self.mod.reauth_in_progress())

    def test_successful_refresh_clears_the_marker(self):
        self._mark()
        self.mod.clear_failures()
        self.assertFalse(self.mod.REAUTH_FILE.exists())

    def test_login_url_marker_is_read_by_the_refresher(self):
        """Both modules must agree on the marker path and format."""
        import whoop_auth
        whoop_auth.CONF_DIR = self.mod.CONF_DIR
        whoop_auth.REAUTH_FILE = self.mod.REAUTH_FILE
        whoop_auth.mark_reauth_pending()
        self.assertTrue(self.mod.reauth_in_progress())
        whoop_auth.clear_reauth_pending()
        self.assertFalse(self.mod.reauth_in_progress())


class TestAlertDestination(RefresherTestCase):
    """Alerts go to WHOOP_ALERT_CHAT_ID when set, else to the owner; with neither, nowhere."""

    def setUp(self):
        super().setUp()
        import os
        for var in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_OWNER_ID", "WHOOP_ALERT_CHAT_ID"):
            os.environ.pop(var, None)
        env = self.home / ".claude" / "channels" / "telegram" / ".env"
        env.parent.mkdir(parents=True, exist_ok=True)
        env.write_text('TELEGRAM_BOT_TOKEN="123:ABC"\nTELEGRAM_OWNER_ID=111222333\n')

    def test_owner_id_is_the_default_alert_destination(self):
        token, chat = self.mod._telegram_conf()
        self.assertEqual(chat, "111222333")

    def test_explicit_alert_chat_wins_over_owner(self):
        import os
        os.environ["WHOOP_ALERT_CHAT_ID"] = "-100555"
        token, chat = self.mod._telegram_conf()
        self.assertEqual(chat, "-100555")
        self.assertEqual(token, "123:ABC")

    def test_dead_grant_sends_nothing_when_no_chat_is_known(self):
        (self.home / ".claude" / "channels" / "telegram" / ".env").write_text('TELEGRAM_BOT_TOKEN="123:ABC"\n')
        sent = []
        self.mod._send_telegram = lambda text: (sent.append(text), True)[1]
        self.mod.send_alert = self.mod.__dict__["send_alert"]  # use the real one
        for _ in range(self.mod.ALERT_AFTER + 2):
            self.mod.note_failure("dead_grant")
        self.assertEqual(sent, [], "an alert was sent although no chat is configured")

    def test_the_log_never_claims_an_alert_was_sent_when_it_was_not(self):
        """Log lines are read months later during an incident, by grep.

        "ALERT sent to owner ... ok=False" is how this file used to record NOT
        sending anything, and a grep for "ALERT sent" then reports a delivery that
        never happened. The log has to be readable as evidence.
        """
        lines = []
        self.mod.log = lambda m: lines.append(m)
        self.mod._send_telegram = lambda text: False   # Telegram refuses; no network here
        self.mod.CREDS_FILE.write_text(json.dumps({"client_id": "c", "client_secret": "s"}))
        self.mod.send_alert("dead_grant")
        self.assertFalse([m for m in lines if "ALERT sent" in m],
                         f"log claims a delivery that did not happen: {lines}")

    def test_an_unconfigured_chat_is_not_retried_every_tick(self):
        """Silence here is the design, not a failure to be re-attempted forever."""
        (self.home / ".claude" / "channels" / "telegram" / ".env").write_text('TELEGRAM_BOT_TOKEN="123:ABC"\n')
        lines = []
        self.mod.log = lambda m: lines.append(m)
        self.mod.CREDS_FILE.write_text(json.dumps({"client_id": "c", "client_secret": "s"}))
        for _ in range(self.mod.ALERT_AFTER + 3):
            self.mod.note_failure("dead_grant")
        self.assertTrue(self.state().get("alerted"),
                        "handled-by-probe must be recorded, or the log fills up forever")

    def test_spare_promotion_is_silent_without_a_chat(self):
        (self.home / ".claude" / "channels" / "telegram" / ".env").write_text('TELEGRAM_BOT_TOKEN="123:ABC"\n')
        sent = []
        self.mod._send_telegram = lambda text: (sent.append(text), True)[1]
        self.mod.CREDS_FILE.write_text(json.dumps({"client_id": "c", "client_secret": "s"}))
        self.mod.notify_spare_used()
        self.assertEqual(sent, [], "spare-promotion note sent without a chat")


class TestTelegramConf(RefresherTestCase):
    def test_reads_bot_token_and_alert_chat_from_channel_env(self):
        """The bot token comes off disk; an explicit WHOOP_ALERT_CHAT_ID beats the owner id."""
        import os
        for var in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_OWNER_ID", "WHOOP_ALERT_CHAT_ID"):
            os.environ.pop(var, None)
        env = self.home / ".claude" / "channels" / "telegram" / ".env"
        env.parent.mkdir(parents=True, exist_ok=True)
        env.write_text('# comment\nTELEGRAM_BOT_TOKEN="123:ABC"\n'
                       'TELEGRAM_OWNER_ID=111,222,333\nWHOOP_ALERT_CHAT_ID=-100999\n')
        token, chat = self.mod._telegram_conf()
        self.assertEqual(token, "123:ABC")
        self.assertEqual(chat, "-100999")


OK_BODY = json.dumps({"access_token": "at-new", "refresh_token": "rt-new", "expires_in": 3600})
DEAD_BODY = json.dumps({"error": "invalid_request", "error_description": "…malformed"})
CF_502 = "error code: 502\n"       # Cloudflare's plain-text origin error, verbatim
PAST = "2000-01-01T00:00:00+00:00"  # forces a refresh instead of "still valid"


class ChainTestCase(RefresherTestCase):
    """The real root cause, measured against WHOOP: a rotation that
    SUCCEEDED server-side whose response was lost in transit. WHOOP does not
    revoke on reuse, so retrying is safe — and the retry's answer tells us whether
    the rotation happened."""

    def setUp(self):
        super().setUp()
        self.mod.RETRY_BACKOFF = (0, 0)  # don't actually sleep in tests
        self.mod.CREDS_FILE.write_text(json.dumps({"client_id": "cid", "client_secret": "sec"}))
        self.mod._send_telegram = lambda text: True
        self.replies = []
        self.mod._post = lambda payload: self.replies.pop(0)

    def creds(self):
        return {"client_id": "cid", "client_secret": "sec"}

    def write_tokens(self, rt, path=None, expires_at=PAST):
        (path or self.mod.TOKENS_FILE).write_text(json.dumps(
            {"access_token": "at", "refresh_token": rt, "expires_at": expires_at}))


class TestTransportDoesNotDestroyRotations(RefresherTestCase):
    """The transport must never be the thing that loses a rotation.

    WHOOP's token endpoint answers in 7-18s during the origin instability its own
    community thread documents (several reports). A client that gives up
    at 20s and discards whatever arrived turns a slow-but-successful rotation into
    a permanent lockout — self-inflicted, indistinguishable from a real 502.
    """

    def _fake_curl(self, *, writes=None, raises=False, status="200"):
        """Stand in for curl: optionally write a body, optionally time out."""
        import subprocess

        def run(args, **kwargs):
            self.captured = args
            if writes is not None:
                Path(args[args.index("-o") + 1]).write_text(writes)
            if raises:
                raise subprocess.TimeoutExpired(cmd="curl", timeout=1)
            return type("R", (), {"stdout": status, "stderr": ""})()
        return run

    def test_curl_bounds_its_own_time_instead_of_being_killed(self):
        """--max-time lets curl finish and flush; SIGKILL from subprocess cannot."""
        self.mod.subprocess.run = self._fake_curl(writes='{"access_token":"a"}')
        self.mod._post({"grant_type": "refresh_token"})
        self.assertIn("--max-time", self.captured)
        self.assertIn("--connect-timeout", self.captured)

    def test_curl_gets_the_documented_slow_response_room(self):
        self.assertGreaterEqual(self.mod.MAX_TIME, 45,
                                "WHOOP is documented answering in 10-18s; 20s cuts real successes")

    def test_subprocess_timeout_is_only_a_backstop(self):
        """If subprocess fires first, curl is killed mid-write — it must fire LAST."""
        self.assertGreater(self.mod.REQUEST_TIMEOUT, self.mod.MAX_TIME)

    def test_a_body_that_arrived_before_the_timeout_is_not_thrown_away(self):
        """The rotation we already hold on disk must survive our own impatience."""
        self.mod.subprocess.run = self._fake_curl(
            writes='{"access_token":"new-at","refresh_token":"new-rt","expires_in":3600}',
            raises=True)
        status, body, ray = self.mod._post({"grant_type": "refresh_token"})
        self.assertIn("new-rt", body, "discarded a rotation curl had already written")

    def test_timeout_with_nothing_written_stays_ambiguous(self):
        self.mod.subprocess.run = self._fake_curl(writes=None, raises=True)
        status, body, ray = self.mod._post({"grant_type": "refresh_token"})
        self.assertEqual((status, body.strip()), (0, ""))

    def test_partial_body_is_not_mistaken_for_a_verdict(self):
        """Truncated JSON must read as ambiguous, never as an OAuth rejection."""
        self.mod.subprocess.run = self._fake_curl(
            writes='{"access_token":"new-at","refre', raises=True)
        verdict, data, meta = self.mod._attempt("rt", {"client_id": "c", "client_secret": "s"})
        self.assertEqual(verdict, "ambiguous")


class TestRetryOnAmbiguousAnswer(ChainTestCase):
    def test_ambiguous_then_success_is_a_clean_recovery(self):
        """Cloudflare failed before reaching the origin — the token was never spent."""
        self.replies = [(502, CF_502, "ray1"), (200, OK_BODY, "ray2")]
        outcome, data = self.mod.refresh_chain("rt0", self.creds())
        self.assertEqual(outcome, self.mod.OK)
        self.assertEqual(data["refresh_token"], "rt-new")
        self.assertFalse(self.mod.LOST_FILE.exists())

    def test_ambiguous_then_rejection_means_the_rotation_was_lost(self):
        """The decisive case: WHOOP rotated, we never got the new token."""
        self.replies = [(502, CF_502, "ray1"), (400, DEAD_BODY, "ray2")]
        outcome, _ = self.mod.refresh_chain("rt0", self.creds())
        self.assertEqual(outcome, self.mod.LOST_ROTATION)

    def test_lost_rotation_is_recorded_with_its_evidence(self):
        """So the agent reports the true moment instead of inventing one."""
        self.replies = [(502, CF_502, "ray-abc"), (400, DEAD_BODY, "ray2")]
        self.mod.refresh_chain("rt0", self.creds())
        rec = json.loads(self.mod.LOST_FILE.read_text())
        self.assertEqual(rec["cf_ray"], "ray-abc")
        self.assertEqual(rec["http_status"], 502)
        self.assertIn("lost_at", rec)

    def test_ambiguous_on_an_already_dead_token_is_not_a_new_loss(self):
        """A 502 landing 20 h into an outage and the same
        ambiguous->rejection shape wrongly announced a fresh loss, overwriting
        rotation_lost.json with a moment 20 h off."""
        self.replies = [(502, CF_502, "late-ray"), (400, DEAD_BODY, "r2")]
        outcome, _ = self.mod.refresh_chain("rt-stale", self.creds(), already_failing=True)
        self.assertEqual(outcome, self.mod.DEAD_GRANT)
        self.assertFalse(self.mod.LOST_FILE.exists())

    def test_a_genuine_loss_still_registers_when_nothing_was_failing(self):
        self.replies = [(502, CF_502, "r1"), (400, DEAD_BODY, "r2")]
        outcome, _ = self.mod.refresh_chain("rt0", self.creds(), already_failing=False)
        self.assertEqual(outcome, self.mod.LOST_ROTATION)

    def test_refresh_does_not_overwrite_an_earlier_loss_record(self):
        """The recorded moment must stay the FIRST one — that is the true one."""
        self.write_tokens("rt0")
        self.replies = [(502, CF_502, "first-ray"), (400, DEAD_BODY, "r2")]
        self.mod.refresh()                                  # genuine loss, recorded
        first = json.loads(self.mod.LOST_FILE.read_text())["cf_ray"]
        self.replies = [(502, CF_502, "later-ray"), (400, DEAD_BODY, "r4")]
        self.mod.refresh()                                  # 502 mid-outage
        self.assertEqual(json.loads(self.mod.LOST_FILE.read_text())["cf_ray"], first)

    def test_plain_rejection_is_not_a_lost_rotation(self):
        """No ambiguity happened, so the token was simply stale — different story."""
        self.replies = [(400, DEAD_BODY, "ray1")]
        outcome, _ = self.mod.refresh_chain("rt0", self.creds())
        self.assertEqual(outcome, self.mod.DEAD_GRANT)
        self.assertFalse(self.mod.LOST_FILE.exists())

    def test_persistent_ambiguity_stays_transient_and_never_alerts(self):
        """We never learned the token's fate — must not nag the client about it."""
        self.replies = [(502, CF_502, "r")] * 3
        outcome, _ = self.mod.refresh_chain("rt0", self.creds())
        self.assertEqual(outcome, self.mod.TRANSIENT)

    def test_timeout_is_ambiguous_not_a_dead_grant(self):
        self.replies = [(0, "", ""), (200, OK_BODY, "r")]
        outcome, _ = self.mod.refresh_chain("rt0", self.creds())
        self.assertEqual(outcome, self.mod.OK)

    def test_retries_are_bounded(self):
        self.replies = [(502, CF_502, "r")] * 10
        self.mod.refresh_chain("rt0", self.creds())
        self.assertEqual(len(self.replies), 10 - (len(self.mod.RETRY_BACKOFF) + 1))


class TestSparePromotion(ChainTestCase):
    """Grants for the same user+client coexist and are isolated (verified against
    WHOOP), which is what makes automatic recovery possible at all."""

    def test_promote_moves_the_spare_into_place(self):
        self.write_tokens("rt-dead")
        self.write_tokens("rt-spare", path=self.mod.SPARE_FILE)
        self.assertTrue(self.mod.promote_spare())
        self.assertEqual(self.mod.load_tokens()["refresh_token"], "rt-spare")
        self.assertFalse(self.mod.SPARE_FILE.exists(), "spare must not be left behind")

    def test_promote_without_a_spare_is_a_no_op(self):
        self.write_tokens("rt-dead")
        self.assertFalse(self.mod.promote_spare())
        self.assertEqual(self.mod.load_tokens()["refresh_token"], "rt-dead")

    def test_lost_rotation_recovers_on_the_spare_without_bothering_the_owner(self):
        self.write_tokens("rt0")
        self.write_tokens("rt-spare", path=self.mod.SPARE_FILE)
        self.replies = [(502, CF_502, "r1"),      # primary: ambiguous
                        (400, DEAD_BODY, "r2"),   # primary: rotation confirmed lost
                        (200, OK_BODY, "r3")]     # promoted spare: works
        self.assertTrue(self.mod.refresh())
        self.assertEqual(self.mod.load_tokens()["refresh_token"], "rt-new")
        self.assertEqual(self.sent, [], "owner must not get an outage alert")
        self.assertFalse(self.mod.STATE_FILE.exists())

    def test_without_a_spare_the_owner_is_alerted_as_before(self):
        self.write_tokens("rt0")
        self.replies = [(502, CF_502, "r1"), (400, DEAD_BODY, "r2")]
        self.assertFalse(self.mod.refresh())
        self.assertEqual(self.state()["last_state"], "dead_grant")

    def test_a_dead_spare_does_not_hide_a_real_outage(self):
        self.write_tokens("rt0")
        self.write_tokens("rt-spare", path=self.mod.SPARE_FILE)
        self.replies = [(400, DEAD_BODY, "r1"),   # primary rejected
                        (400, DEAD_BODY, "r2")]   # spare rejected too
        self.assertFalse(self.mod.refresh())
        self.assertEqual(self.state()["last_state"], "dead_grant")

    def test_successful_refresh_leaves_the_spare_untouched(self):
        self.write_tokens("rt0")
        self.write_tokens("rt-spare", path=self.mod.SPARE_FILE)
        self.mod.SPARE_KEEPALIVE_HOURS = 0  # keep-alive off for this test
        self.replies = [(200, OK_BODY, "r")]
        self.assertTrue(self.mod.refresh())
        self.assertEqual(self.mod.load_tokens(self.mod.SPARE_FILE)["refresh_token"], "rt-spare")


class TestAuthModuleSpareAgreement(ChainTestCase):
    """Both modules must agree on where the standby grant lives."""

    def test_spare_path_matches(self):
        import whoop_auth
        self.assertEqual(self.mod.SPARE_FILE.name, whoop_auth.SPARE_FILE.name)

    def test_auth_stores_spare_without_clearing_the_outage_state(self):
        import whoop_auth
        whoop_auth.CONF_DIR = self.mod.CONF_DIR
        whoop_auth.TOKENS_FILE = self.mod.TOKENS_FILE
        whoop_auth.SPARE_FILE = self.mod.SPARE_FILE
        self.mod.note_failure("dead_grant")
        whoop_auth.save_tokens({"access_token": "a", "refresh_token": "r", "expires_in": 3600},
                               path=whoop_auth.SPARE_FILE)
        self.assertTrue(self.mod.STATE_FILE.exists(),
                        "arming a spare is not the same as fixing the outage")
        self.assertEqual(self.mod.load_tokens(self.mod.SPARE_FILE)["refresh_token"], "r")


class TestRotateOnlyWhenNeeded(ChainTestCase):
    """Every rotation is a chance to lose the grant, so only rotate for a reason.

    Rotation is not idempotent and WHOOP has no grace period: when a 502 eats the
    response the new token is lost and access is gone. Measured in practice, about 2.5% of
    rotations end that way. At the old cadence — a timer refreshing hourly to keep
    the token permanently warm — that is a dead grant every ~1.7 days, which is
    exactly what we were seeing: 24 rotations a day to serve 2 briefings.

    So the timer stops refreshing a token nobody asked for. Data fetches refresh on
    demand, and the timer only steps in when the chain has gone unused long enough
    that keeping it warm is worth one rotation.
    """

    def now_iso(self, hours_ahead):
        from datetime import datetime, timezone, timedelta
        return (datetime.now(timezone.utc) + timedelta(hours=hours_ahead)).isoformat()

    def test_valid_token_is_left_alone(self):
        self.write_tokens("rt0", expires_at=self.now_iso(+1))
        self.replies = []  # any network call would raise IndexError
        self.assertTrue(self.mod.refresh())

    def test_timer_does_not_rotate_an_expired_token_that_was_just_used(self):
        """The old behaviour, and the whole cost: 22 pointless rotations a day."""
        self.write_tokens("rt0", expires_at=self.now_iso(-0.2))  # issued ~1h ago
        self.replies = []
        self.assertTrue(self.mod.refresh(), "timer refreshed a token nobody needed")

    def test_timer_keeps_the_chain_warm_once_it_goes_stale(self):
        """Unused for long enough that we would rather spend one rotation than
        discover a broken chain at briefing time."""
        self.write_tokens("rt0", expires_at=self.now_iso(-(self.mod.KEEPALIVE_AFTER_H + 2)))
        self.replies = [(200, OK_BODY, "r")]
        self.assertTrue(self.mod.refresh())
        self.assertEqual(self.replies, [], "expected exactly one keepalive rotation")

    def test_on_demand_always_refreshes_an_expired_token(self):
        """A caller that needs data now cannot be told to wait for the timer."""
        self.write_tokens("rt0", expires_at=self.now_iso(-0.1))
        self.replies = [(200, OK_BODY, "r")]
        self.assertTrue(self.mod.refresh(on_demand=True))
        self.assertEqual(self.replies, [])

    def test_on_demand_still_skips_a_token_that_is_still_good(self):
        self.write_tokens("rt0", expires_at=self.now_iso(+1))
        self.replies = []
        self.assertTrue(self.mod.refresh(on_demand=True))

    def test_on_demand_keeps_the_spare_recovery(self):
        """On-demand must not be a second, weaker refresh path — that was the bug
        in whoop_client, which had no retry and no spare at all."""
        self.write_tokens("rt0", expires_at=self.now_iso(-0.1))
        self.write_tokens("rt-spare", path=self.mod.SPARE_FILE)
        self.replies = [(502, CF_502, "r1"),      # primary: ambiguous
                        (400, DEAD_BODY, "r2"),   # retry: rotation was lost
                        (200, OK_BODY, "r3")]     # promoted spare works
        self.assertTrue(self.mod.refresh(on_demand=True))
        self.assertFalse(self.mod.SPARE_FILE.exists(), "spare should have been promoted")


class TestClientUsesTheHardenedPath(unittest.TestCase):
    """whoop_client must not refresh on its own.

    Its inline `_refresh` posted with no timeout, no retry, no spare promotion, and
    `json.loads` straight onto the response — so a Cloudflare 502 raised ValueError
    and, worse, burned the rotation with none of the recovery the timer path has.
    Harmless while the timer did nearly all refreshing; fatal once refreshes happen
    on demand, which is the point of this change.
    """

    def test_client_delegates_instead_of_posting_its_own_grant(self):
        import inspect
        import whoop_client
        src = inspect.getsource(whoop_client.WhoopClient._refresh)
        self.assertNotIn("grant_type", src,
                         "client is still building its own refresh grant")
        self.assertIn("refresh", src)

    def test_client_can_locate_the_refresher(self):
        import whoop_client
        self.assertTrue(callable(whoop_client._hardened_refresh))


if __name__ == "__main__":
    unittest.main()
