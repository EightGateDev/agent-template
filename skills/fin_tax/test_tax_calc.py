"""fin_tax — розрахунок і попередження про ліміт. Фікстури детерміновані."""
import pytest

import tax
from test_tax_rates import BASE_2026


def test_group3_quarter_uses_income_percentages():
    result = tax.calc(BASE_2026, group=3, income_minor=12_000_000, months=3)
    assert result["ep_minor"] == 600_000        # 5% від 120 000 грн
    assert result["vz_minor"] == 120_000        # 1%
    assert result["esv_minor"] == 570_702       # 1 902,34 * 3
    assert result["total_minor"] == 1_290_702


def test_group3_vat_payer_pays_three_percent():
    assert tax.calc(BASE_2026, group=3, income_minor=12_000_000, months=3,
                    vat=True)["ep_minor"] == 360_000


def test_group2_pays_a_flat_monthly_ceiling_not_a_percentage():
    result = tax.calc(BASE_2026, group=2, months=3)
    assert result["ep_minor"] == 518_820        # 1 729,40 * 3
    assert result["vz_minor"] == 259_410        # 864,70 * 3
    assert result["esv_minor"] == 570_702


def test_a_local_council_rate_override_wins_for_groups_one_and_two():
    """«До 20%» — це стеля; місцева рада може встановити НИЖЧУ ставку."""
    result = tax.calc(BASE_2026, group=2, months=3, ep_override_minor=100_000)
    assert result["ep_minor"] == 300_000
    assert result["ep_is_ceiling"] is False


def test_calc_refuses_when_an_input_is_missing():
    incomplete = {k: v for k, v in BASE_2026.items() if k != "esv_pct_bp"}
    with pytest.raises(KeyError):
        tax.calc(incomplete, group=3, income_minor=1, months=1)


# ── ліміт ────────────────────────────────────────────────────────────────────

def test_limit_fixture_is_exact():
    result = tax.limits(limit_minor=1_009_104_900, used_minor=860_000_000, months_elapsed=9)
    assert result["used_pct"] == 85.22
    assert result["run_rate_annual_minor"] == 1_146_666_666
    assert result["projected_breach_month"] == 11
    assert result["status"] == "warn"


def test_thresholds():
    assert tax.limits(1_000_000, 500_000, 12)["status"] == "ok"       # 50%
    assert tax.limits(1_000_000, 720_000, 12)["status"] == "watch"    # 72%
    assert tax.limits(1_000_000, 850_000, 12)["status"] == "warn"     # 85%
    assert tax.limits(1_000_000, 960_000, 12)["status"] == "critical"  # 96%


def test_a_fast_run_rate_escalates_a_low_percentage_to_warn():
    """30% обігу за квартал — це темп на 120% річного ліміту. Мовчати не можна."""
    result = tax.limits(1_000_000, 300_000, 3)
    assert result["used_pct"] == 30.0
    assert result["projected_breach_month"] == 10
    assert result["status"] == "warn"


def test_no_months_elapsed_means_no_projection():
    result = tax.limits(1_000_000, 0, 0)
    assert result["projected_breach_month"] is None
    assert result["status"] == "ok"


def test_a_breach_beyond_december_is_not_reported_as_one():
    result = tax.limits(1_000_000, 100_000, 6)
    assert result["projected_breach_month"] is None
