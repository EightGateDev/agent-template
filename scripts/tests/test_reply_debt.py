"""reply_debt: one test per legitimate reason to stay silent, and per real miss. All texts and ids
are synthetic."""
import json
import sqlite3
import time

import pytest

import reply_debt as rd

BOT = "Assistant_test_bot"
NOW_MS = int(time.time() * 1000)


def iso(ms):
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(ms / 1000)) + ".000Z"


class World:
    """An agent home: messages.db + access.json + one session transcript."""

    def __init__(self, tmp_path, allow=("111", "222"), groups=None, dm_policy="allowlist"):
        self.home = tmp_path / "agent"
        tg = self.home / ".claude" / "channels" / "telegram"
        tg.mkdir(parents=True)
        self.db = tg / "messages.db"
        con = sqlite3.connect(str(self.db))
        con.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, chat_id TEXT, user_id TEXT, "
                    "username TEXT, direction TEXT, text TEXT, ts INTEGER, message_id INTEGER)")
        con.commit()
        con.close()
        (tg / "access.json").write_text(json.dumps({
            "dmPolicy": dm_policy, "allowFrom": list(allow), "groups": groups or {}}), encoding="utf-8")
        proj = self.home / ".claude" / "projects" / "-opt-agent"
        proj.mkdir(parents=True)
        self.transcript = proj / "session.jsonl"
        self.entries = []
        # A session that was already running before anything in the test happened.
        self.say("session start", NOW_MS - 6 * 3600_000)

    # messages.db
    def row(self, chat, direction, text, ago_s, mid, user=None, username=None):
        con = sqlite3.connect(str(self.db))
        con.execute("INSERT INTO messages (chat_id,user_id,username,direction,text,ts,message_id) "
                    "VALUES (?,?,?,?,?,?,?)",
                    (chat, user or (chat if direction == "in" else ""),
                     username or ("client" if direction == "in" else BOT), direction, text,
                     NOW_MS - ago_s * 1000, mid))
        con.commit()
        con.close()
        return NOW_MS - ago_s * 1000

    # transcript
    def _add(self, entry):
        self.entries.append(entry)
        self.transcript.write_text("\n".join(json.dumps(e, ensure_ascii=False, separators=(",", ":")) for e in self.entries) + "\n",
                                   encoding="utf-8")

    def deliver(self, chat, mid, text, ts_ms, extra=""):
        self._add({"type": "user", "timestamp": iso(ts_ms), "message": {"role": "user", "content":
                   f'<channel source="plugin:telegram:telegram" chat_id="{chat}" message_id="{mid}" '
                   f'user="client" user_id="{chat}" ts="{iso(ts_ms)}"{extra}>\n{text}\n</channel>'}})

    def deliver_queued(self, chat, mid, text, ts_ms):
        """A message that arrived while the session was busy: Claude Code logs a queued_command."""
        tag = (f'<channel source="plugin:telegram:telegram" chat_id="{chat}" message_id="{mid}" '
               f'user="client" user_id="{chat}" ts="{iso(ts_ms)}">\n{text}\n</channel>')
        self._add({"type": "attachment", "timestamp": iso(ts_ms), "attachment": {
            "type": "queued_command", "prompt": tag, "commandMode": "prompt",
            "origin": {"kind": "channel", "server": "plugin:telegram:telegram"}}})

    def prompt(self, text, ts_ms):
        self._add({"type": "user", "timestamp": iso(ts_ms), "message": {"role": "user", "content": text}})

    def say(self, text, ts_ms):
        self._add({"type": "assistant", "timestamp": iso(ts_ms),
                   "message": {"content": [{"type": "text", "text": text}]}})

    def tool(self, name, args, ts_ms):
        self._add({"type": "assistant", "timestamp": iso(ts_ms),
                   "message": {"content": [{"type": "tool_use", "name": name, "input": args}]}})
        self._add({"type": "user", "timestamp": iso(ts_ms + 500),
                   "message": {"content": [{"type": "tool_result", "content": "ok"}]}})

    def api_error(self, text, ts_ms):
        self._add({"type": "assistant", "timestamp": iso(ts_ms), "isApiErrorMessage": True,
                   "message": {"content": [{"type": "text", "text": text}]}})

    def assess(self, groups=False):
        return rd.assess(self.home, since_ms=NOW_MS - 24 * 3600_000, until_ms=NOW_MS - 60_000,
                         include_groups=groups)

    def verdict(self, chat, groups=False):
        for record in self.assess(groups):
            if record["chat_id"] == chat:
                return record
        return None


