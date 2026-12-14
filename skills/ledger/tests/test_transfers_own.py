"""Одноногі перекази собі: підтверджений список власних контрагентів і кандидати.

Кейс, який це закриває: у книзі ОДИН рахунок,
monobank у виписці по картці не дає IBAN контрагента для P2P — обидва старі сигнали
сліпі, і операції дають is_internal=0, а «Перекази фізособам» стали найбільшою
статтею витрат.
"""
from ledgerlib import db, transfers, writes


def _one_account_book(tmp_path):
    """Рівно один власний рахунок — форма, у якій парування двох ніг неможливе."""
    conn = db.open_ledger(str(tmp_path / "l.db"))
    writes.upsert_account(conn, {"id": "monobank:a", "source": "monobank", "external_id": "a",
                                 "owner_scope": "personal", "title": "Чорна", "currency": "UAH",
                                 "iban": "UA111", "is_own": 1})
    return conn


def _tx(conn, amount, day, base, cp="Іван Франко", **kw):
    row = {"dedup_base": base, "source": "mono_api", "source_family": "monobank",
           "external_id": base, "account_id": "monobank:a", "booked_at": f"{day}T10:00:00Z",
           "booked_on": day, "amount_minor": amount, "currency": "UAH",
           "counterparty_raw": cp, "amount_base_minor": amount, "base_currency": "UAH",
           "fx_rate_e8": 10 ** 8, "fx_source": "same"}
    row.update(kw)
    writes.insert_api_rows(conn, [row])


# ---------------------------------------------------------------- normalisation

def test_word_order_and_punctuation_do_not_change_the_key():
    """Один банк пише «ФРАНКО ІВАН», інший «Іван Франко» — це та сама людина."""
    assert transfers.norm_text("ФРАНКО ІВАН") == transfers.norm_text("Іван Франко")
    assert transfers.norm_text("Франко, Іван.") == transfers.norm_text("іван франко")


def test_an_initial_is_not_the_same_as_a_name():
    """«Франко І.» ≠ «Франко Іван»: інакше один підтверджений контрагент почав би
    ковтати всіх однофамільців. Нечіткість живе в suggest(), де питають клієнта."""
    assert transfers.norm_text("Франко І.") != transfers.norm_text("Франко Іван")


def test_iban_comparison_ignores_spacing():
    assert transfers.norm_digits("UA11 3220 0100") == transfers.norm_digits("ua113220 0100")


# ---------------------------------------------------------------- own list

def test_a_confirmed_name_marks_the_single_leg(tmp_path):
    conn = _one_account_book(tmp_path)
    _tx(conn, -5_000_000, "2026-03-10", "out1", cp="ІВАН ФРАНКО")
    transfers.add_own(conn, "name", "Іван Франко", note="моя картка в Приваті")
    res = transfers.pair_internal(conn)
    assert res["by_own_list"] == 1 and res["own_by_kind"] == {"own_name": 1}
    row = conn.execute("SELECT is_internal, internal_source FROM tx").fetchone()
    assert row["is_internal"] == 1 and row["internal_source"] == "own_name"
    conn.close()


def test_someone_else_with_a_similar_name_is_untouched(tmp_path):
    conn = _one_account_book(tmp_path)
    _tx(conn, -5_000_000, "2026-03-10", "out1", cp="Іван Петренко")
    transfers.add_own(conn, "name", "Іван Франко")
    assert transfers.pair_internal(conn)["by_own_list"] == 0
    assert conn.execute("SELECT SUM(is_internal) FROM tx").fetchone()[0] == 0
    conn.close()


def test_a_card_tail_matches_the_end_of_the_counterparty_iban(tmp_path):
    conn = _one_account_book(tmp_path)
    _tx(conn, -1_000_000, "2026-03-10", "out1", counterparty_iban="UA9932200100000004488")
    transfers.add_own(conn, "pan", "4488")
    assert transfers.pair_internal(conn)["own_by_kind"] == {"own_pan": 1}
    conn.close()


