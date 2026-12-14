"""Higgsfield skill: login relay, result harvesting and the spend gate — the parts that decide
whether the owner's credits go where they meant them to."""
import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path

SPEC = importlib.util.spec_from_file_location("higgsfield_handler", Path(__file__).with_name("handler.py"))
handler = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(handler)

# What `higgsfield auth login` 1.1.26 wrote on a Linux server (2026-09-29), trimmed.
SIGN_IN = (
    '<!doctype html><html><head><meta charset="utf-8"><meta name="referrer" content="no-referrer">'
    '<meta http-equiv="refresh" content="0;url=https://clerk.higgsfield.ai/oauth/authorize?'
    'client_id=sRGCQJvvJkPrrtRj&amp;code_challenge=1Jip&amp;code_challenge_method=S256&amp;'
    'redirect_uri=http%3A%2F%2Flocalhost%3A8765%2Fcallback&amp;response_type=code&amp;'
    'scope=email+profile+offline_access+user%3Aorg%3Aread&amp;state=ZVRLjsHZ"><title>Higgsfield sign-in'
    '</title></head><body><a href="https://clerk.higgsfield.ai/oauth/authorize?client_id=x">'
    'Continue</a></body></html>')
UUID = "0b8f3c4e-1d2a-4f5b-9c6d-7e8f9a0b1c2d"


# ── login relay ───────────────────────────────────────────────────────────────────────────────

def test_the_sign_in_page_gives_the_link_and_the_port_and_state_to_wait_on():
    url = handler.authorize_url(SIGN_IN)
    assert url.startswith("https://clerk.higgsfield.ai/oauth/authorize?client_id=sRGCQJvvJkPrrtRj&code_challenge=")
    assert "&amp;" not in url
    assert handler.login_target(url) == (8765, "ZVRLjsHZ")


def test_a_page_without_an_authorize_link_is_refused():
    assert handler.authorize_url('<meta http-equiv="refresh" content="0;url=https://evil.example/x">') is None
    assert handler.authorize_url("") is None


def test_the_address_the_owner_pastes_is_read_in_every_shape_it_arrives():
    full = "http://localhost:8765/callback?code=abc123&state=ZVRLjsHZ&iss=https%3A%2F%2Fclerk.higgsfield.ai"
    p = handler.callback_params(f"ось: {full} ")
    assert p["code"] == ["abc123"] and p["state"] == ["ZVRLjsHZ"]
    assert p["iss"] == ["https://clerk.higgsfield.ai"]  # forwarded as-is, the CLI checks it
    # Mobile browsers hide the scheme; some owners send only the tail.
    assert handler.callback_params("localhost:8766/callback?state=s1&code=c1")["code"] == ["c1"]
    assert handler.callback_params("code=c2&state=s2")["state"] == ["s2"]
    assert handler.callback_params("http://localhost:8765/callback?error=access_denied&state=s")["error"] == ["access_denied"]


def test_text_without_a_callback_is_not_mistaken_for_one():
    assert handler.callback_params("готово, я увійшов") is None
    assert handler.callback_params("https://higgsfield.ai/genjutsu") is None


def test_the_one_time_code_never_leaks_into_printed_log_tails():
    fake_jwt = "ey" + "J" + "fakeheader0000.fakepayload000.sig"  # obviously fake, built at runtime
    tail = f"GET /callback?code=SECRET&state=abc token={fake_jwt}"
    out = handler._redact(tail)
    assert "SECRET" not in out and "fakeheader" not in out and "abc" not in out


# ── what a job returns ────────────────────────────────────────────────────────────────────────

def test_results_are_taken_from_the_result_fields_not_from_the_inputs_or_the_poster_frame():
    out = json.dumps([{
        "id": "job-1", "status": "completed",
        "params": {"medias": [{"url": "https://cdn.higgsfield.ai/uploads/my-photo.jpg"}]},
        "result_url": "https://cdn.higgsfield.ai/jobs/job-1/video.mp4",
        "results": {"raw": {"url": "https://cdn.higgsfield.ai/jobs/job-1/video.mp4"},
                    "thumbnail_url": "https://cdn.higgsfield.ai/jobs/job-1/poster.jpg"},
    }])
    assert handler.jobs_from(out) == [
        {"id": "job-1", "status": "completed", "urls": ["https://cdn.higgsfield.ai/jobs/job-1/video.mp4"]}]