REPLY = "mcp__plugin_telegram_telegram__reply"
REACT = "mcp__plugin_telegram_telegram__react"


def reasons(record):
    return [e["reason"] for e in record["excused"]]


def kinds(record):
    return [m["kind"] for m in record["owed_msgs"]]


# ── not owed ─────────────────────────────────────────────────────────────────────────────────

def test_a_reaction_is_an_answer(tmp_path):
    """«Спасибо дорогой» → ❤: a reaction alone answers a closer."""
    w = World(tmp_path)
    w.row("111", "out", "Evening report", 900, 1)
    ts = w.row("111", "in", "Спасибо дорогой", 600, 2)
    w.deliver("111", 2, "Спасибо дорогой", ts)
    w.tool(REACT, {"chat_id": "111", "message_id": "2", "emoji": "❤"}, ts + 2000)
    w.say("Реакція ❤. Тепле закриття дня.", ts + 3000)
    rec = w.verdict("111")
    assert rec["owed"] is False and reasons(rec) == ["reacted"]


def test_a_reaction_to_a_message_queued_mid_turn_is_an_answer(tmp_path):
    """«76552 + @bot» came in while the agent was busy (queued_command) and it reacted 👍 —
    that must not read as «lost»."""
    w = World(tmp_path, groups={GROUP: {"requireMention": True, "allowFrom": []}})
    w.row(GROUP, "out", "Shipment created", 7200, 1)
    text = f"76552 + @{BOT}"
    ts = w.row(GROUP, "in", text, 600, 7006, user="333")
    w.tool("Bash", {"command": "python3 skills/custom/report.py"}, ts - 1000)
    w.deliver_queued(GROUP, 7006, text, ts)
    w.tool(REACT, {"chat_id": GROUP, "message_id": "7006", "emoji": "👍"}, ts + 2000)
    rec = w.verdict(GROUP, groups=True)
    assert rec["owed"] is False and reasons(rec) == ["reacted"]


def test_a_queued_message_left_unhandled_is_still_owed(tmp_path):
    w = World(tmp_path)
    w.row("111", "out", "Готово", 900, 1)
    ts = w.row("111", "in", "а що з рахунком?", 600, 2)
    w.deliver_queued("111", 2, "а що з рахунком?", ts)
    rec = w.verdict("111")
    assert rec["owed"] is True and kinds(rec) == ["unprocessed"]


def test_a_closer_read_and_left_alone_is_not_owed(tmp_path):
    """«окі» — the agent noted it needs no answer and moved on."""
    w = World(tmp_path)
    w.row("111", "out", "План на місяць", 900, 1)
    ts = w.row("111", "in", "окі", 600, 2)
    w.deliver("111", 2, "окі", ts)
    w.say("The client said ok. Updating the task.", ts + 2000)
    w.tool("mcp__vikunja__task_update", {}, ts + 3000)
    assert reasons(w.verdict("111")) == ["ack"]


def test_a_closer_that_never_reached_the_session_is_still_not_owed(tmp_path):
    """«Дякую 🙏»: nothing to answer, whether or not it was seen."""
    w = World(tmp_path)
    w.row("111", "out", "Готово", 900, 1)
    w.row("111", "in", "Дякую 🙏", 600, 2)
    assert reasons(w.verdict("111")) == ["ack"]


def test_a_sticker_is_not_a_question(tmp_path):
    """«(sticker 🥵)» is not a question and must not be re-injected."""
    w = World(tmp_path)
    w.row("111", "out", "👌", 900, 1)
    w.row("111", "in", "(sticker 🥵)", 600, 2)
    assert reasons(w.verdict("111")) == ["ack"]


def test_the_agent_saying_it_stays_quiet(tmp_path):
    """«Хай крутиться. Як сяду працювати — скажу» — the agent decides to stand by."""
    w = World(tmp_path)
    w.row("111", "out", "Вивантаження йде", 900, 1)
    text = "Хай крутиться Як сяду працювати і треба будеш ти - скажу"
    ts = w.row("111", "in", text, 600, 2)
    w.deliver("111", 2, text, ts)
    w.say("Understood — letting the pull continue, standing by until he calls on me.", ts + 2000)
    assert reasons(w.verdict("111")) == ["silent_decision"]


