"""Біологічна доба, види записів щоденника, кухня й міри в анкеті (usage rules: RULES.md §4, §2, §3)."""
import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import nutrition as n

KYIV = ZoneInfo("Europe/Kyiv")
CLIENT = {"sex": "female", "age": 34, "height_cm": 165, "weight_kg": 72, "activity": "light", "goal": "lose"}


def at(day, hour, minute=0):                 # 2026-10-16 — п'ятниця
    return datetime(2026, 10, day, hour, minute, tzinfo=KYIV)


def rows(tmp_path):
    return n.read_jsonl(tmp_path / "nutrition" / "log.jsonl")


# ── біологічна доба ───────────────────────────────────────────────────────────────────────────

def test_bio_day_cutoff_is_two_hours_before_wake():
    late_riser = {"wake": "10:30"}
    assert n.bio_day(at(17, 1, 0), late_riser) == "2026-10-16"       # 01:00 — ще вчорашня доба
    assert n.bio_day(at(17, 8, 29), late_riser) == "2026-10-16"
    assert n.bio_day(at(17, 8, 30), late_riser) == "2026-10-17"
    assert n.bio_day(at(17, 9, 0), late_riser) == "2026-10-17"


def test_bio_day_never_wraps_before_midnight():
    assert n.bio_day(at(17, 0, 10), {"wake": "01:30"}) == "2026-10-17"      # підйом о 01:30: межа не ходить у вчора
    assert n.bio_day(at(17, 0, 5), {"wake": "02:10"}) == "2026-10-16"       # межа 00:10: о 00:05 ще вчора
    assert n.bio_day(at(17, 0, 10), {"wake": "02:10"}) == "2026-10-17"


def test_bio_day_falls_back_to_the_default_wake():
    assert n.bio_day(at(17, 3, 0)) == "2026-10-16"                  # типовий підйом 07:30 → межа 05:30
    assert n.bio_day(at(17, 6, 0), None) == "2026-10-17"
    assert n.bio_day(at(17, 3, 0), {"wake": "сьома"}) == "2026-10-16"   # сміття в розкладі не валить облік


def test_log_add_reads_the_clients_wake_time(tmp_path):
    d = n.data_dir(tmp_path)
    n.save_json(d / "schedule.json", n.validate_schedule({"wake": "10:30"}))
    assert n.log_add(tmp_path, meal="snack", what="сир", kcal=200, now=at(17, 9, 0))["date"] == "2026-10-17"
    assert n.log_add(tmp_path, meal="snack", what="сир", kcal=200, now=at(17, 8, 0))["date"] == "2026-10-16"
    assert n.log_add(tmp_path, meal="snack", what="сир", kcal=200, day="2026-10-10", now=at(17, 8, 0))["date"] == "2026-10-10"


def test_a_corrupt_schedule_does_not_break_the_log(tmp_path):
    d = n.data_dir(tmp_path)
    (d / "schedule.json").write_text("{\"wake\": ", encoding="utf-8")
    assert n.log_add(tmp_path, meal="snack", what="сир", kcal=200, now=at(17, 3, 0))["date"] == "2026-10-16"


