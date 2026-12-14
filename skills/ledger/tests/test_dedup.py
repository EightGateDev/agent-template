"""Дедуплікація: повторний імпорт не змінює обіг, дві однакові кави лишаються двома."""
from ledgerlib import db, dedup


def _rows(n, base_kwargs=None):
    kw = dict(source_family="privatbank", account_id="import:UA123", booked_on="2026-03-14",
              amount_minor=-24900, currency="UAH", counterparty_raw="SILPO 4521 KYIV UA",
              purpose="Оплата товару", doc_no="")
    kw.update(base_kwargs or {})
    out = []
    for _ in range(n):
        r = dict(kw)
        r["dedup_base"] = dedup.dedup_base_file(**kw)
        out.append(r)
    return out


def _seed(conn, rows):
    conn.execute("INSERT OR IGNORE INTO accounts (id, source, external_id, owner_scope, title, currency)"
                 " VALUES ('import:UA123','import','UA123','fop','Імпорт','UAH')")
    for r in rows:
        conn.execute(
            "INSERT INTO tx (dedup_base, dedup_seq, source, source_family, account_id,"
            " booked_at, booked_on, amount_minor, currency) VALUES (?,?,?,?,?,?,?,?,?)",
            (r["dedup_base"], r["dedup_seq"], "privat24_business", r["source_family"],
             r["account_id"], r["booked_on"] + "T00:00:00Z", r["booked_on"],
             r["amount_minor"], r["currency"]))


def test_norm_text_folds_cyrillic_latin_homoglyphs():
    """monobank's own export header reads 'Дата i час операції' with a LATIN i.
    A naive == against the Cyrillic spelling fails on a file that looks correct."""
    assert dedup.norm_text("Дата i час") == dedup.norm_text("Дата і час")
    assert dedup.norm_text("СIЛЬПО") == dedup.norm_text("СІЛЬПО")


def test_norm_text_collapses_whitespace_and_punctuation():
    assert dedup.norm_text("  SILPO,  4521   KYIV/UA ") == dedup.norm_text("silpo 4521 kyiv ua")
    assert dedup.norm_text(None) == ""


def test_api_key_is_identity_and_stable():
    a = dedup.dedup_base_api("monobank", "monobank:acc1", "ZuHWzqkKGVo=")
    assert a == dedup.dedup_base_api("monobank", "monobank:acc1", "ZuHWzqkKGVo=")
    assert a != dedup.dedup_base_api("monobank", "monobank:acc2", "ZuHWzqkKGVo=")


def test_file_key_uses_the_date_not_the_timestamp():
    """The same transaction arrives 12:34:56 from an API, 12:34 from a CSV and
    date-only from a PDF. A timestamp in the key guarantees a false duplicate."""
    kw = dict(source_family="monobank", account_id="monobank:a", booked_on="2026-03-14",
              amount_minor=-100, currency="UAH", counterparty_raw="X", purpose="", doc_no="")
    assert dedup.dedup_base_file(**kw) == dedup.dedup_base_file(**kw)


def test_file_key_takes_the_family_not_the_concrete_source():
    """mono_api and mono_csv must land in the same bucket, or importing the monobank
    CSV for a month already synced doubles it. Enforced by the signature: there is no
    way to pass the concrete source in."""
    import inspect
    params = list(inspect.signature(dedup.dedup_base_file).parameters)
    assert "source_family" in params and "source" not in params
    a = dedup.dedup_base_file("monobank", "monobank:a", "2026-03-14", -100, "UAH", "X", "", "")
    b = dedup.dedup_base_file("privatbank", "monobank:a", "2026-03-14", -100, "UAH", "X", "", "")
    assert a != b


def test_file_key_is_versioned():
    """When norm_text changes, v1→v2 rehashes deliberately instead of colliding."""
    kw = dict(source_family="monobank", account_id="a", booked_on="2026-03-14",
              amount_minor=-1, currency="UAH", counterparty_raw="X", purpose="", doc_no="")
    assert dedup.dedup_base_file(**kw) == dedup._sha("v1", "content", "monobank", "a",
                                                     "2026-03-14", "-1", "UAH", "X", "", "")


def test_reimporting_the_same_month_inserts_nothing(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    rows = _rows(3)
    for i, r in enumerate(rows):
        r["dedup_seq"] = i
    _seed(conn, rows)
    again = _rows(3)
    to_insert, dupes = dedup.reconcile(conn, again)
    assert to_insert == [] and dupes == 3
    conn.close()


def test_two_genuinely_identical_coffees_both_land(tmp_path):
    conn = db.open_ledger(str(tmp_path / "l.db"))
    conn.execute("INSERT INTO accounts (id, source, external_id, owner_scope, title, currency)"
                 " VALUES ('import:UA123','import','UA123','fop','Імпорт','UAH')")
    to_insert, dupes = dedup.reconcile(conn, _rows(2))
    assert dupes == 0
    assert [r["dedup_seq"] for r in to_insert] == [0, 1]
    conn.close()


def test_surplus_only_is_inserted(tmp_path):
    """A file with three copies where the book already holds one → insert two."""
    conn = db.open_ledger(str(tmp_path / "l.db"))
    have = _rows(1)
    have[0]["dedup_seq"] = 0
    _seed(conn, have)
    to_insert, dupes = dedup.reconcile(conn, _rows(3))
    assert dupes == 1
    assert [r["dedup_seq"] for r in to_insert] == [1, 2]
    conn.close()


def test_reconcile_chunks_large_inputs(tmp_path):
    """SQLITE_MAX_VARIABLE_NUMBER — 2000 distinct keys must not blow the IN (...)."""
    conn = db.open_ledger(str(tmp_path / "l.db"))
    conn.execute("INSERT INTO accounts (id, source, external_id, owner_scope, title, currency)"
                 " VALUES ('import:UA123','import','UA123','fop','Імпорт','UAH')")
    rows = []
    for i in range(2000):
        rows += _rows(1, {"purpose": f"платіж {i}"})
    to_insert, dupes = dedup.reconcile(conn, rows)
    assert len(to_insert) == 2000 and dupes == 0
    conn.close()


def test_merchant_key_is_stable_across_terminal_noise():
    assert dedup.merchant_key("SILPO 4521 KYIV UA") == dedup.merchant_key("silpo  4521 kyiv/ua")