def test_doing_it_in_another_chat_is_the_answer(tmp_path):
    """«ask them to accept the invite» → the agent posted in another chat instead."""
    w = World(tmp_path)
    w.row("111", "out", "Ок", 900, 1)
    text = "попроси їх прийняти інвайт в команду застосунка"
    ts = w.row("111", "in", text, 600, 2)
    w.deliver("111", 2, text, ts)
    w.tool(REPLY, {"chat_id": "-2001", "text": "@someone прийміть інвайт"}, ts + 3000)
    assert reasons(w.verdict("111")) == ["acted_elsewhere"]


def test_answering_a_different_waiting_person_is_not_acting_on_this_one(tmp_path):
    """Two DMs arrive together; the agent answers only the second. The first is still owed."""
    w = World(tmp_path)
    w.row("111", "out", "Привіт", 900, 1)
    w.row("222", "out", "Привіт", 900, 2)
    ts1 = w.row("111", "in", "Скинь звіт за вчора", 600, 3)
    ts2 = w.row("222", "in", "Скільки лідів?", 598, 4, user="222")
    w.row("222", "out", "53 ліди", 590, 5)
    w.deliver("111", 3, "Скинь звіт за вчора", ts1)
    w.deliver("222", 4, "Скільки лідів?", ts2)
    w.tool(REPLY, {"chat_id": "222", "text": "53 ліди"}, ts2 + 8000)
    rec = w.verdict("111")
    assert rec["owed"] is True and kinds(rec) == ["silent_work"]


def test_a_voice_answer_through_the_skill_counts(tmp_path):
    """A voice note answered with tg_voice_output — no `out` row back then."""
    w = World(tmp_path)
    w.row("111", "out", "Привіт", 900, 1)
    ts = w.row("111", "in", "(voice message)", 600, 2)
    w.deliver("111", 2, "(voice message)", ts, extra=' attachment_kind="voice"')
    w.tool("Bash", {"command": "python3 /opt/a/skills/tg_voice_output/handler.py 111 \"Hello, ...\""},
           ts + 5000)
    assert reasons(w.verdict("111")) == ["sent_by_script"]


def test_a_stranger_outside_the_allowlist(tmp_path):
    """A stranger's «Тут ?» ×3 is not owed an answer."""
    w = World(tmp_path, allow=("111",))
    w.row("999", "in", "Тут ?", 600, 1, user="999")
    rec = w.verdict("999")
    assert rec["owed"] is False and reasons(rec) == ["gate"]


def test_pairing_mode_is_not_membership(tmp_path):
    w = World(tmp_path, allow=("111",), dm_policy="pairing")
    w.row("999", "in", "/telegram:access pair abc123", 600, 1, user="999")
    assert reasons(w.verdict("999")) == ["gate"]


def test_a_reply_logged_under_another_bot_name_leaves_nothing_to_judge(tmp_path):
    """The bot answers under another name; the chat's last row is `out`, whatever it is signed."""
    w = World(tmp_path)
    w.row("111", "in", "Додай у календар", 600, 1)
    w.row("111", "out", "Додав", 590, 2, username="Other_bot")
    assert w.verdict("111") is None


def test_a_fallback_stamp_counts_as_an_answer(tmp_path):
    w = World(tmp_path)
    ts = w.row("111", "in", "Що з доступом?", 600, 1)
    stamps = w.home / ".claude" / "channels" / "telegram" / "fallback-outbound"
    stamps.mkdir()
    (stamps / "111.ts").write_text(str(ts + 5000))
    assert reasons(w.verdict("111")) == ["answered"]


