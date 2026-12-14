"""Перекази, яких раніше книга не бачила: обмін валют між своїми рахунками, власні банки
monobank і депозит.

Приклад: «Часткове зняття банки «Назва банки»» на 88 000 ₴ сиділо б у доходах — той
місяць лежав поза випискою самої банки, — а «Виплата депозиту» теж рахувалась би доходом.
"""
from ledgerlib import db, queries, transfers, writes


def _book(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    accs = [
        ("monobank:uah", "UAH", "Чорна", "UA111", "5375********1111"),
        ("monobank:usd", "USD", "Долари", "UA222", "5375********2222"),
        ("monobank:jar1", "UAH", "Банка Відпустка", None, None),
        ("monobank:jar2", "UAH", "Банка", None, None),
    ]
    for aid, ccy, title, iban, pan in accs:
        writes.upsert_account(conn, {"id": aid, "source": "monobank", "external_id": aid,
                                     "owner_scope": "personal", "title": title,
                                     "currency": ccy, "iban": iban, "masked_pan": pan,
                                     "is_own": 1})
    return conn


def _tx(conn, base, account, amount, day, cp, ccy="UAH", at="10:00:00", **kw):
    row = {"dedup_base": base, "source": "mono_api", "source_family": "monobank",
           "external_id": base, "account_id": account, "booked_at": f"{day}T{at}Z",
           "booked_on": day, "amount_minor": amount, "currency": ccy,
           "counterparty_raw": cp, "mcc": 4829}
    if ccy == "UAH":
        row.update(amount_base_minor=amount, base_currency="UAH", fx_rate_e8=10 ** 8,
                   fx_source="same")
    row.update(kw)
    writes.insert_api_rows(conn, [row])


def _flags(conn):
    return {r["dedup_base"]: (r["is_internal"], r["internal_source"]) for r in conn.execute(
        "SELECT dedup_base, is_internal, internal_source FROM tx")}


# ---------------------------------------------------------------- обмін валют

def test_a_currency_exchange_between_own_accounts_is_one_transfer(tmp_path):
    """300 $ пішли з доларової картки, 13 338 ₴ прийшли на гривневу — та сама сума,
    виміряна двічі. Банк сам назвав гривневий еквівалент на доларовій нозі."""
    conn = _book(tmp_path)
    _tx(conn, "usd_out", "monobank:usd", -30_000, "2026-08-05", "Продаж валюти", ccy="USD",
        op_amount_minor=-1_333_800, op_currency="UAH")
    _tx(conn, "uah_in", "monobank:uah", 1_333_800, "2026-08-05", "З доларового рахунку",
        at="10:00:05")
    res = transfers.pair_internal(conn)
    assert res["fx_pairs"] == 1
    assert _flags(conn) == {"usd_out": (1, "pair_fx"), "uah_in": (1, "pair_fx")}
    groups = {r[0] for r in conn.execute("SELECT transfer_group FROM tx")}
    assert len(groups) == 1
    conn.close()


def test_the_leg_that_names_the_other_currency_may_be_the_incoming_one(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "uah_out", "monobank:uah", -4_460_000, "2026-08-05", "Купівля валюти")
    _tx(conn, "usd_in", "monobank:usd", 100_000, "2026-08-05", "З гривневого рахунку",
        ccy="USD", op_amount_minor=4_460_000, op_currency="UAH")
    assert transfers.pair_internal(conn)["fx_pairs"] == 1
    conn.close()


def test_an_unrelated_dollar_income_is_not_paired_with_a_hryvnia_spend(tmp_path):
    """Різні суми — різні гроші. Жодних «приблизно за курсом»."""
    conn = _book(tmp_path)
    _tx(conn, "usd_in", "monobank:usd", 1_020_000, "2026-08-11", "YOUSCAN LIMITED",
        ccy="USD", op_amount_minor=1_020_000, op_currency="USD")
    _tx(conn, "uah_out", "monobank:uah", -45_000_000, "2026-08-11", "Оренда")
    assert transfers.pair_internal(conn)["fx_pairs"] == 0
    assert _flags(conn) == {"usd_in": (0, None), "uah_out": (0, None)}
    conn.close()


# ---------------------------------------------------------------- банки monobank

def test_money_out_of_an_own_jar_is_a_transfer_even_without_the_jar_leg(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "w", "monobank:uah", 8_800_000, "2026-04-13",
        "Часткове зняття банки «Банка Відпустка»")
    res = transfers.pair_internal(conn)
    assert res["own_product_by_kind"] == {"own_jar": 1}
    assert _flags(conn)["w"] == (1, "own_jar")
    conn.close()


def test_a_top_up_outside_the_jar_statement_is_trusted(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "jar_later", "monobank:jar1", 100_000, "2026-06-01", "Поповнення з картки")
    _tx(conn, "t", "monobank:uah", -50_000, "2026-03-18", "Поповнення «Банка Відпустка»")
    transfers.pair_internal(conn)
    assert _flags(conn)["t"] == (1, "own_jar")
    conn.close()


def test_a_top_up_inside_the_jar_statement_without_its_leg_is_someone_elses_jar(tmp_path):
    """Виписка банки покриває день, а другої ноги немає — отже, це чужа банка з такою
    самою назвою, тобто донат. Він лишається витратою."""
    conn = _book(tmp_path)
    _tx(conn, "jar_early", "monobank:jar1", 100_000, "2026-01-01", "Поповнення з картки")
    _tx(conn, "t", "monobank:uah", -50_000, "2026-03-18", "Поповнення «Банка Відпустка»")
    transfers.pair_internal(conn)
    assert _flags(conn)["t"] == (0, None)
    conn.close()


def test_a_donation_to_a_strangers_jar_stays_an_expense(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "d", "monobank:uah", -30_000, "2026-08-24", "Поповнення «Чужа банка»",
        mcc=8398)
    transfers.pair_internal(conn)
    assert _flags(conn)["d"] == (0, None)
    conn.close()


def test_the_default_jar_title_proves_nothing(tmp_path):
    """«Банка» — назва за замовчуванням; збіг із нею нічого не каже про власника."""
    conn = _book(tmp_path)
    _tx(conn, "t", "monobank:uah", -50_000, "2026-03-18", "Поповнення «Банка»")
    transfers.pair_internal(conn)
    assert _flags(conn)["t"] == (0, None)
    conn.close()


def test_a_closed_jar_is_a_question_not_a_decision(tmp_path):
    """Банки вже немає в книзі: власник — клієнт, але що в неї заходило, знає лише він.
    Збір донатів («Збір Альфа», 180 299 ₴ за місяць) — це надходження."""
    conn = _book(tmp_path)
    _tx(conn, "w1", "monobank:uah", 11_729_900, "2026-08-10",
        "Часткове зняття банки «Збір Альфа»")
    _tx(conn, "w2", "monobank:uah", 6_300_000, "2026-08-16", "Виплата банки «Збір Альфа»")
    transfers.pair_internal(conn)
    assert _flags(conn) == {"w1": (0, None), "w2": (0, None)}
    cands = transfers.suggest(conn, "2026-08-01", "2026-08-31")["candidates"]
    jar = [c for c in cands if c["reason"] == "own_jar"]
    assert len(jar) == 2
    assert jar[0]["confirm"] == 'transfers --own-add keyword "Збір Альфа"'
    assert jar[0]["sum_in_base_minor"] == 11_729_900          # найбільший — першим
    conn.close()


def test_confirming_a_closed_jar_marks_both_directions(tmp_path):
    """Одне «так» закриває і зняття, і поповнення тієї самої банки."""
    conn = _book(tmp_path)
    _tx(conn, "w", "monobank:uah", 1_500_000, "2026-08-10",
        "Часткове зняття банки «На відпустку»")
    _tx(conn, "t", "monobank:uah", -500_000, "2026-07-01", "Поповнення «На відпустку»")
    transfers.add_own(conn, "keyword", "На відпустку")
    transfers.pair_internal(conn)
    assert _flags(conn) == {"w": (1, "own_keyword"), "t": (1, "own_keyword")}
    conn.close()


# ---------------------------------------------------------------- депозит

def test_deposit_principal_moving_home_is_not_income(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "p", "monobank:usd", 472_170, "2026-08-04", "Виплата депозиту", ccy="USD")
    _tx(conn, "o", "monobank:uah", -3_000_000, "2026-02-01", "Відкриття депозиту")
    transfers.pair_internal(conn)
    assert _flags(conn) == {"p": (1, "own_deposit"), "o": (1, "own_deposit")}
    conn.close()


def test_deposit_interest_and_fees_stay_what_they_are(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "i", "monobank:uah", 45_000, "2026-08-04", "Виплата відсотків за депозитом")
    _tx(conn, "f", "monobank:uah", -10_000, "2026-08-04",
        "Комісія за дострокове розірвання депозиту")
    transfers.pair_internal(conn)
    assert _flags(conn) == {"i": (0, None), "f": (0, None)}
    conn.close()


def test_the_monthly_income_no_longer_counts_the_deposit(tmp_path):
    conn = _book(tmp_path)
    _tx(conn, "p", "monobank:uah", 3_179_109, "2026-01-01", "Виплата депозиту")
    _tx(conn, "s", "monobank:uah", 5_000_000, "2026-01-03", "Зарплата ТОВ Ромашка", mcc=0)
    transfers.pair_internal(conn)
    s = queries.q_summary(conn, "2026-01-01", "2026-01-31", "category", direction="in")
    assert s["total_base_minor"] == 5_000_000
    assert s["internal_excluded"]["in_base_minor"] == 3_179_109
    conn.close()


def test_the_round_up_feature_only_ever_feeds_an_own_jar(tmp_path):
    """«Округлення балансу «✨»» — копійки, які monobank сам відкладає у ВЛАСНУ банку.
    Такі рядки лишались би непарованими і стирчали в кандидатах."""
    conn = _book(tmp_path)
    writes.upsert_account(conn, {"id": "monobank:sparkle", "source": "monobank",
                                 "external_id": "sparkle", "owner_scope": "personal",
                                 "title": "✨", "currency": "UAH", "is_own": 1})
    _tx(conn, "r", "monobank:uah", -300, "2026-09-03", "Округлення балансу «✨»")
    transfers.pair_internal(conn)
    assert _flags(conn)["r"] == (1, "own_jar")
    conn.close()
