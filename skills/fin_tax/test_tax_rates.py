"""fin_tax — два числа з мережі, решта обчислюється. Жодної захардкодженої ставки."""
from datetime import date

import pytest

import tax

# Два числа з мережі (МЗП і ПМ) плюс множники та відсотки з ПКУ, у базисних пунктах.
# Усі опубліковані значення 2026 нижче — наслідок цих входів, не константи.
BASE_2026 = {
    "mzp_minor": 864700,
    "pm_pracezdatni_minor": 332800,
    "limit_g1_mult": 167, "limit_g2_mult": 834, "limit_g3_mult": 1167,
    "ep_g1_pct_bp": 1000, "ep_g2_pct_bp": 2000,
    "ep_g3_bp": 500, "ep_g3_vat_bp": 300,
    "esv_pct_bp": 2200, "vz_g12_pct_bp": 1000, "vz_g3_bp": 100,
}


@pytest.mark.parametrize("key,expected", [
    ("limit_g1_minor", 144_404_900),     # 1 444 049 грн
    ("limit_g2_minor", 721_159_800),     # 7 211 598 грн
    ("limit_g3_minor", 1_009_104_900),   # 10 091 049 грн
    ("ep_g1_max_minor", 33_280),         # 332,80 грн — до 10% ПМ
    ("ep_g2_max_minor", 172_940),        # 1 729,40 грн — до 20% МЗП
    ("esv_minor", 190_234),              # 1 902,34 грн — 22% МЗП
    ("vz_g12_minor", 86_470),            # 864,70 грн — 10% МЗП
])
def test_published_2026_values_are_derived_exactly(key, expected):
    assert tax.derive(BASE_2026)[key] == expected


def test_derivation_is_integer_only():
    for value in tax.derive(BASE_2026).values():
        assert isinstance(value, int)


def test_a_missing_input_refuses_to_derive_instead_of_defaulting():
    incomplete = {k: v for k, v in BASE_2026.items() if k != "esv_pct_bp"}
    with pytest.raises(KeyError, match="esv_pct_bp"):
        tax.derive(incomplete)


# ── свіжість ─────────────────────────────────────────────────────────────────

def test_never_fetched_is_missing():
    assert tax.status_for("mzp_minor", 2026, None, date(2026, 7, 29)) == "missing"


def test_a_base_value_fetched_before_the_year_started_is_stale():
    """Дістали до набрання чинності бюджетним законом — значення ще торішнє."""
    assert tax.status_for("mzp_minor", 2026, "2025-11-02", date(2026, 1, 15)) == "stale"


def test_a_base_value_older_than_thirty_days_is_stale():
    assert tax.status_for("mzp_minor", 2026, "2026-05-01", date(2026, 7, 29)) == "stale"


def test_a_fresh_base_value_is_fresh():
    assert tax.status_for("mzp_minor", 2026, "2026-07-20", date(2026, 7, 29)) == "fresh"


def test_pku_multipliers_get_a_long_ttl():
    assert tax.status_for("limit_g3_mult", 2026, "2026-03-01", date(2026, 7, 29)) == "fresh"
    assert tax.status_for("limit_g3_mult", 2026, "2025-10-01", date(2026, 7, 29)) == "stale"


# ── сховище ──────────────────────────────────────────────────────────────────

def test_rates_report_status_and_source_per_key(tmp_path):
    conn = tax.connect(str(tmp_path / "ledger.db"))
    tax.set_rate(conn, 2026, "mzp_minor", 864700,
                 "https://index.minfin.com.ua/ua/labour/salary/min/",
                 fetched_at="2026-07-29")
    report = tax.rates(conn, 2026, today=date(2026, 7, 29))
    assert report["mzp_minor"]["value"] == 864700
    assert report["mzp_minor"]["source_url"].startswith("https://index.minfin.com.ua")
    assert report["mzp_minor"]["fetched_at"] == "2026-07-29"
    assert report["pm_pracezdatni_minor"]["status"] == "missing"
    assert report["pm_pracezdatni_minor"]["value"] is None