def test_a_keyword_matches_inside_the_raw_counterparty(tmp_path):
    """Банки пишуть «Поповнення скарбнички Мрія №123» — ціле поле не збігається ні з чим.

    (Депозит тут був прикладом раніше; тепер рух депозиту книга розпізнає сама —
    див. test_transfers_products.py.)"""
    conn = _one_account_book(tmp_path)
    _tx(conn, -2_000_000, "2026-03-10", "out1", cp="Поповнення скарбнички Мрія 123")
    transfers.add_own(conn, "keyword", "скарбнички Мрія")
    assert transfers.pair_internal(conn)["own_by_kind"] == {"own_keyword": 1}
    conn.close()


def test_adding_the_same_owner_twice_is_idempotent(tmp_path):
    conn = _one_account_book(tmp_path)
    transfers.add_own(conn, "name", "Іван Франко")
    transfers.add_own(conn, "name", "ФРАНКО ІВАН", note="той самий")
    assert len(transfers.list_own(conn)) == 1
    conn.close()


def test_removing_an_owner_stops_future_marking(tmp_path):
    conn = _one_account_book(tmp_path)
    transfers.add_own(conn, "name", "Іван Франко")
    assert transfers.remove_own(conn, "name", "франко іван") == 1
    _tx(conn, -5_000_000, "2026-03-10", "out1", cp="Іван Франко")
    assert transfers.pair_internal(conn)["by_own_list"] == 0
    conn.close()


def test_an_unknown_kind_is_refused(tmp_path):
    conn = _one_account_book(tmp_path)
    try:
        transfers.add_own(conn, "телефон", "+380")
    except Exception as exc:
        assert getattr(exc, "code", "") == "BAD_ARGS"
    else:
        raise AssertionError("невідомий kind мусив впасти")
    conn.close()


# ---------------------------------------------------------------- manual override

def test_the_client_word_marks_and_unmarks_one_row(tmp_path):
    conn = _one_account_book(tmp_path)
    _tx(conn, -5_000_000, "2026-03-10", "out1", cp="Лакі")
    tx_id = conn.execute("SELECT id FROM tx").fetchone()[0]
    assert transfers.mark(conn, tx_id, internal=True)["is_internal"] == 1
    assert conn.execute("SELECT internal_source FROM tx").fetchone()[0] == "client"
    assert transfers.mark(conn, tx_id, internal=False)["is_internal"] == 0
    assert conn.execute("SELECT internal_source FROM tx").fetchone()[0] is None
    conn.close()


def test_marking_a_missing_row_says_so(tmp_path):
    conn = _one_account_book(tmp_path)
    try:
        transfers.mark(conn, 999, internal=True)
    except Exception as exc:
        assert getattr(exc, "code", "") == "NOT_FOUND"
    else:
        raise AssertionError("неіснуюча операція мусила впасти")
    conn.close()


# ---------------------------------------------------------------- candidates

def test_a_counterparty_matching_the_client_name_is_a_candidate(tmp_path):
    conn = _one_account_book(tmp_path)
    conn.execute("INSERT INTO client_profile (key, value, updated_at)"
                 " VALUES ('full_name','Іван Франко',strftime('%Y-%m-%dT%H:%M:%SZ','now'))")
    _tx(conn, -5_000_000, "2026-03-10", "out1", cp="Франко І. І.")
    res = transfers.suggest(conn)
    assert res["candidates"] and res["candidates"][0]["reason"] == "name_match"
    conn.close()


def test_suggest_marks_nothing(tmp_path):
    """Приховати справжній дохід гірше, ніж показати переказ: рішення за клієнтом."""
    conn = _one_account_book(tmp_path)
    conn.execute("INSERT INTO client_profile (key, value, updated_at)"
                 " VALUES ('full_name','Іван Франко',strftime('%Y-%m-%dT%H:%M:%SZ','now'))")
    _tx(conn, -5_000_000, "2026-03-10", "out1", cp="Франко Іван")
    transfers.suggest(conn)
    assert conn.execute("SELECT SUM(is_internal) FROM tx").fetchone()[0] == 0
    conn.close()


