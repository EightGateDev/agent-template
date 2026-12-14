import json
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

import nutrition as n

KYIV = ZoneInfo("Europe/Kyiv")
PERSON = {"sex": "male", "age": 25, "height_cm": 168, "weight_kg": 75, "activity": "sedentary", "goal": "lose"}


def test_targets_follow_the_playbook_for_the_owners_own_numbers():
    t = n.targets(n.validate_profile(PERSON))
    assert t["tdee"] == 2350          # Mifflin 1680 × 1.4
    assert t["kcal"] == 1940          # −0.5% ваги на тиждень
    assert (t["protein_g"], t["protein_min_g"], t["protein_max_g"]) == (135, 120, 165)
    assert t["goal"] == "lose" and t["medical_hold"] is False


def test_floor_and_medical_hold_never_let_the_target_go_too_low():
    small = {"sex": "female", "age": 60, "height_cm": 150, "weight_kg": 45, "activity": "sedentary", "goal": "lose"}
    assert n.targets(n.validate_profile(small))["kcal"] == 1200
    held = n.targets(n.validate_profile({**PERSON, "medical_flags": ["diabetes"]}))
    assert held["goal"] == "keep" and held["kcal"] == held["tdee"] and held["medical_hold"] is True


def test_profile_rejects_minors_and_nonsense():
    with pytest.raises(n.InputError, match="under_18"):
        n.validate_profile({**PERSON, "age": 17})
    with pytest.raises(n.InputError):
        n.validate_profile({**PERSON, "activity": "couch"})
    with pytest.raises(n.InputError, match="medical_flags"):
        n.validate_profile({**PERSON, "medical_flags": ["diabetes", "pregnant"]})


def test_log_and_day_summary(tmp_path):
    now = datetime(2026, 10, 16, 13, 40, tzinfo=KYIV)
    n.log_add(tmp_path, meal="lunch", what="гречка з куркою", kcal=650, lo=550, hi=750, protein=45, now=now)
    n.log_add(tmp_path, meal="breakfast", what="3 яйця", kcal=420, protein=26, now=now.replace(hour=8))
    entries = n.read_jsonl(tmp_path / "nutrition" / "log.jsonl")
    s = n.day_summary(entries, "2026-10-16", kcal_target=1940, protein_target=135)
    assert (s["kcal"], s["kcal_lo"], s["kcal_hi"], s["protein"]) == (1070, 970, 1170, 71)
    assert s["meals"] == ["breakfast", "lunch"] and s["kcal_left"] == 870 and s["protein_left"] == 64


def test_meal_after_midnight_belongs_to_the_previous_biological_day(tmp_path):
    late = datetime(2026, 10, 17, 0, 30, tzinfo=KYIV)          # 21:30 UTC of the 16th
    entry = n.log_add(tmp_path, meal="snack", what="йогурт", kcal=150, protein=10, now=late)
    assert entry["date"] == "2026-10-16"                        # типовий підйом 07:30 → доба переходить о 05:30
    morning = n.log_add(tmp_path, meal="breakfast", what="яйця", kcal=300, protein=20, now=late.replace(hour=8))
    assert morning["date"] == "2026-10-17"


def test_a_torn_line_does_not_hide_the_day(tmp_path):
    path = tmp_path / "nutrition" / "log.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"date": "2026-10-16", "meal": "lunch", "kcal": 500}) + "\n{\"date\": \"2026-",
                    encoding="utf-8")
    assert len(n.read_jsonl(path)) == 1


def test_weight_trend_compares_weekly_averages(tmp_path):
    for day, kg in (("2026-10-03", 80.0), ("2026-10-05", 79.6), ("2026-10-10", 79.2), ("2026-10-14", 78.8)):
        n.weight_add(tmp_path, kg, day=day)
    t = n.weight_trend(n.read_jsonl(tmp_path / "nutrition" / "weight.jsonl"), "2026-10-16")
    assert (t["avg7"], t["n7"], t["prev7"], t["nprev"], t["delta"]) == (79.0, 2, 79.8, 2, -0.8)


def test_schedule_validation_fills_defaults_and_rejects_bad_times():
    s = n.validate_schedule({"wake": "7:05", "meals": {"lunch": "13:00"}})
    assert s["wake"] == "07:05" and s["meals"] == {"lunch": "13:00"} and s["weekly_day"] == "sun"
    with pytest.raises(n.InputError):
        n.validate_schedule({"wake": "25:00"})
    with pytest.raises(n.InputError):
        n.validate_schedule({"off": ["spam"]})
    with pytest.raises(n.InputError):
        n.validate_schedule({"prep_days": ["sunday"]})


