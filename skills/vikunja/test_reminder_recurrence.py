from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

import reminder_worker as rw


def _lbl(title):
    return [{"title": title}]


# ── Task 1: parse_rep_label ──────────────────────────────────────────────────

def test_parse_weekdays():
    assert rw.parse_rep_label(_lbl("rep:weekdays")) == {"kind": "weekday", "days": {1, 2, 3, 4, 5}}


def test_parse_weekends():
    assert rw.parse_rep_label(_lbl("rep:weekends")) == {"kind": "weekday", "days": {6, 7}}


def test_parse_day_codes():
    assert rw.parse_rep_label(_lbl("rep:mon,wed,fri")) == {"kind": "weekday", "days": {1, 3, 5}}


def test_parse_day_numbers():
    assert rw.parse_rep_label(_lbl("rep:1,4")) == {"kind": "weekday", "days": {1, 4}}


def test_parse_monthly():
    assert rw.parse_rep_label(_lbl("rep:day-15")) == {"kind": "monthly", "dom": 15}


def test_parse_monthly_out_of_range():
    assert rw.parse_rep_label(_lbl("rep:day-40")) is None


def test_parse_case_insensitive():
    assert rw.parse_rep_label(_lbl("REP:Weekdays")) == {"kind": "weekday", "days": {1, 2, 3, 4, 5}}


def test_parse_no_rep_label():
    assert rw.parse_rep_label(_lbl("reminded")) is None


def test_parse_garbage_after_rep():
    assert rw.parse_rep_label(_lbl("rep:nonsense")) is None


def test_parse_empty_and_none():
    assert rw.parse_rep_label([]) is None
    assert rw.parse_rep_label(None) is None


def test_parse_first_rep_wins():
    labels = [{"title": "reminded"}, {"title": "rep:weekends"}, {"title": "rep:weekdays"}]
    assert rw.parse_rep_label(labels) == {"kind": "weekday", "days": {6, 7}}


# ── Task 2: tz + iso parse helpers ───────────────────────────────────────────

def test_agent_tz_valid():
    assert rw.agent_tz({"AGENT_TIMEZONE": "Europe/Kyiv"}) == ZoneInfo("Europe/Kyiv")


def test_agent_tz_fallback():
    assert rw.agent_tz({}) == ZoneInfo("UTC")
    assert rw.agent_tz({"AGENT_TIMEZONE": "Not/AZone"}) == ZoneInfo("UTC")


def test_parse_local_z_suffix():
    tz = ZoneInfo("Europe/Kyiv")
    d = rw._parse_local("2026-07-20T06:00:00Z", tz)   # 06:00 UTC = 09:00 Kyiv (summer)
    assert d.hour == 9 and d.tzinfo == tz


def test_parse_local_naive_treated_utc():
    tz = ZoneInfo("UTC")
    d = rw._parse_local("2026-07-20T11:00:00", tz)
    assert d.hour == 11


def test_fmt_utc():
    tz = ZoneInfo("Europe/Kyiv")
    d = datetime(2026, 7, 20, 9, 0, 0, tzinfo=tz)      # 09:00 Kyiv = 06:00 UTC
    assert rw._fmt_utc(d) == "2026-07-20T06:00:00Z"


# ── Task 3: _advance_weekday ─────────────────────────────────────────────────

def _local(nd, tz):
    return datetime.fromisoformat(nd.replace("Z", "+00:00")).astimezone(tz)


def test_advance_weekday_fri_to_mon():
    tz = ZoneInfo("Europe/Kyiv")
    now_l = datetime(2026, 7, 17, 9, 30, tzinfo=tz)          # Fri 17 Jul, just fired
    due = "2026-07-17T06:00:00Z"                             # 09:00 Kyiv Fri
    got = _local(rw._advance_weekday(due, {1, 2, 3, 4, 5}, tz, now_l), tz)
    assert got.isoweekday() == 1                             # Monday
    assert (got.hour, got.minute) == (9, 0)
    assert got.date() == datetime(2026, 7, 20, tzinfo=tz).date()   # Mon 20 Jul (+3)


