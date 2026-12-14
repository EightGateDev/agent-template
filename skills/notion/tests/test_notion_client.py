#!/usr/bin/env python3
"""Tests for the Notion client.

Two things here are worth more than the rest of the file:

1. `extract_id` — the client pastes a URL, never a UUID, and a Notion database URL
   carries TWO ids (`…/<database-id>?v=<view-id>`). Taking the wrong one gives a
   404 that reads exactly like a permission problem.

2. `probe` — Notion answers "this page exists but is not shared with your
   connection" with the same 404 `object_not_found` it uses for a page that does
   not exist. Notion's own docs call the unshared case out as the usual cause, so
   the skill must branch on a classified STATE, never on the raw message.
"""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from notion_client import (  # noqa: E402
    NotionError,
    _paragraphs,
    extract_id,
    probe,
)


class TestExtractId(unittest.TestCase):
    PLAIN = "1f2e3d4c5b6a7988990a1b2c3d4e5f60"
    DASHED = "1f2e3d4c-5b6a-7988-990a-1b2c3d4e5f60"

    def test_bare_uuid_unchanged(self):
        self.assertEqual(extract_id(self.DASHED), self.DASHED)

    def test_undashed_uuid_gets_dashes(self):
        self.assertEqual(extract_id(self.PLAIN), self.DASHED)

    def test_page_url_with_slugified_title(self):
        url = f"https://www.notion.so/My-Project-Notes-{self.PLAIN}"
        self.assertEqual(extract_id(url), self.DASHED)

    def test_workspace_prefixed_url(self):
        url = f"https://www.notion.so/myspace/Roadmap-{self.PLAIN}"
        self.assertEqual(extract_id(url), self.DASHED)

    def test_database_url_view_id_is_ignored(self):
        """The `?v=` view id must NOT win — that is the wrong object entirely."""
        view = "aaaaaaaabbbbccccddddeeeeeeeeeeee"
        url = f"https://www.notion.so/Tasks-{self.PLAIN}?v={view}"
        self.assertEqual(extract_id(url), self.DASHED)

    def test_query_params_after_id(self):
        url = f"https://www.notion.so/Tasks-{self.PLAIN}?pvs=4&source=copy_link"
        self.assertEqual(extract_id(url), self.DASHED)

    def test_no_id_raises(self):
        with self.assertRaises(ValueError):
            extract_id("https://www.notion.so/")

    def test_empty_raises(self):
        with self.assertRaises(ValueError):
            extract_id("")


class TestParagraphs(unittest.TestCase):
    def test_splits_on_newlines(self):
        blocks = _paragraphs("one\ntwo\nthree")
        self.assertEqual(len(blocks), 3)
        self.assertEqual(
            blocks[0]["paragraph"]["rich_text"][0]["text"]["content"], "one")

    def test_long_line_split_at_2000_chars(self):
        """Notion rejects rich_text over 2000 chars — split before it does."""
        blocks = _paragraphs("x" * 4500)
        self.assertEqual(len(blocks), 3)
        for b in blocks:
            self.assertLessEqual(
                len(b["paragraph"]["rich_text"][0]["text"]["content"]), 2000)

    def test_caps_at_100_blocks(self):
        """A block array is capped at 100 elements per request."""
        self.assertEqual(len(_paragraphs("\n".join(str(i) for i in range(250)))), 100)

    def test_empty_text_yields_one_empty_block(self):
        blocks = _paragraphs("")
        self.assertEqual(len(blocks), 1)
        self.assertEqual(
            blocks[0]["paragraph"]["rich_text"][0]["text"]["content"], "")


