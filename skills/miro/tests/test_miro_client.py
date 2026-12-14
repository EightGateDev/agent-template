#!/usr/bin/env python3
"""Tests for the Miro client.

What matters most here:

1. `board_id` — the client pastes a link (`…/app/board/uXjVK…=/?share_link_id=…`), never
   a bare id, and the id ends in `=` which must survive the trip into a URL path.
2. `probe` — the agent branches on STATE=. A 400 from /v1/oauth-token is a dead token, not
   a hiccup; a token without boards:write is NOT a bad token (no_scope).
3. `save-token` — the secret never reaches stdout, and a dead token is never stored.
4. `layout` — the whole spec is validated before the first API call, frames never
   overlap, and stickies stay inside their frame as its children.
"""
import email.message
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import miro_client  # noqa: E402
from miro_client import (  # noqa: E402
    FRAME_GAP,
    STICKY_H,
    STICKY_W,
    LayoutError,
    MiroClient,
    MiroError,
    board_id,
    due_to_iso,
    main,
    plain,
    plan_layout,
    probe,
    run_layout,
    save_token_from_stdin,
    to_html,
    validate_spec,
)

TOKEN = "tok-SECRET-1234567890"
CTX_OK = {"type": "oAuthToken", "scopes": ["boards:read", "boards:write"],
          "team": {"type": "team", "name": "Main Team", "id": "345"},
          "user": {"type": "user", "name": "Alice", "id": "777"}}


def http_error(status, payload=None, headers=None):
    msg = email.message.Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    body = json.dumps(payload if payload is not None else {"message": "nope"}).encode()
    return urllib.error.HTTPError("https://api.miro.com/x", status, "err", msg, io.BytesIO(body))


