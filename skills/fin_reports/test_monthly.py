"""Місячний звіт: шаблон, який не залежить від настрою моделі.

Тести тримають дві речі: (1) розділи стоять у ФІКСОВАНОМУ порядку і з'являються за
однаковими правилами; (2) перекази між власними рахунками названі ВГОЛОС, а не мовчки
зникли з підсумку — саме мовчазне зникнення розходиться з банківським додатком і вбиває
довіру до чисел.
"""
import monthly


def _data(**over):
    """Мінімальний, але повний `collect()`-подібний словник."""
    base = {
        "anchor": "2026-08", "month": "серпень 2026", "from": "2026-08-01",
        "to": "2026-08-31", "prev_anchor": "2026-07", "prev_month": "липень 2026",
        "prev_month_gen": "липня 2026", "currency": "UAH", "generated_on": "2026-09-01",
        "out_by_category": {"Продукти": 500_000, "Кафе і ресторани": 300_000},
        "in_by_category": {"Дохід ФОП": 9_000_000},
        "prev_out_by_category": {"Продукти": 400_000},
        "prev_in_by_category": {"Дохід ФОП": 8_000_000},
        "total_out_minor": 800_000, "total_in_minor": 9_000_000,
        "prev_out_minor": 400_000, "prev_in_minor": 8_000_000,
        "top_merchants": [], "top_spends": [], "top_incomes": [],
        "internal_count": 0, "internal_rows": 0, "internal_minor": 0,
        "uncategorised_count": 0, "uncategorised_minor": 0, "unconverted_count": 0,
        "tx_count": 12, "balances": [], "balance_total": None, "cashflow": [],
        "budget": [], "goal": None, "alerts": [], "turnover": None,
    }
    base.update(over)
    return base


# ---------------------------------------------------------------- період

def test_the_month_report_defaults_to_the_month_that_has_ended():
    """«Звіт за місяць» 3 вересня — це серпень, а не недожитий вересень."""
    from datetime import date
    assert monthly.last_closed_month(date(2026, 9, 3)) == "2026-08"
    assert monthly.last_closed_month(date(2026, 1, 2)) == "2025-12"


def test_february_bounds_come_from_the_calendar():
    assert monthly.month_bounds("2024-02") == ("2024-02-01", "2024-02-29")
    assert monthly.month_bounds("2026-02") == ("2026-02-01", "2026-02-28")


def test_the_previous_month_crosses_the_year():
    assert monthly.previous_month("2026-01") == "2025-12"


def test_the_genitive_month_is_used_where_ukrainian_needs_it():
    assert monthly.month_name_ua("2026-07") == "липень 2026"
    assert monthly.month_name_ua("2026-07", genitive=True) == "липня 2026"


# ---------------------------------------------------------------- мова

def test_operations_are_counted_in_ukrainian():
    assert monthly.ops(1) == "1 операція"
    assert monthly.ops(3) == "3 операції"
    assert monthly.ops(5) == "5 операцій"
    assert monthly.ops(11) == "11 операцій"      # 11-14 — виняток, не «одинадцять операція»
    assert monthly.ops(22) == "22 операції"


def test_money_shows_a_currency_symbol_not_a_code():
    text = monthly.render_text(_data())
    assert "₴" in text and "UAH" not in text


# ---------------------------------------------------------------- структура

def test_sections_appear_in_the_fixed_order():
    text = monthly.render_text(_data(
        goal={"kind": "spend_cap", "label": "x", "target_minor": 1_000_000,
              "actual_minor": 800_000, "diff_minor": -200_000, "on_track": True,
              "note": None, "deadline": None},
        budget=[{"category": "Продукти", "limit_minor": 600_000, "used_minor": 500_000,
                 "left_minor": 100_000, "share_pct": 83.3, "state": "ok"}],
        top_spends=[{"day": "2026-08-12", "name": "Comfy", "minor": 500_000,
                     "category": "Техніка"}]))
    order = ["*Підсумок*", "*Куди пішли гроші*", "*Що змінилось", "*Найбільші витрати*",
             "*Фінансова ціль*", "*Бюджет по категоріях*", "*Що важливо знати*"]
    positions = [text.index(s) for s in order]
    assert positions == sorted(positions), text


def test_an_empty_section_is_omitted_not_left_blank():
    text = monthly.render_text(_data())
    assert "*Фінансова ціль*" not in text and "*Бюджет" not in text
    assert "*Найбільші витрати*" not in text
    assert "*Підсумок*" in text                      # а обов'язкові — на місці


def test_the_closing_section_is_always_there():
    """«Що важливо знати» — єдиний розділ без умов: там живе застереження про курс."""
    text = monthly.render_text(_data())
    assert text.rstrip().endswith("на дату кожної операції.")


# ---------------------------------------------------------------- перекази