def test_advance_weekday_weekends_only():
    tz = ZoneInfo("Europe/Kyiv")
    now_l = datetime(2026, 7, 18, 10, 0, tzinfo=tz)          # Sat
    due = "2026-07-18T07:00:00Z"                             # 10:00 Kyiv Sat
    got = _local(rw._advance_weekday(due, {6, 7}, tz, now_l), tz)
    assert got.isoweekday() == 7                             # Sunday (next allowed)


def test_advance_weekday_preserves_time():
    tz = ZoneInfo("Europe/Kyiv")
    now_l = datetime(2026, 7, 20, 19, 40, tzinfo=tz)         # Mon 19:30 just fired
    due = "2026-07-20T16:30:00Z"                             # 19:30 Kyiv
    got = _local(rw._advance_weekday(due, {1, 2, 3, 4, 5}, tz, now_l), tz)
    assert (got.hour, got.minute) == (19, 30)
    assert got.isoweekday() == 2                             # Tuesday


def test_advance_weekday_dst_wall_clock_stable():
    # Kyiv DST ends 2026-10-25 (03:00→02:00). 09:00 must stay 09:00 across it.
    tz = ZoneInfo("Europe/Kyiv")
    now_l = datetime(2026, 10, 23, 9, 30, tzinfo=tz)         # Fri before switch
    due = "2026-10-23T06:00:00Z"                             # 09:00 Kyiv (summer, +3)
    got = _local(rw._advance_weekday(due, {1, 2, 3, 4, 5}, tz, now_l), tz)
    assert got.isoweekday() == 1                             # Mon 26 Oct (after switch)
    assert (got.hour, got.minute) == (9, 0)                  # wall-clock preserved


# ── Task 4: _advance_monthly ─────────────────────────────────────────────────

def test_advance_monthly_basic():
    tz = ZoneInfo("Europe/Kyiv")
    now_l = datetime(2026, 7, 15, 9, 5, tzinfo=tz)          # 15th, just fired
    due = "2026-07-15T06:00:00Z"                             # 09:00 Kyiv
    got = _local(rw._advance_monthly(due, 15, tz, now_l), tz)
    assert (got.year, got.month, got.day) == (2026, 8, 15)
    assert (got.hour, got.minute) == (9, 0)


def test_advance_monthly_clamp_february():
    tz = ZoneInfo("Europe/Kyiv")
    now_l = datetime(2026, 1, 31, 12, 1, tzinfo=tz)         # Jan 31 fired
    due = "2026-01-31T10:00:00Z"                             # 12:00 Kyiv (winter +2)
    got = _local(rw._advance_monthly(due, 31, tz, now_l), tz)
    assert (got.year, got.month, got.day) == (2026, 2, 28)  # 2026 not leap → clamp 28


def test_advance_monthly_year_wrap():
    tz = ZoneInfo("Europe/Kyiv")
    now_l = datetime(2026, 12, 1, 9, 5, tzinfo=tz)
    due = "2026-12-01T07:00:00Z"                             # 09:00 Kyiv
    got = _local(rw._advance_monthly(due, 1, tz, now_l), tz)
    assert (got.year, got.month, got.day) == (2027, 1, 1)


# ── Task 5: dispatcher + weekday gate ────────────────────────────────────────
# NOTE: _advance_next calls real datetime.now() internally (only the advance
# helpers take now_l). So assert INVARIANTS (weekday-ness / day-of-month /
# time-of-day / strictly-future), never a fixed calendar date.

def test_advance_next_weekday_dispatch():
    tz = ZoneInfo("Europe/Kyiv")
    task = {"due_date": "2026-07-17T06:00:00Z", "repeat_after": 86400,
            "labels": [{"title": "rep:weekdays"}]}
    got = _local(rw._advance_next(task, tz), tz)
    assert got.isoweekday() in {1, 2, 3, 4, 5}         # always a weekday, never Sat/Sun
    assert got > datetime.now(tz)                       # strictly future