class FakeResp:
    status = 200

    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return b"" if self.payload is None else json.dumps(self.payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FakeHTTP:
    """Stands in for urllib.request.urlopen: records requests, answers from a queue.
    An exception in the queue is raised; None answers with an empty body (204)."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def __call__(self, req, timeout=None):
        self.calls.append({
            "method": req.get_method(),
            "url": req.full_url,
            "headers": {k.lower(): v for k, v in req.headers.items()},
            "body": json.loads(req.data.decode()) if req.data else None,
        })
        answer = self.answers.pop(0) if self.answers else {}
        if isinstance(answer, BaseException):
            raise answer
        return FakeResp(answer)


def http(*answers):
    return mock.patch("urllib.request.urlopen", FakeHTTP(*answers))


def no_sleep():
    return mock.patch("miro_client.time.sleep")


class TestBoardId(unittest.TestCase):
    BID = "uXjVKabc123="

    def test_bare_id(self):
        self.assertEqual(board_id(self.BID), self.BID)

    def test_share_link(self):
        url = f"https://miro.com/app/board/{self.BID}/?share_link_id=873455012345"
        self.assertEqual(board_id(url), self.BID)

    def test_percent_encoded_equals(self):
        self.assertEqual(board_id("https://miro.com/app/board/uXjVKabc123%3D/"), self.BID)

    def test_live_embed_link(self):
        url = f"https://miro.com/app/live-embed/{self.BID}/?moveToViewport=-1,-1,2,2"
        self.assertEqual(board_id(url), self.BID)

    def test_link_without_scheme(self):
        self.assertEqual(board_id(f"miro.com/app/board/{self.BID}"), self.BID)

    def test_dashboard_link_is_not_a_board(self):
        with self.assertRaises(ValueError):
            board_id("https://miro.com/app/dashboard/")

    def test_empty_and_spaces_raise(self):
        for bad in ("", "   ", "uXjV abc="):
            with self.assertRaises(ValueError):
                board_id(bad)

    def test_id_is_quoted_in_the_path(self):
        """`=` must not leak raw into the path — quote(…, safe='')."""
        with http({"id": self.BID, "name": "B"}) as fake:
            MiroClient(token=TOKEN).board(self.BID)
        self.assertEqual(fake.calls[0]["url"], "https://api.miro.com/v2/boards/uXjVKabc123%3D")


class TestText(unittest.TestCase):
    def test_to_html_escapes_and_breaks_lines(self):
        self.assertEqual(to_html("a < b & c\nnext"), "a &lt; b &amp; c<br>next")

    def test_quotes_stay_readable(self):
        self.assertEqual(to_html('say "hi"'), 'say "hi"')

    def test_plain_reverses_miro_html(self):
        self.assertEqual(plain("<p>a &lt; b</p><p>c</p>"), "a < b\nc")
        self.assertEqual(plain(to_html("x & y\nz")), "x & y\nz")


class TestProbe(unittest.TestCase):
    def _probe(self, *answers):
        with http(*answers), no_sleep():
            return probe(TOKEN)

    def test_no_token(self):
        with mock.patch("miro_client.load_token", return_value=""):
            state, _, _ = probe()
        self.assertEqual(state, "no_token")

    def test_400_is_bad_token(self):
        """/v1/oauth-token answers 400 for a dead token — that is not a hiccup."""
        state, why, _ = self._probe(http_error(400, {"message": "Invalid token"}))
        self.assertEqual(state, "bad_token")
        self.assertIn("Expire user authorization token", why)

    def test_401_is_bad_token(self):
        self.assertEqual(self._probe(http_error(401))[0], "bad_token")

    def test_429_after_retry_is_transient(self):
        self.assertEqual(self._probe(http_error(429), http_error(429))[0], "transient")

    def test_5xx_is_transient(self):
        self.assertEqual(self._probe(http_error(503))[0], "transient")

    def test_network_is_transient(self):
        self.assertEqual(self._probe(urllib.error.URLError("timed out"))[0], "transient")

    def test_other_status_is_error(self):
        self.assertEqual(self._probe(http_error(404))[0], "error")

    def test_missing_write_scope_is_no_scope_not_bad_token(self):
        ctx = dict(CTX_OK, scopes=["boards:read"])
        state, why, info = self._probe(ctx)
        self.assertEqual(state, "no_scope")
        self.assertIn("boards:write", why)
        self.assertEqual(info["team"]["name"], "Main Team")

    def test_ok_names_the_team(self):
        """The agent confirms the team with the client — it must not be the Developer team."""
        state, why, _ = self._probe(CTX_OK)
        self.assertEqual(state, "ok")
        self.assertIn("Main Team", why)


class TestSaveToken(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.creds = Path(self.tmp.name) / "miro" / "credentials.json"
        patches = [mock.patch.object(miro_client, "CREDS_FILE", self.creds),
                   mock.patch.dict(os.environ, {}, clear=False)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop("MIRO_TOKEN", None)
        self.addCleanup(self.tmp.cleanup)

    def _save(self, stdin_text, *answers):
        out, err = io.StringIO(), io.StringIO()
        with http(*answers) as fake, no_sleep(), redirect_stdout(out), redirect_stderr(err):
            rc = save_token_from_stdin(io.StringIO(stdin_text))
        return rc, out.getvalue(), err.getvalue(), fake

    def test_valid_token_is_saved_and_never_printed(self):
        rc, out, err, fake = self._save(TOKEN + "\n", CTX_OK)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(self.creds.read_text()), {"token": TOKEN})
        self.assertNotIn(TOKEN, out + err)
        self.assertIn("STATE=ok", out)
        self.assertIn(miro_client.token_fingerprint(TOKEN), out)
        self.assertEqual(fake.calls[0]["url"], "https://api.miro.com/v1/oauth-token")
        self.assertEqual(fake.calls[0]["headers"]["authorization"], f"Bearer {TOKEN}")

    def test_file_and_dir_modes(self):
        chmods = []
        real_chmod = os.chmod

        def spy(path, mode, *a, **kw):
            chmods.append((Path(path).name, mode))
            return real_chmod(path, mode, *a, **kw)

        with mock.patch("miro_client.os.chmod", spy):
            self._save(TOKEN, CTX_OK)
        self.assertIn(("miro", 0o700), chmods)
        self.assertIn(("credentials.json.tmp", 0o600), chmods)
        if os.name == "posix":
            self.assertEqual(self.creds.stat().st_mode & 0o777, 0o600)
            self.assertEqual(self.creds.parent.stat().st_mode & 0o777, 0o700)

    def test_dead_token_is_not_saved(self):
        rc, out, err, _ = self._save(TOKEN, http_error(400, {"message": "Invalid token"}))
        self.assertEqual(rc, 1)
        self.assertFalse(self.creds.exists())
        self.assertIn("STATE=bad_token", out)
        self.assertIn("NOT saved", out)
        self.assertNotIn(TOKEN, out + err)

    def test_token_echoed_by_an_error_is_scrubbed(self):
        rc, out, err, _ = self._save(TOKEN, http_error(404, {"message": f"no such token {TOKEN}"}))
        self.assertEqual(rc, 1)
        self.assertFalse(self.creds.exists())
        self.assertNotIn(TOKEN, out + err)

    def test_token_without_write_scope_is_kept_but_not_ok(self):
        rc, out, _, _ = self._save(TOKEN, dict(CTX_OK, scopes=["boards:read"]))
        self.assertEqual(rc, 1)
        self.assertTrue(self.creds.exists())
        self.assertIn("STATE=no_scope", out)

    def test_terminal_stdin_is_refused(self):
        tty = io.StringIO(TOKEN)
        tty.isatty = lambda: True
        err = io.StringIO()
        with http() as fake, redirect_stderr(err):
            rc = save_token_from_stdin(tty)
        self.assertEqual(rc, 2)
        self.assertEqual(fake.calls, [])
        self.assertFalse(self.creds.exists())

    def test_empty_or_two_words_refused_without_a_call(self):
        for text in ("", "   \n", "two words"):
            rc, _, _, fake = self._save(text)
            self.assertEqual(rc, 2)
            self.assertEqual(fake.calls, [])


class TestPayloads(unittest.TestCase):
    BID = "uXjVKabc123="

    def setUp(self):
        self.c = MiroClient(token=TOKEN)

    def _one(self, fn, answer=None):
        with http({"id": "999", "type": "x"} if answer is None else answer) as fake:
            fn()
        self.assertEqual(len(fake.calls), 1)
        return fake.calls[0]

    def test_create_board(self):
        call = self._one(lambda: self.c.create_board("Робоча область", "для Олі"))
        self.assertEqual(call["method"], "POST")
        self.assertEqual(call["url"], "https://api.miro.com/v2/boards")
        self.assertEqual(call["body"], {"name": "Робоча область", "description": "для Олі"})
        self.assertEqual(call["headers"]["content-type"], "application/json")
        self.assertEqual(call["headers"]["authorization"], f"Bearer {TOKEN}")

    def test_board_limits_checked_before_any_call(self):
        with http() as fake:
            with self.assertRaises(ValueError):
                self.c.create_board("x" * 61)
            with self.assertRaises(ValueError):
                self.c.create_board("ok", "d" * 301)
            with self.assertRaises(ValueError):
                self.c.create_board("   ")
        self.assertEqual(fake.calls, [])

    def test_frame(self):
        call = self._one(lambda: self.c.create_frame(self.BID, "Цілі", 10, 20, 800, 600, "#fff9b1"))
        self.assertTrue(call["url"].endswith("/v2/boards/uXjVKabc123%3D/frames"))
        self.assertEqual(call["body"]["data"], {"title": "Цілі", "format": "custom", "type": "freeform"})
        self.assertEqual(call["body"]["geometry"], {"width": 800, "height": 600})
        self.assertEqual(call["body"]["position"], {"x": 10, "y": 20})
        self.assertEqual(call["body"]["style"], {"fillColor": "#fff9b1"})

    def test_frame_bad_colour(self):
        with self.assertRaises(ValueError):
            self.c.create_frame(self.BID, "T", color="yellow")

    def test_sticky_in_frame_escaped_width_only(self):
        call = self._one(lambda: self.c.create_sticky(
            self.BID, "a <b>\nc", 160, 190, w=200, color="Light_Green", frame="3458764"))
        self.assertTrue(call["url"].endswith("/sticky_notes"))
        body = call["body"]
        self.assertEqual(body["data"], {"content": "a &lt;b&gt;<br>c", "shape": "square"})
        self.assertEqual(body["geometry"], {"width": 200})  # never width AND height
        self.assertEqual(body["style"], {"fillColor": "light_green"})
        self.assertEqual(body["parent"], {"id": "3458764"})
        self.assertEqual(body["position"], {"x": 160, "y": 190})

    def test_sticky_bad_colour_no_call(self):
        with http() as fake:
            with self.assertRaises(ValueError):
                self.c.create_sticky(self.BID, "x", color="purple")
        self.assertEqual(fake.calls, [])

    def test_card_due_date_is_midday_utc(self):
        call = self._one(lambda: self.c.create_card(self.BID, "Здати звіт", "до обіду", "2026-10-09"))
        self.assertEqual(call["body"]["data"],
                         {"title": "Здати звіт", "description": "до обіду",
                          "dueDate": "2026-10-09T12:00:00Z"})

    def test_due_date_forms(self):
        self.assertEqual(due_to_iso("2026-10-09T18:30:00+03:00"), "2026-10-09T15:30:00Z")
        self.assertEqual(due_to_iso("2026-10-09T15:30:00Z"), "2026-10-09T15:30:00Z")
        for bad in ("09.10.2026", "2026-02-30", "2026-10-09T18:30:00", "завтра"):
            with self.assertRaises(ValueError):
                due_to_iso(bad)

    def test_connect(self):
        call = self._one(lambda: self.c.connect(self.BID, "111", "222", "веде до", "elbowed"))
        self.assertTrue(call["url"].endswith("/connectors"))
        self.assertEqual(call["body"], {"startItem": {"id": "111"}, "endItem": {"id": "222"},
                                        "shape": "elbowed", "captions": [{"content": "веде до"}]})

    def test_connect_limits(self):
        with self.assertRaises(ValueError):
            self.c.connect(self.BID, "1", "2", "x" * 201)
        with self.assertRaises(ValueError):
            self.c.connect(self.BID, "1", "2", style="zigzag")
        with self.assertRaises(ValueError):
            self.c.connect(self.BID, "1 OR 1", "2")

    def test_move_and_delete(self):
        call = self._one(lambda: self.c.move(self.BID, "555", -40, 75.5, frame="777"))
        self.assertEqual(call["method"], "PATCH")
        self.assertTrue(call["url"].endswith("/items/555"))
        self.assertEqual(call["body"], {"position": {"x": -40, "y": 75.5}, "parent": {"id": "777"}})
        with http(None) as fake:  # 204, empty body
            self.assertEqual(self.c.delete(self.BID, "555"), {})
        self.assertEqual(fake.calls[0]["method"], "DELETE")
        self.assertNotIn("content-type", fake.calls[0]["headers"])

    def test_share(self):
        call = self._one(lambda: self.c.share(self.BID, ["you@example.com"], "commenter"),
                         {"successful": ["you@example.com"], "failed": []})
        self.assertEqual(call["body"], {"emails": ["you@example.com"], "role": "commenter"})
        with self.assertRaises(ValueError):
            self.c.share(self.BID, ["not-an-email"])
        with self.assertRaises(ValueError):
            self.c.share(self.BID, ["a@b.co"], "owner")


class TestRetry(unittest.TestCase):
    def test_429_retried_once_honouring_retry_after(self):
        with http(http_error(429, headers={"Retry-After": "3"}), {"data": []}) as fake, \
                no_sleep() as sleep:
            self.assertEqual(MiroClient(token=TOKEN).boards(), [])
        sleep.assert_called_once_with(3.0)
        self.assertEqual(len(fake.calls), 2)

    def test_retry_after_is_capped(self):
        with http(http_error(429, headers={"Retry-After": "120"}), {"data": []}), no_sleep() as sleep:
            MiroClient(token=TOKEN).boards()
        sleep.assert_called_once_with(10.0)

    def test_second_429_raises(self):
        with http(http_error(429), http_error(429)), no_sleep() as sleep:
            with self.assertRaises(MiroError) as ctx:
                MiroClient(token=TOKEN).boards()
        self.assertEqual(ctx.exception.status, 429)
        sleep.assert_called_once_with(2.0)  # no Retry-After header → 2 s default

    def test_error_body_parsed(self):
        with http(http_error(400, {"type": "error", "code": "2.0703", "message": "Invalid parameters",
                                   "context": {"fields": [{"field": "data.shape"}]}})):
            with self.assertRaises(MiroError) as ctx:
                MiroClient(token=TOKEN).create_shape("b", "x", shape="blob")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (400, "2.0703"))
        self.assertIn("data.shape", ctx.exception.message)

    def test_missing_token_raises_before_any_call(self):
        with mock.patch("miro_client.load_token", return_value=""), http() as fake:
            with self.assertRaises(MiroError) as ctx:
                MiroClient()
        self.assertEqual(ctx.exception.code, "no_token")
        self.assertEqual(fake.calls, [])


class TestItemsPagination(unittest.TestCase):
    def test_follows_cursor_to_the_end(self):
        pages = ({"data": [{"id": "1"}, {"id": "2"}], "cursor": "c1"}, {"data": [{"id": "3"}]})
        with http(*pages) as fake:
            items, more = MiroClient(token=TOKEN).items("b", limit=500)
        self.assertEqual([i["id"] for i in items], ["1", "2", "3"])
        self.assertFalse(more)
        self.assertIn("limit=50", fake.calls[0]["url"])
        self.assertNotIn("cursor=", fake.calls[0]["url"])
        self.assertIn("cursor=c1", fake.calls[1]["url"])

    def test_page_cap_reports_more(self):
        pages = [{"data": [{"id": str(i)}], "cursor": f"c{i}"} for i in range(5)]
        with http(*pages) as fake:
            items, more = MiroClient(token=TOKEN).items("b", limit=500, max_pages=2)
        self.assertEqual(len(fake.calls), 2)
        self.assertEqual(len(items), 2)
        self.assertTrue(more)

    def test_limit_truncates(self):
        page = {"data": [{"id": str(i)} for i in range(5)], "cursor": "next"}
        with http(page) as fake:
            items, more = MiroClient(token=TOKEN).items("b", item_type="frame", limit=3)
        self.assertEqual(len(items), 3)
        self.assertTrue(more)
        self.assertIn("type=frame", fake.calls[0]["url"])
        self.assertIn("limit=10", fake.calls[0]["url"])  # Miro's minimum page size


SPEC = {"columns": 3, "frames": [
    {"title": "Цілі", "color": "#fff9b1", "stickies": ["Ціль 1", {"text": "Ціль 2", "color": "light_green"}]},
    {"title": "Задачі", "sticky_color": "light_blue", "stickies": [f"задача {i}" for i in range(9)]},
    {"title": "Ідеї", "stickies": []},
    {"title": "Контакти", "stickies": ["a", "b", "c", "d", "e"]},
    {"title": "Нотатки", "stickies": ["x"]},
]}


class TestLayoutSpec(unittest.TestCase):
    def test_normalised(self):
        frames, cols = validate_spec(SPEC)
        self.assertEqual(cols, 3)
        self.assertEqual(frames[0]["stickies"][0], {"text": "Ціль 1", "color": None})
        self.assertEqual(frames[0]["stickies"][1], {"text": "Ціль 2", "color": "light_green"})
        self.assertEqual(frames[1]["stickies"][0]["color"], "light_blue")  # sticky_color default
        self.assertEqual(validate_spec({"frames": [{"title": "A"}]})[1], 1)  # columns ≤ frames

    def test_rejects(self):
        bad_specs = [
            [], {"frames": []}, {"frames": "x"}, {"frame": [{"title": "A"}]},
            {"frames": [{"title": ""}]}, {"frames": [{"title": "A", "colour": "#fff9b1"}]},
            {"frames": [{"title": "A", "color": "yellow"}]},
            {"frames": [{"title": "A", "stickies": [{"text": "x", "color": "purple"}]}]},
            {"frames": [{"title": "A", "stickies": ["  "]}]},
            {"frames": [{"title": "A", "stickies": [42]}]},
            {"frames": [{"title": "A", "stickies": "abc"}]},
            {"frames": [{"title": str(i)} for i in range(25)]},
            {"frames": [{"title": "A", "stickies": ["x"] * 41}]},
            {"columns": 0, "frames": [{"title": "A"}]},
            {"columns": 7, "frames": [{"title": "A"}]},
            {"columns": "3", "frames": [{"title": "A"}]},
            {"columns": True, "frames": [{"title": "A"}]},
        ]
        for spec in bad_specs:
            with self.subTest(spec=str(spec)[:60]):
                with self.assertRaises(ValueError):
                    validate_spec(spec)

    def _cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"MIRO_TOKEN": TOKEN}), http() as fake, \
                redirect_stdout(out), redirect_stderr(err):
            rc = main(list(argv))
        return rc, out.getvalue(), err.getvalue(), fake

    def test_bad_spec_costs_no_api_call(self):
        """A half-built board is worse than none: nothing is created on a bad spec."""
        rc, _, err, fake = self._cli("layout", "--new-board", "Робоча", '{"frames": [{"title": ""}]}')
        self.assertEqual(rc, 2)
        self.assertIn("frame #1 has no title", err)
        self.assertEqual(fake.calls, [])

    def test_bad_board_name_or_ref_costs_no_api_call(self):
        rc, _, _, fake = self._cli("layout", "--new-board", "x" * 61, json.dumps(SPEC))
        self.assertEqual((rc, fake.calls), (2, []))
        rc, _, _, fake = self._cli("layout", "https://miro.com/app/dashboard/", json.dumps(SPEC))
        self.assertEqual((rc, fake.calls), (2, []))
        rc, _, _, fake = self._cli("layout", json.dumps(SPEC))  # neither board nor --new-board
        self.assertEqual((rc, fake.calls), (2, []))

    def test_spec_from_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "spec.json"
            path.write_text(json.dumps({"frames": [{"title": "A", "stickies": ["", "x"]}]}),
                            encoding="utf-8")
            rc, _, err, fake = self._cli("layout", "--new-board", "B", str(path))
        self.assertEqual((rc, fake.calls), (2, []))
        self.assertIn("sticky #1 is empty", err)


def _overlap_gap(a, b):
    """Gap between two frames' boxes along the axis that separates them (negative = overlap)."""
    ax0, ax1 = a["x"] - a["w"] / 2, a["x"] + a["w"] / 2
    ay0, ay1 = a["y"] - a["h"] / 2, a["y"] + a["h"] / 2
    bx0, bx1 = b["x"] - b["w"] / 2, b["x"] + b["w"] / 2
    by0, by1 = b["y"] - b["h"] / 2, b["y"] + b["h"] / 2
    return max(bx0 - ax1, ax0 - bx1, by0 - ay1, ay0 - by1)


class TestLayoutGeometry(unittest.TestCase):
    def setUp(self):
        frames, cols = validate_spec(SPEC)
        self.plan = plan_layout(frames, cols)

    def test_frames_never_overlap_and_keep_the_gap(self):
        for i, a in enumerate(self.plan):
            for b in self.plan[i + 1:]:
                self.assertGreaterEqual(_overlap_gap(a, b), FRAME_GAP, (a["title"], b["title"]))

    def test_stickies_inside_their_frame(self):
        """Child coordinates = CENTRE from the frame's TOP-LEFT; a real square sticky 200
        wide is ~230 tall — both the cell and the real note must fit."""
        for frame in self.plan:
            for st in frame["stickies"]:
                for half_h in (STICKY_H / 2, 115):
                    self.assertGreaterEqual(st["x"] - STICKY_W / 2, 0)
                    self.assertLessEqual(st["x"] + STICKY_W / 2, frame["w"])
                    self.assertGreaterEqual(st["y"] - half_h, 0)
                    self.assertLessEqual(st["y"] + half_h, frame["h"])

    def test_stickies_never_overlap_each_other(self):
        for frame in self.plan:
            spots = [(st["x"], st["y"]) for st in frame["stickies"]]
            for i, (x1, y1) in enumerate(spots):
                for x2, y2 in spots[i + 1:]:
                    self.assertTrue(abs(x1 - x2) >= STICKY_W or abs(y1 - y2) >= STICKY_H)

    def test_at_most_four_per_row_and_three_columns(self):
        for frame in self.plan:
            self.assertLessEqual(len({st["x"] for st in frame["stickies"]}), 4)
        self.assertEqual(len({f["x"] for f in self.plan}), 3)

    def test_grid_centred_without_origin(self):
        left = min(f["x"] - f["w"] / 2 for f in self.plan)
        right = max(f["x"] + f["w"] / 2 for f in self.plan)
        top = min(f["y"] - f["h"] / 2 for f in self.plan)
        bottom = max(f["y"] + f["h"] / 2 for f in self.plan)
        self.assertAlmostEqual(left, -right)
        self.assertAlmostEqual(top, -bottom)

    def test_origin_is_the_grid_top_left(self):
        frames, cols = validate_spec(SPEC)
        plan = plan_layout(frames, cols, origin=(5000, -300))
        self.assertEqual(min(f["x"] - f["w"] / 2 for f in plan), 5000)
        self.assertEqual(min(f["y"] - f["h"] / 2 for f in plan), -300)


class FakeClient:
    def __init__(self, existing=None, fail_on_sticky=None):
        self.calls = []
        self.existing = existing or []
        self.fail_on_sticky = fail_on_sticky
        self.stickies = 0
        self.next_id = 1000

    def _id(self):
        self.next_id += 1
        return str(self.next_id)

    def create_board(self, name):
        self.calls.append(("create_board", name))
        return {"id": "uXjVnew=", "name": name, "viewLink": "https://miro.com/app/board/uXjVnew=/"}

    def board(self, bid):
        self.calls.append(("board", bid))
        return {"id": bid, "name": "Old", "viewLink": f"https://miro.com/app/board/{bid}/"}

    def items(self, bid, item_type=None, limit=50, max_pages=10):
        self.calls.append(("items", bid))
        return self.existing, False

    def create_frame(self, bid, title, x, y, w, h, color):
        fid = self._id()
        self.calls.append(("frame", fid, title, x, y, w, h, color))
        return {"id": fid, "type": "frame"}

    def create_sticky(self, bid, text, x, y, w=None, color=None, frame=None, shape="square"):
        self.stickies += 1
        if self.stickies == self.fail_on_sticky:
            raise MiroError(429, "", "rate limited")
        sid = self._id()
        self.calls.append(("sticky", sid, text, x, y, w, color, frame))
        return {"id": sid, "type": "sticky_note"}


class TestRunLayout(unittest.TestCase):
    def test_new_board_frames_then_children(self):
        client = FakeClient()
        result = run_layout(client, SPEC, new_board="Робоча область Олі")
        self.assertEqual(client.calls[0], ("create_board", "Робоча область Олі"))
        current_frame = None
        for call in client.calls[1:]:
            if call[0] == "frame":
                current_frame = call[1]
            else:
                self.assertEqual(call[0], "sticky")
                self.assertEqual(call[7], current_frame)  # parent = the frame just made
                self.assertEqual(call[5], STICKY_W)
        self.assertEqual(result["board"]["viewLink"], "https://miro.com/app/board/uXjVnew=/")
        self.assertEqual(len(result["frames"]), 5)
        self.assertEqual(sum(len(f["stickies"]) for f in result["frames"]), 17)

    def test_existing_board_layout_lands_beside_existing_work(self):
        existing = [
            {"id": "1", "type": "frame", "position": {"x": 0, "y": 0, "relativeTo": "canvas_center"},
             "geometry": {"width": 2000, "height": 1000}},
            {"id": "2", "type": "sticky_note", "parent": {"id": "1"},
             "position": {"x": 99999, "y": 0, "relativeTo": "parent_top_left"},
             "geometry": {"width": 200, "height": 228}},
        ]
        client = FakeClient(existing=existing)
        run_layout(client, SPEC, board_ref="https://miro.com/app/board/uXjVold=/?share_link_id=1")
        frames = [c for c in client.calls if c[0] == "frame"]
        self.assertEqual(client.calls[0], ("board", "uXjVold="))
        for _, _, _, x, y, w, h, _ in frames:
            self.assertGreaterEqual(x - w / 2, 1000 + 2 * FRAME_GAP)  # existing right edge + gap
        self.assertEqual(min(c[4] - c[6] / 2 for c in frames), -500)  # aligned to existing top

    def test_partial_failure_reports_what_exists(self):
        client = FakeClient(fail_on_sticky=3)
        with self.assertRaises(LayoutError) as ctx:
            run_layout(client, SPEC, new_board="B")
        partial = ctx.exception.partial
        self.assertEqual(len(partial["frames"]), 2)
        self.assertEqual(len(partial["frames"][0]["stickies"]), 2)
        self.assertEqual(partial["frames"][1]["stickies"], [])
        self.assertEqual(ctx.exception.cause.status, 429)

    def test_cli_partial_failure_exit_1_with_listing(self):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"MIRO_TOKEN": TOKEN}), \
                mock.patch("miro_client.MiroClient", lambda: FakeClient(fail_on_sticky=2)), \
                redirect_stdout(out), redirect_stderr(err):
            rc = main(["layout", "--new-board", "B", json.dumps(SPEC)])
        self.assertEqual(rc, 1)
        self.assertIn("link  https://miro.com/app/board/uXjVnew=/", out.getvalue())
        self.assertIn("STOPPED", err.getvalue())


