"""Перевірки worker_loop без мережі й без claude: subprocess.run і Vikunja — моки.

    python3 skills/worker/test_worker_loop.py      # на боксі: друкує «усі перевірки пройшли»
    pytest skills/worker/test_worker_loop.py       # те саме під pytest (на Windows — skip: fcntl)
"""
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

try:
    import fcntl  # noqa: F401 — worker_loop is POSIX-only
except ImportError:  # dev box on Windows: nothing to check here
    import pytest
    pytest.skip("worker_loop needs fcntl (POSIX)", allow_module_level=True)

_SPEC = importlib.util.spec_from_file_location("worker_loop", Path(__file__).with_name("worker_loop.py"))
wl = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(wl)

# The date/DST tests below assume a fixed local zone (UTC+2 / UTC+3 with DST).
os.environ["AGENT_TIMEZONE"] = "Europe/Kyiv"

WCFG = {"home": tempfile.gettempdir(), "timeout": 3000, "max_turns": 120}


def _run_with(fake):
    real = wl.subprocess.run
    wl.subprocess.run = fake
    try:
        return wl.run_claude("writer", WCFG, "prompt", {})
    finally:
        wl.subprocess.run = real


def _done(stdout, rc=0):
    return lambda cmd, **kw: subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr="")


def test_timeout_is_named_and_too_big():
    def fake(cmd, **kw):
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"), output=b"")
    r = _run_with(fake)
    assert r["rc"] == 124 and r["too_big"] and r["failed"] and not r["limited"], r
    assert "ТАЙМАУТ ЗАХОДУ" in r["summary"] and "з 3000 с" in r["summary"] and "≤ 5" in r["summary"], r["summary"]


def test_turn_ceiling_is_too_big():
    r = _run_with(_done(json.dumps({"result": "ще шукаю…", "num_turns": 120, "total_cost_usd": 1.0})))
    assert r["too_big"] and "ВИЧЕРПАНО ЛІМІТ ХОДІВ (120 з 120)" in r["summary"], r["summary"]


def test_subscription_limit_is_not_too_big():
    r = _run_with(_done(json.dumps({"result": "You've hit your weekly limit · resets 5pm", "num_turns": 1}), rc=1))
    assert r["limited"] and not r["too_big"], r


def test_ordinary_result_is_ok():
    r = _run_with(_done(json.dumps({"result": "готово\nRESULT: надіслано 5 з 5", "num_turns": 20})))
    assert not r["failed"] and not r["too_big"] and r["summary"].startswith("RESULT: надіслано"), r


class FakeVik:
    project = 7

    def __init__(self, task):
        self.task, self.calls = task, []

    def req(self, method, path, body=None):
        self.calls.append((method, path, body))
        return dict(self.task) if method == "GET" else {"id": 999}

    def update(self, task, **kw):
        assert isinstance(task, dict), f"update() got {type(task).__name__}, not the task"
        self.calls.append(("update", task.get("id"), kw))

    def add_label(self, tid, label):
        self.calls.append(("label", tid, label))


def _handle(res, attempts_before=0, created="2026-10-06T10:19:00Z"):
    """One handle() pass with run_claude → `res`; returns (vik calls, saved record)."""
    tmp = Path(tempfile.mkdtemp())
    saved = (wl.AGENT_DIR, wl.STATE_DIR, wl.run_claude, wl.sync_credentials)
    try:
        wl.AGENT_DIR, wl.STATE_DIR = str(tmp), str(tmp / "state")
        wl.sync_credentials = lambda home: False
        wl.run_claude = lambda *a, **k: dict(res)
        task = {"id": 344, "title": "Звіт: 15 пунктів", "created": created, "repeat_after": 0,
                "description": "15 пунктів для chat_id 100200300"}
        if attempts_before:
            wl.save_state("writer", {"344": {"attempts": attempts_before}})
        vik = FakeVik(task)
        wl.handle("writer", {}, WCFG, vik, {}, task)
        return vik.calls, wl.load_state("writer").get("344")
    finally:
        wl.AGENT_DIR, wl.STATE_DIR, wl.run_claude, wl.sync_credentials = saved
        shutil.rmtree(tmp, ignore_errors=True)