def test_advance_next_monthly_dispatch():
    tz = ZoneInfo("Europe/Kyiv")
    task = {"due_date": "2026-07-15T06:00:00Z", "repeat_after": 86400,
            "labels": [{"title": "rep:day-15"}]}
    got = _local(rw._advance_next(task, tz), tz)
    assert got.day == 15                               # always the 15th
    assert got > datetime.now(tz)


def test_advance_next_legacy_no_label():
    # no rep: label → legacy _advance_due path (preserves time-of-day, strictly future)
    tz = ZoneInfo("UTC")
    task = {"due_date": "2026-07-17T09:00:00Z", "repeat_after": 86400, "labels": []}
    d = datetime.fromisoformat(rw._advance_next(task, tz).replace("Z", "+00:00"))
    assert d > datetime.now(timezone.utc)              # strictly future
    assert (d.hour, d.minute, d.second) == (9, 0, 0)   # 09:00 grid preserved


def test_due_weekday_allowed_true_on_weekday():
    tz = ZoneInfo("Europe/Kyiv")
    task = {"due_date": "2026-07-20T06:00:00Z", "labels": [{"title": "rep:weekdays"}]}  # Mon
    assert rw._due_weekday_allowed(task, tz) is True


def test_due_weekday_allowed_false_on_weekend():
    tz = ZoneInfo("Europe/Kyiv")
    task = {"due_date": "2026-07-18T06:00:00Z", "labels": [{"title": "rep:weekdays"}]}  # Sat
    assert rw._due_weekday_allowed(task, tz) is False


def test_due_weekday_allowed_true_when_no_pattern():
    tz = ZoneInfo("Europe/Kyiv")
    task = {"due_date": "2026-07-18T06:00:00Z", "labels": []}
    assert rw._due_weekday_allowed(task, tz) is True


# ── rep: declared only in the DESCRIPTION ──────────────────────────────
# A task as it appears in Vikunja: repeat_after=86400, NO labels, the pattern only as prose.
# Patterns were read from labels only, so it fired every day at 09:00 ET; ten weekday reminders
# reached the owner before anyone looked at the task itself.

_DESCR_34 = ("<p>Топік thread_id=3146. Alice: «кожну суботу і неділю нагадувати подивитись "
             "оголошення про машини». Recurring на weekends (rep:weekends label). Постити update у той топік "
             "після кожного огляду.</p>")
ET = ZoneInfo("America/New_York")


def _task34(**kw):
    t = {"id": 34, "title": "Used car search (weekends)", "description": _DESCR_34,
         "done": False, "labels": [], "repeat_after": 86400, "due_date": "2026-09-13T13:00:00Z"}
    t.update(kw)
    return t


def test_descr_of_task_34_declares_weekends():
    pat = rw.parse_rep_description(_DESCR_34)
    assert (pat["kind"], pat["days"]) == ("weekday", {6, 7})


@pytest.mark.parametrize("text,days", [
    ("Рекурентна rep:wed. НЕ ставити done/лейбл", {3}),               # as written there
    ("rep:mon, wed, fri о 9:00", {1, 3, 5}),
    ("по вихідних (rep:weekends, 09:00 ET)", {6, 7}),                 # trailing time is not a day
    ("`REP:WEEKDAYS`", {1, 2, 3, 4, 5}),
    ("rep:weekends … і ще раз: rep:sat,sun", {6, 7}),                 # two spellings, one pattern
    ("rep:tue,thu, 7:00", {2, 4}),                                    # the hour is not Sunday
    ("rep:mon, 6:30 ранку", {1}),                                     # …nor Saturday
])
def test_descr_weekday_specs(text, days):
    pat = rw.parse_rep_description(text)
    assert pat["kind"] == "weekday" and pat["days"] == days


def test_descr_monthly_survives_markdown_escaping():
    assert rw.parse_rep_description("<p>rep:day\\-15</p>")["dom"] == 15


