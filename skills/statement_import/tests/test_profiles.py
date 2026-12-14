"""Профілі банків: структура пінеться тестом, а не памʼяттю."""
import probe
import pytest
from profiles import (binance_csv, clientbank, generic_table, mono_csv, privat24_personal,
                      ua_personal, wise_csv)


def _csv(tmp_path, name, text, encoding="utf-8"):
    p = tmp_path / name
    p.write_text(text, encoding=encoding)
    return probe.probe(p)


# ---------------------------------------------------------------- Privat24 personal

# Eight POSITIONAL columns, no reliable header text — confirmed against
# leonid-shevtsov/privatbank2csv, which parses the same export with Roo::Excel.
PRIVAT_ROWS = [
    ["Виписка по картці"],
    [],
    ["01.03.2026 14:05", "4149*1234", "SILPO 4521 KYIV UA", "-249,00", "UAH",
     "-249,00", "UAH", "12 345,67"],
    ["02.03.2026", "4149*1234", "AMAZON.COM", "-1 200,00", "UAH",
     "-28,50", "USD", "11 145,67"],
]


def test_privat24_personal_maps_by_position():
    res = privat24_personal.map_rows(PRIVAT_ROWS, tz="Europe/Kyiv")
    assert len(res.rows) == 2
    first = res.rows[0]
    assert first["booked_on"] == "2026-03-01"
    assert first["amount_minor"] == -24900
    assert first["currency"] == "UAH"
    assert first["counterparty_raw"] == "SILPO 4521 KYIV UA"
    assert first["balance_after_minor"] == 1234567


def test_privat24_personal_derives_the_implied_rate():
    """Columns 3-6 give BOTH currencies by name, so the rate the client actually paid
    is right there — better than the NBU's official rate for that day."""
    res = privat24_personal.map_rows(PRIVAT_ROWS, tz="Europe/Kyiv")
    usd = res.rows[1]
    assert usd["op_amount_minor"] == -2850 and usd["op_currency"] == "USD"
    assert usd["fx_source"] == "implied"
    # 1200.00 UAH / 28.50 USD = 42.105263... UAH per USD
    assert 4_210_000_000 < usd["fx_rate_e8"] < 4_211_000_000


def test_privat24_personal_skips_rows_whose_date_cell_is_not_a_date():
    rows = PRIVAT_ROWS + [["Всього", "", "", "-1 449,00", "UAH", "", "", ""]]
    assert len(privat24_personal.map_rows(rows, tz="Europe/Kyiv").rows) == 2


def test_privat24_personal_does_not_leak_the_card_column_into_the_ledger_row(tmp_path):
    """`card` is a parse-time carrier for the account hint; a stray key would reach
    writes._values() as an unknown column."""
    class P:
        kind = "xls"
        rows = PRIVAT_ROWS
        sheet_names: list = []

    res = privat24_personal.PROFILE.parse(P(), tz="Europe/Kyiv")
    assert all("card" not in r for r in res.rows)
    assert res.account_hint["masked_pan"] == "4149*1234"


# ---------------------------------------------------------------- client-bank (Oschad / Privat business)

CLIENTBANK = (
    "ndoc;dt;acccli;namecli;okpocor;acccor;namecor;dk;summa;nazn;val\n"
    "17;01.03.2026;UA111;ФОП Іваненко;12345678;UA999;ТОВ Ромашка;1;5000,00;Оплата за послуги;UAH\n"
    "18;02.03.2026;UA111;ФОП Іваненко;87654321;UA888;ТОВ Лютик;0;1200,50;Оренда;UAH\n"
)


def test_clientbank_dk_polarity_credit_is_incoming(tmp_path):
    """CorpLight documents 0 = debit, 1 = credit. It is a PER-PROFILE constant because
    other banks invert it."""
    p = _csv(tmp_path, "vyp.csv", CLIENTBANK)
    res = clientbank.OSCHAD.parse(p, tz="Europe/Kyiv")
    assert [r["amount_minor"] for r in res.rows] == [500000, -120050]
    assert res.rows[0]["counterparty_tax_id"] == "12345678"
    assert res.rows[0]["counterparty_iban"] == "UA999"
    assert res.rows[0]["comment"] == "Оплата за послуги"
    assert res.rows[0]["doc_ref"] == "17"


def test_clientbank_sniffs_above_threshold(tmp_path):
    p = _csv(tmp_path, "vyp.csv", CLIENTBANK)
    assert clientbank.OSCHAD.sniff(p) >= 60


