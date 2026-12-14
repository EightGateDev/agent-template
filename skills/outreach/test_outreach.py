import os
os.environ.setdefault("AGENT_TIMEZONE", "Europe/Kyiv")
import json
import time

import pytest

import outreach as o

NOON = 1_800_000_000          # a fixed instant; the day window is computed from it
DRY = {"OUTREACH_MODE": "dry"}
DRAFT = {"OUTREACH_MODE": "draft", "OUTREACH_FROM": "sales@example.com"}
LIVE = {"OUTREACH_MODE": "live", "OUTREACH_FROM": "sales@example.com"}
GOG = ["gog", "-a", "sales@example.com"]


@pytest.fixture
def conn(tmp_path):
    c = o.connect(tmp_path / "outreach.db")
    yield c
    c.close()


def lead(conn, n=1, **kw):
    return o.add_lead(conn, kw.pop("company", f"Factory {n}"), kw.pop("email", f"buyer{n}@firm{n}.com"), **kw)


class Runner:
    def __init__(self, rc=0, out="id-1", by_cmd=None):
        self.calls, self.rc, self.out, self.by_cmd = [], rc, out, by_cmd or {}

    def __call__(self, args):
        self.calls.append(args)
        out = next((v for k, v in self.by_cmd.items() if k in " ".join(args)), self.out)
        return type("R", (), {"returncode": self.rc, "stdout": out, "stderr": "boom"})()


def test_unknown_or_missing_mode_is_dry():
    assert o.mode({}) == "dry" and o.mode({"OUTREACH_MODE": "LIVE "}) == "live" and o.mode({"OUTREACH_MODE": "go"}) == "dry"


def test_dry_run_sends_nothing_and_is_not_a_proposal(conn):
    runner = Runner()
    msg = o.draft(conn, lead(conn), "Привіт", "текст")
    assert o.send(conn, msg, DRY, NOON, runner) == {"status": "dry-sent", "mode": "dry"}
    assert runner.calls == []
    s = o.stats(conn, NOON, DRY)
    assert (s["proposals_sent"], s["proposals_dry"]) == (0, 1)


def test_draft_mode_makes_a_gmail_draft_not_a_proposal(conn):
    runner = Runner()
    msg = o.draft(conn, lead(conn), "Привіт", "текст")
    assert o.send(conn, msg, DRAFT, NOON, runner)["status"] == "draft-created"
    assert runner.calls[0][:6] == [*GOG, "gmail", "drafts", "create"]
    s = o.stats(conn, NOON, DRAFT)
    assert (s["proposals_sent"], s["drafts_created"]) == (0, 1)


def test_live_needs_a_sender_and_counts_proposals(conn):
    runner = Runner()
    msg = o.draft(conn, lead(conn), "Привіт", "текст")
    with pytest.raises(o.Refused, match="OUTREACH_FROM"):
        o.send(conn, msg, {"OUTREACH_MODE": "live"}, NOON, runner)
    assert runner.calls == []
    assert o.send(conn, msg, LIVE, NOON, runner)["status"] == "sent"
    assert runner.calls[0][:5] == [*GOG, "gmail", "send"]
    assert o.stats(conn, NOON, LIVE)["proposals_sent"] == 1


def test_daily_cap_stops_first_mails_only(conn):
    env = {**LIVE, "OUTREACH_DAILY_CAP": "2"}
    runner = Runner()
    ids = [o.draft(conn, lead(conn, n), "s", "b") for n in range(3)]
    o.send(conn, ids[0], env, NOON, runner)
    o.send(conn, ids[1], env, NOON + 60, runner)
    with pytest.raises(o.Refused, match="ліміт"):
        o.send(conn, ids[2], env, NOON + 120, runner)
    reply = o.draft(conn, 1, "Re", "відповідь", kind="reply")
    assert o.send(conn, reply, env, NOON + 180, runner)["status"] == "sent"      # answering is not capped
    assert len(runner.calls) == 3
    o.send(conn, ids[2], env, NOON + 86400, runner)                              # next day it goes


def test_a_message_goes_out_once(conn):
    msg = o.draft(conn, lead(conn), "s", "b")
    o.send(conn, msg, DRY, NOON)
    with pytest.raises(o.Refused, match="другий раз"):
        o.send(conn, msg, DRY, NOON)


def test_one_first_mail_per_company_domain(conn):
    a = lead(conn, 1, email="anna@acme.com")
    b = lead(conn, 2, email="boris@acme.com")
    o.send(conn, o.draft(conn, a, "s", "b"), DRY, NOON)
    with pytest.raises(o.Refused, match="домен"):
        o.send(conn, o.draft(conn, b, "s", "b"), DRY, NOON)


def test_gog_failure_leaves_the_message_unsent(conn):
    msg = o.draft(conn, lead(conn), "s", "b")
    with pytest.raises(o.Refused, match="gog"):
        o.send(conn, msg, LIVE, NOON, Runner(rc=1))
    assert conn.execute("SELECT status FROM messages WHERE id=?", (msg,)).fetchone()[0] == "drafted"
    assert o.stats(conn, NOON, LIVE)["proposals_sent"] == 0