@pytest.mark.parametrize("text", [
    "Рекурентна rep:1-7 щодня",                                   # a range is not a spec
    "rep:1,3,5",                                                  # prose names days, never numbers
    "это НЕ рекуррентная задача, нет лейбла rep:*",                 # anastasiya: a negation
    "`rep:weekdays` — Пн-Пт, `rep:weekends` — Сб-Нд",               # pasted recipe: two patterns
    "https://example.com/rep:weekends",
    "prep:weekends",
    "",
    None,
])
def test_descr_decides_nothing_when_not_exactly_one_valid_pattern(text):
    assert rw.parse_rep_description(text) is None


def test_task_pattern_label_wins_over_description():
    task = _task34(labels=[{"title": "rep:weekdays"}])
    assert rw.task_rep_pattern(task)["days"] == {1, 2, 3, 4, 5}


def test_task_pattern_description_never_makes_a_one_off_recurring():
    # a dead one-off whose text mentions a pattern must stay dead
    assert rw.task_rep_pattern(_task34(repeat_after=0, labels=[{"title": "reminded"}])) is None


def test_task_pattern_falls_back_to_description_on_a_repeating_task():
    pat = rw.task_rep_pattern(_task34())
    assert pat["days"] == {6, 7} and pat["src"] == "description" and pat["spec"] == "weekends"


@pytest.mark.parametrize("due_utc,allowed", [
    ("2026-10-03T03:30:00Z", False),   # Fri 23:30 ET — Saturday only in UTC
    ("2026-10-03T04:30:00Z", True),    # Sat 00:30 ET
    ("2026-10-05T03:30:00Z", True),    # Sun 23:30 ET — Monday only in UTC
    ("2026-10-05T04:30:00Z", False),   # Mon 00:30 ET
])
def test_weekday_gate_for_description_pattern_uses_agent_tz(due_utc, allowed):
    assert rw._due_weekday_allowed(_task34(due_date=due_utc), ET) is allowed