FAIL = {"rc": 0, "secs": 60, "cost": 0.4, "turns": 15, "stderr": "", "limited": False, "reset_at": None,
        "failed": True, "too_big": False, "summary": "RESULT: FAILED: товар не знайдено"}
TIMEOUT = dict(FAIL, rc=124, secs=3000, turns=None, cost=None, too_big=True,
               summary="RESULT: FAILED: ТАЙМАУТ ЗАХОДУ (3000 з 3000 с) — задача завелика для одного заходу")


def _handover(calls):
    return [c for c in calls if c[0] == "PUT" and c[1] == "/projects/7/tasks"]


OK = {"rc": 0, "secs": 60, "cost": 0.4, "turns": 15, "stderr": "", "limited": False, "reset_at": None,
      "failed": False, "too_big": False, "summary": "RESULT: OK: надіслано 10 з 10"}
DAILY = {"id": 6, "title": "Щоденний звіт 17:00", "created": "2026-11-05T11:51:47Z",
       "due_date": "2026-11-12T15:00:00Z", "repeat_after": 86400, "description": "щоденний звіт"}


def _handle_task(task, res, state=None):
    """Як _handle(), але задача й стан задаються; повертає (виклики Vikunja, стан після)."""
    tmp = Path(tempfile.mkdtemp())
    saved = (wl.AGENT_DIR, wl.STATE_DIR, wl.run_claude, wl.sync_credentials)
    try:
        wl.AGENT_DIR, wl.STATE_DIR = str(tmp), str(tmp / "state")
        wl.sync_credentials = lambda home: False
        wl.run_claude = lambda *a, **k: dict(res)
        if state:
            wl.save_state("writer", state)
        vik = FakeVik(task)
        wl.handle("writer", {}, WCFG, vik, {}, task)
        return vik.calls, wl.load_state("writer")
    finally:
        wl.AGENT_DIR, wl.STATE_DIR, wl.run_claude, wl.sync_credentials = saved
        shutil.rmtree(tmp, ignore_errors=True)


def test_recurring_run_remembers_its_repeat():
    calls, st = _handle_task(DAILY, OK)
    upd = [c for c in calls if c[0] == "update"]
    assert upd and upd[0][2]["done"] is False and upd[0][2]["repeat_after"] == 86400, calls
    assert st[wl.REP_MEMORY] == {"6": 86400}, st


def test_lost_repeat_does_not_close_the_task():
    # MCP task_update обнулив repeat_after у щоденної задачі, виконавець прийняв її за разову, дописав
    # «✅» і закрив — регулярна задача мовчала б тижнями. Памʼять повтору це перехоплює.
    wiped = dict(DAILY, repeat_after=0)
    calls, st = _handle_task(wiped, OK, {wl.REP_MEMORY: {"6": 86400}})
    upd = [c for c in calls if c[0] == "update"]
    assert len(upd) == 1, calls
    kw = upd[0][2]
    assert kw["done"] is False and kw["repeat_after"] == 86400 and kw["due_date"] > "2026-11-13", kw
    assert "description" not in kw, kw                         # нотатку «✅» не дописуємо — задача не закрита
    assert st[wl.REP_MEMORY] == {"6": 86400}, st


def test_one_off_without_memory_is_still_closed():
    one = dict(DAILY, id=344, repeat_after=0, title="Звіт: 15 пунктів")
    calls, st = _handle_task(one, OK)
    upd = [c for c in calls if c[0] == "update"]
    assert upd and upd[0][2]["done"] is True and "✅" in upd[0][2]["description"], calls
    assert wl.REP_MEMORY not in st, st


def test_lost_repeat_keeps_a_non_daily_step():
    wiped = dict(DAILY, repeat_after=0)
    calls, _ = _handle_task(wiped, OK, {wl.REP_MEMORY: {"6": 7200}})
    kw = [c for c in calls if c[0] == "update"][0][2]
    assert kw["repeat_after"] == 7200, kw


def test_closed_task_is_forgotten_not_resurrected():
    st = {wl.REP_MEMORY: {"6": 86400, "7": 86400}}
    assert wl.forget_closed_recurrence(st, [dict(DAILY, done=True, repeat_after=0), dict(DAILY, id=7, done=False)])
    assert st[wl.REP_MEMORY] == {"7": 86400}, st
    assert not wl.forget_closed_recurrence(st, [dict(DAILY, id=7, done=False)])
    # закритої задачі в памʼяті більше нема — recurrence_of її не воскрешає
    assert wl.recurrence_of(st, dict(DAILY, repeat_after=0)) == (0, False)