def test_the_two_clientbank_profiles_do_not_tie_in_auto(tmp_path):
    """Identical field sets would make every client-bank file AMBIGUOUS_FORMAT."""
    p = _csv(tmp_path, "vyp.csv", CLIENTBANK)
    assert clientbank.OSCHAD.sniff(p) > clientbank.PRIVAT24_BUSINESS.sniff(p)
    assert clientbank.PRIVAT24_BUSINESS.sniff(p) < 60
    # …and it is still reachable, with the right source_family, when the agent knows
    assert clientbank.PRIVAT24_BUSINESS.parse(p, tz="Europe/Kyiv").rows[0]["amount_minor"] == 500000
    assert clientbank.PRIVAT24_BUSINESS.source_family == "privatbank"


def test_clientbank_reads_cp1251(tmp_path):
    p = _csv(tmp_path, "vyp.csv", CLIENTBANK, encoding="cp1251")
    res = clientbank.OSCHAD.parse(p, tz="Europe/Kyiv")
    assert res.rows[0]["counterparty_raw"] == "ТОВ Ромашка"


def test_clientbank_account_hint_carries_the_client_iban(tmp_path):
    p = _csv(tmp_path, "vyp.csv", CLIENTBANK)
    hint = clientbank.OSCHAD.parse(p, tz="Europe/Kyiv").account_hint
    assert hint["external_id"] == "UA111" and hint["owner_scope"] == "fop"


# ---------------------------------------------------------------- monobank CSV

MONO_CSV = (
    "Дата i час операції;Опис операції;MCC;Сума в валюті картки (UAH);"
    "Сума в валюті операції;Валюта;Курс;Сума комісії (UAH);Кешбек (UAH);Залишок після операції\n"
    "01.03.2026 14:05:09;SILPO 4521 KYIV UA;5411;-249.00;-249.00;UAH;—;0.00;2.49;12345.67\n"
)


def test_mono_csv_header_has_a_latin_i_and_still_matches(tmp_path):
    p = _csv(tmp_path, "mono.csv", MONO_CSV)
    assert mono_csv.PROFILE.sniff(p) >= 60
    res = mono_csv.PROFILE.parse(p, tz="Europe/Kyiv")
    assert res.rows[0]["amount_minor"] == -24900
    assert res.rows[0]["mcc"] == 5411
    assert res.rows[0]["cashback_minor"] == 249
    assert res.rows[0]["balance_after_minor"] == 1234567


def test_mono_csv_lands_in_the_same_family_as_the_api(tmp_path):
    """mono_api and mono_csv must share source_family or importing the CSV for a month
    already synced doubles it."""
    assert mono_csv.PROFILE.source_family == "monobank"


def test_mono_csv_reads_the_card_currency_out_of_the_header(tmp_path):
    """The amount column is headed 'Сума в валюті картки (USD)' on a dollar card; taking
    UAH on faith would convert every row at the wrong rate."""
    p = _csv(tmp_path, "mono.csv", MONO_CSV.replace("картки (UAH)", "картки (USD)"))
    res = mono_csv.PROFILE.parse(p, tz="Europe/Kyiv")
    assert res.rows[0]["currency"] == "USD"


# ---------------------------------------------------------------- Sense / Універсал (§4.6)

SENSE_CSV = (
    "АТ «Сенс Банк» — виписка по картковому рахунку\n"
    "Період: 01.03.2026 - 31.03.2026\n"
    "\n"
    "Дата операції;Опис операції;Сума;Валюта;Залишок\n"
    "01.03.2026 14:05;SILPO 4521 KYIV UA;-249,00;UAH;12 345,67\n"
    "02.03.2026;Зарахування зарплати;25 000,00;UAH;37 345,67\n"
)

UNIVERSAL_CSV = (
    "АТ «УНІВЕРСАЛ БАНК» — виписка по рахунку\n"
    "Період: 01.03.2026 - 31.03.2026\n"
    "\n"
    "Дата;Деталі операції;Сума;Валюта;Залишок\n"
    "01.03.2026;ATB MARKET KYIV;-310,50;UAH;5 000,00\n"
    "02.03.2026;Переказ від Іваненко І.І.;1 200,00;UAH;6 200,00\n"
)


def test_sense_parses_and_keeps_its_own_family(tmp_path):
    p = _csv(tmp_path, "sense.csv", SENSE_CSV)
    assert ua_personal.SENSE.sniff(p) >= 60
    res = ua_personal.SENSE.parse(p, tz="Europe/Kyiv")
    assert [r["amount_minor"] for r in res.rows] == [-24900, 2_500_000]
    assert res.rows[0]["counterparty_raw"] == "SILPO 4521 KYIV UA"
    assert res.rows[0]["balance_after_minor"] == 1234567
    assert res.period == {"from": "2026-03-01", "to": "2026-03-02"}
    # Own source_family, like oschad: dedup_base_file takes the family, so two
    # import-only banks sharing 'import' would reconcile against each other.
    assert ua_personal.SENSE.source_family == "sense"


