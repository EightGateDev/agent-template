"""Трекер холодильника (`fridge`) і нагадування (`remind`) — RULES.md §5, §6, §9."""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import nutrition as n

KYIV = ZoneInfo("Europe/Kyiv")


def at(day, hour, minute=0):                 # 2026-10-16 — п'ятниця
    return datetime(2026, 10, day, hour, minute, tzinfo=KYIV)


def stored(tmp_path, name):
    return json.loads((tmp_path / "nutrition" / name).read_text(encoding="utf-8"))


def add(tmp_path, **fields):
    return n.fridge_add(tmp_path, {"product": "суші", "eat_by": "2026-10-17", **fields})


# ── fridge ────────────────────────────────────────────────────────────────────────────────────

def test_fridge_add_assigns_ids_and_fills_defaults(tmp_path):
    a = n.fridge_add(tmp_path, {"product": "суші", "eat_by": "2026-10-17", "eat_by_source": "оцінка"})
    b = n.fridge_add(tmp_path, {"product": "курка", "where": "морозилка (ПОРАДА, НЕ підтверджено)",
                                "eat_by": "2026-10-18T12:00"})
    assert (a["id"], b["id"]) == (1, 2)
    assert a["where"] == "холодильник" and a["status"] == "active" and a["asks"] == 0
    assert a["remind_at"] is None and a["reminded_at"] is None and a["closed"] is None
    assert a["eat_by"] == "2026-10-17" and b["eat_by"] == "2026-10-18T12:00"
    saved = stored(tmp_path, "fridge.json")
    assert saved["next_id"] == 3 and [i["id"] for i in saved["items"]] == [1, 2]
    assert set(a) == {"id", "product", "where", "left", "opened", "eat_by", "eat_by_source", "remind_at",
                      "status", "asks", "reminded_at", "closed"}


def test_fridge_needs_a_product_and_a_date_for_active_items(tmp_path):
    with pytest.raises(n.InputError, match="product"):
        n.fridge_add(tmp_path, {"eat_by": "2026-10-17"})
    with pytest.raises(n.InputError, match="eat_by"):
        n.fridge_add(tmp_path, {"product": "суші"})
    n.fridge_add(tmp_path, {"product": "заготовка: гречка з куркою", "status": "plan"})
    n.fridge_add(tmp_path, {"product": "олія", "status": "nonperishable"})


def test_fridge_rejects_bad_values(tmp_path):
    bad_values = [{"eat_by": "17.10"}, {"eat_by": "2026-13-01"}, {"eat_by": "2026-10-17T25:00"},
                  {"remind_at": "2026-10-16"}, {"remind_at": "завтра"}, {"opened": "вчора"},
                  {"status": "closed"}, {"status": "gone"}, {"colour": "red"}, {"asks": -1}, {"asks": "many"},
                  {"where": "x" * 200}, {"id": 7}, {"closed": {"how": "eaten"}}]
    for bad in bad_values:
        with pytest.raises(n.InputError):
            n.fridge_add(tmp_path, {"product": "x", "eat_by": "2026-10-17", **bad})
    assert not (tmp_path / "nutrition" / "fridge.json").exists()      # відмова нічого не пише


def test_fridge_remind_at_cannot_be_after_the_deadline(tmp_path):
    with pytest.raises(n.InputError, match="remind_at"):
        add(tmp_path, remind_at="2026-10-18T10:00")
    ok = add(tmp_path, remind_at="2026-10-17T12:00")             # eat_by без часу = до кінця дня
    assert ok["remind_at"] == "2026-10-17T12:00"
    with pytest.raises(n.InputError, match="remind_at"):
        add(tmp_path, eat_by="2026-10-17T10:00", remind_at="2026-10-17T11:00")


def test_fridge_update_merges_and_resets_reminded_at_only_when_remind_at_changes(tmp_path):
    item = add(tmp_path, remind_at="2026-10-16T18:00")
    saved = stored(tmp_path, "fridge.json")
    saved["items"][0]["reminded_at"] = "2026-10-16T18:00:03+03:00"      # так позначає таймер
    n.save_json(tmp_path / "nutrition" / "fridge.json", saved)
    u = n.fridge_update(tmp_path, item["id"], {"left": "пів порції"})
    assert u["left"] == "пів порції" and u["product"] == "суші" and u["reminded_at"] == "2026-10-16T18:00:03+03:00"
    same = n.fridge_update(tmp_path, 1, {"remind_at": "2026-10-16T18:00"})
    assert same["reminded_at"] == "2026-10-16T18:00:03+03:00"             # те саме значення — нічого не скинуто
    moved = n.fridge_update(tmp_path, 1, {"remind_at": "2026-10-17T09:00"})
    assert moved["remind_at"] == "2026-10-17T09:00" and moved["reminded_at"] is None
    cleared = n.fridge_update(tmp_path, 1, {"remind_at": None})
    assert cleared["remind_at"] is None