class TestProbe(unittest.TestCase):
    def test_no_token(self):
        with mock.patch("notion_client.load_token", return_value=""):
            state, _ = probe()
        self.assertEqual(state, "no_token")

    def test_401_is_bad_token_not_transient(self):
        with mock.patch("notion_client.load_token", return_value="ntn_x"), \
             mock.patch("notion_client.NotionClient.me",
                        side_effect=NotionError(401, "unauthorized", "API token is invalid.")):
            state, _ = probe()
        self.assertEqual(state, "bad_token")

    def test_429_is_transient(self):
        """Rate limit is not a client-facing problem — never tell them anything."""
        with mock.patch("notion_client.load_token", return_value="ntn_x"), \
             mock.patch("notion_client.NotionClient.me",
                        side_effect=NotionError(429, "rate_limited", "slow down")):
            state, _ = probe()
        self.assertEqual(state, "transient")

    def test_network_failure_is_transient(self):
        with mock.patch("notion_client.load_token", return_value="ntn_x"), \
             mock.patch("notion_client.NotionClient.me",
                        side_effect=NotionError(0, "network", "timed out")):
            state, _ = probe()
        self.assertEqual(state, "transient")

    def test_valid_token_but_nothing_shared_is_no_access(self):
        """The single most common Notion setup failure — and it is NOT a bad token."""
        with mock.patch("notion_client.load_token", return_value="ntn_x"), \
             mock.patch("notion_client.NotionClient.me", return_value={"name": "My Assistant"}), \
             mock.patch("notion_client.NotionClient.search", return_value=[]):
            state, why = probe()
        self.assertEqual(state, "no_access")
        self.assertIn("share", why.lower())

    def test_ok(self):
        with mock.patch("notion_client.load_token", return_value="ntn_x"), \
             mock.patch("notion_client.NotionClient.me", return_value={"name": "My Assistant"}), \
             mock.patch("notion_client.NotionClient.search",
                        return_value=[{"id": "1", "object": "page"}]):
            state, why = probe()
        self.assertEqual(state, "ok")
        self.assertIn("My Assistant", why)


class TestRequestShape(unittest.TestCase):
    """The version header is not optional — Notion changes response shape by date."""

    def _capture(self, fn):
        seen = {}

        class FakeResp:
            def read(self_inner):
                return json.dumps({"results": []}).encode()

            def __enter__(self_inner):
                return self_inner

            def __exit__(self_inner, *a):
                return False

        def fake_urlopen(req, timeout=None):
            seen["url"] = req.full_url
            seen["method"] = req.get_method()
            seen["headers"] = {k.lower(): v for k, v in req.headers.items()}
            seen["body"] = json.loads(req.data.decode()) if req.data else None
            return FakeResp()

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            fn()
        return seen

    def test_search_sends_version_and_auth(self):
        from notion_client import NotionClient
        c = NotionClient(token="ntn_secret")
        seen = self._capture(lambda: c.search("roadmap"))
        self.assertEqual(seen["headers"]["notion-version"], "2026-03-11")
        self.assertEqual(seen["headers"]["authorization"], "Bearer ntn_secret")
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(seen["body"]["query"], "roadmap")

    def test_query_hits_data_sources_endpoint(self):
        """2026-03-11 queries a data_source, not the legacy /databases/{id}/query."""
        from notion_client import NotionClient
        c = NotionClient(token="ntn_secret")
        seen = self._capture(lambda: c.query("ds-1", limit=5))
        self.assertIn("/data_sources/ds-1/query", seen["url"])
        self.assertEqual(seen["body"]["page_size"], 5)

    def test_page_size_clamped_to_100(self):
        from notion_client import NotionClient
        c = NotionClient(token="ntn_secret")
        seen = self._capture(lambda: c.query("ds-1", limit=5000))
        self.assertEqual(seen["body"]["page_size"], 100)

    def test_missing_token_raises_before_any_network_call(self):
        from notion_client import NotionClient
        with mock.patch("notion_client.load_token", return_value=""):
            with self.assertRaises(NotionError) as ctx:
                NotionClient()
        self.assertEqual(ctx.exception.code, "no_token")


if __name__ == "__main__":
    unittest.main()