def test_universal_parses_its_own_header_wording(tmp_path):
    p = _csv(tmp_path, "univ.csv", UNIVERSAL_CSV)
    assert ua_personal.UNIVERSAL.sniff(p) >= 60
    res = ua_personal.UNIVERSAL.parse(p, tz="Europe/Kyiv")
    assert [r["amount_minor"] for r in res.rows] == [-31050, 120000]
    assert res.rows[1]["counterparty_raw"] == "Переказ від Іваненко І.І."
    assert ua_personal.UNIVERSAL.source_family == "universal"


def test_the_same_table_without_a_bank_name_is_not_claimed(tmp_path):
    """Дата/сума/опис без назви банку — це рівно робота generic_table. Оголосити
    його Sense означало б поставити чужий source_family на виписку Ощаду."""
    p = _csv(tmp_path, "any.csv", SENSE_CSV.split("\n", 2)[2])   # drop the title block
    assert ua_personal.SENSE.sniff(p) == 0
    assert ua_personal.UNIVERSAL.sniff(p) == 0


def test_a_monobank_export_is_never_claimed_by_universal_bank(tmp_path):
    """Універсал Банк — банк-емітент monobank, і його назва СТОЇТЬ на виписках
    monobank. Без анти-маркера кожен monobank-CSV сів би під source_family
    'universal' і перестав дедуплікуватись проти API-синку."""
    text = "АТ «УНІВЕРСАЛ БАНК»\n" + MONO_CSV
    p = _csv(tmp_path, "mono.csv", text)
    assert ua_personal.UNIVERSAL.sniff(p) == 0
    assert mono_csv.PROFILE.sniff(p) >= 60


def test_sense_and_universal_do_not_tie_with_each_other(tmp_path):
    """Нічия в auto → AMBIGUOUS_FORMAT на кожній виписці."""
    p = _csv(tmp_path, "sense.csv", SENSE_CSV)
    assert ua_personal.SENSE.sniff(p) > ua_personal.UNIVERSAL.sniff(p)
    p2 = _csv(tmp_path, "univ.csv", UNIVERSAL_CSV)
    assert ua_personal.UNIVERSAL.sniff(p2) > ua_personal.SENSE.sniff(p2)


def test_the_former_alfa_bank_naming_still_matches(tmp_path):
    """Sense Bank був Альфа-Банком; експорти, збережені клієнтом раніше, і досі
    так підписані. Клієнт не має чути «формат не впізнав» через ребрендинг."""
    p = _csv(tmp_path, "alfa.csv", SENSE_CSV.replace("АТ «Сенс Банк»", "АТ «Альфа-Банк»"))
    assert ua_personal.SENSE.sniff(p) >= 60


# ---------------------------------------------------------------- Wise CSV

WISE_CSV = (
    "TransferWise ID,Date,Amount,Currency,Description,Payment Reference,Running Balance,"
    "Exchange From,Exchange To,Exchange Rate,Payer Name,Payee Name,Payee Account Number,"
    "Merchant,Card Last Four Digits,Card Holder Full Name,Attachment,Note,Total fees\n"
    "CARD-123,01-03-2026,-24.90,EUR,Card transaction of 24.90 EUR,,975.10,,,,,,,SILPO,1234,"
    "IVAN I,,,0.35\n"
)


def test_wise_csv_uses_the_transfer_id_as_the_external_key(tmp_path):
    p = _csv(tmp_path, "wise.csv", WISE_CSV)
    res = wise_csv.PROFILE.parse(p, tz="Europe/Kyiv")
    assert res.rows[0]["external_id"] == "CARD-123"
    assert res.rows[0]["amount_minor"] == -2490
    assert res.rows[0]["currency"] == "EUR"
    assert res.rows[0]["balance_after_minor"] == 97510
    assert res.rows[0]["counterparty_raw"] == "SILPO"


def test_wise_ddmmyyyy_is_not_read_as_an_iso_date(tmp_path):
    """'01-03-2026' is 1 March. Read as ISO it would be an invalid date silently
    dropped — a whole statement parsing to zero rows."""
    p = _csv(tmp_path, "wise.csv", WISE_CSV)
    assert wise_csv.PROFILE.parse(p, tz="UTC").rows[0]["booked_on"] == "2026-03-01"


# ---------------------------------------------------------------- Binance CSV

BINANCE_TX = (
    "User_ID,UTC_Time,Account,Operation,Coin,Change,Remark\n"
    "123,2026-03-01 10:00:00,Spot,Deposit,USDT,100.00000000,\n"
    "123,2026-03-02 11:00:00,Spot,Withdraw,BTC,-0.00100000,\n"
)


def test_binance_csv_keeps_eight_decimals(tmp_path):
    """×100 on a BTC amount destroys six significant digits."""
    p = _csv(tmp_path, "b.csv", BINANCE_TX)
    res = binance_csv.TRANSACTIONS.parse(p, tz="UTC")
    assert res.rows[0]["amount_minor"] == 10_000_000_000     # 100 USDT at 8 dp
    assert res.rows[1]["amount_minor"] == -100_000           # 0.001 BTC at 8 dp
    assert res.rows[1]["currency"] == "BTC"