def test_a_result_url_without_an_extension_still_counts():
    out = json.dumps({"id": "j", "status": "succeeded", "result_url": "https://cdn.example/r/abc"})
    assert handler.jobs_from(out) == [{"id": "j", "status": "completed", "urls": ["https://cdn.example/r/abc"]}]


def test_content_policy_and_plain_text_output():
    failed = handler.jobs_from(json.dumps([{"id": "j2", "status": "nsfw"}]))
    assert failed[0]["status"] == "nsfw" and failed[0]["urls"] == []
    assert handler.outcome(failed, done=False) == "failed"
    text = handler.jobs_from("Done: https://cdn.higgsfield.ai/a/b.png\n")
    assert text[0]["urls"] == ["https://cdn.higgsfield.ai/a/b.png"] and text[0]["status"] == "completed"


def test_credits_are_read_from_json_nested_json_and_text():
    assert handler.credits_from("12") == 12
    assert handler.credits_from(json.dumps({"job_set_type": "seedance_2_5", "credits": 40})) == 40
    assert handler.credits_from(json.dumps({"cost": {"credits": 7.5, "usd": 0.4}})) == 7.5
    assert handler.credits_from("Estimated cost: 18 credits") == 18
    assert handler.credits_from("") is None


def test_account_status_json_and_its_text_line():
    acct = handler.account_from(json.dumps({"email": "you@example.com", "plan": {"name": "Pro"},
                                            "credits": {"available": 540}}))
    assert acct == {"email": "you@example.com", "plan": "Pro", "credits": 540}
    assert handler.account_from("you@example.com — Ultimate plan, 1200 credits") == {
        "email": "you@example.com", "plan": "Ultimate", "credits": 1200}


# ── inputs and the spend gate ─────────────────────────────────────────────────────────────────

def test_local_media_is_uploaded_once_and_only_a_uuid_replaces_the_path(tmp_path, monkeypatch):
    photo, clip = tmp_path / "p.jpg", tmp_path / "c.mp4"
    photo.write_bytes(b"x")
    clip.write_bytes(b"y")
    args = ["seedance_2_5", "--start-image", str(photo), f"--video={clip}", "--image", "/nope.png",
            "--prompt", str(photo)]
    assert [(i, inline) for i, _, inline in handler.media_paths(args)] == [(2, False), (3, True)]
    answers = {str(photo): {"id": UUID}, str(clip): {"id": "not-a-uuid"}}
    monkeypatch.setattr(handler, "_cli", lambda a, **_: (0, json.dumps(answers[a[2]]), ""))
    out = handler._preupload(args)
    assert out[2] == UUID                     # uploaded once, reused by cost and create
    assert out[3] == f"--video={clip}"        # unknown id shape: the CLI uploads it itself
    assert out[7] == str(photo)               # a prompt is never treated as media


def _fake_cli(cost: str, calls: list):
    def run(args, timeout=120, as_json=True):
        calls.append(args)
        if args[:2] == ["generate", "cost"]:
            return 0, cost, ""
        if args[:2] == ["generate", "create"]:
            return 0, json.dumps([{"id": "j", "status": "completed",
                                   "result_url": "https://cdn.example/j/out.mp4"}]), ""
        raise AssertionError(args)
    return run


def _gate(monkeypatch, tmp_path, cost, balance):
    calls = []
    monkeypatch.setattr(handler, "_authed", lambda: True)
    monkeypatch.setattr(handler, "_balance", lambda: balance)
    monkeypatch.setattr(handler, "_cli", _fake_cli(cost, calls))
    monkeypatch.setattr(handler, "_download", lambda url, stem: None)
    monkeypatch.setattr(handler, "STATE_DIR", tmp_path)
    monkeypatch.setattr(handler, "LEDGER", tmp_path / "ledger.jsonl")
    monkeypatch.setattr(handler, "OUT_DIR", tmp_path / "out")
    monkeypatch.setattr(handler, "CONFIRM_ABOVE", 10.0)
    return calls