def test_optout_blocks_everything_after(conn):
    lid = lead(conn, 1, email="x@y.com")
    msg = o.draft(conn, lid, "s", "b")
    o.opt_out(conn, "X@y.com")
    with pytest.raises(o.Refused):
        o.send(conn, msg, LIVE, NOON, Runner())
    with pytest.raises(o.Refused, match="відписався"):
        o.add_lead(conn, "Y", "x@y.com")


def test_duplicate_and_empty_leads_are_refused(conn):
    lead(conn, 1, email="a@b.com")
    with pytest.raises(o.Refused, match="уже є"):
        o.add_lead(conn, "Other", "A@B.com")
    with pytest.raises(o.Refused):
        o.add_lead(conn, "NoContact")
    with pytest.raises(o.Refused):
        o.draft(conn, 1, "s", "   ")


def test_instagram_is_off_and_never_cold(conn):
    lid = lead(conn)
    msg = o.draft(conn, lid, "", "привіт", channel="instagram")
    with pytest.raises(o.Refused, match="вимкнений"):
        o.send(conn, msg, DRY, NOON)
    on = {**DRY, "OUTREACH_INSTAGRAM_ENABLED": "true"}
    with pytest.raises(o.Refused, match="24 год"):
        o.send(conn, msg, on, NOON)                                               # no inbound at all: cold
    o.inbound(conn, lid, "цікаво", channel="instagram", now=NOON - 25 * 3600)
    with pytest.raises(o.Refused, match="24 год"):
        o.send(conn, msg, on, NOON)                                               # window closed
    o.inbound(conn, lid, "ще питання", channel="instagram", now=NOON - 3600)
    assert o.send(conn, msg, on, NOON)["status"] == "dry-sent"
    with pytest.raises(o.Refused, match="лише готує"):
        o.send(conn, o.draft(conn, lid, "", "ще", channel="instagram"), {**on, **LIVE}, NOON)


def test_at_most_five_mockups_per_lead(conn):
    lid = lead(conn)
    for n in range(5):
        assert o.add_mockup(conn, lid, f"/m/{n}.png") == n + 1
    with pytest.raises(o.Refused, match="5"):
        o.add_mockup(conn, lid, "/m/6.png")
    o.add_mockup(conn, lead(conn, 2), "/m/other.png")                              # another lead has its own five


def test_reply_notifies_once_and_opens_a_dialog(conn):
    lid = lead(conn)
    o.send(conn, o.draft(conn, lid, "s", "b"), LIVE, NOON, Runner())
    o.inbound(conn, lid, "цікаво, скільки коштує?", now=NOON + 100)
    o.inbound(conn, lid, "і терміни?", now=NOON + 200)
    notes = conn.execute("SELECT kind FROM notifications").fetchall()
    assert [n[0] for n in notes] == ["reply"]
    s = o.stats(conn, NOON + 300, LIVE)
    assert (s["dialogs"], s["proposals_sent"]) == (1, 1)
    assert conn.execute("SELECT status FROM leads WHERE id=?", (lid,)).fetchone()[0] == "replied"


def test_dry_dialogs_do_not_reach_the_live_counters(conn):
    lid = lead(conn)
    o.send(conn, o.draft(conn, lid, "s", "b"), DRY, NOON)
    o.inbound(conn, lid, "тест", now=NOON + 10)
    s = o.stats(conn, NOON + 20, DRY)
    assert (s["dialogs"], s["dialogs_dry"], s["proposals_sent"]) == (0, 1, 0)


def test_offer_is_a_draft_for_the_manager_and_notifies(conn):
    lid = lead(conn)
    o.add_offer(conn, lid, "100 hoodies, 450 UAH each")
    assert conn.execute("SELECT status FROM leads WHERE id=?", (lid,)).fetchone()[0] == "offer"
    assert conn.execute("SELECT kind FROM notifications").fetchone()[0] == "offer"
    assert o.stats(conn, NOON, DRY)["offers"] == 1


def test_mode_is_read_from_the_box_env_without_restart(tmp_path, monkeypatch):
    monkeypatch.setattr(o, "AGENT_DIR", tmp_path)
    monkeypatch.setenv("OUTREACH_MODE", "dry")
    (tmp_path / ".env").write_text("SECRET=zzz\nOUTREACH_MODE=live\nexport OUTREACH_FROM='a@b.ua'\n")
    env = o.runtime_env()
    assert o.mode(env) == "live" and env["OUTREACH_FROM"] == "a@b.ua"
    (tmp_path / ".env").write_text("OUTREACH_MODE=dry\n")
    assert o.mode(o.runtime_env()) == "dry"