def test_a_planned_batch_becomes_active_only_with_a_date(tmp_path):
    p = n.fridge_add(tmp_path, {"product": "заготовка", "status": "plan"})
    with pytest.raises(n.InputError, match="eat_by"):
        n.fridge_update(tmp_path, p["id"], {"status": "active"})
    a = n.fridge_update(tmp_path, p["id"], {"status": "active", "eat_by": "2026-10-19", "opened": "2026-10-16"})
    assert a["status"] == "active" and a["opened"] == "2026-10-16"


def test_fridge_update_guards_what_the_cli_must_not_touch(tmp_path):
    add(tmp_path)
    for bad in ({"status": "closed"}, {"id": 5}, {"closed": None}, {"reminded_at": None}, {"product": ""}):
        with pytest.raises(n.InputError):
            n.fridge_update(tmp_path, 1, bad)
    with pytest.raises(n.InputError, match="#99"):
        n.fridge_update(tmp_path, 99, {"left": "x"})
    assert stored(tmp_path, "fridge.json")["items"][0]["left"] == ""


def test_a_closed_item_cannot_be_edited(tmp_path):
    add(tmp_path)
    n.fridge_close(tmp_path, 1, "thrown", now=at(16, 20))
    with pytest.raises(n.InputError, match="закрито"):
        n.fridge_update(tmp_path, 1, {"left": "x"})


def test_fridge_close_records_how_and_when(tmp_path):
    add(tmp_path)
    c = n.fridge_close(tmp_path, 1, "eaten", now=at(16, 20))
    assert c["status"] == "closed" and c["closed"]["how"] == "eaten" and c["closed"]["at"].startswith("2026-10-16T20:00")
    with pytest.raises(n.InputError, match="закрито"):
        n.fridge_close(tmp_path, 1, "thrown", now=at(16, 21))
    add(tmp_path, product="сир")
    with pytest.raises(n.InputError, match="how"):
        n.fridge_close(tmp_path, 2, "melted", now=at(16, 21))
    with pytest.raises(n.InputError, match="#9"):
        n.fridge_close(tmp_path, 9, "eaten", now=at(16, 21))
    assert n.fridge_close(tmp_path, 2, "assumed", now=at(17, 8))["closed"]["how"] == "assumed"


def test_fridge_show_hides_the_closed_unless_asked(tmp_path):
    add(tmp_path, product="сир", eat_by="2026-10-19")
    add(tmp_path, product="суші", eat_by="2026-10-17")
    n.fridge_add(tmp_path, {"product": "олія", "status": "nonperishable"})
    n.fridge_add(tmp_path, {"product": "заготовка", "status": "plan"})
    add(tmp_path, product="борщ", eat_by="2026-10-16")
    n.fridge_close(tmp_path, 5, "eaten", now=at(16, 20))
    live = n.fridge_show(tmp_path)
    assert [i["product"] for i in live] == ["суші", "сир", "заготовка", "олія"]       # active за терміном, потім plan, потім решта
    assert [i["product"] for i in n.fridge_show(tmp_path, "closed")] == ["борщ"]
    assert [i["product"] for i in n.fridge_show(tmp_path, "plan")] == ["заготовка"]
    assert len(n.fridge_show(tmp_path, "all")) == 5
    with pytest.raises(n.InputError, match="status"):
        n.fridge_show(tmp_path, "rotten")


def test_fridge_due_lists_active_items_up_to_tomorrow_and_the_overdue(tmp_path):
    add(tmp_path, product="суші", eat_by="2026-10-16T20:00")
    add(tmp_path, product="сир", eat_by="2026-10-17")
    add(tmp_path, product="курка", eat_by="2026-10-18")
    add(tmp_path, product="борщ", eat_by="2026-10-15")
    n.fridge_add(tmp_path, {"product": "олія", "status": "nonperishable"})
    n.fridge_add(tmp_path, {"product": "заготовка", "status": "plan"})
    add(tmp_path, product="йогурт", eat_by="2026-10-16")
    n.fridge_close(tmp_path, 7, "eaten", now=at(16, 15))
    due = n.fridge_due(tmp_path, "2026-10-16")
    assert [i["product"] for i in due] == ["борщ", "суші", "сир"]
    assert {i["product"]: i["overdue"] for i in due} == {"борщ": True, "суші": False, "сир": False}
    assert n.fridge_due(tmp_path, "2026-10-10") == []
    assert [i["product"] for i in n.fridge_due(tmp_path, "2026-10-17")][-1] == "курка"
    assert "overdue" not in stored(tmp_path, "fridge.json")["items"][0]       # обчислюване поле у файл не потрапляє