def test_a_video_above_the_threshold_waits_for_the_owners_yes(monkeypatch, tmp_path, capsys):
    calls = _gate(monkeypatch, tmp_path, '{"credits": 40}', balance=500)
    assert handler.cmd_make(["seedance_2_5", "--prompt", "дрон над горами"]) == 3
    assert "NEEDS_CONFIRMATION credits=40 balance=500" in capsys.readouterr().out
    assert not any(c[:2] == ["generate", "create"] for c in calls)
    assert handler.cmd_make(["seedance_2_5", "--prompt", "дрон над горами", "--yes"]) == 0
    create = next(c for c in calls if c[:2] == ["generate", "create"])
    assert "--yes" not in create and create[-3:] == ["--wait", "--wait-timeout", "20m"]
    row = json.loads((tmp_path / "ledger.jsonl").read_text(encoding="utf-8"))
    assert row["credits"] == 40 and row["outcome"] == "done" and row["prompt"] == "дрон над горами"


def test_a_cheap_image_goes_without_asking_and_an_unknown_price_asks(monkeypatch, tmp_path):
    calls = _gate(monkeypatch, tmp_path, '{"credits": 2}', balance=500)
    assert handler.cmd_make(["gpt_image_2_5", "--prompt", "кіт"]) == 0
    calls = _gate(monkeypatch, tmp_path, "no price here", balance=500)
    assert handler.cmd_make(["gpt_image_2_5", "--prompt", "кіт"]) == 3


def test_not_enough_credits_stops_even_with_yes(monkeypatch, tmp_path, capsys):
    _gate(monkeypatch, tmp_path, '{"credits": 90}', balance=30)
    assert handler.cmd_make(["seedance_2_5", "--prompt", "x", "--yes"]) == 4
    assert "NOT_ENOUGH_CREDITS need=90 have=30" in capsys.readouterr().out


def test_a_workflow_is_priced_and_run_through_its_own_commands():
    create, cost, label = handler._job_command(["workflow", "reframe", "--aspect-ratio", "9:16"])
    assert create == ["generate", "workflow", "reframe", "--aspect-ratio", "9:16"]
    assert cost == ["generate", "cost", "workflow", "reframe", "--aspect-ratio", "9:16"]
    assert label == "workflow:reframe"


def test_spent_counts_only_finished_runs_inside_the_window():
    now = datetime(2026, 9, 29, 12, 0, tzinfo=timezone.utc)
    rows = [
        {"ts": "2026-09-28T10:00:00+00:00", "event": "make", "model": "seedance_2_5", "credits": 40, "outcome": "done"},
        {"ts": "2026-09-27T10:00:00+00:00", "event": "make", "model": "gpt_image_2_5", "credits": 2, "outcome": "partial"},
        {"ts": "2026-09-27T11:00:00+00:00", "event": "make", "model": "seedance_2_5", "credits": 40, "outcome": "failed"},
        {"ts": "2026-08-01T10:00:00+00:00", "event": "make", "model": "seedance_2_5", "credits": 40, "outcome": "done"},
        {"ts": "2026-09-28T10:05:00+00:00", "event": "get", "jobs": ["j"], "outcome": "done"},
    ]
    s = handler.spent_summary([json.dumps(r) for r in rows] + ["garbage"], days=30, now=now)
    assert s == {"total": 42, "runs": 2, "per_model": {"seedance_2_5": 40, "gpt_image_2_5": 2}}


def test_durations():
    assert handler.parse_duration("20m") == 1200
    assert handler.parse_duration("90s") == 90
    assert handler.parse_duration("1h") == 3600
    assert handler.parse_duration("600") == 600

def test_the_sign_in_page_the_cli_drops_into_the_agent_dir_is_cleaned_up(tmp_path, monkeypatch):
    page = tmp_path / "higgsfield-auth-123" / "sign-in.html"
    page.parent.mkdir()
    page.write_text(SIGN_IN)
    (tmp_path / "keep.txt").write_text("x")
    login = tmp_path / "login.json"
    login.write_text('{"pid": 999999999, "port": 8765, "state": "s"}')
    monkeypatch.setattr(handler, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(handler, "LOGIN", login)
    handler._stop_pending()               # a dead login: nothing to kill, still tidied
    assert not page.parent.exists() and not login.exists() and (tmp_path / "keep.txt").exists()
