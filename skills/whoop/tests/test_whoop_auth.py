#!/usr/bin/env python3
"""Tests for the WHOOP auth-state classifier.

The classifier exists because of a real failure mode:
WHOOP answers a DEAD refresh_token with `invalid_request` — byte-identical to the
answer for a syntactically broken request. Proven by control experiment:

    stored refresh_token   -> 400 invalid_request
    "GARBAGE-never-existed"-> 400 invalid_request   (same)
    missing refresh_token  -> 400 invalid_request   (same)
    wrong client_secret    -> 401 invalid_client    (different)

So `invalid_request` from OUR fixed-shape request means "grant is gone, re-run
OAuth", NOT "create a new WHOOP app". Getting that wrong is what made the agent
tell the owner to rebuild an app that was alive the whole time.
"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from whoop_auth import (  # noqa: E402
    SCOPES,
    STATE_BAD_CLIENT,
    STATE_DEAD_GRANT,
    STATE_TRANSIENT,
    classify_token_error,
    explain_callback_error,
    remedy_for,
)


class TestClassifyTokenError(unittest.TestCase):
    def test_dead_refresh_token_is_dead_grant(self):
        """The exact payload WHOOP returns for a dead grant."""
        self.assertEqual(
            classify_token_error({
                "error": "invalid_request",
                "error_description": "The request is missing a required parameter, "
                                     "includes an invalid parameter value, includes a "
                                     "parameter more than once, or is otherwise malformed",
                "status_code": 400,
            }),
            STATE_DEAD_GRANT,
        )

    def test_invalid_grant_is_dead_grant(self):
        self.assertEqual(
            classify_token_error({"error": "invalid_grant"}), STATE_DEAD_GRANT
        )

    def test_bad_credentials_is_bad_client(self):
        """Wrong secret / deleted app — the ONLY case where creds are suspect."""
        self.assertEqual(
            classify_token_error({
                "error": "invalid_client",
                "error_description": "Client authentication failed",
            }),
            STATE_BAD_CLIENT,
        )

    def test_server_error_is_transient(self):
        self.assertEqual(
            classify_token_error({"error": "server_error"}), STATE_TRANSIENT
        )

    def test_empty_response_is_transient(self):
        """curl returned nothing (network blip) — never burn a re-auth on this."""
        self.assertEqual(classify_token_error(None), STATE_TRANSIENT)
        self.assertEqual(classify_token_error({}), STATE_TRANSIENT)

    def test_unknown_error_is_transient_not_dead(self):
        """Default to the non-destructive reading: don't nag the client on noise."""
        self.assertEqual(
            classify_token_error({"error": "teapot"}), STATE_TRANSIENT
        )


class TestExplainCallbackError(unittest.TestCase):
    """A real-shaped callback. WHOOP said the client may not
    request scope "offl$ne" — one corrupted character in a link that got mangled
    on its way through a terminal. The agent read the hint literally and told the
    owner to add the `offline` scope to an app that already had it. Proven wrong by
    probe: `offline` alone and the full 7-scope set both pass for this client_id.
    """

    CORRUPT = ("http://localhost:8765/callback?error=invalid_scope"
               "&error_description=The+requested+scope+is+invalid%2C+unknown%2C+or+malformed"
               "&error_hint=The+OAuth+2.0+Client+is+not+allowed+to+request+scope+%22offl%24ne%22."
               "&state=")

    def test_corrupted_scope_is_reported_as_a_mangled_link(self):
        msg = explain_callback_error(self.CORRUPT)
        self.assertIn("offl$ne", msg, "must quote what WHOOP actually received")
        self.assertIn("побив", msg.lower() + msg)

    def test_corrupted_scope_never_blames_the_app(self):
        msg = explain_callback_error(self.CORRUPT).lower()
        for forbidden in ("developer.whoop.com", "додай", "увімкни scope", "налаштуванн"):
            self.assertNotIn(forbidden, msg, f"blamed the app via {forbidden!r}")

    def test_unknown_scope_that_we_never_sent_is_still_a_mangled_link(self):
        cb = ("http://localhost:8765/callback?error=invalid_scope&error_hint="
              "The+OAuth+2.0+Client+is+not+allowed+to+request+scope+%22read%3Aslee%22.")
        self.assertIn("read:slee", explain_callback_error(cb))

    def test_scope_we_genuinely_did_not_request_is_flagged_differently(self):
        """If WHOOP names a scope that IS in our list, the app really lacks it."""
        cb = ("http://localhost:8765/callback?error=invalid_scope&error_hint="
              "The+OAuth+2.0+Client+is+not+allowed+to+request+scope+%22read%3Aprofile%22.")
        self.assertIn("read:profile", SCOPES)
        msg = explain_callback_error(cb)
        self.assertIn("developer.whoop.com", msg)

    def test_access_denied_is_the_user_declining(self):
        cb = "http://localhost:8765/callback?error=access_denied"
        self.assertIn("відхилив", explain_callback_error(cb).lower())

    def test_successful_callback_returns_none(self):
        self.assertIsNone(explain_callback_error(
            "http://localhost:8765/callback?code=abc123&state=deadbeefdeadbeef"))


class TestAuthTransportBudget(unittest.TestCase):
    """`refresh` here rotates the same single-use token the timer does, so it
    carries the identical lockout risk: cutting a slow-but-successful rotation
    loses the new token permanently. WHOOP is documented answering in 7-18s
    during origin instability, so a 30s ceiling with no --max-time is not enough
    room, and killing curl mid-write discards what did arrive."""

    def test_curl_bounds_its_own_request_time(self):
        import inspect
        import whoop_auth
        src = inspect.getsource(whoop_auth._curl_post)
        self.assertIn("--max-time", src)
        self.assertIn("--connect-timeout", src)

    def test_transport_budget_matches_the_refresher(self):
        import whoop_auth
        self.assertGreaterEqual(whoop_auth.MAX_TIME, 45)
        self.assertGreater(whoop_auth.REQUEST_TIMEOUT, whoop_auth.MAX_TIME)


class TestRemedy(unittest.TestCase):
    def test_dead_grant_says_reauth_not_new_app(self):
        text = remedy_for(STATE_DEAD_GRANT).lower()
        self.assertIn("login-url", text)
        self.assertNotIn("developer.whoop.com", text)

    def test_bad_client_is_the_only_one_pointing_at_the_portal(self):
        self.assertIn("developer.whoop.com", remedy_for(STATE_BAD_CLIENT))

    def test_transient_says_wait(self):
        self.assertIn("retry", remedy_for(STATE_TRANSIENT).lower())


if __name__ == "__main__":
    unittest.main()
