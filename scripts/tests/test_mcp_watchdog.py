"""mcp_watchdog: detectors, stuck-inbound recovery and the allowlist gate. All data is synthetic."""
import time

import pytest

import mcp_watchdog as mw


@pytest.fixture(autouse=True)
def _isolated_watchdog_log(tmp_path, monkeypatch):
    """Tests must never depend on permission to create the production /opt/agent log path."""
    monkeypatch.setattr(mw, "LOG_PATH", tmp_path / "mcp_watchdog.log")


def test_heartbeat_fresh_returns_none(tmp_path, monkeypatch):
    hb = tmp_path / "poll_heartbeat"
    hb.write_text(str(int(time.time() * 1000)))
    monkeypatch.setattr(mw, "POLL_HB_PATH", hb)
    assert mw.detect_poll_heartbeat_stale() is None


def test_heartbeat_stale_is_detected(tmp_path, monkeypatch):
    hb = tmp_path / "poll_heartbeat"
    hb.write_text(str(int((time.time() - 9999) * 1000)))  # ~2.7h old
    monkeypatch.setattr(mw, "POLL_HB_PATH", hb)
    monkeypatch.setattr(mw, "POLL_STALE_S", 240)
    r = mw.detect_poll_heartbeat_stale()
    assert r is not None and "stale" in r.lower()


def test_heartbeat_missing_is_inert(tmp_path, monkeypatch):
    # old agents without the plugin heartbeat patch → file absent → NEVER restart on this signal
    monkeypatch.setattr(mw, "POLL_HB_PATH", tmp_path / "does-not-exist")
    assert mw.detect_poll_heartbeat_stale() is None


def test_heartbeat_garbage_is_inert(tmp_path, monkeypatch):
    hb = tmp_path / "poll_heartbeat"
    hb.write_text("not-a-number")
    monkeypatch.setattr(mw, "POLL_HB_PATH", hb)
    assert mw.detect_poll_heartbeat_stale() is None