def test_an_answer_after_a_catchup_prompt_counts(tmp_path):
    """The re-injected copy is a delivery too — what the agent did then settles it."""
    w = World(tmp_path)
    w.row("111", "out", "Привіт", 900, 1)
    ts = w.row("111", "in", "по відео кружечку, що думаєш?", 600, 2)
    w.deliver("111", 2, "по відео кружечку, що думаєш?", ts)
    w.say("Так, реально — sendVideoNote надсилає саме кружечок.", ts + 3000)
    w.prompt("[PLATFORM-CATCHUP] VERIFIED local recovery: ... chat_id=111; user=client; "
             "message=«по відео кружечку, що думаєш?». Answer its substance now", ts + 130_000)
    w.tool(REACT, {"chat_id": "111", "message_id": "2", "emoji": "👍"}, ts + 135_000)
    assert reasons(w.verdict("111")) == ["reacted"]


# ── groups ───────────────────────────────────────────────────────────────────────────────────

GROUP = "-1001"


def test_group_chatter_that_never_tagged_the_bot(tmp_path):
    w = World(tmp_path, groups={GROUP: {"requireMention": True, "allowFrom": []}})
    w.row(GROUP, "in", "ух ти", 600, 1, user="444")
    assert reasons(w.verdict(GROUP, groups=True)) == ["group_unaddressed"]


def test_a_group_message_read_and_left_alone(tmp_path):
    """«Не мій тег — мовчу» — the engagement rule doing its job."""
    w = World(tmp_path, groups={GROUP: {"requireMention": False, "allowFrom": []}})
    ts = w.row(GROUP, "in", "шо за скачок", 600, 1, user="444")
    w.deliver(GROUP, 1, "шо за скачок", ts)
    w.say("Не мій тег — мовчу.", ts + 2000)
    assert reasons(w.verdict(GROUP, groups=True)) == ["group_silence"]


def test_a_tag_that_never_reached_the_session_is_owed(tmp_path):
    w = World(tmp_path, groups={GROUP: {"requireMention": True, "allowFrom": []}})
    w.row(GROUP, "out", "Доброго ранку", 7200, 1)
    w.row(GROUP, "in", f"@{BOT} скинь звіт по вересню", 600, 2, user="444")
    rec = w.verdict(GROUP, groups=True)
    assert rec["owed"] is True and kinds(rec) == ["lost"]


def test_a_group_the_bot_was_never_allowlisted_into(tmp_path):
    w = World(tmp_path, groups={})
    w.row(GROUP, "in", f"@{BOT} привіт", 600, 1, user="444")
    assert reasons(w.verdict(GROUP, groups=True)) == ["gate"]


# ── owed ─────────────────────────────────────────────────────────────────────────────────────

def test_a_message_that_never_reached_the_session(tmp_path):
    """msg 1771 «Ще треба виділити жирним…» is in messages.db, never in the transcript —
    the request was lost."""
    w = World(tmp_path)
    ts0 = w.row("111", "out", "Done — edited the post in thread 2", 900, 1770)
    w.say("The post in thread 2 is fixed.", ts0 + 1000)
    w.row("111", "in", "Ще треба виділити жирним @name1 та @name2", 600, 1771)
    rec = w.verdict("111")
    assert rec["owed"] is True and kinds(rec) == ["lost"]


def test_an_answer_written_only_to_the_terminal(tmp_path):
    """«дата стоїть як у було?» — the answer went to the terminal, not to the person."""
    w = World(tmp_path)
    w.row("111", "out", "Перевірила рядки", 900, 1)
    ts = w.row("111", "in", "дата стоїть як у було?", 600, 2)
    w.deliver("111", 2, "дата стоїть як у було?", ts)
    w.tool("Bash", {"command": "python3 skills/custom/client.py get 1"}, ts + 2000)
    w.say("Так, дата 03.08 збереглась як у оригіналі на обох рядках.", ts + 5000)
    rec = w.verdict("111")
    assert rec["owed"] is True and kinds(rec) == ["terminal_only"]


def test_a_turn_that_never_ran(tmp_path):
    """Every message met «You've hit your weekly limit»: the turn never ran."""
    w = World(tmp_path)
    w.row("111", "out", "Роблю картку", 900, 1)
    ts = w.row("111", "in", "Ти робиш? Щось довго", 600, 2)
    w.deliver("111", 2, "Ти робиш? Щось довго", ts)
    w.api_error("You've hit your weekly limit · resets Sep 3, 5pm (UTC)", ts + 1000)
    w.say("No response requested.", ts + 1500)
    rec = w.verdict("111")
    assert rec["owed"] is True and kinds(rec) == ["api_error"]