def test_derived_keys_appear_only_when_all_their_inputs_are_present(tmp_path):
    conn = tax.connect(str(tmp_path / "ledger.db"))
    for key, value in BASE_2026.items():
        tax.set_rate(conn, 2026, key, value, "https://example.org/law",
                     fetched_at="2026-07-29")
    report = tax.rates(conn, 2026, today=date(2026, 7, 29))
    assert report["limit_g3_minor"]["value"] == 1_009_104_900
    assert report["limit_g3_minor"]["method"] == "derived"


# ── парсери джерел (офлайн, на збережених фрагментах) ────────────────────────

MINFIN_HTML = """
<table><tbody>
<tr><td>з 01.01.2026</td><td>8647</td></tr>
<tr><td>з 01.01.2025</td><td>8000</td></tr>
</tbody></table>
"""

PKU_TEXT = """
291.4. Суб'єкти господарювання, які застосовують спрощену систему оподаткування,
поділяються на такі групи платників єдиного податку:
1) перша група - фізичні особи - підприємці, які не використовують працю найманих осіб,
обсяг доходу яких протягом календарного року не перевищує 167 розмірів мінімальної
заробітної плати, встановленої законом на 1 січня податкового (звітного) року;
2) друга група - фізичні особи - підприємці, які здійснюють господарську діяльність з
надання послуг, за умови що обсяг доходу не перевищує 834 розміри мінімальної заробітної
плати, встановленої законом на 1 січня податкового (звітного) року;
3) третя група - фізичні особи - підприємці та юридичні особи, у яких протягом
календарного року обсяг доходу не перевищує 1167 розмірів мінімальної заробітної плати.
"""


def test_minimum_wage_is_parsed_from_the_minfin_table():
    assert tax._parse_mzp(MINFIN_HTML, 2026) == 864700
    assert tax._parse_mzp(MINFIN_HTML, 2025) == 800000


def test_pku_group_multipliers_are_parsed_in_the_right_order():
    assert tax._parse_pku_limits(PKU_TEXT) == {
        "limit_g1_mult": 167, "limit_g2_mult": 834, "limit_g3_mult": 1167}


# ── справжня розмітка Мінфіну (фікстура вище надто чиста) ────────
#
# Знято зі справжньої сторінки. Дві відмінності від чистої фікстури ламали б парсер
# мовчки, а не помилкою: сервер віддає СУТНІСТЬ `&nbsp;` (а не символ), і після зарплати
# в рядку йдуть ще дві колонки — приріст і відсоток.
MINFIN_LIVE = (
    "<table><tr><td>з &nbsp;01.01.2026</td><td>8647</td><td>647</td><td>8.1%</td>"
    "<td>52,00</td><td>4.00</td></tr>"
    "<tr><td>з &nbsp;01.01.2025 по &nbsp;31.12.2025</td><td>8000</td><td>0</td>"
    "<td>0%</td></tr></table>"
)


def test_the_live_minfin_row_survives_entities_and_neighbouring_columns():
    assert tax._parse_mzp(MINFIN_LIVE, 2026) == 864700     # не 864 764 780
    assert tax._parse_mzp(MINFIN_LIVE, 2025) == 800000


@pytest.mark.parametrize("cell", ["8647647", "10 000"])
def test_an_implausible_minimum_wage_is_refused_not_stored(cell):
    """Склеїло сусідню колонку або обрізало розділювач тисяч — краще відмова, ніж число."""
    with pytest.raises(ValueError, match="поза межами"):
        tax._parse_mzp(f"<td>з &nbsp;01.01.2026</td><td>{cell}</td>", 2026)


def test_a_gzipped_body_is_decompressed():
    """Без Accept-Encoding: gzip rada віддає 8.9 КБ заглушку, яка не декодується взагалі."""
    import gzip
    payload = "не перевищує 167 розмірів".encode("utf-8")
    assert tax._maybe_gunzip(gzip.compress(payload), "gzip") == payload
    assert tax._maybe_gunzip(payload, None) == payload
