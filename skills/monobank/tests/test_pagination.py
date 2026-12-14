"""Пагінація: рівно 500 рядків означає «є ще», а не «це все»."""
import monobank_client as mc


def _txn(i, t):
    return {"id": f"id{i}", "time": t, "amount": -100, "currencyCode": 980,
            "description": "SILPO", "hold": False}


def test_a_short_page_ends_the_walk(monkeypatch):
    calls = []

    def fake(token, account, frm, to=None):
        calls.append((frm, to))
        return [_txn(i, to - i) for i in range(10)]

    monkeypatch.setattr(mc, "statement", fake)
    out = mc.statement_paged("tok", "acc", 1_000_000, 1_100_000, sleep=0)
    assert len(out) == 10 and len(calls) == 1


def test_exactly_500_triggers_another_page(monkeypatch):
    """Not documented as an error, not an error at all — just silently incomplete."""
    pages = [[_txn(i, 1_100_000 - i) for i in range(500)],
             [_txn(500 + i, 1_050_000 - i) for i in range(7)]]
    seen = []

    def fake(token, account, frm, to=None):
        seen.append(to)
        return pages[min(len(seen) - 1, len(pages) - 1)]

    monkeypatch.setattr(mc, "statement", fake)
    out = mc.statement_paged("tok", "acc", 1_000_000, 1_100_000, sleep=0)
    assert len(seen) == 2
    assert seen[1] == 1_100_000 - 499        # cursor = oldest item of the full page
    assert len(out) == 507


def test_the_boundary_transaction_is_not_counted_twice(monkeypatch):
    """`to` is inclusive on both ends, so the oldest item of page N reappears as the
    newest item of page N+1."""
    first = [_txn(i, 1_100_000 - i) for i in range(500)]
    second = [_txn(499, 1_100_000 - 499)] + [_txn(600 + i, 1_040_000 - i) for i in range(3)]
    pages = [first, second]
    seen = []

    def fake(token, account, frm, to=None):
        seen.append(to)
        return pages[min(len(seen) - 1, 1)]

    monkeypatch.setattr(mc, "statement", fake)
    out = mc.statement_paged("tok", "acc", 1_000_000, 1_100_000, sleep=0)
    assert len({t["id"] for t in out}) == len(out)
    assert len(out) == 503


def test_the_window_constant_is_31_days_plus_an_hour():
    assert mc.MAX_WINDOW_SEC == 2_682_000
    assert mc.MAX_WINDOW_SEC != 31 * 24 * 3600      # the off-by-an-hour everyone writes


def test_paging_stops_at_the_requested_start(monkeypatch):
    monkeypatch.setattr(mc, "statement",
                        lambda t, a, frm, to=None: [_txn(i, to - i) for i in range(500)])
    out = mc.statement_paged("tok", "acc", 1_099_000, 1_100_000, sleep=0)
    assert out and all(t["time"] >= 1_099_000 - 500 for t in out)


# ── додано понад план ───────────────────────────────────────────────────────────

def test_a_page_whose_rows_share_one_timestamp_cannot_loop_forever(monkeypatch):
    """A naive cursor was `min(time of the page)`. 500 rows stamped with the same
    second leave that cursor exactly where it was — a full-speed infinite loop against
    an API that allows one request a minute."""
    calls = []

    def fake(token, account, frm, to=None):
        calls.append(to)
        return [{"id": f"{to}-{i}", "time": to, "amount": -1, "currencyCode": 980}
                for i in range(500)]

    monkeypatch.setattr(mc, "statement", fake)
    out = mc.statement_paged("tok", "acc", 1_000_000, 1_000_010, sleep=0)
    assert calls == [1_000_010, 1_000_009, 1_000_008, 1_000_007, 1_000_006,
                     1_000_005, 1_000_004, 1_000_003, 1_000_002, 1_000_001]
    assert len(out) == 500 * 10


def test_the_walk_is_capped_and_says_so(monkeypatch, capsys):
    """A cap that stops silently would be the same silent truncation we are fixing."""
    monkeypatch.setattr(mc, "statement",
                        lambda t, a, frm, to=None: [_txn(f"{to}-{i}", to - i)
                                                    for i in range(500)])
    out = mc.statement_paged("tok", "acc", 0, 10_000_000, sleep=0, max_pages=3)
    assert len(out) == 1500
    assert "зупиняюсь після 3" in capsys.readouterr().err


def test_it_waits_between_pages_and_never_after_the_last_one(monkeypatch):
    """61 s per extra page is the rate limit, not caution; sleeping after the final page
    would add a minute of dead time to every sync run."""
    slept = []
    monkeypatch.setattr(mc.time, "sleep", lambda s: slept.append(s))
    pages = [[_txn(i, 1_100_000 - i) for i in range(500)], [_txn(999, 1_000_500)]]
    seen = []

    def fake(token, account, frm, to=None):
        seen.append(to)
        return pages[min(len(seen) - 1, 1)]

    monkeypatch.setattr(mc, "statement", fake)
    mc.statement_paged("tok", "acc", 1_000_000, 1_100_000)
    assert slept == [61]


def test_an_empty_window_costs_no_api_call(monkeypatch):
    calls = []
    monkeypatch.setattr(mc, "statement",
                        lambda t, a, frm, to=None: calls.append(to) or [])
    assert mc.statement_paged("tok", "acc", 1_100_000, 1_100_000, sleep=0) == []
    assert calls == []