def test_heartbeat_predating_current_claude_is_inert(tmp_path, monkeypatch):
    # The plugin cache was upgraded, the fresh server had no emitter, and the leftover file froze.
    # Restarting can never refresh it, so treating it as "poller wedged" restart-loops the stack.
    hb = tmp_path / "poll_heartbeat"
    hb.write_text(str(int((time.time() - 9999) * 1000)))
    monkeypatch.setattr(mw, "POLL_HB_PATH", hb)
    monkeypatch.setattr(mw, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(mw, "POLL_STALE_S", 240)
    monkeypatch.setattr(mw, "claude_proc_age_s", lambda: 120.0)  # claude booted after that write
    assert mw.detect_poll_heartbeat_stale() is None


def test_heartbeat_stale_within_claude_lifetime_still_detected(tmp_path, monkeypatch):
    # the genuine wedge: the emitter DID write under this process, then the long-poll stalled
    hb = tmp_path / "poll_heartbeat"
    hb.write_text(str(int((time.time() - 600) * 1000)))
    monkeypatch.setattr(mw, "POLL_HB_PATH", hb)
    monkeypatch.setattr(mw, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(mw, "POLL_STALE_S", 240)
    monkeypatch.setattr(mw, "claude_proc_age_s", lambda: 7200.0)
    r = mw.detect_poll_heartbeat_stale()
    assert r is not None and "stale" in r.lower()


def test_zombie_when_session_up_but_claude_dead(monkeypatch):
    monkeypatch.setattr(mw, "session_exists", lambda: True)
    monkeypatch.setattr(mw, "claude_pid", lambda: None)
    assert mw.claude_is_zombie() is True


def test_not_zombie_when_claude_alive(monkeypatch):
    monkeypatch.setattr(mw, "session_exists", lambda: True)
    monkeypatch.setattr(mw, "claude_pid", lambda: 4242)
    assert mw.claude_is_zombie() is False


def test_not_zombie_when_no_session(monkeypatch):
    # no session at all → the supervisor handles it; NOT a zombie
    monkeypatch.setattr(mw, "session_exists", lambda: False)
    monkeypatch.setattr(mw, "claude_pid", lambda: None)
    assert mw.claude_is_zombie() is False


# ── find_stuck_inbound: every private chat, per-chat in/out ───────────────────

import json
import sqlite3


def _db(tmp_path, rows):
    """rows: (chat_id, direction, ts_offset_s, username). ts_offset_s is seconds AGO.

    Inbound rows carry user_id == chat_id, which is what Telegram actually does for a DM and
    what the allowlist check reads.
    """
    path = tmp_path / "messages.db"
    con = sqlite3.connect(str(path))
    con.execute(
        "CREATE TABLE messages (chat_id TEXT, user_id TEXT, username TEXT, "
        "direction TEXT, text TEXT, ts INTEGER, message_id TEXT)"
    )
    now_ms = int(time.time() * 1000)
    for i, (chat_id, direction, ago_s, username) in enumerate(rows):
        con.execute(
            "INSERT INTO messages VALUES (?,?,?,?,?,?,?)",
            (chat_id, chat_id if direction == "in" else "", username, direction, "t",
             now_ms - ago_s * 1000, str(i)),
        )
    con.commit()
    con.close()
    return path


def _access(tmp_path, allow, dm_policy="allowlist"):
    path = tmp_path / "access.json"
    path.write_text(json.dumps({"dmPolicy": dm_policy, "allowFrom": list(allow), "groups": {}}),
                    encoding="utf-8")
    return path


def _arm(monkeypatch, tmp_path, rows, allow=None, dm_policy="allowlist"):
    """allow=None means "every chat in these rows is allowlisted" — the ordinary case."""
    if allow is None:
        allow = sorted({r[0] for r in rows})
    monkeypatch.setattr(mw, "DB_PATH", _db(tmp_path, rows))
    monkeypatch.setattr(mw, "ACCESS_PATH", _access(tmp_path, allow, dm_policy))
    monkeypatch.setattr(mw, "STALE_THRESHOLD_S", 120)


def test_stuck_owner_dm_is_found(tmp_path, monkeypatch):
    # the old outbound marks it a real conversation; the new inbound is the hang
    _arm(monkeypatch, tmp_path, [("111", "out", 9000, "bot"), ("111", "in", 300, "owner")])
    stuck = mw.find_stuck_inbound()
    assert stuck is not None and stuck["chat_id"] == "111"


def test_stuck_non_owner_dm_is_found(tmp_path, monkeypatch):
    """The actual fix: a client DM hanging was invisible when only the owner was watched."""
    _arm(monkeypatch, tmp_path, [("999", "out", 9000, "bot"), ("999", "in", 300, "client")])
    stuck = mw.find_stuck_inbound()
    assert stuck is not None and stuck["chat_id"] == "999"


def test_group_is_ignored(tmp_path, monkeypatch):
    """Untagged group traffic is deliberately unanswered — it must never look like a hang."""
    _arm(monkeypatch, tmp_path, [("-1001", "in", 300, "member")])
    assert mw.find_stuck_inbound() is None


def test_answered_chat_is_not_stuck(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path, [("111", "in", 300, "owner"), ("111", "out", 200, "bot")])
    assert mw.find_stuck_inbound() is None


def test_reply_in_one_chat_does_not_mask_a_hang_in_another(tmp_path, monkeypatch):
    """Per-chat comparison: a global 'latest outbound' would hide chat 222 behind chat 111."""
    _arm(monkeypatch, tmp_path, [
        ("111", "in", 400, "owner"), ("111", "out", 150, "bot"),
        ("222", "out", 9000, "bot"), ("222", "in", 300, "client"),
    ])
    stuck = mw.find_stuck_inbound()
    assert stuck is not None and stuck["chat_id"] == "222"


def test_fresh_inbound_is_not_stuck_yet(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path, [("111", "in", 30, "owner")])
    assert mw.find_stuck_inbound() is None


def test_newest_stuck_message_wins(tmp_path, monkeypatch):
    """Caller's futile-loop guard compares ts to last_restart — it needs the newest one."""
    _arm(monkeypatch, tmp_path, [
        ("111", "out", 9000, "bot"), ("111", "in", 900, "owner"),
        ("222", "out", 9000, "bot"), ("222", "in", 300, "client"),
    ])
    stuck = mw.find_stuck_inbound()
    assert stuck is not None and stuck["chat_id"] == "222"


def test_missing_db_is_inert(tmp_path, monkeypatch):
    monkeypatch.setattr(mw, "DB_PATH", tmp_path / "nope.db")
    assert mw.find_stuck_inbound() is None


def test_a_reply_counts_whatever_username_it_is_logged_under(tmp_path, monkeypatch):
    """The plugin may answer under a different bot name than getMe on the .env token says.
    Filtering on that name would make every answered DM look stuck."""
    _arm(monkeypatch, tmp_path, [("111", "in", 300, "owner"), ("111", "out", 200, "Other_bot")])
    assert mw.find_stuck_inbound() is None


def test_a_reply_logged_without_a_username_still_counts(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path, [("111", "in", 300, "owner"), ("111", "out", 200, None)])
    assert mw.find_stuck_inbound() is None


def test_an_already_reinjected_message_does_not_hide_a_newer_hang(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path, [
        ("111", "out", 9000, "bot"), ("111", "in", 900, "owner"),
        ("222", "out", 9000, "bot"), ("222", "in", 300, "client"),
    ])
    newest = mw.find_stuck_inbound()
    assert newest["chat_id"] == "222"
    older = mw.find_stuck_inbound(skip={mw.recovery_key(newest)})
    assert older is not None and older["chat_id"] == "111"
    assert mw.find_stuck_inbound(skip={mw.recovery_key(newest), mw.recovery_key(older)}) is None


def test_never_answered_dm_from_a_stranger_is_ignored(tmp_path, monkeypatch):
    """A stranger outside the allowlist is ignored by design — not a hang.

    Such chats exist (inbound rows, never an outbound one). Without this the first spam DM
    would restart the agent on every tick.
    """
    _arm(monkeypatch, tmp_path, [("777", "in", 300, "stranger"), ("777", "in", 280, "stranger")],
         allow=["111"])
    assert mw.find_stuck_inbound() is None


def test_a_first_message_from_an_allowlisted_person_can_be_stuck(tmp_path, monkeypatch):
    """"Never answered" used to stand in for "stranger". The gate now answers that directly, so a
    new client's very first message that the session never saw is recoverable too."""
    _arm(monkeypatch, tmp_path, [("777", "in", 300, "new client")])
    stuck = mw.find_stuck_inbound()
    assert stuck is not None and stuck["chat_id"] == "777"


def test_previously_answered_dm_still_counts(tmp_path, monkeypatch):
    """An old reply proves this is a real conversation, so a new hang must still fire."""
    _arm(monkeypatch, tmp_path, [
        ("777", "in", 5000, "client"), ("777", "out", 4900, "bot"),  # answered long ago
        ("777", "in", 300, "client"),                                # now hanging
    ])
    stuck = mw.find_stuck_inbound()
    assert stuck is not None and stuck["chat_id"] == "777"


def test_recovery_prompt_routes_exact_missed_message_back_to_telegram():
    stuck = {
        "chat_id": "777",
        "username": "alice",
        "message_id": "23",
        "text": "name@example.com",
        "ts": 1,
    }

    prompt = mw.recovery_prompt(stuck)

    assert prompt.startswith("[PLATFORM-CATCHUP]")
    assert "chat_id=777" in prompt
    assert "name@example.com" in prompt
    assert "Telegram `reply`" in prompt
    assert "\n" not in prompt


def test_nudge_stuck_inbound_uses_literal_tmux_input(monkeypatch):
    calls = []

    def fake_run(args, **kwargs):
        calls.append(args)
        return type("Completed", (), {"returncode": 0})()

    monkeypatch.setattr(mw.subprocess, "run", fake_run)
    stuck = {"chat_id": "777", "username": "alice", "message_id": "23", "text": "hello", "ts": 1}

    assert mw.nudge_stuck_inbound(stuck) is True
    assert calls[0][:4] == ["tmux", "send-keys", "-t", mw.SESSION]
    assert "-l" in calls[0]
    assert calls[1][-1] == "Enter"


def test_main_reinjects_stuck_private_message_instead_of_restarting(monkeypatch):
    stuck = {"chat_id": "777", "username": "alice", "message_id": "23", "text": "hello", "ts": 1}
    state = {"last_restart": 0.0, "no_conn_misses": 0, "zombie_misses": 0}
    nudges = []
    restarts = []

    monkeypatch.setattr(mw, "session_exists", lambda: True)
    monkeypatch.setattr(mw, "_load_state", lambda: dict(state))
    monkeypatch.setattr(mw, "_save_state", lambda new: state.update(new))
    monkeypatch.setattr(mw, "claude_is_zombie", lambda: False)
    monkeypatch.setattr(mw, "claude_is_busy", lambda: False)
    monkeypatch.setattr(mw, "detect_failed_mcp_in_tmux", lambda: None)
    monkeypatch.setattr(mw, "detect_telegram_connection_loss", lambda: None)
    monkeypatch.setattr(mw, "detect_poll_heartbeat_stale", lambda: None)
    monkeypatch.setattr(mw, "detect_plugin_absent", lambda state: None)
    monkeypatch.setattr(mw, "find_stuck_inbound", lambda skip=frozenset(), last_restart=0.0: stuck)
    monkeypatch.setattr(mw, "nudge_stuck_inbound", lambda item: nudges.append(item) or True)
    monkeypatch.setattr(mw, "restart_claude_process", lambda: restarts.append(True) or True)

    assert mw.main() == 0
    assert nudges == [stuck]
    assert restarts == []
    assert state["last_recovery_key"] == "777:23:1"


def test_restart_cooldown_does_not_hide_a_ready_stuck_message(monkeypatch):
    stuck = {"chat_id": "777", "username": "alice", "message_id": "23", "text": "hello", "ts": 1}
    now = time.time()
    state = {"last_restart": now - 60, "no_conn_misses": 0, "zombie_misses": 0}
    nudges = []

    monkeypatch.setattr(mw, "session_exists", lambda: True)
    monkeypatch.setattr(mw, "_load_state", lambda: dict(state))
    monkeypatch.setattr(mw, "_save_state", lambda new: state.update(new))
    monkeypatch.setattr(mw, "claude_session_ready", lambda: True)
    monkeypatch.setattr(mw, "find_stuck_inbound", lambda skip=frozenset(), last_restart=0.0: stuck)
    monkeypatch.setattr(mw, "nudge_stuck_inbound", lambda item: nudges.append(item) or True)

    assert mw.main() == 0
    assert nudges == [stuck]
    assert state["last_recovery_key"] == "777:23:1"


def _main_world(monkeypatch, tmp_path, rows, state):
    """Real find_stuck_inbound over a real messages.db; everything that touches tmux is faked."""
    _arm(monkeypatch, tmp_path, rows)
    nudges = []
    monkeypatch.setattr(mw, "session_exists", lambda: True)
    monkeypatch.setattr(mw, "_load_state", lambda: json.loads(json.dumps(state)))
    monkeypatch.setattr(mw, "_save_state", lambda new: state.clear() or state.update(new))
    monkeypatch.setattr(mw, "claude_is_zombie", lambda: False)
    monkeypatch.setattr(mw, "claude_is_busy", lambda: False)
    monkeypatch.setattr(mw, "claude_session_ready", lambda: True)
    monkeypatch.setattr(mw, "detect_failed_mcp_in_tmux", lambda: None)
    monkeypatch.setattr(mw, "detect_telegram_connection_loss", lambda: None)
    monkeypatch.setattr(mw, "detect_poll_heartbeat_stale", lambda: None)
    monkeypatch.setattr(mw, "detect_plugin_absent", lambda state: None)
    monkeypatch.setattr(mw, "nudge_open_mentions", lambda state: False)
    monkeypatch.setattr(mw, "nudge_stuck_inbound", lambda item: nudges.append(item["chat_id"]) or True)
    monkeypatch.setattr(mw, "restart_claude_process", lambda: False)
    return nudges


def test_a_message_is_reinjected_once_not_every_cooldown(tmp_path, monkeypatch):
    """A DM the agent had already acted on must not come back every cooldown."""
    state = {"last_restart": 0.0}
    nudges = _main_world(monkeypatch, tmp_path,
                         [("111", "out", 9000, "bot"), ("111", "in", 300, "owner")], state)
    mw.main()
    assert nudges == ["111"]
    # Well past the old 5-minute cooldown: still the same unanswered row, still no second nudge.
    state["recovered_keys"] = {k: t - 3 * mw.COOLDOWN_S for k, t in state["recovered_keys"].items()}
    state["last_recovery_at"] -= 3 * mw.COOLDOWN_S
    mw.main()
    assert nudges == ["111"]


def test_state_from_before_the_map_still_blocks_its_last_key(tmp_path, monkeypatch):
    """The first tick after this ships must not re-nudge what the old code nudged last."""
    state = {"last_restart": 0.0}
    nudges = _main_world(monkeypatch, tmp_path,
                         [("111", "out", 9000, "bot"), ("111", "in", 300, "owner")], state)
    state["last_recovery_key"] = mw.recovery_key(mw.find_stuck_inbound())
    state["last_recovery_at"] = time.time() - 600
    mw.main()
    assert nudges == []


def _plugin_world(tmp_path, monkeypatch, pids, proc_age):
    db = tmp_path / "messages.db"
    db.write_text("")
    monkeypatch.setattr(mw, "DB_PATH", db)
    monkeypatch.setattr(mw, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(mw, "_own_poller_pids", lambda: pids)
    monkeypatch.setattr(mw, "claude_proc_age_s", lambda: proc_age)


def test_absent_plugin_is_caught_even_though_heartbeat_went_inert(tmp_path, monkeypatch):
    """Heartbeat older than the process ⇒ inert ⇒ the watchdog must still catch a missing plugin."""
    _plugin_world(tmp_path, monkeypatch, set(), 4000)
    state = {}
    assert mw.detect_plugin_absent(state) is None          # first tick only arms the marker
    assert state["plugin_absent_since"]
    state["plugin_absent_since"] = time.time() - 9999
    r = mw.detect_plugin_absent(state)
    assert r is not None and "no telegram plugin process" in r


def test_booting_agent_is_never_killed_for_a_missing_plugin(tmp_path, monkeypatch):
    _plugin_world(tmp_path, monkeypatch, set(), 30)
    assert mw.detect_plugin_absent({"plugin_absent_since": time.time() - 9999}) is None


def test_live_plugin_clears_the_absence_marker(tmp_path, monkeypatch):
    _plugin_world(tmp_path, monkeypatch, {"123"}, 4000)
    state = {"plugin_absent_since": time.time() - 9999}
    assert mw.detect_plugin_absent(state) is None
    assert "plugin_absent_since" not in state


def test_unreadable_process_table_is_no_opinion(tmp_path, monkeypatch):
    _plugin_world(tmp_path, monkeypatch, None, 4000)
    assert mw.detect_plugin_absent({"plugin_absent_since": time.time() - 9999}) is None


def test_agent_without_a_bot_channel_is_inert(tmp_path, monkeypatch):
    monkeypatch.setattr(mw, "DB_PATH", tmp_path / "nope.db")
    monkeypatch.setattr(mw, "_own_poller_pids", lambda: set())
    monkeypatch.setattr(mw, "claude_proc_age_s", lambda: 4000)
    assert mw.detect_plugin_absent({"plugin_absent_since": time.time() - 9999}) is None


# -- the allowlist decides what may be re-injected ----------------------------
# A non-allowlisted DM reading "/telegram:access pair <code>" is written to messages.db by the
# pre-gate logger; it must never be handed back to the session as something to answer.
# messages.db proves DELIVERY, never AUTHORIZATION — that is what access.json is for.


def test_a_non_allowlisted_dm_is_not_a_hang(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path,
         [("999", "out", 9000, "bot"), ("999", "in", 300, "stranger")], allow=["111"])
    assert mw.find_stuck_inbound() is None


def test_a_stranger_at_the_top_does_not_mask_a_real_hang_below(tmp_path, monkeypatch):
    """Taking the newest stuck chat blindly let one stranger hide every genuine one."""
    _arm(monkeypatch, tmp_path, [
        ("111", "out", 9000, "bot"), ("111", "in", 600, "owner"),      # real hang, older
        ("999", "out", 9000, "bot"), ("999", "in", 300, "stranger"),   # newer, not allowlisted
    ], allow=["111"])
    stuck = mw.find_stuck_inbound()
    assert stuck is not None and stuck["chat_id"] == "111"


def test_pairing_mode_does_not_make_a_stranger_allowlisted(tmp_path, monkeypatch):
    """dmPolicy=pairing: holding a pending code is not membership."""
    _arm(monkeypatch, tmp_path,
         [("999", "out", 9000, "bot"), ("999", "in", 300, "stranger")],
         allow=["111"], dm_policy="pairing")
    assert mw.find_stuck_inbound() is None


def test_an_unreadable_access_json_blocks_everything(tmp_path, monkeypatch):
    """Fail closed: no proof of authorization means no re-injection."""
    _arm(monkeypatch, tmp_path, [("111", "out", 9000, "bot"), ("111", "in", 300, "owner")])
    monkeypatch.setattr(mw, "ACCESS_PATH", tmp_path / "does-not-exist.json")
    assert mw.find_stuck_inbound() is None


def test_dm_policy_disabled_blocks_even_the_owner(tmp_path, monkeypatch):
    _arm(monkeypatch, tmp_path, [("111", "out", 9000, "bot"), ("111", "in", 300, "owner")],
         allow=["111"], dm_policy="disabled")
    assert mw.find_stuck_inbound() is None


# -- what the session did decides what comes back (reply_debt) -------------------------------
# Every DM whose last row was inbound used to come back, however the agent had handled it: a bare
# «Ок» got a forced «👍», an agent apologised for a pause that never happened, and so on.

from test_reply_debt import REACT, World  # noqa: E402


def _home(monkeypatch, tmp_path):
    w = World(tmp_path)
    monkeypatch.setattr(mw, "AGENT_DIR", w.home)
    monkeypatch.setattr(mw, "DB_PATH", w.db)
    monkeypatch.setattr(mw, "ACCESS_PATH", w.home / ".claude" / "channels" / "telegram" / "access.json")
    monkeypatch.setattr(mw, "STALE_THRESHOLD_S", 120)
    return w


def test_a_closer_is_left_alone(tmp_path, monkeypatch):
    w = _home(monkeypatch, tmp_path)
    w.row("111", "out", "Готово", 900, 1)
    w.row("111", "in", "Дякую", 600, 2)
    assert mw.find_stuck_inbound() is None


def test_a_reacted_message_is_left_alone(tmp_path, monkeypatch):
    w = _home(monkeypatch, tmp_path)
    w.row("111", "out", "Звіт", 900, 1)
    ts = w.row("111", "in", "А все точно вспомнил все", 600, 2)
    w.deliver("111", 2, "А все точно вспомнил все", ts)
    w.tool(REACT, {"chat_id": "111", "message_id": "2", "emoji": "👍"}, ts + 2000)
    assert mw.find_stuck_inbound() is None


def test_an_answer_left_in_the_terminal_comes_back_named_as_such(tmp_path, monkeypatch):
    """«по відео кружечку, що думаєш?» answered in the terminal only."""
    w = _home(monkeypatch, tmp_path)
    w.row("111", "out", "Потрібно 2 речі", 900, 1)
    ts = w.row("111", "in", "по відео кружечку, що думаєш?", 600, 2)
    w.deliver("111", 2, "по відео кружечку, що думаєш?", ts)
    w.say("Так, реально — sendVideoNote надсилає саме кружечок.", ts + 3000)
    stuck = mw.find_stuck_inbound()
    assert stuck["kind"] == "terminal_only"
    prompt = mw.recovery_prompt(stuck)
    assert "only in the terminal" in prompt and "\n" not in prompt


def test_a_lost_burst_comes_back_whole_and_is_spent_whole(tmp_path, monkeypatch):
    """question, photo, follow-up, «Тут?» — all four lost."""
    w = _home(monkeypatch, tmp_path)
    ts0 = w.row("111", "out", "Привіт", 3600, 1)
    w.say("sent", ts0 + 500)
    w.row("111", "in", "Покупаю плюшевого медведя", 700, 2)
    w.row("111", "in", "(photo)", 690, 3)
    w.row("111", "in", "Мне предлагают следующее. Что делать?", 680, 4)
    w.row("111", "in", "Тут?", 600, 5)
    stuck = mw.find_stuck_inbound()
    assert stuck["text"] == "Тут?" and [m["text"] for m in stuck["burst"]] == [
        "Покупаю плюшевого медведя", "(photo)", "Мне предлагают следующее. Что делать?"]
    prompt = mw.recovery_prompt(stuck)
    assert "Покупаю плюшевого медведя" in prompt and "«Тут?»" in prompt
    state = {}
    monkeypatch.setattr(mw, "_save_state", lambda new: None)
    mw.remember_nudge(state, *mw._burst_keys(stuck))
    assert mw.find_stuck_inbound(skip=mw.nudged_keys(state)) is None


def test_a_catch_up_that_met_the_limit_is_tried_again(tmp_path, monkeypatch):
    """After the limit lifts, messages that failed on it must be answered — the one catch-up had
    died on the same limit and must not count as spent."""
    w = _home(monkeypatch, tmp_path)
    w.row("111", "out", "Working on it", 3600, 1)
    ts = w.row("111", "in", "Ти тут?", 1800, 2)
    w.deliver("111", 2, "Ти тут?", ts)
    w.api_error("You've hit your limit · resets 6pm (UTC)", ts + 1000)
    stuck = mw.find_stuck_inbound()
    assert stuck["kind"] == "api_error" and "apology for the long wait" in mw.recovery_prompt(stuck)
    key = mw.recovery_key(stuck)
    just_now = {key: time.time() - 60}
    assert mw.find_stuck_inbound(skip=just_now) is None                        # still on the limit: wait
    assert mw.find_stuck_inbound(skip={key: time.time() - mw.API_ERROR_RETRY_S - 5})["text"] == "Ти тут?"
    assert mw.find_stuck_inbound(skip=just_now, last_restart=time.time())["text"] == "Ти тут?"   # new session


def test_an_answered_catch_up_is_spent_for_good(tmp_path, monkeypatch):
    w = _home(monkeypatch, tmp_path)
    w.row("111", "out", "Привіт", 3600, 1)
    ts = w.row("111", "in", "Скинь звіт?", 1800, 2)
    w.deliver("111", 2, "Скинь звіт?", ts)
    stuck = mw.find_stuck_inbound()
    assert stuck["kind"] != "api_error"
    old = {mw.recovery_key(stuck): time.time() - mw.API_ERROR_RETRY_S - 5}
    assert mw.find_stuck_inbound(skip=old, last_restart=time.time()) is None


def test_an_unreadable_access_json_still_blocks_through_reply_debt(tmp_path, monkeypatch):
    w = _home(monkeypatch, tmp_path)
    w.row("111", "out", "Привіт", 900, 1)
    w.row("111", "in", "Скинь звіт", 600, 2)
    monkeypatch.setattr(mw, "ACCESS_PATH", tmp_path / "missing.json")
    assert mw.find_stuck_inbound() is None


# -- an IPv6 long-poll is a live channel ----------------------------------------------------

def test_an_ipv6_telegram_connection_counts(tmp_path, monkeypatch):
    """bun may talk to api.telegram.org over IPv6; an IPv4-only check would read that as
    "no Telegram TCP" and restart claude every few minutes."""
    monkeypatch.setattr(mw, "STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(mw, "_own_poller_pids", lambda: {"4242"})
    ss = ("ESTAB 0 0 [2a01:4f8:c17::1]:51234 [2001:67c:4e8:f004::9]:443 "
          'users:(("bun",pid=4242,fd=23))')
    monkeypatch.setattr(mw.subprocess, "check_output", lambda *a, **k: ss)
    assert mw.detect_telegram_connection_loss() is None
    assert mw._load_state()["no_conn_misses"] == 0


def test_a_failed_tool_call_summary_is_not_a_dead_plugin(monkeypatch):
    """One refused reply leaves this line on screen; --continue redraws it after every restart."""
    pane = ("● Read 1 file, called plugin:telegram:telegram 2 times · 1 failed      │\n"
            "❯ \n  ⏵⏵ bypass permissions on (shift+tab to cycle)\n")
    monkeypatch.setattr(mw.subprocess, "check_output", lambda *a, **k: pane)
    assert mw.detect_failed_mcp_in_tmux() is None
    dead = "  plugin:telegram:telegram · ✗ failed\n"
    monkeypatch.setattr(mw.subprocess, "check_output", lambda *a, **k: dead)
    assert mw.detect_failed_mcp_in_tmux() == "plugin:telegram:telegram · ✗ failed"