def test_a_refused_group_tag_stays_owed_after_the_session_moves_on(tmp_path):
    """A tag in the group met «weekly limit»; later the agent answered another chat. That answer
    is not this turn's work."""
    w = World(tmp_path, groups={GROUP: {"requireMention": True, "allowFrom": []}})
    w.row(GROUP, "out", "Доброго ранку", 7200, 1)
    text = f"@{BOT} по локації все вже скинули"
    ts = w.row(GROUP, "in", text, 3600, 2, user="444")
    w.deliver(GROUP, 2, text, ts)
    w.api_error("You've hit your weekly limit · resets Nov 25, 5pm (UTC)", ts + 1000)
    ts2 = w.row("111", "in", "заповни звіт за минулий тиждень", 600, 3)
    w.deliver("111", 3, "заповни звіт за минулий тиждень", ts2)
    w.tool(REPLY, {"chat_id": "111", "text": "Взяла в роботу"}, ts2 + 5000)
    w.row("111", "out", "Взяла в роботу", 590, 4)
    rec = w.verdict(GROUP, groups=True)
    assert rec["owed"] is True and kinds(rec) == ["api_error"]


def test_a_reply_to_the_message_is_not_the_message(tmp_path):
    """` reply_to_message_id="1771"` must not read as the delivery of 1771."""
    w = World(tmp_path)
    w.row("111", "out", "Готово", 900, 1)
    w.row("111", "in", "Зроби ще жирним", 600, 1771)
    later = NOW_MS - 300_000
    w.deliver("-1002", 9, "інше", later, extra=' reply_to_message_id="1771"')
    rec = w.verdict("111")
    assert kinds(rec) == ["lost"]


def test_transcripts_that_start_after_the_message_cannot_tell(tmp_path):
    w = World(tmp_path)
    w.entries.clear()
    w.row("111", "out", "Привіт", 900, 1)
    w.row("111", "in", "Скинь звіт", 600, 2)
    w.say("fresh session", NOW_MS - 120_000)
    assert kinds(w.verdict("111")) == ["unverified"]


def test_a_reaction_in_a_transcript_moved_out_by_a_rolling_clear_counts(tmp_path):
    """👍 on «Я удалил», then a rolling clear moved the transcript out — it must not be handed back later."""
    w = World(tmp_path)
    w.row("111", "out", "Видалив?", 3000, 1)
    ts = w.row("111", "in", "Я удалил", 2400, 2)
    w.deliver("111", 2, "Я удалил", ts)
    w.tool(REACT, {"chat_id": "111", "message_id": "2", "emoji": "👍"}, ts + 2000)
    archive = w.home / ".claude" / "session-archive-rolling"
    archive.mkdir()
    w.transcript.rename(archive / "session.jsonl")
    fresh = w.transcript.parent / "fresh.jsonl"
    fresh.write_text(json.dumps({"type": "assistant", "timestamp": iso(NOW_MS - 120_000),
                                 "message": {"content": [{"type": "text", "text": "after clear"}]}}) + "\n",
                     encoding="utf-8")
    rec = w.verdict("111")
    assert rec["owed"] is False and reasons(rec) == ["reacted"]


def test_only_the_waiting_messages_are_listed(tmp_path):
    w = World(tmp_path)
    w.row("111", "out", "Привіт", 900, 1)
    w.row("111", "in", "Порахуй профіт", 700, 2)
    w.row("111", "in", "дякую", 600, 3)
    rec = w.verdict("111")
    assert kinds(rec) == ["lost"] and reasons(rec) == ["ack"]
    assert rec["owed_msgs"][0]["message_id"] == "2"


# ── needs_reply ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", ["Дякую 🙏", "Спасибо ,окей", "👍", "Класс, дякую", "Жду",
                                  "Я буду ждать", "ок", "Okay", "(sticker 🥵)", "",
                                  "аа окей", "Я разобрался"])
def test_closers(text):
    assert rd.needs_reply(text) is False


@pytest.mark.parametrize("text", ["так", "Ні", "є", "Привіт", "?", "(voice message)", "(photo)",
                                  "Ти скажеш щось?", "дякую, а де звіт"])
def test_not_closers(text):
    assert rd.needs_reply(text) is True