class TestCli(unittest.TestCase):
    def _cli(self, argv, *answers, env=None):
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, env if env is not None else {"MIRO_TOKEN": TOKEN}), \
                http(*answers) as fake, no_sleep(), redirect_stdout(out), redirect_stderr(err):
            rc = main(argv)
        return rc, out.getvalue(), err.getvalue(), fake

    def test_status_line_first(self):
        rc, out, _, _ = self._cli(["status"], CTX_OK)
        self.assertEqual(rc, 0)
        self.assertTrue(out.startswith("STATE=ok\n"))

    def test_status_no_token_exit_1(self):
        with mock.patch("miro_client.load_token", return_value=""):
            rc, out, _, fake = self._cli(["status"])
        self.assertEqual(rc, 1)
        self.assertTrue(out.startswith("STATE=no_token"))
        self.assertEqual(fake.calls, [])

    def test_sticky_in_frame_without_xy_goes_to_its_middle(self):
        rc, out, _, fake = self._cli(
            ["sticky", "https://miro.com/app/board/uXjVb=/", "Привіт", "--frame", "345"],
            {"id": "345", "type": "frame", "geometry": {"width": 1040, "height": 380}},
            {"id": "900", "type": "sticky_note"})
        self.assertEqual(rc, 0)
        self.assertEqual(fake.calls[0]["method"], "GET")
        self.assertTrue(fake.calls[0]["url"].endswith("/v2/boards/uXjVb%3D/items/345"))
        self.assertEqual(fake.calls[1]["body"]["position"], {"x": 520.0, "y": 190.0})
        self.assertEqual(fake.calls[1]["body"]["parent"], {"id": "345"})
        self.assertIn("created sticky_note 900", out)

    def test_create_board_prints_link(self):
        rc, out, _, _ = self._cli(["create-board", "Робоча область"],
                                  {"id": "uXjVn=", "viewLink": "https://miro.com/app/board/uXjVn=/"})
        self.assertEqual(rc, 0)
        self.assertIn("link  https://miro.com/app/board/uXjVn=/", out)

    def test_404_gets_team_hint(self):
        rc, _, err, _ = self._cli(["board", "uXjVb="], http_error(404, {"message": "Not found"}))
        self.assertEqual(rc, 1)
        self.assertIn("team this token was NOT installed to", err)

    def test_no_abbreviated_flags(self):
        """`--h` on a sticky must be an error, not a silent `--help`."""
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            main(["sticky", "uXjVb=", "x", "--h", "5"])


if __name__ == "__main__":
    unittest.main()