def test_state_keys_with_underscore_are_not_tasks():
    # _rep лежить у тому самому файлі, що й записи задач: відновлення обірваних прогонів його не чіпає
    tmp = Path(tempfile.mkdtemp())
    saved = (wl.AGENT_DIR, wl.STATE_DIR)
    try:
        wl.AGENT_DIR, wl.STATE_DIR = str(tmp), str(tmp / "state")
        wl.save_state("writer", {wl.REP_MEMORY: {"6": 86400}})
        assert wl.recover_interrupted("writer", {}, ListVik([DAILY]), {}) == []
    finally:
        wl.AGENT_DIR, wl.STATE_DIR = saved
        shutil.rmtree(tmp, ignore_errors=True)


def test_timeout_goes_to_the_agent_after_one_attempt():
    calls, rec = _handle(TIMEOUT)
    hand = _handover(calls)
    assert len(hand) == 1 and "ТАЙМАУТ ЗАХОДУ" in hand[0][2]["description"], calls
    assert ("label", 344, wl.NEEDS_ATTENTION) in calls and rec["attempts"] == wl.MAX_ATTEMPTS, (calls, rec)


def test_ordinary_failure_retries_once_before_handover():
    calls, rec = _handle(FAIL)
    assert not _handover(calls) and rec["attempts"] == 1, (calls, rec)


def test_final_failure_hands_over_instead_of_crashing():
    # 21.09–06.10: this exact path raised AttributeError ('bool' object has no attribute 'get')
    calls, rec = _handle(FAIL, attempts_before=1)
    assert len(_handover(calls)) == 1 and ("label", 344, wl.NEEDS_ATTENTION) in calls, calls


class ListVik(FakeVik):
    def __init__(self, tasks):
        super().__init__({})
        self._tasks = tasks

    def tasks(self):
        return list(self._tasks)


def _in_tmp_state(fn):
    tmp = Path(tempfile.mkdtemp())
    saved = wl.STATE_DIR
    try:
        wl.STATE_DIR = str(tmp)
        return fn()
    finally:
        wl.STATE_DIR = saved
        shutil.rmtree(tmp, ignore_errors=True)


def test_priority_beats_due():
    urgent = {"id": 2, "labels": [{"title": "worker:writer"}], "priority": 4, "due_date": "2026-10-09T10:00:00Z"}
    older = {"id": 1, "labels": [{"title": "worker:writer"}], "priority": 0, "due_date": "2026-10-09T09:00:00Z"}
    t = _in_tmp_state(lambda: wl.pick(ListVik([older, urgent]), "worker:writer", {}, me="writer"))
    assert t["id"] == 2, t


def test_claimed_task_is_not_picked_by_the_other_worker():
    task = {"id": 5, "labels": [{"title": "worker:writer"}], "due_date": "2026-10-09T09:00:00Z"}

    def run():
        assert wl.claim(5, "writer2")
        assert not wl.claim(5, "writer")                      # одну задачу двоє не беруть
        assert wl.pick(ListVik([task]), "worker:writer", {}, me="writer") is None
        wl.release(5, "writer2")
        return wl.pick(ListVik([task]), "worker:writer", {}, me="writer")
    assert _in_tmp_state(run)["id"] == 5


def test_cancel_label_is_not_picked():
    task = {"id": 6, "labels": [{"title": "worker:writer"}, {"title": "cancel"}], "due_date": ""}
    assert _in_tmp_state(lambda: wl.pick(ListVik([task]), "worker:writer", {}, me="writer")) is None


def test_assist_only_when_own_task_is_far():
    acfg = {"timeout": 3000}
    hourly = lambda due: {"id": 8, "labels": [{"title": "worker:report"}], "due_date": due, "repeat_after": 86400}
    real = wl.now_utc
    wl.now_utc = lambda: wl.parse_iso("2026-10-09T10:06:00Z")
    try:
        assert not wl.assist_allowed([hourly("2026-10-09T11:00:00Z")], "worker:report", acfg)   # 54 хв — ні
        assert wl.assist_allowed([hourly("2026-10-10T09:00:00Z")], "worker:report", acfg)       # завтра — так
        assert wl.assist_allowed([], "worker:report", acfg)
    finally:
        wl.now_utc = real