def test_a_corrupt_fridge_is_empty_for_the_timer_and_set_aside_by_the_cli(tmp_path):
    d = n.data_dir(tmp_path)
    (d / "fridge.json").write_text("{\"items\": [", encoding="utf-8")
    assert n.load_fridge(d) == []
    assert n.load_fridge(d / "no-such-dir") == []
    add(tmp_path)
    assert (d / "fridge.json.bad").read_text(encoding="utf-8") == "{\"items\": ["
    assert stored(tmp_path, "fridge.json")["items"][0]["product"] == "суші"


def test_items_that_are_not_objects_are_dropped_on_load(tmp_path):
    d = n.data_dir(tmp_path)
    n.save_json(d / "fridge.json", {"next_id": 2, "items": [{"id": 1, "product": "суші"}, "сміття", 7]})
    assert [i["id"] for i in n.load_fridge(d)] == [1]


def test_cli_fridge_roundtrip(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(n, "now_local", lambda: at(16, 14))

    def run(*argv):
        code = n.main(list(argv))
        out = capsys.readouterr()
        return code, (json.loads(out.out) if out.out.strip() else None), out.err

    code, item, _ = run("fridge", "add", json.dumps({"product": "суші", "eat_by": "2026-10-17"}))
    assert code == 0 and item["id"] == 1
    assert run("fridge", "update", "1", json.dumps({"left": "пів порції"}))[1]["left"] == "пів порції"
    assert [i["product"] for i in run("fridge", "due")[1]["items"]] == ["суші"]          # дата за замовчуванням — біодоба
    assert run("fridge", "due", "--date", "2026-10-10")[1] == {"date": "2026-10-10", "items": []}
    assert len(run("fridge", "show")[1]["items"]) == 1
    assert run("fridge", "close", "1", "--how", "thrown")[1]["status"] == "closed"
    assert run("fridge", "show")[1]["items"] == []
    assert len(run("fridge", "show", "--status", "closed")[1]["items"]) == 1
    for bad in (("fridge", "close", "1", "--how", "thrown"), ("fridge", "close", "1"), ("fridge", "add", "{not json"),
                ("fridge", "add", "[]"), ("fridge", "update", "x", "{}"), ("fridge", "update", "1"),
                ("fridge", "show", "--status", "rotten"), ("fridge", "due", "--date", "завтра")):
        code, _, err = run(*bad)
        assert code == 2 and err.startswith("ERROR"), bad


# ── remind ────────────────────────────────────────────────────────────────────────────────────

def remind(tmp_path, **kw):
    kw.setdefault("kind", "fridge_check")
    kw.setdefault("note", "сковорідка з гречкою")
    kw.setdefault("now", at(16, 14, 3))
    return n.remind_add(tmp_path, **kw)


def test_remind_add_in_minutes(tmp_path):
    r = remind(tmp_path, in_min=60)
    assert r["id"] == 1 and r["kind"] == "fridge_check" and r["note"] == "сковорідка з гречкою"
    assert r["next_at"] == "2026-10-16T15:03"
    assert (r["status"], r["fired"], r["every_min"], r["until"]) == ("open", 0, None, None)
    assert r["created"].startswith("2026-10-16T14:03")
    assert stored(tmp_path, "followups.json")["next_id"] == 2


def test_remind_at_a_clock_time_means_the_next_such_moment(tmp_path):
    assert remind(tmp_path, at="19:00", now=at(16, 14))["next_at"] == "2026-10-16T19:00"
    assert remind(tmp_path, at="09:00", now=at(16, 14))["next_at"] == "2026-10-17T09:00"
    assert remind(tmp_path, at="14:00", now=at(16, 14))["next_at"] == "2026-10-17T14:00"      # «зараз» вже минуло
    assert remind(tmp_path, at="2026-10-18T10:30", now=at(16, 14))["next_at"] == "2026-10-18T10:30"
    assert remind(tmp_path, at="2026-10-18T10:30:00+03:00", now=at(16, 14))["next_at"] == "2026-10-18T10:30"
    assert remind(tmp_path, at="2026-10-18T07:30:00+00:00", now=at(16, 14))["next_at"] == "2026-10-18T10:30"


def test_remind_repeat_and_until(tmp_path):
    r = remind(tmp_path, in_min=60, every=30, until="20:30")
    assert r["every_min"] == 30 and r["until"] == "2026-10-16T20:30"
    later = remind(tmp_path, at="21:00", until="20:30")                  # перша поява 20:30 після 21:00 — завтра
    assert later["until"] == "2026-10-17T20:30"
    iso = remind(tmp_path, in_min=60, until="2026-10-17T00:30")
    assert iso["until"] == "2026-10-17T00:30"


def test_remind_add_validation(tmp_path):
    bad = [dict(kind="nope", in_min=5), dict(kind="custom", note="", in_min=5), dict(),
           dict(in_min=5, at="19:00"), dict(in_min=0), dict(in_min=100000), dict(in_min=5, every=3),
           dict(in_min=5, every=5000), dict(at="25:00"), dict(at="вечором"), dict(in_min=5, until="soon"),
           dict(in_min=5, note="x" * 300)]
    for kw in bad:
        with pytest.raises(n.InputError):
            remind(tmp_path, **kw)
    assert not (tmp_path / "nutrition" / "followups.json").exists()
    assert remind(tmp_path, kind="cart_pending", note="", in_min=5)["note"] == ""      # примітка потрібна лише для custom


def test_remind_done_by_id_or_by_kind(tmp_path):
    a = remind(tmp_path, in_min=60)
    b = remind(tmp_path, in_min=90)
    c = remind(tmp_path, kind="cart_pending", in_min=120)
    done = n.remind_done(tmp_path, item_id=a["id"])
    assert [i["id"] for i in done] == [a["id"]] and done[0]["status"] == "done"
    rest = n.remind_done(tmp_path, kind="fridge_check")
    assert [i["id"] for i in rest] == [b["id"]]
    assert [i["status"] for i in stored(tmp_path, "followups.json")["items"]] == ["done", "done", "open"]
    assert n.remind_done(tmp_path, kind="delivery_labels") == []        # нічого відкритого — не помилка
    assert n.remind_done(tmp_path, kind="fridge_check") == []
    assert c["id"] == 3


def test_remind_done_by_id_also_closes_a_carried_item(tmp_path):
    a = remind(tmp_path, in_min=60)
    saved = stored(tmp_path, "followups.json")
    saved["items"][0]["status"] = "carried"
    n.save_json(tmp_path / "nutrition" / "followups.json", saved)
    assert n.remind_done(tmp_path, kind="fridge_check") == []            # за видом — лише відкриті
    assert n.remind_done(tmp_path, item_id=a["id"])[0]["status"] == "done"


def test_remind_done_arguments(tmp_path):
    remind(tmp_path, in_min=60)
    with pytest.raises(n.InputError):
        n.remind_done(tmp_path)
    with pytest.raises(n.InputError):
        n.remind_done(tmp_path, item_id=1, kind="fridge_check")
    with pytest.raises(n.InputError, match="#9"):
        n.remind_done(tmp_path, item_id=9)
    with pytest.raises(n.InputError, match="kind"):
        n.remind_done(tmp_path, kind="nope")


def test_remind_list_shows_what_is_still_pending(tmp_path):
    remind(tmp_path, in_min=60)
    remind(tmp_path, kind="cart_pending", in_min=120)
    n.remind_done(tmp_path, kind="cart_pending")
    assert [i["kind"] for i in n.remind_list(tmp_path)] == ["fridge_check"]
    assert len(n.remind_list(tmp_path, everything=True)) == 2


def test_cli_remind_roundtrip(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(n, "now_local", lambda: at(16, 14, 3))

    def run(*argv):
        code = n.main(list(argv))
        out = capsys.readouterr()
        return code, (json.loads(out.out) if out.out.strip() else None), out.err

    code, item, _ = run("remind", "add", "--kind", "fridge_check", "--note", "сковорідка", "--in", "60",
                        "--every", "30", "--until", "20:30")
    assert code == 0 and item["next_at"] == "2026-10-16T15:03" and item["every_min"] == 30
    assert run("remind", "add", "--kind", "cart_pending", "--at", "19:00")[1]["next_at"] == "2026-10-16T19:00"
    assert [i["id"] for i in run("remind", "list")[1]["items"]] == [1, 2]
    assert [i["id"] for i in run("remind", "done", "--kind", "fridge_check")[1]["closed"]] == [1]
    assert [i["id"] for i in run("remind", "done", "2")[1]["closed"]] == [2]
    assert run("remind", "list")[1]["items"] == []
    for bad in (("remind", "add", "--kind", "fridge_check"), ("remind", "add", "--in", "5"), ("remind", "done"),
                ("remind", "done", "x"), ("remind", "done", "77"), ("remind", "add", "--kind", "custom", "--in", "5")):
        code, _, err = run(*bad)
        assert code == 2 and err.startswith("ERROR"), bad