def test_transfers_to_self_are_named_out_loud():
    text = monthly.render_text(_data(internal_count=3, internal_minor=5_000_000))
    assert "Перекази між твоїми ж рахунками: 3 операції на 50 000,00 ₴" in text
    assert "НЕ враховані" in text


def test_no_transfers_no_line():
    assert "Перекази між твоїми" not in monthly.render_text(_data())


def test_the_transfer_line_explains_the_gap_with_the_bank_app():
    """Клієнт бачить у банку більшу суму — рядок мусить сам пояснювати різницю."""
    text = monthly.render_text(_data(internal_count=1, internal_minor=2_000_000))
    assert "«списано» в банку" in text


# ---------------------------------------------------------------- зміни

def test_a_new_category_is_reported_as_new_not_as_infinite_growth():
    text = monthly.render_text(_data(
        out_by_category={"Техніка": 1_890_000}, prev_out_by_category={},
        total_out_minor=1_890_000, prev_out_minor=0))
    assert "Техніка: нова стаття" in text


def test_a_category_that_disappeared_is_reported():
    text = monthly.render_text(_data(
        out_by_category={}, prev_out_by_category={"Подорожі": 1_000_000},
        total_out_minor=0, prev_out_minor=1_000_000))
    assert "Подорожі: зникла" in text


def test_a_tiny_change_is_not_news():
    text = monthly.render_text(_data(
        out_by_category={"Продукти": 400_500}, prev_out_by_category={"Продукти": 400_000},
        total_out_minor=400_500, prev_out_minor=400_000))
    assert "*Що змінилось" not in text


def test_a_month_with_no_previous_data_does_not_divide_by_zero():
    text = monthly.render_text(_data(prev_out_minor=0, prev_in_minor=0,
                                     prev_out_by_category={}, prev_in_by_category={}))
    assert "%" not in text.split("*Куди пішли гроші*")[0].split("Надійшло")[1][:40]


# ---------------------------------------------------------------- ціль і бюджет

def test_a_missed_goal_states_the_overshoot():
    text = monthly.render_text(_data(goal={
        "kind": "spend_cap", "label": "x", "target_minor": 4_500_000,
        "actual_minor": 6_120_000, "diff_minor": 1_620_000, "on_track": False,
        "note": None, "deadline": None}))
    assert "⚠️" in text and "перевищення 16 200,00 ₴" in text


def test_budget_states_are_colour_coded():
    text = monthly.render_text(_data(budget=[
        {"category": "Кафе і ресторани", "limit_minor": 600_000, "used_minor": 790_000,
         "left_minor": -190_000, "share_pct": 131.7, "state": "over"},
        {"category": "Продукти", "limit_minor": 600_000, "used_minor": 470_000,
         "left_minor": 130_000, "share_pct": 78.3, "state": "ok"}]))
    assert "🔴 Кафе і ресторани" in text and "🟢 Продукти" in text


def test_pdf_payload_keeps_the_comparison_column():
    lines, table = monthly.pdf_payload(_data())
    assert table[0][-1] == "Було (2026-07)"
    assert any("Витрачено" in ln for ln in lines)


# ---------------------------------------------------------------- шаблон 28.09: ТОП-5, доходи, діаграма

SEVEN = {"Продукти": 700_000, "Кафе і ресторани": 600_000, "Транспорт": 500_000,
         "Житло": 400_000, "Здоровʼя": 300_000, "Одяг": 200_000, "Підписки": 100_000}


def test_spending_shows_the_top_five_and_folds_the_rest():
    text = monthly.render_text(_data(out_by_category=SEVEN, total_out_minor=2_800_000))
    block = text.split("*Куди пішли гроші*")[1].split("\n\n")[0]
    assert "Здоровʼя" in block and "Одяг" not in block and "Підписки" not in block
    assert "Решта (2 категорії) — 3 000,00" in block


def test_income_by_category_has_its_own_section_right_after_spending():
    """До 28.09 доходи збирались, але в текст не потрапляли — лише три найбільші надходження."""
    text = monthly.render_text(_data(
        in_by_category={"Дохід ФОП": 9_000_000, "Повернення": 50_000},
        prev_in_by_category={"Дохід ФОП": 8_000_000}, total_in_minor=9_050_000))
    assert text.index("*Куди пішли гроші*") < text.index("*Звідки прийшли гроші*") \
        < text.index("*Що важливо знати*")
    block = text.split("*Звідки прийшли гроші*")[1].split("\n\n")[0]
    assert "Дохід ФОП — *90 000,00* · ↑ 10 000,00 ₴ (+12%)" in block
    assert "Повернення — *500,00*" in block


def test_no_income_no_income_section():
    text = monthly.render_text(_data(in_by_category={}, total_in_minor=0))
    assert "*Звідки прийшли гроші*" not in text


