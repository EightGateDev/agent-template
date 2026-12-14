"""fin_tax — строки. Дати перевірені на календарі 2026, а не виведені з памʼяті."""
from datetime import date

import tax
from test_tax_rates import BASE_2026


def _row(rows, kind, period):
    matches = [r for r in rows if r["kind"] == kind and r["period"] == period]
    assert len(matches) == 1, f"очікував рівно один рядок {kind}/{period}, знайшов {len(matches)}"
    return matches[0]


def test_business_day_shift_skips_the_weekend():
    assert tax._shift_to_business(date(2026, 8, 9)) == date(2026, 8, 10)   # неділя -> понеділок
    assert tax._shift_to_business(date(2026, 8, 10)) == date(2026, 8, 10)


def test_three_business_days_back_skips_the_weekend():
    assert tax._minus_business_days(date(2026, 8, 10), 3) == date(2026, 8, 5)


def test_group3_quarterly_declaration_is_forty_calendar_days_after_the_quarter():
    row = _row(tax.deadlines(2026, 3), "declaration_ep", "2026-Q2")
    assert row["statutory"] == "2026-08-09"     # 30.06 + 40 к.д., неділя
    assert row["business"] == "2026-08-10"
    assert row["remind_at"] == "2026-08-05"
    assert "40" in row["rule"]


def test_group3_payment_is_ten_days_after_the_declaration_deadline():
    row = _row(tax.deadlines(2026, 3), "payment_ep_vz", "2026-Q2")
    assert row["statutory"] == "2026-08-19"     # 50 к.д. після кварталу
    assert row["remind_at"] == "2026-08-14"


def test_esv_is_due_by_the_twentieth_of_the_month_after_the_quarter():
    row = _row(tax.deadlines(2026, 3), "esv", "2026-Q2")
    assert row["statutory"] == "2026-07-20"
    assert row["remind_at"] == "2026-07-15"


def test_annual_declaration_for_groups_one_and_two_is_sixty_days_after_the_year():
    row = _row(tax.deadlines(2026, 1), "declaration_ep_annual", "2025")
    assert row["statutory"] == "2026-03-01"     # 31.12.2025 + 60 к.д., неділя
    assert row["business"] == "2026-03-02"
    assert row["remind_at"] == "2026-02-25"


def test_monthly_obligation_is_one_recurring_task_not_twelve():
    rows = tax.deadlines(2026, 2)
    monthly = [r for r in rows if r["kind"] == "ep_vz_monthly"]
    assert len(monthly) == 1
    assert monthly[0]["recurrence"] == "rep:day-17"
    payload = tax.vikunja_payload(monthly[0])
    assert payload["repeat_after"] == 2592000 and payload["repeat_mode"] == 0


def test_quarterly_tasks_are_discrete_because_vikunja_has_no_quarterly_pattern():
    """parse_rep_label знає лише day-N і дні тижня; legacy repeat_after дрейфує 90/91/92."""
    rows = [r for r in tax.deadlines(2026, 3) if r["recurrence"] is None]
    assert rows, "квартальні строки мають бути дискретними"
    assert all(tax.vikunja_payload(r)["repeat_after"] == 0 for r in rows)


def test_group3_year_has_twelve_discrete_obligations():
    rows = tax.deadlines(2026, 3)
    assert len([r for r in rows if r["kind"] == "declaration_ep"]) == 4
    assert len([r for r in rows if r["kind"] == "payment_ep_vz"]) == 4
    assert len([r for r in rows if r["kind"] == "esv"]) == 4


def test_seed_title_is_deterministic_so_reseeding_creates_nothing():
    row = _row(tax.deadlines(2026, 3), "esv", "2026-Q2")
    title = tax.seed_title(row)
    assert title.startswith("[ПОДАТКИ 2026-Q2]")
    assert tax._already_seeded([title], title) is True
    assert tax._already_seeded(["щось інше"], title) is False


def test_seed_description_is_auditable_not_trust_me(tmp_path):
    conn = tax.connect(str(tmp_path / "ledger.db"))
    for key, value in BASE_2026.items():
        tax.set_rate(conn, 2026, key, value, "https://example.org/law", fetched_at="2026-07-29")
    report = tax.rates(conn, 2026, today=date(2026, 7, 29))
    row = _row(tax.deadlines(2026, 3), "esv", "2026-Q2")
    text = tax.seed_description(row, 570_702, report)
    assert "5 707.02" in text
    assert row["rule"] in text
    assert "https://example.org/law" in text
    assert "2026-07-29" in text