def test_cli_today_defaults_to_the_biological_day(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(n, "now_local", lambda: at(17, 0, 40))
    assert n.main(["log", "add", "--meal", "snack", "--what", "йогурт", "--kcal", "150"]) == 0
    capsys.readouterr()
    assert n.main(["today"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["date"] == "2026-10-16" and out["kcal"] == 150


# ── види записів щоденника ────────────────────────────────────────────────────────────────────

def test_every_row_stores_kind_and_source(tmp_path):
    n.log_add(tmp_path, meal="lunch", what="паста", kcal=700, protein=30, now=at(16, 13, 30))
    n.log_add(tmp_path, meal="lunch", what="фото", kcal=100, source="photo", now=at(16, 13, 40))
    first, second = rows(tmp_path)
    assert (first["kind"], first["source"]) == ("meal", "text")
    assert (second["kind"], second["source"]) == ("meal", "photo")


def test_corrections_and_leftovers_carry_negative_deltas(tmp_path):
    n.log_add(tmp_path, meal="lunch", what="паста", kcal=700, protein=30, now=at(16, 13, 30))
    n.log_add(tmp_path, meal="lunch", what="не доїв пів порції", kcal=-250, protein=-10, kind="leftover",
              source="photo", now=at(16, 14, 0))
    n.log_add(tmp_path, meal="lunch", what="вилив соус", kcal=-120, protein=0, kind="correction",
              source="voice", now=at(16, 14, 5))
    s = n.day_summary(rows(tmp_path), "2026-10-16", 1940, 135)
    assert (s["kcal"], s["protein"], s["kcal_left"]) == (330, 20, 1610)
    assert s["kcal_lo"] == 330 and s["kcal_hi"] == 330          # діапазон за замовчуванням = центр, дельта теж
    assert s["meals"] == ["lunch"]


def test_a_correction_can_also_add(tmp_path):
    n.log_add(tmp_path, meal="breakfast", what="3 яйця", kcal=300, protein=20, now=at(16, 9, 0))
    n.log_add(tmp_path, meal="breakfast", what="не три, а чотири", kcal=100, protein=6, kind="correction",
              source="voice", now=at(16, 9, 5))
    assert n.day_summary(rows(tmp_path), "2026-10-16")["kcal"] == 400


def test_a_plain_meal_cannot_be_negative_or_huge(tmp_path):
    with pytest.raises(n.InputError):
        n.log_add(tmp_path, meal="lunch", what="x", kcal=-5, now=at(16, 13))
    with pytest.raises(n.InputError):
        n.log_add(tmp_path, meal="lunch", what="x", kcal=100, protein=-3, now=at(16, 13))
    with pytest.raises(n.InputError):
        n.log_add(tmp_path, meal="lunch", what="x", kcal=5001, now=at(16, 13))


def test_delta_rows_are_bounded_too(tmp_path):
    for kcal in (-5001, 5001):
        with pytest.raises(n.InputError):
            n.log_add(tmp_path, meal="lunch", what="x", kcal=kcal, kind="correction", now=at(16, 13))
    n.log_add(tmp_path, meal="lunch", what="x", kcal=-5000, kind="leftover", now=at(16, 13))


def test_kind_and_source_are_validated(tmp_path):
    with pytest.raises(n.InputError, match="kind"):
        n.log_add(tmp_path, meal="lunch", what="x", kcal=1, kind="snack", now=at(16, 13))
    with pytest.raises(n.InputError, match="source"):
        n.log_add(tmp_path, meal="lunch", what="x", kcal=1, source="telepathy", now=at(16, 13))


def test_a_skipped_meal_counts_nothing_but_is_not_silently_eaten(tmp_path):
    n.log_add(tmp_path, meal="breakfast", what="яйця", kcal=300, protein=20, now=at(16, 9, 0))
    skipped = n.log_add(tmp_path, meal="snack", what="прийом ПРОПУЩЕНО", kcal=0, kind="skipped", now=at(16, 17))
    assert (skipped["kind"], skipped["kcal"], skipped["protein"]) == ("skipped", 0, 0)
    s = n.day_summary(rows(tmp_path), "2026-10-16")
    assert s["kcal"] == 300 and s["meals"] == ["breakfast"] and s["skipped"] == ["snack"]


def test_a_skipped_meal_must_be_zero(tmp_path):
    with pytest.raises(n.InputError):
        n.log_add(tmp_path, meal="snack", what="x", kcal=50, kind="skipped", now=at(16, 17))


def test_a_meal_eaten_after_being_marked_skipped_is_not_skipped_any_more(tmp_path):
    n.log_add(tmp_path, meal="snack", what="пропущено", kcal=0, kind="skipped", now=at(16, 17))
    n.log_add(tmp_path, meal="snack", what="сир", kcal=200, protein=20, now=at(16, 18))
    s = n.day_summary(rows(tmp_path), "2026-10-16")
    assert s["meals"] == ["snack"] and s["skipped"] == []


def test_old_rows_without_a_kind_still_count_as_meals():
    old = [{"date": "2026-10-16", "meal": "lunch", "kcal": 500, "protein": 30}]
    s = n.day_summary(old, "2026-10-16")
    assert s["meals"] == ["lunch"] and s["skipped"] == [] and s["kcal"] == 500


def test_cli_log_add_kinds(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    monkeypatch.setattr(n, "now_local", lambda: at(16, 17, 5))
    assert n.main(["log", "add", "--meal", "snack", "--kind", "skipped"]) == 0       # без --kcal і --what
    assert n.main(["log", "add", "--meal", "lunch", "--what", "залишок", "--kcal", "-200", "--protein", "-8",
                   "--kind", "leftover", "--source", "photo"]) == 0
    assert n.main(["log", "add", "--meal", "lunch", "--what", "x", "--kcal", "-200"]) == 2     # звичайний прийом
    assert n.main(["log", "add", "--meal", "lunch", "--what", "x"]) == 2                       # kcal обов'язковий
    capsys.readouterr()
    saved = rows(tmp_path)
    assert [r["kind"] for r in saved] == ["skipped", "leftover"] and saved[1]["source"] == "photo"


# ── анкета: кухня, міри, конверсії ────────────────────────────────────────────────────────────

def test_kitchen_and_measures_are_cleaned_lists():
    p = n.validate_profile({**CLIENT, "kitchen": ["плита", " мікрохвильовка ", "плита", ""], "measures": ["ложки"]})
    assert p["kitchen"] == ["плита", "мікрохвильовка"] and p["measures"] == ["ложки"]
    with pytest.raises(n.InputError, match="kitchen"):
        n.validate_profile({**CLIENT, "kitchen": "плита"})
    with pytest.raises(n.InputError, match="measures"):
        n.validate_profile({**CLIENT, "measures": [1, ["x"]]})


def test_conversions_are_a_table_of_short_strings():
    p = n.validate_profile({**CLIENT, "conversions": {"хліб": "1 скибка = 40 г", "огірок": "1 з долоню = 150 г"}})
    assert p["conversions"]["хліб"] == "1 скибка = 40 г"
    with pytest.raises(n.InputError, match="conversions"):
        n.validate_profile({**CLIENT, "conversions": ["хліб"]})


def test_cli_kitchen_is_replaced_but_conversions_merge_by_key(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert n.main(["profile", "set", json.dumps({**CLIENT, "kitchen": ["плита", "духовка"], "measures": ["ваги"],
                                                  "conversions": {"хліб": "1 скибка = 40 г"}})]) == 0
    assert n.main(["profile", "set", json.dumps({"kitchen": ["плита"], "conversions": {"сир": "пів пачки = 175 г"}})]) == 0
    assert n.main(["profile", "set", json.dumps({"conversions": {"хліб": None}})]) == 0      # null прибирає рядок
    capsys.readouterr()
    saved = json.loads((tmp_path / "nutrition" / "profile.json").read_text(encoding="utf-8"))
    assert saved["kitchen"] == ["плита"]                       # повний список щоразу: зламана духовка не лишається
    assert saved["measures"] == ["ваги"]
    assert saved["conversions"] == {"сир": "пів пачки = 175 г"}