def test_transfers_to_self_stand_in_the_summary_as_a_movement():
    """«Показувати в балансі як переміщення» — поруч із витратами, а не лише примітка."""
    text = monthly.render_text(_data(internal_count=4, internal_minor=4_270_000))
    summary = text.split("*Підсумок*")[1].split("\n\n")[0]
    assert "Між своїми рахунками: 42 700,00 ₴ — переміщення, не витрата й не дохід" in summary


def test_rows_without_a_rate_name_their_currency_and_invite_a_rate():
    text = monthly.render_text(_data(unconverted_count=2, unconverted_currencies=["BTC"]))
    assert "Без курсу на дату: 2 операції (BTC) — вони НЕ входять у підсумок." in text
    assert "Назви свій курс" in text


def test_the_client_rate_is_named_and_the_nbu_line_covers_only_the_rest():
    text = monthly.render_text(_data(client_rate_count=3,
                                     client_rates=[{"currency": "USD", "rate": "45,2"}]))
    assert "За твоїм курсом, а не НБУ: 3 операції (USD 45,2)." in text
    assert text.rstrip().endswith("Решту валютних операцій переведено за курсом НБУ на дату "
                                  "кожної операції.")


def test_pdf_lists_income_categories_with_last_month():
    lines, _ = monthly.pdf_payload(_data())
    assert "Надходження за категоріями:" in lines
    assert any(ln.startswith("• Дохід ФОП — 90 000,00 ₴ (було 80 000,00 ₴") for ln in lines)


def test_the_chart_compares_this_month_with_the_last(tmp_path):
    import pytest
    pytest.importorskip("matplotlib")
    out = monthly.render_month_chart(_data(out_by_category=SEVEN), tmp_path / "c.png")
    assert out is not None and out.exists() and out.stat().st_size > 5_000


def test_one_category_is_not_worth_a_chart(tmp_path):
    assert monthly.render_month_chart(_data(out_by_category={"Продукти": 1}),
                                      tmp_path / "c.png") is None


def test_the_chart_lands_inside_the_pdf(tmp_path):
    import pytest
    pytest.importorskip("matplotlib")
    pytest.importorskip("reportlab")
    from report import render_pdf
    d = _data(out_by_category=SEVEN)
    chart = monthly.render_month_chart(d, tmp_path / "c.png")
    lines, table = monthly.pdf_payload(d)
    with_chart = render_pdf(tmp_path / "a.pdf", "t", lines, table,
                            images=[{"path": str(chart), "width_mm": 170}])
    without = render_pdf(tmp_path / "b.pdf", "t", lines, table)
    assert with_chart.stat().st_size > without.stat().st_size + 5_000


# ---------------------------------------------------------------- нерозібране і неповний минулий місяць

def test_uncategorised_is_not_ranked_as_a_category():
    """Коли «Без категорії» було 95–100% витрат, воно не відкриває ТОП."""
    text = monthly.render_text(_data(
        out_by_category={"Без категорії": 9_000_000, "Житло": 500_000, "Продукти": 500_000},
        prev_out_by_category={"Без категорії": 1_000_000}, total_out_minor=10_000_000))
    block = text.split("*Куди пішли гроші*")[1].split("\n\n")[0]
    lines = block.strip().splitlines()
    assert "Житло" in lines[0]
    assert lines[-1].endswith("Ще не розібрано по категоріях — 90 000,00")
    assert "90.0%" in lines[-1] and "Без категорії" not in block


def test_more_uncategorised_is_not_news_about_spending():
    text = monthly.render_text(_data(
        out_by_category={"Без категорії": 9_000_000}, prev_out_by_category={"Без категорії": 1},
        total_out_minor=9_000_000))
    assert "*Що змінилось" not in text


def test_no_comparison_against_a_month_the_book_never_saw():
    """Книга з 03.08 — «↑ на 1 097 047 ₴ проти липня» було б порівнянням із порожнечею."""
    text = monthly.render_text(_data(book_from="2026-08-03", prev_complete=False,
                                     month_complete=False))
    assert "↑" not in text and "↓" not in text and "*Що змінилось" not in text
    assert "Порівняння з липня 2026 немає: книга веде облік з 03.08.2026" in text
    assert "Цей місяць у книзі теж неповний — операції з 03.08." in text


def test_a_complete_previous_month_is_compared():
    text = monthly.render_text(_data(book_from="2026-07-01", prev_complete=True,
                                     month_complete=True))
    assert "↑" in text and "Порівняння з" not in text


def test_the_chart_ignores_uncategorised_and_needs_two_real_categories(tmp_path):
    d = _data(out_by_category={"Без категорії": 9_000_000, "Житло": 500_000})
    assert monthly.render_month_chart(d, tmp_path / "c.png") is None


def test_the_chart_without_a_previous_month_draws_one_series(tmp_path):
    import pytest
    pytest.importorskip("matplotlib")
    d = _data(out_by_category=SEVEN, prev_complete=False)
    assert monthly.render_month_chart(d, tmp_path / "c.png") is not None