class _Clock(datetime):
    """Frozen `datetime` for the worker module: now() answers the simulated instant."""
    at = datetime(2026, 1, 1, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.at.astimezone(tz) if tz else cls.at.replace(tzinfo=None)


def _simulate(monkeypatch, tmp_path, task, start, days, tick_min=5):
    """Run the real worker loop every `tick_min` minutes for `days` days against a one-task
    fake Vikunja. The agent "delivers" each wake at once (the receipt is confirmed), so the
    worker's own bookkeeping decides every next due. Returns (wakes as ET datetimes, log)."""
    import copy
    from datetime import timedelta
    import types
    import reminder_receipt as receipts

    store, state, wakes, log = {"t": copy.deepcopy(task)}, {}, [], []
    monkeypatch.setattr(rw, "datetime", _Clock)
    monkeypatch.setattr(rw, "time", types.SimpleNamespace(
        time=lambda: _Clock.at.timestamp(), strftime=__import__("time").strftime,
        gmtime=__import__("time").gmtime))
    monkeypatch.setattr(rw, "AGENT_DIR", tmp_path)
    monkeypatch.setattr(rw, "IS_CODEX", False)
    monkeypatch.setattr(rw, "load_owners", lambda: [])
    monkeypatch.setattr(rw, "consolidate_to_mon", lambda *a: None)
    monkeypatch.setattr(rw, "fetch_all_tasks", lambda *a: [copy.deepcopy(store["t"])])
    monkeypatch.setattr(rw, "load_state", lambda: state)
    monkeypatch.setattr(rw, "save_state", lambda s: state.update(s))
    monkeypatch.setattr(rw, "session_ready", lambda *a: True)
    monkeypatch.setattr(rw, "_log", lambda m: log.append(m))
    monkeypatch.setattr(rw, "_mark_reminded_label", lambda *a: None)
    monkeypatch.setattr(rw, "_task_update", lambda env, t, **kw: store["t"].update(kw))

    def wake(session, prompt):
        wakes.append(_Clock.at.astimezone(ET))
        key = prompt.split("--event ")[1].split()[0]
        receipts.write(tmp_path, dict(receipts.read(tmp_path, key), status="delivered"))
        return True

    monkeypatch.setattr(rw, "wake_session", wake)
    env = {"VIKUNJA_PROJECT_ID": "2", "TELEGRAM_OWNER_ID": "111111111", "AGENT_TIMEZONE": "America/New_York"}
    _Clock.at = start
    while _Clock.at < start + timedelta(days=days):
        rw.run(env)
        _Clock.at += timedelta(minutes=tick_min)
    return wakes, log


@pytest.mark.parametrize("where", ["label", "description"])
@pytest.mark.parametrize("first_due_utc", [
    "2026-09-13T13:00:00Z",   # Sun 09:00 ET — the live #34
    "2026-09-14T03:30:00Z",   # Sun 23:30 ET — already Monday in UTC: must still fire
    "2026-09-12T03:30:00Z",   # Fri 23:30 ET — already Saturday in UTC: must realign, not fire
])
def test_rep_weekends_never_wakes_on_a_weekday(monkeypatch, tmp_path, where, first_due_utc):
    """3 weeks of real worker ticks: every wake lands on an ET Saturday/Sunday, and every weekend
    day gets its one wake — the gate must not simply swallow the task."""
    from datetime import timedelta
    task = _task34(due_date=first_due_utc)
    if where == "label":
        task.update(labels=[{"title": "rep:weekends"}], description="")
    start = datetime.fromisoformat(first_due_utc.replace("Z", "+00:00")) - timedelta(hours=1)
    wakes, log = _simulate(monkeypatch, tmp_path, task, start, days=21)
    assert wakes, "the task never fired at all"
    assert all(w.isoweekday() in (6, 7) for w in wakes), [w.strftime("%a %d.%m %H:%M") for w in wakes]
    assert len({w.date() for w in wakes}) == len(wakes) == 6      # 3 weekends × Sat+Sun, once each
    # the fallback names itself in the agent-readable log — once, not on every tick
    assert sum("беру з її опису" in m for m in log) == (1 if where == "description" else 0)


# ── codex --json parsing (codex-cli 0.145) ───────────────────────────────────────────────────
# The codex branch was shipped and "verified" on a box with no due task, so this parser had never
# once run against a real answer. It matched nothing codex-cli 0.145 emits: every reminder logged
# `codex formulate: no final answer (rc=0)` and was silently dropped. These lines are the real
# event stream, captured from a real run.

_CODEX_JSON_0145 = [
    '{"type":"thread.started","thread_id":"01a0"}',
    '{"type":"turn.started"}',
    '{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"Alice, о 19:00 — дзвінок."}}',
    '{"type":"turn.completed","usage":{"input_tokens":35396,"output_tokens":15}}',
]


def _formulate_with(monkeypatch, stdout, rc=0, stderr=""):
    import subprocess
    import types
    mod = _load_worker() if "_load_worker" in globals() else None
    import importlib.util
    from pathlib import Path
    if mod is None:
        spec = importlib.util.spec_from_file_location(
            "rw_under_test", Path(__file__).with_name("reminder_worker.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    captured = {}

    def fake_run(cmd, **kw):
        captured.update(kw)
        return types.SimpleNamespace(stdout=stdout, stderr=stderr, returncode=rc)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(mod, "_log", lambda *a, **k: None)
    return mod._codex_formulate("prompt", "/opt/x/codex-workspace"), captured


def test_codex_answer_read_from_item_completed(monkeypatch):
    answer, _ = _formulate_with(monkeypatch, "\n".join(_CODEX_JSON_0145))
    assert answer == "Alice, о 19:00 — дзвінок."


def test_codex_stdin_is_closed(monkeypatch):
    """Inherited stdin makes codex wait to append a `<stdin>` block — a hang wherever stdin is a
    pipe nobody closes (which is how every manual probe of this path stalled)."""
    import subprocess
    _answer, kw = _formulate_with(monkeypatch, "\n".join(_CODEX_JSON_0145))
    assert kw.get("stdin") is subprocess.DEVNULL


def test_codex_no_answer_returns_empty_not_garbage(monkeypatch):
    answer, _ = _formulate_with(monkeypatch, '{"type":"turn.completed","usage":{}}')
    assert answer == ""