def test_cancel_stops_a_running_task():
    tmp = Path(tempfile.mkdtemp())
    fake = tmp / "claude"
    fake.write_text("#!/bin/sh\nsleep 30\n")
    fake.chmod(0o755)
    polls = []
    saved = wl.CANCEL_POLL_S
    try:
        wl.CANCEL_POLL_S = 0.3
        r = wl.run_claude("writer", dict(WCFG, home=str(tmp), claude_bin=str(fake)), "prompt", {},
                          should_stop=lambda: polls.append(1) or len(polls) >= 2)
    finally:
        wl.CANCEL_POLL_S = saved
        shutil.rmtree(tmp, ignore_errors=True)
    assert r.get("cancelled") and not r["failed"] and r["secs"] < 15, r


def test_cancelled_task_is_closed_without_retry_or_handover():
    calls, rec = _handle(dict(FAIL, failed=False, cancelled=True, summary="RESULT: CANCELLED: …"))
    assert not _handover(calls) and rec is None, (calls, rec)
    assert not any(c[0] == "label" for c in calls), calls


def _due_at(now_iso, task):
    real = wl.now_utc
    wl.now_utc = lambda: wl.parse_iso(now_iso)
    try:
        return wl.is_due(task)
    finally:
        wl.now_utc = real


def test_bare_date_after_local_midnight_is_due():
    # the agent handed off with a bare dueDate "2026-10-09" -> 00:00 UTC, which is already morning in a zone east of UTC.
    task = {"due_date": "2026-10-09T00:00:00Z", "repeat_after": 0}
    assert _due_at("2026-10-08T22:30:00Z", task)


def test_bare_date_tomorrow_still_waits():
    task = {"due_date": "2026-10-10T00:00:00Z", "repeat_after": 0}
    assert not _due_at("2026-10-08T22:30:00Z", task)


def test_exact_time_in_future_still_waits():
    task = {"due_date": "2026-10-09T00:15:00Z", "repeat_after": 0}
    assert not _due_at("2026-10-08T22:30:00Z", task)


def test_recurring_midnight_task_keeps_its_time():
    task = {"due_date": "2026-10-09T00:00:00Z", "repeat_after": 86400}
    assert not _due_at("2026-10-08T22:30:00Z", task)


def test_past_due_and_empty_due_are_due():
    assert _due_at("2026-10-08T22:30:00Z", {"due_date": "2026-10-08T20:00:00Z"})
    assert _due_at("2026-10-08T22:30:00Z", {"due_date": "0001-01-01T00:00:00Z"})
    assert _due_at("2026-10-08T22:30:00Z", {"due_date": ""})


def _next_due_at(now_iso, task):
    real = wl.now_utc
    wl.now_utc = lambda: wl.parse_iso(now_iso)
    try:
        return wl.next_due(task)
    finally:
        wl.now_utc = real


def test_daily_recurrence_keeps_local_wall_clock_across_dst():
    # "12:00" local stays 12:00 local across DST; +86400 s in UTC would drift by an hour.
    t = {"due_date": "2026-10-24T09:00:00Z", "repeat_after": 86400}
    assert _next_due_at("2026-10-24T09:10:00Z", t) == "2026-10-25T10:00:00Z"   # 12:00 зимового
    t = {"due_date": "2027-03-27T10:00:00Z", "repeat_after": 86400}
    assert _next_due_at("2027-03-27T10:10:00Z", t) == "2027-03-28T09:00:00Z"   # 12:00 літнього
    # кілька пропущених днів — одразу на найближчий майбутній, той самий місцевий час
    t = {"due_date": "2026-10-20T09:00:00Z", "repeat_after": 86400}
    assert _next_due_at("2026-10-31T09:30:00Z", t) == "2026-10-31T10:00:00Z"   # 11:30 → сьогодні 12:00
    assert _next_due_at("2026-10-31T10:30:00Z", t) == "2026-11-01T10:00:00Z"