def test_money_moving_both_ways_with_one_name_is_a_candidate(tmp_path):
    conn = _one_account_book(tmp_path)
    _tx(conn, -5_000_000, "2026-03-10", "out1", cp="Ivan F")
    _tx(conn, 5_000_000, "2026-03-20", "in1", cp="Ivan F")
    reasons = [c["reason"] for c in transfers.suggest(conn)["candidates"]]
    assert "mirror" in reasons
    conn.close()


def test_a_confirmed_owner_stops_being_a_candidate(tmp_path):
    conn = _one_account_book(tmp_path)
    conn.execute("INSERT INTO client_profile (key, value, updated_at)"
                 " VALUES ('full_name','Іван Франко',strftime('%Y-%m-%dT%H:%M:%SZ','now'))")
    _tx(conn, -5_000_000, "2026-03-10", "out1", cp="Франко Іван")
    transfers.add_own(conn, "name", "Франко Іван")
    assert transfers.suggest(conn)["candidates"] == []
    conn.close()


def test_a_real_merchant_is_never_a_candidate(tmp_path):
    """Мерчант розпізнаний — це покупка, а не переказ собі."""
    conn = _one_account_book(tmp_path)
    mid = conn.execute("INSERT INTO merchants (key, display_name) VALUES ('silpo','Сільпо')"
                       " RETURNING id").fetchone()[0]
    _tx(conn, -1_000_000, "2026-03-10", "out1", cp="SILPO", merchant_id=mid, mcc=5411)
    _tx(conn, -1_000_000, "2026-03-11", "out2", cp="SILPO", merchant_id=mid, mcc=5411)
    assert transfers.suggest(conn)["candidates"] == []
    conn.close()


def test_a_one_word_profile_name_produces_no_name_matches(tmp_path):
    """«Іван» у профілі збігався б з кожним Іваном, якому клієнт платить."""
    conn = _one_account_book(tmp_path)
    conn.execute("INSERT INTO client_profile (key, value, updated_at)"
                 " VALUES ('full_name','Іван',strftime('%Y-%m-%dT%H:%M:%SZ','now'))")
    _tx(conn, -5_000_000, "2026-03-10", "out1", cp="Іван Петренко", mcc=5411)
    assert [c for c in transfers.suggest(conn)["candidates"]
            if c["reason"] == "name_match"] == []
    conn.close()


def test_a_company_is_never_a_frequent_p2p_candidate(tmp_path):
    """Найбільшим кандидатом був би постачальник «ФОП Прізвище Імʼя» на
    400 000 ₴ — чотири різні люди з цим прізвищем, і жоден не клієнт. Список, де зверху
    очевидно не те, вчить клієнта не читати питання взагалі."""
    conn = _one_account_book(tmp_path)
    for i in range(4):
        _tx(conn, -10_000_000, f"2026-03-1{i}", f"org{i}", cp="ФОП Шевчук Юлія")
    assert transfers.suggest(conn)["candidates"] == []
    conn.close()


def test_the_clients_own_sole_proprietorship_still_matches_by_name(tmp_path):
    """Виняток: «ФОП <прізвище клієнта>» — це САМ клієнт, і name_match його бачить."""
    conn = _one_account_book(tmp_path)
    conn.execute("INSERT INTO client_profile (key, value, updated_at)"
                 " VALUES ('full_name','Іван Франко',strftime('%Y-%m-%dT%H:%M:%SZ','now'))")
    _tx(conn, -5_000_000, "2026-03-10", "own1", cp="ФОП Франко Іван Іванович")
    res = transfers.suggest(conn)
    assert res["candidates"] and res["candidates"][0]["reason"] == "name_match"
    conn.close()


def test_an_org_marker_must_be_a_whole_token(tmp_path):
    """«ПАТрік» — це людина, а не ПАТ."""
    assert transfers.looks_like_org(transfers.norm_text("ПАТ Банк")) is True
    assert transfers.looks_like_org(transfers.norm_text("Патрік Свейзі")) is False