def test_cli_profile_set_merges_and_prints_targets(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert n.main(["profile", "set", json.dumps(PERSON)]) == 0
    assert n.main(["profile", "set", json.dumps({"weight_kg": 74})]) == 0
    saved = json.loads((tmp_path / "nutrition" / "profile.json").read_text(encoding="utf-8"))
    assert saved["weight_kg"] == 74 and saved["sex"] == "male" and saved["targets"]["protein_g"] == 133
    assert '"kcal"' in capsys.readouterr().out


def test_cli_reports_input_errors_without_a_traceback(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert n.main(["profile", "set", json.dumps({**PERSON, "age": 16})]) == 2
    assert "under_18" in capsys.readouterr().err


def test_cli_profile_set_unions_restrictions_and_flags(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert n.main(["profile", "set", json.dumps({**PERSON, "restrictions": ["лактоза"], "medical_flags": ["medication"]})]) == 0
    assert n.main(["profile", "set", json.dumps({"restrictions": ["гриби", "лактоза"], "medical_flags": ["diabetes"]})]) == 0
    saved = json.loads((tmp_path / "nutrition" / "profile.json").read_text(encoding="utf-8"))
    assert saved["restrictions"] == ["лактоза", "гриби"] and saved["medical_flags"] == ["medication", "diabetes"]
    assert saved["targets"]["medical_hold"] is True


def test_target_kcal_agreement_is_honored_within_the_floor():
    base = n.validate_profile({**PERSON, "goal": "keep"})
    t = n.targets({**base, "target_kcal": 1800})
    assert t["kcal"] == 1800 and t["target_kcal"] == 1800 and t["kcal_computed"] == 2350
    low = n.targets({**n.validate_profile({"sex": "female", "age": 30, "height_cm": 165, "weight_kg": 70,
                                           "activity": "light", "goal": "lose"}), "target_kcal": 900})
    assert low["kcal"] == 1200                      # не нижче безпечного мінімуму
    med = n.targets({**base, "target_kcal": 1800, "medical_flags": ["pregnancy"]})
    assert med["kcal"] == med["tdee"] and "target_kcal" not in med    # медичний прапорець override не чіпає


def test_profile_accepts_and_clears_target_kcal():
    p = n.validate_profile({**PERSON, "target_kcal": 2200})
    assert p["target_kcal"] == 2200
    assert "target_kcal" not in n.validate_profile({**p, "target_kcal": None})
    with pytest.raises(n.InputError):
        n.validate_profile({**PERSON, "target_kcal": 99999})


def test_dashboard_is_one_readonly_snapshot_for_my_base(tmp_path):
    now = datetime(2026, 10, 16, 13, 40, tzinfo=KYIV)
    prof = n.validate_profile(PERSON)
    n.save_json(n.data_dir(tmp_path) / "profile.json", {**prof, "targets": n.targets(prof)})
    n.log_add(tmp_path, meal="breakfast", what="3 яйця", kcal=420, protein=26, now=now.replace(hour=8))
    n.weight_add(tmp_path, 74.5, now=now)
    n.fridge_add(tmp_path, {"product": "суші", "eat_by": "2026-10-16", "eat_by_source": "оцінка"})
    (n.data_dir(tmp_path) / "week_plan.md").write_text("# Меню\nД1 ...", encoding="utf-8")
    dash = n.dashboard(tmp_path, now)
    assert dash["date"] == "2026-10-16" and dash["has_profile"] is True
    assert dash["norm"]["kcal"] == 1940 and dash["norm"]["protein_g"] == 135
    assert dash["today"]["kcal"] == 420 and "breakfast" in dash["today"]["meals"]
    assert dash["week"]["days_logged"] == 1 and dash["weight"]["avg7"] == 74.5
    assert dash["fridge"]["active"] == 1 and dash["fridge"]["due"][0]["product"] == "суші"
    assert dash["schedule"]["meals"]["lunch"] and dash["plan_md"].startswith("# Меню")


def test_dashboard_without_a_profile_is_empty_but_valid(tmp_path):
    dash = n.dashboard(tmp_path, datetime(2026, 10, 16, 12, 0, tzinfo=KYIV))
    assert dash["has_profile"] is False and dash["norm"] is None
    assert dash["today"]["kcal"] == 0 and dash["fridge"]["active"] == 0 and dash["plan_md"] == ""