def test_due_in_future_and_subday_steps_unchanged():
    t = {"due_date": "2026-11-01T10:00:00Z", "repeat_after": 86400}
    assert _next_due_at("2026-10-31T11:00:00Z", t) == "2026-11-01T10:00:00Z"
    t = {"due_date": "2026-10-25T00:40:00Z", "repeat_after": 1200}             # 20-хвилинний крок
    assert _next_due_at("2026-10-25T00:50:00Z", t) == "2026-10-25T01:00:00Z"


def test_placeholder_in_angle_brackets_survives():
    # 15.10: «<назва файлу без розширення>» вирізали як HTML-тег → 12 відео з підписом «UA · ».
    task = {"id": 650, "title": "t",
            "description": "<p>Підпис до кожного готового: «UA · <назва файлу без розширення>»."
                           "<br/>Чат <strong>100200300</strong> &amp; reply</p>"}
    prompt = wl.build_prompt("writer", {}, task)
    assert "«UA · <назва файлу без розширення>»" in prompt
    assert "<p>" not in prompt and "<br/>" not in prompt and "<strong>" not in prompt
    assert "Чат 100200300 & reply" in prompt
    assert wl.task_text('<a href="https://x.y/z">лінк</a> <file name>') == "лінк <file name>"


def test_prompt_tells_worker_it_is_the_named_worker():
    # a note in the shared persona ("this is done by a separate worker, not this session") must not make the worker refuse.
    task = {"id": 7, "title": "Report 13:00", "description": "звіт"}
    assert "виконавець «report»" in wl.build_prompt("report", {}, task)
    p = wl.build_prompt("writer2", {"role": "writer"}, task)
    assert "`worker:writer`" in p and "«writer» — це ти" in p


def test_recurring_prompt_drops_old_worker_reports():
    # an old report in the description of a recurring task must not make the worker answer "already done".
    descr = ("<p>Щоденний звіт, 10 пунктів</p>\n\n--- виконавець «writer» 2026-11-12T15:09:03Z: ✅ RESULT: 10 з 10"
             "\n\n--- виконавець «writer» 2026-11-13T15:09:03Z: ⛔ FAILED")
    p = wl.build_prompt("writer", {}, {"id": 6, "title": "CA", "description": descr, "repeat_after": 86400})
    assert "Щоденний звіт, 10 пунктів\n--- кінець опису" in p and "2026-11-12" not in p and "2026-11-13" not in p
    once = wl.build_prompt("writer", {}, {"id": 9, "title": "One-off", "description": descr, "repeat_after": 0})
    assert "2026-11-12" in once and "2026-11-13" in once



def _recover(name, rec, task, assist=False, claim_by=None):
    """recover_interrupted() на одному обірваному записі → (vik calls, запис у стані, claims)."""
    tmp = Path(tempfile.mkdtemp())
    saved = (wl.AGENT_DIR, wl.STATE_DIR)
    try:
        wl.AGENT_DIR, wl.STATE_DIR = str(tmp), str(tmp / "state")
        wl.save_state(name, {"1246": rec})
        if claim_by:
            assert wl.claim(1246, claim_by)
        vik = ListVik([task] if task else [])
        vik.task = task or {}
        wl.recover_interrupted(name, {}, vik, {}, assist=assist)
        cp = Path(wl.STATE_DIR) / "claims.json"
        claims = json.load(open(cp, encoding="utf-8")) if cp.exists() else {}
        return vik.calls, wl.load_state(name).get("1246"), claims
    finally:
        wl.AGENT_DIR, wl.STATE_DIR = saved
        shutil.rmtree(tmp, ignore_errors=True)


LONG = {"id": 1246, "title": "Підготувати 2 документи", "repeat_after": 0, "done": False,
       "labels": [{"title": "worker:writer"}], "description": "задача для chat_id 100200300"}


