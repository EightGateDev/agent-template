"""Context overflow watchdog: wipes the session only when compaction cannot help.

Checked against a replayed wedge (compaction left 1.43M of a 1M window, then a long run of
"Prompt is too long" failures) and against the case where one oversized input hits a normal
context: only an alert, no wipe.
"""
import json

import pytest

import context_overflow as co

T0 = 1_791_700_000.0          # the last reply that worked
SONNET = "claude-sonnet-5-5"


def iso(t):
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def ok(t, used):
    return {"type": "assistant", "timestamp": iso(t), "message": {
        "model": SONNET, "content": [{"type": "text", "text": "done"}],
        "usage": {"input_tokens": 2, "cache_read_input_tokens": 32_498,
                  "cache_creation_input_tokens": used - 32_500}}}


def ptl(t, tokens=3_090_341, maximum=1_000_000):
    detail = ('400 {"type":"error","error":{"type":"invalid_request_error","message":'
              f'"prompt is too long: {tokens} tokens > {maximum} maximum"}}}}')
    return {"type": "assistant", "timestamp": iso(t), "isApiErrorMessage": True, "apiErrorStatus": 400,
            "error": "invalid_request", "errorDetails": detail, "message": {
                "model": "<synthetic>", "content": [{"type": "text", "text": "Prompt is too long"}],
                "usage": {"input_tokens": 0, "output_tokens": 0}}}


def boundary(t, pre, post):
    return {"type": "system", "subtype": "compact_boundary", "timestamp": iso(t),
            "compactMetadata": {"trigger": "auto", "preTokens": pre, "postTokens": post,
                                "preservedSegment": {"headUuid": "a"}}}


def user(t, text="Message 81 Photo 27"):
    return {"type": "user", "timestamp": iso(t), "message": {"role": "user", "content": text}}


def write(path, entries):
    # Claude Code writes compact JSON — the scanner's cheap pre-filter relies on it
    path.write_text("".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) + "\n"
                            for e in entries), encoding="utf-8")
    return path


def wedge(tmp_path, minutes=15):
    """ok 988,579 → compaction leaves 1,435,910 → a failure for every incoming message."""
    entries = [user(T0 - 60), ok(T0, 988_579), boundary(T0 + 89, 2_415_005, 1_435_910)]
    for m in range(minutes):
        entries += [user(T0 + 90 + m * 60), ptl(T0 + 91 + m * 60)]
    return write(tmp_path / "s.jsonl", entries)


def test_the_wedge_is_reset_after_ten_minutes(tmp_path):
    path = wedge(tmp_path)
    assert co.check(path, T0 + 91 + 5 * 60)["verdict"] == "ok"        # compaction may still fix it
    got = co.check(path, T0 + 91 + 14 * 60)
    assert got["verdict"] == "reset", got
    assert got["compaction_post"] == 1_435_910 and got["window"] == 1_000_000
    assert got["used_before"] == 988_579 and got["tokens_now"] == 3_090_341


def test_one_oversized_input_into_a_normal_context_is_never_wiped(tmp_path):
    """Never wipe just because one prompt is too big while the context itself is still normal."""
    entries = [ok(T0, 300_000), boundary(T0 + 30, 1_250_000, 950_000)]
    entries += [ptl(T0 + 60 + m * 60, tokens=1_200_000) for m in range(30)]
    got = co.check(write(tmp_path / "s.jsonl", entries), T0 + 60 + 29 * 60)
    assert got["verdict"] == "alert" and "not big before" in got["why"]


def test_a_reply_that_works_ends_the_story(tmp_path):
    entries = [ok(T0, 990_000), boundary(T0 + 10, 1_100_000, 950_000), ptl(T0 + 20), ptl(T0 + 80),
               ok(T0 + 700, 400_000)]
    assert co.check(write(tmp_path / "s.jsonl", entries), T0 + 1500)["verdict"] == "ok"


def test_old_cli_that_never_compacts_again_is_reset_after_twenty_minutes(tmp_path):
    entries = [ok(T0, 960_000)] + [ptl(T0 + 60 + m * 300, tokens=1_010_000) for m in range(6)]
    path = write(tmp_path / "s.jsonl", entries)
    assert co.check(path, T0 + 60 + 15 * 60)["verdict"] == "alert"
    assert co.check(path, T0 + 60 + 25 * 60)["verdict"] == "reset"


def test_compaction_that_made_room_proves_nothing(tmp_path):
    entries = [ok(T0, 900_000), boundary(T0 + 10, 1_000_000, 150_000)]
    entries += [ptl(T0 + 30 + m * 60, tokens=1_001_000) for m in range(15)]
    assert co.check(write(tmp_path / "s.jsonl", entries), T0 + 30 + 14 * 60)["verdict"] == "alert"


def test_failures_that_stopped_long_ago_are_left_alone(tmp_path):
    path = wedge(tmp_path, minutes=3)
    assert co.check(path, T0 + 3 * 3600)["verdict"] == "ok"


def test_a_single_failure_is_not_a_wedge(tmp_path):
    entries = [ok(T0, 990_000), boundary(T0 + 10, 1_100_000, 990_000), ptl(T0 + 20)]
    assert co.check(write(tmp_path / "s.jsonl", entries), T0 + 3600)["verdict"] == "ok"


def test_window_comes_from_the_api_then_the_env_then_the_model(tmp_path, monkeypatch):
    assert co.window_of({"failures": [{"max": 200_000}]}) == 200_000
    assert co.window_of({"failures": [], "last_ok": {"model": "claude-haiku-4-5"}}) == 200_000
    assert co.window_of({"failures": [], "last_ok": {"model": SONNET}}) == 1_000_000
    monkeypatch.setenv("CONTEXT_WINDOW_TOKENS", "500000")
    assert co.window_of({"failures": [{"max": 200_000}]}) == 500_000


def test_backward_scan_survives_lines_split_across_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(co, "CHUNK", 97)                    # far smaller than one line
    path = wedge(tmp_path)
    facts = co.scan(path)
    assert facts["last_ok"]["used"] == 988_579
    assert len(facts["failures"]) == 15 and facts["compactions"][0]["post"] == 1_435_910


def test_sidechain_replies_do_not_count_as_the_session_working(tmp_path):
    side = ok(T0 + 400, 50_000)
    side["isSidechain"] = True
    entries = [ok(T0, 988_579), boundary(T0 + 89, 2_415_005, 1_435_910)]
    entries += [ptl(T0 + 91 + m * 60) for m in range(15)] + [side]
    assert co.check(write(tmp_path / "s.jsonl", entries), T0 + 91 + 14 * 60)["verdict"] == "reset"