def test_binance_trades_is_a_separate_profile(tmp_path):
    trades = ("Date(UTC),Pair,Side,Price,Executed,Amount,Fee\n"
              "2026-03-01 10:00:00,BTCUSDT,BUY,60000.00,0.00100000BTC,60.00USDT,0.00000100BTC\n")
    p = _csv(tmp_path, "t.csv", trades)
    assert binance_csv.TRADES.sniff(p) > binance_csv.TRANSACTIONS.sniff(p)


def test_a_binance_buy_is_two_legs_in_opposite_directions(tmp_path):
    """A trade is a conversion, not a payment: the coin bought comes IN and the quote
    currency goes OUT. One leg with the wrong sign inflates the crypto balance."""
    trades = ("Date(UTC),Pair,Side,Price,Executed,Amount,Fee\n"
              "2026-03-01 10:00:00,BTCUSDT,BUY,60000.00,0.00100000BTC,60.00USDT,0.00000100BTC\n")
    p = _csv(tmp_path, "t.csv", trades)
    res = binance_csv.TRADES.parse(p, tz="UTC")
    got = {(r["currency"], r["amount_minor"]) for r in res.rows}
    assert got == {("BTC", 100_000), ("USDT", -6_000_000_000)}


def test_a_binance_sell_flips_both_legs(tmp_path):
    trades = ("Date(UTC),Pair,Side,Price,Executed,Amount,Fee\n"
              "2026-03-01 10:00:00,BTCUSDT,SELL,60000.00,0.00100000BTC,60.00USDT,0.00000100BTC\n")
    p = _csv(tmp_path, "t.csv", trades)
    res = binance_csv.TRADES.parse(p, tz="UTC")
    got = {(r["currency"], r["amount_minor"]) for r in res.rows}
    assert got == {("BTC", -100_000), ("USDT", 6_000_000_000)}


# ---------------------------------------------------------------- generic + negative cases

def test_generic_table_is_the_low_scoring_last_resort(tmp_path):
    text = "Дата;Сума;Опис\n01.03.2026;-249,00;Кава\n"
    p = _csv(tmp_path, "any.csv", text)
    assert 0 < generic_table.PROFILE.sniff(p) < 60
    res = generic_table.PROFILE.parse(p, tz="Europe/Kyiv")
    assert res.rows[0]["amount_minor"] == -24900


def test_a_random_csv_scores_nothing_anywhere(tmp_path):
    p = _csv(tmp_path, "todo.csv", "task,done\nbuy milk,no\n")
    for prof in (clientbank.OSCHAD, mono_csv.PROFILE, wise_csv.PROFILE,
                 binance_csv.TRANSACTIONS, ua_personal.SENSE, ua_personal.UNIVERSAL,
                 generic_table.PROFILE):
        assert prof.sniff(p) < 60


def test_xlsx_roundtrip_through_the_real_reader(tmp_path):
    """Generated here rather than committed: a binary fixture nobody can read in a diff
    is a fixture nobody maintains."""
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Виписка по рахунку UA111"])
    ws.append([])
    ws.append(["ndoc", "dt", "acccor", "namecor", "okpocor", "dk", "summa", "nazn", "val"])
    ws.append(["17", "01.03.2026", "UA999", "ТОВ Ромашка", "12345678", 1, 5000.0,
               "Оплата", "UAH"])
    path = tmp_path / "vyp.xlsx"
    wb.save(path)
    p = probe.probe(path)
    assert p.kind == "xlsx"
    res = clientbank.OSCHAD.parse(p, tz="Europe/Kyiv")
    assert res.rows[0]["amount_minor"] == 500000


def test_an_html_table_named_xls_parses_as_a_client_bank(tmp_path):
    """The '.xls' that is really markup — a UA bank / 1C habit the magic bytes catch."""
    html = ("<html><body><table>"
            "<tr><th>ndoc</th><th>dt</th><th>acccli</th><th>namecor</th>"
            "<th>dk</th><th>summa</th><th>nazn</th><th>val</th></tr>"
            "<tr><td>17</td><td>01.03.2026</td><td>UA111</td><td>ТОВ Ромашка</td>"
            "<td>1</td><td>5&nbsp;000,00</td><td>Оплата</td><td>UAH</td></tr>"
            "</table></body></html>")
    f = tmp_path / "vypyska.xls"
    f.write_text(html, encoding="utf-8")
    p = probe.probe(f)
    assert p.kind == "html"
    res = clientbank.OSCHAD.parse(p, tz="Europe/Kyiv")
    assert res.rows[0]["amount_minor"] == 500000