def test_interrupted_assist_run_releases_claim_and_hands_task_to_primary():
    # an assist worker killed mid-run (OOM -> systemd stops the unit): claim released, task goes to the primary.
    # Захоплення висіло 2 год, спроби «почато» без кінця — задача стояла, доки агент не зняв її руками.
    calls, rec, claims = _recover("writer2", {"attempts": 1, "started": wl.iso(wl.now_utc())}, LONG,
                                  assist=True, claim_by="writer2")
    assert "1246" not in claims, claims                                  # захоплення знято
    assert rec["interrupted"] and rec["attempts"] == wl.MAX_ATTEMPTS, rec  # сам більше не бере
    assert not _handover(calls) and not any(c[0] == "label" for c in calls), calls
    upd = [c for c in calls if c[0] == "update"]
    assert upd and "звір із чатом" in upd[0][2]["description"], calls     # наступному — що могли надіслати
    st = {"1246": rec}
    assert wl.pick(ListVik([LONG]), "worker:writer", st, me="writer2") is None  # writer2 не бере
    assert _in_tmp_state(lambda: wl.pick(ListVik([LONG]), "worker:writer", {}, me="writer"))["id"] == 1246


def test_interrupted_primary_run_retries_later_then_goes_to_agent():
    now = wl.iso(wl.now_utc())
    calls, rec, _ = _recover("writer", {"attempts": 1, "started": now}, LONG)
    assert rec["retry_after"] > wl.iso(wl.now_utc()) and not _handover(calls), (calls, rec)
    calls, rec, _ = _recover("writer", {"attempts": 2, "started": now, "finished": "2026-11-04T01:20:00Z"}, LONG)
    assert len(_handover(calls)) == 1 and ("label", 1246, wl.NEEDS_ATTENTION) in calls, calls


def test_interrupted_run_of_closed_task_is_dropped():
    calls, rec, _ = _recover("writer2", {"attempts": 2, "started": "2026-11-04T00:28:19Z"},
                             dict(LONG, done=True), assist=True)
    assert rec is None and not _handover(calls), (calls, rec)


def test_finished_run_is_not_interrupted():
    assert not wl._interrupted({"attempts": 1, "started": "2026-11-04T01:18:17Z",
                                "finished": "2026-11-04T01:30:00Z"})
    assert wl._interrupted({"attempts": 1, "started": "2026-11-04T01:18:17Z"})
    assert not wl._interrupted({"attempts": 1, "retry_after": "2026-11-04T01:18:17Z"})

def test_old_or_escalated_interrupted_run_is_only_closed():
    # #917: обрив 23.10, задача вже з needs_attention — не слати агентові нову «⛔» через 12 днів.
    esc = dict(LONG, labels=[{"title": "worker:writer"}, {"title": wl.NEEDS_ATTENTION}])
    calls, rec, _ = _recover("writer", {"attempts": 2, "started": wl.iso(wl.now_utc())}, esc)
    assert rec["interrupted"] and not _handover(calls) and not calls, (calls, rec)
    calls, rec, _ = _recover("writer", {"attempts": 2, "started": "2026-10-23T16:06:08Z"}, LONG)
    assert rec["interrupted"] and not _handover(calls) and not calls, (calls, rec)
    assert wl.pick(ListVik([LONG]), "worker:writer", {"1246": rec}, me="writer") is None


def test_browser_session_per_worker_and_closed_after_task():
    # Chrome of workers used to live for days in a shared "default" session.
    seen = []

    def fake(cmd, **kw):
        seen.append((list(cmd), dict(kw.get("env") or {})))
        if cmd[-1] == "close":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise subprocess.TimeoutExpired(cmd, kw.get("timeout"), output=b"")
    real_which = wl.shutil.which
    wl.shutil.which = lambda exe, path=None: "/usr/bin/agent-browser" if exe == "agent-browser" else None
    try:
        r = _run_with(fake)
    finally:
        wl.shutil.which = real_which
    assert r["rc"] == 124, r
    assert [c[0] for c in seen][-1] == ["/usr/bin/agent-browser", "close"], seen
    for _, env in seen:
        assert env["AGENT_BROWSER_SESSION"] == "worker-writer", env.get("AGENT_BROWSER_SESSION")
        assert env["AGENT_BROWSER_IDLE_TIMEOUT_MS"] == wl.BROWSER_IDLE_MS


def test_no_agent_browser_no_close():
    seen = []

    def fake(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, stdout='{"result": "RESULT: ok"}', stderr="")
    real_which = wl.shutil.which
    wl.shutil.which = lambda exe, path=None: None
    try:
        r = _run_with(fake)
    finally:
        wl.shutil.which = real_which
    assert not r["failed"] and len(seen) == 1, (r, seen)

if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
    print("усі перевірки пройшли")
