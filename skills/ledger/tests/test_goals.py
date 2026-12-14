"""Ціль і бюджет: записати, порахувати факт проти ліміту, дати сигнал ЗАВЧАСНО.

Кейс, який це закриває: клієнт сказав «ціль — 45 000 ₴/міс», агент
відповів «Зафіксував ціль, записав» — і записати не було куди. Ціль жила в переписці,
доки не проскролилась, і жоден пізніший звіт її не згадав.
"""
from datetime import date, timedelta

import pytest

from ledgerlib import db, goals, writes


def _book(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    writes.upsert_account(conn, {"id": "monobank:a", "source": "monobank", "external_id": "a",
                                 "owner_scope": "personal", "title": "Чорна", "currency": "UAH",
                                 "is_own": 1})
    return conn


def _spend(conn, amount_major, day, base, category="Кафе і ресторани"):
    minor = int(amount_major * 100)
    writes.insert_api_rows(conn, [{
        "dedup_base": base, "source": "mono_api", "source_family": "monobank",
        "external_id": base, "account_id": "monobank:a", "booked_at": f"{day}T10:00:00Z",
        "booked_on": day, "amount_minor": -minor, "currency": "UAH",
        "counterparty_raw": "Кафе", "amount_base_minor": -minor, "base_currency": "UAH",
        "fx_rate_e8": 10 ** 8, "fx_source": "same", "category": category,
        "category_source": "rule"}])


# ---------------------------------------------------------------- goal

def test_a_goal_survives_the_conversation(tmp_path):
    conn = _book(tmp_path)
    goals.set_goal(conn, "spend_cap", "45 000", note="хочу вкластись")
    conn.close()
    again = db.open_ledger(str(tmp_path / "l.db"))
    g = goals.describe_goal(again)["goal"]
    assert g["amount_minor"] == 4_500_000 and g["note"] == "хочу вкластись"
    again.close()


def test_the_goal_reads_as_a_sentence(tmp_path):
    conn = _book(tmp_path)
    assert goals.set_goal(conn, "spend_cap", 45000)["goal"]["label"] == \
        "витрачати не більше 45000.00 UAH на місяць"
    conn.close()


def test_a_target_without_a_deadline_is_refused(tmp_path):
    """«Зібрати 200 тисяч» без дати не можна ні перевірити, ні нагадати про неї."""
    conn = _book(tmp_path)
    with pytest.raises(Exception) as e:
        goals.set_goal(conn, "target", 200000, period="once")
    assert getattr(e.value, "code", "") == "BAD_ARGS"
    conn.close()


def test_an_unparseable_amount_says_what_it_did_not_understand(tmp_path):
    conn = _book(tmp_path)
    with pytest.raises(Exception) as e:
        goals.set_goal(conn, "spend_cap", "багато")
    assert getattr(e.value, "code", "") == "BAD_ARGS"
    conn.close()


def test_clearing_a_goal_reports_whether_there_was_one(tmp_path):
    conn = _book(tmp_path)
    assert goals.clear_goal(conn)["cleared"] is False
    goals.set_goal(conn, "spend_cap", 1000)
    assert goals.clear_goal(conn)["cleared"] is True
    assert goals.describe_goal(conn)["goal"] is None
    conn.close()


# ---------------------------------------------------------------- budget

def test_a_budget_for_an_unknown_category_is_refused_with_the_list(tmp_path):
    conn = _book(tmp_path)
    with pytest.raises(Exception) as e:
        goals.set_budget(conn, "Кальян", 1000)
    assert "Продукти" in e.value.message
    conn.close()


def test_zero_removes_the_limit(tmp_path):
    conn = _book(tmp_path)
    goals.set_budget(conn, "Продукти", 10000)
    assert goals.set_budget(conn, "Продукти", 0)["removed"] is True
    assert goals.get_budget(conn) == {}
    conn.close()


# ---------------------------------------------------------------- status

def test_spending_counts_against_its_category_limit(tmp_path):
    conn = _book(tmp_path)
    goals.set_budget(conn, "Кафе і ресторани", 8000)
    _spend(conn, 3000, "2026-03-05", "a")
    row = goals.status(conn, "2026-03-01", "2026-03-31", day="2026-04-01")["budget"][0]
    assert row["used_minor"] == 300_000 and row["left_minor"] == 500_000
    assert row["share_pct"] == 37.5 and row["state"] == "ok"
    conn.close()


def test_going_over_the_limit_is_flagged(tmp_path):
    conn = _book(tmp_path)
    goals.set_budget(conn, "Кафе і ресторани", 2000)
    _spend(conn, 3000, "2026-03-05", "a")
    res = goals.status(conn, "2026-03-01", "2026-03-31", day="2026-04-01")
    assert res["budget"][0]["state"] == "over" and len(res["alerts"]) == 1
    conn.close()


def test_burning_the_limit_early_is_flagged_before_it_is_too_late(tmp_path):
    """Головний сенс: «попереду графіка» на 5-те число, а не «перевитрата» 31-го."""
    conn = _book(tmp_path)
    goals.set_budget(conn, "Кафе і ресторани", 10000)
    _spend(conn, 5000, "2026-03-02", "a")     # половина ліміту за 3 дні з 31
    res = goals.status(conn, "2026-03-01", "2026-03-31", day="2026-03-03")
    assert res["budget"][0]["state"] == "ahead"
    assert 0 < res["pace"] < 0.2
    conn.close()


def test_the_same_spending_late_in_the_month_is_normal(tmp_path):
    conn = _book(tmp_path)
    goals.set_budget(conn, "Кафе і ресторани", 10000)
    _spend(conn, 5000, "2026-03-02", "a")
    res = goals.status(conn, "2026-03-01", "2026-03-31", day="2026-03-25")
    assert res["budget"][0]["state"] == "ok"
    conn.close()


def test_a_finished_month_has_no_pace(tmp_path):
    conn = _book(tmp_path)
    res = goals.status(conn, "2026-03-01", "2026-03-31", day="2026-05-01")
    assert res["pace"] is None and res["days_gone"] == res["days_total"]
    conn.close()


def test_a_spend_cap_projects_the_month_from_the_pace(tmp_path):
    """8 000 за перші 8 днів → до кінця місяця вийде ~31 000, і це вже видно."""
    conn = _book(tmp_path)
    goals.set_goal(conn, "spend_cap", 20000)
    _spend(conn, 8000, "2026-03-03", "a")
    g = goals.status(conn, "2026-03-01", "2026-03-31", day="2026-03-08")["goal"]
    assert g["actual_minor"] == 800_000
    assert g["projected_minor"] > g["target_minor"] and g["on_track"] is False
    conn.close()


def test_an_income_goal_is_measured_the_other_way_round(tmp_path):
    conn = _book(tmp_path)
    goals.set_goal(conn, "income", 10000)
    writes.insert_api_rows(conn, [{
        "dedup_base": "in1", "source": "mono_api", "source_family": "monobank",
        "external_id": "in1", "account_id": "monobank:a", "booked_at": "2026-03-05T10:00:00Z",
        "booked_on": "2026-03-05", "amount_minor": 1_500_000, "currency": "UAH",
        "counterparty_raw": "Клієнт", "amount_base_minor": 1_500_000, "base_currency": "UAH",
        "fx_rate_e8": 10 ** 8, "fx_source": "same"}])
    g = goals.status(conn, "2026-03-01", "2026-03-31", day="2026-04-01")["goal"]
    assert g["actual_minor"] == 1_500_000 and g["on_track"] is True
    conn.close()


def test_transfers_to_self_never_count_against_the_goal(tmp_path):
    """Найважливіше з усього файлу: переказ собі не має валити ціль по витратах."""
    conn = _book(tmp_path)
    goals.set_goal(conn, "spend_cap", 1000)
    writes.insert_api_rows(conn, [{
        "dedup_base": "t1", "source": "mono_api", "source_family": "monobank",
        "external_id": "t1", "account_id": "monobank:a", "booked_at": "2026-03-05T10:00:00Z",
        "booked_on": "2026-03-05", "amount_minor": -5_000_000, "currency": "UAH",
        "counterparty_raw": "Іван Ф.", "amount_base_minor": -5_000_000, "base_currency": "UAH",
        "fx_rate_e8": 10 ** 8, "fx_source": "same", "is_internal": 1,
        "internal_source": "own_name"}])
    g = goals.status(conn, "2026-03-01", "2026-03-31", day="2026-04-01")["goal"]
    assert g["actual_minor"] == 0 and g["on_track"] is True
    conn.close()


def test_a_book_with_no_goal_and_no_budget_is_silent(tmp_path):
    conn = _book(tmp_path)
    today = date.today()
    res = goals.status(conn, (today - timedelta(days=5)).isoformat(), today.isoformat())
    assert res["goal"] is None and res["budget"] == [] and res["alerts"] == []
    conn.close()