def test_notifications_never_leave_in_dry_and_go_once_in_live(conn):
    lid = lead(conn)
    o.add_offer(conn, lid, "Offer")
    runner = Runner()
    dry = o.deliver_notifications(conn, {"OUTREACH_MODE": "dry", "TELEGRAM_OWNER_ID": "123456789"}, runner)
    assert dry[0]["sent"] is False and runner.calls == []
    env = {**LIVE, "TELEGRAM_OWNER_ID": "123456789"}
    off = o.deliver_notifications(conn, env, runner)                             # live, but notices not switched on
    assert off[0]["sent"] is False and "NOTIFY" in off[0]["why"] and runner.calls == []
    env["OUTREACH_NOTIFY_ENABLED"] = "true"
    sent = o.deliver_notifications(conn, env, runner)
    assert sent[0]["sent"] is True and "123456789" in runner.calls[0] and "tg_send.py" in runner.calls[0][1]
    assert o.deliver_notifications(conn, env, runner) == []                      # delivered once
    assert o.stats(conn, NOON, env)["notifications_pending"] == 0
    assert o.deliver_notifications(conn, {**LIVE}, runner) == []                 # nothing queued = nothing to send


DAY = 86400


def test_warmup_cap_grows_by_week_from_the_first_live_mail_and_never_above_50(conn):
    assert o.daily_cap({}, conn, NOON) == 20                                     # nothing sent yet
    runner = Runner()
    o.send(conn, o.draft(conn, lead(conn, 1), "s", "b"), LIVE, NOON, runner)
    assert o.daily_cap({}, conn, NOON + 6 * DAY) == 20
    assert o.daily_cap({}, conn, NOON + 7 * DAY) == 30
    assert o.daily_cap({}, conn, NOON + 14 * DAY) == 40
    assert o.daily_cap({"OUTREACH_DAILY_CAP": "200"}, conn, NOON) == 50
    assert o.daily_cap({"OUTREACH_DAILY_CAP": "25"}, conn, NOON) == 25


def test_warmup_cap_is_enforced_without_an_explicit_cap(conn):
    runner = Runner()
    ids = [o.draft(conn, lead(conn, n), "s", "b") for n in range(21)]
    for i in ids[:20]:
        o.send(conn, i, LIVE, NOON, runner)
    with pytest.raises(o.Refused, match="ліміт 20"):
        o.send(conn, ids[20], LIVE, NOON + 60, runner)


def test_draft_needs_the_mailbox_too(conn):
    msg = o.draft(conn, lead(conn), "s", "b")
    with pytest.raises(o.Refused, match="OUTREACH_FROM"):
        o.send(conn, msg, {"OUTREACH_MODE": "draft"}, NOON, Runner())


def test_reply_goes_into_the_same_gmail_thread(conn):
    lid = lead(conn)
    runner = Runner(out='{"id": "m1", "threadId": "t-77"}')
    o.send(conn, o.draft(conn, lid, "s", "b"), LIVE, NOON, runner)
    o.send(conn, o.draft(conn, lid, "Re: s", "ще", kind="reply"), LIVE, NOON + 60, runner)
    assert runner.calls[1][-2:] == ["--thread-id", "t-77"]


SEARCH = json.dumps({"messages": [
    {"id": "g1", "threadId": "t1", "from": "Buyer <buyer1@firm1.com>", "subject": "Re: s", "body": "скільки коштує?"},
    {"id": "g2", "threadId": "t9", "from": "stranger@else.com", "subject": "hi", "body": "spam"}]})
BOUNCE = json.dumps({"messages": [{"id": "b1", "from": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>",
                                   "subject": "Delivery Status Notification", "body": "Address not found: buyer2@firm2.com"}]})


def test_sync_reads_replies_and_bounces_once_and_only_for_really_written_leads(conn):
    runner = Runner(by_cmd={"mailer-daemon": BOUNCE, "from:(": SEARCH})
    assert o.sync(conn, LIVE, runner, now=NOON) == {"replies": 0, "bounces": 0, "checked_leads": 0}
    assert runner.calls == []                                                    # nothing really sent → no Gmail call
    o.send(conn, o.draft(conn, lead(conn, 1), "s", "b"), DRY, NOON)
    assert o.sync(conn, LIVE, runner, now=NOON)["checked_leads"] == 0             # dry mail is not a real one
    o.send(conn, o.draft(conn, 1, "Re", "x", kind="followup"), LIVE, NOON, Runner())   # now lead 1 really got mail
    l2 = lead(conn, 2)
    o.send(conn, o.draft(conn, l2, "s", "b"), LIVE, NOON, Runner())
    res = o.sync(conn, LIVE, runner, now=NOON + 100)
    assert res == {"replies": 1, "bounces": 1, "checked_leads": 2}
    assert all(c[:3] == GOG and c[3:6] == ["gmail", "messages", "search"] for c in runner.calls)   # read-only
    assert o.sync(conn, LIVE, runner, now=NOON + 200)["replies"] == 0              # seen once
    st = {r[0]: r[1] for r in conn.execute("SELECT id, status FROM leads")}
    assert st == {1: "replied", l2: "bounced"}
    assert conn.execute("SELECT thread_id FROM messages WHERE direction='in'").fetchone()[0] == "t1"
