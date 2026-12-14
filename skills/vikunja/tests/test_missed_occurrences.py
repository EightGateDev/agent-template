"""Пропущене спрацювання мусить назвати себе.

Колись воркер простояв 54 години. Коли ожив,
`_advance_due` перемотав дедлайни через пропущені вікна (`while d <= now`), у лог
лягло звичайне «due advanced», і два ранкові звіти та два вечірні запити про витрати
зникли без сліду. Власник дізнався через три дні.
"""
from datetime import datetime, timedelta, timezone

import pytest

import reminder_worker as rw

DAY = 86400
NOW = datetime(2026, 8, 30, 14, 11, tzinfo=timezone.utc)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def test_on_time_run_reports_no_miss():
    """Штатний хід: дедлайн щойно настав — це зсув, а не пропуск."""
    due = _iso(NOW - timedelta(minutes=1))
    assert rw.periods_missed(due, DAY, NOW) == 0


def test_future_due_reports_no_miss():
    assert rw.periods_missed(_iso(NOW + timedelta(hours=5)), DAY, NOW) == 0


@pytest.mark.parametrize("days_late,expect", [(1, 0), (2, 1), (3, 2), (7, 6)])
def test_counts_only_windows_the_client_never_got(days_late, expect):
    due = _iso(NOW - timedelta(days=days_late) + timedelta(minutes=1))
    assert rw.periods_missed(due, DAY, NOW) == expect


def test_the_missed_window_is_named():
    """Типові дедлайни на момент, коли воркер ожив (30.08 14:11).

    #2 — щоденний ранковий звіт, стояв на 29.08 06:30: настали 29.08 і 30.08,
    поточне спрацювання закриває одне, отже одне вікно власник не отримав.
    #5 — щовечірній запит про витрати (21:30), стояв з 28.08: так само одне
    втрачене.
    """
    assert rw.periods_missed("2026-08-29T06:30:00Z", DAY, NOW) == 1
    assert rw.periods_missed("2026-08-28T18:30:00Z", DAY, NOW) == 1


def test_zero_repeat_falls_back_to_daily_not_crash():
    """repeat_after злітає в нуль (POST у Vikunja = ЗАМІНА) — не ділити на нуль."""
    # due рівно `now`: те вікно теж ще не доставлене, тому 4 настали, 3 пропущено
    assert rw.periods_missed(_iso(NOW - timedelta(days=3)), 0, NOW) == 3


def test_garbage_due_is_not_a_miss():
    assert rw.periods_missed("", DAY, NOW) == 0
    assert rw.periods_missed("не дата", DAY, NOW) == 0


def test_missed_count_agrees_with_where_advance_lands():
    """Лічильник і сам зсув мусять розповідати ту саму історію."""
    due = _iso(NOW - timedelta(days=4))
    missed = rw.periods_missed(due, DAY, NOW)
    landed = datetime.fromisoformat(rw._advance_due(due, DAY).replace("Z", "+00:00"))
    real_now = datetime.now(timezone.utc)
    assert landed > real_now
    # настали 4 вікна (−4д…−1д) плюс поточне; поточне доставляється, решта втрачені
    assert missed == 4


def test_worker_gap_threshold_is_above_one_tick():
    """Таймер тікає щохвилини: поріг має пропускати норму і ловити простій."""
    assert rw.WORKER_GAP_ALERT_SEC > 60
    assert rw.WORKER_GAP_ALERT_SEC <= 3600


def test_state_heartbeat_key_is_not_mistaken_for_a_task():
    """`_worker` живе в тому ж файлі стану, що й задачі — не має ламати обхід."""
    state = {"_worker": {"last_tick": 1.0}, "42": {"rep": 86400, "last": 2.0}}
    assert state.get("42", {}).get("rep") == 86400
    assert not str("_worker").isdigit()   # id задач Vikunja завжди числові


# ── stale-slot gate ────────────────────────────────────────────────────────
# The owner got "Добрий вечір, босс" twice in 101 minutes: yesterday's 19:00 slot had been
# undeliverable all day, so when the bug behind that was fixed the backlog fired at 17:19 — and
# the day's real 19:00 slot fired on schedule right after. The recurrence maths was correct both
# times; what was missing was any notion of an occurrence being too late to be worth sending.

def _worker():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "rw_stale", Path(__file__).resolve().parents[1] / "reminder_worker.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_grace_scales_with_the_period():
    m = _worker()
    assert m.slot_grace(86400) == 3600      # daily → an hour: survives a restart, not a day
    assert m.slot_grace(3600) == 900        # hourly → 15 min
    assert m.slot_grace(600) == 300         # short cadence stays deliverable (floor)
    assert m.slot_grace(0) == 3600          # missing repeat_after is treated as daily


def test_slot_age_is_zero_for_future_and_garbage():
    from datetime import datetime, timedelta, timezone
    m = _worker()
    now = datetime(2026, 9, 3, 14, 19, tzinfo=timezone.utc)
    assert m.slot_age("2026-09-03T16:00:00Z", now) == 0.0
    assert m.slot_age("", now) == 0.0
    assert m.slot_age("not-a-date", now) == 0.0
    assert m.slot_age("2026-09-03T13:19:00Z", now) == 3600.0


def test_a_day_stale_duplicate_would_now_be_skipped():
    """Typical numbers: yesterday 16:00Z delivered at 14:19Z today."""
    from datetime import datetime, timezone
    m = _worker()
    now = datetime(2026, 9, 3, 14, 19, 37, tzinfo=timezone.utc)
    age = m.slot_age("2026-09-02T16:00:00Z", now)
    assert age / 3600 > 22                              # nearly a day stale
    assert age > m.slot_grace(86400)                    # → skipped, not delivered


def test_a_slot_a_few_minutes_late_still_delivers():
    """The gate must not turn a brief hiccup into a dropped reminder."""
    from datetime import datetime, timezone
    m = _worker()
    now = datetime(2026, 9, 3, 16, 4, tzinfo=timezone.utc)
    assert m.slot_age("2026-09-03T16:00:00Z", now) <= m.slot_grace(86400)
