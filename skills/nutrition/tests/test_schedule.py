"""Розклад клієнта: нові події, ping_until, старі назви (usage rules: RULES.md §1)."""
import json

import pytest

import nutrition as n


def test_default_schedule_is_the_new_rhythm():
    d = n.DEFAULT_SCHEDULE
    assert d["wake"] == "07:30" and d["sleep"] == "23:00" and d["ping_until"] is None
    assert d["meals"] == {"breakfast": "08:00", "lunch": "13:00", "snack": "16:30", "dinner": "19:00"}
    assert (d["weekly_day"], d["weekly_time"], d["prep_days"], d["prep_time"], d["summary_day"]) == \
        ("sun", "18:00", ["sun", "wed"], "15:00", "mon")
    assert d["off"] == ["protein_evening"]


def test_events_are_the_new_set():
    assert n.EVENTS == ("day_plan", "meal_ping", "prep", "defrost", "weekly_plan", "spoil", "followup", "protein_evening",
                        "recipe_ping", "menu_defrost", "evening_review", "water", "log_gap", "pause_offer",
                        "app_changes", "goal_review", "support", "streak_save")


def test_validate_schedule_keeps_the_protein_check_off_by_default():
    assert n.validate_schedule({})["off"] == ["protein_evening"]
    assert n.validate_schedule({"off": []})["off"] == []


def test_validate_schedule_does_not_share_the_default_lists():
    s = n.validate_schedule({})
    s["off"].append("x")
    s["prep_days"].append("mon")
    assert n.DEFAULT_SCHEDULE["off"] == ["protein_evening"] and n.DEFAULT_SCHEDULE["prep_days"] == ["sun", "wed"]


def test_legacy_event_names_are_mapped_not_refused():
    s = n.validate_schedule({"off": ["morning_menu", "meal_check", "prep_reminder", "weekly_summary", "weekly_plan"]})
    assert s["off"] == ["day_plan", "meal_ping", "prep", "weekly_plan"]
    with pytest.raises(n.InputError):
        n.validate_schedule({"off": ["spam"]})


def test_ping_until_is_validated_and_may_be_null():
    assert n.validate_schedule({"ping_until": "21:00"})["ping_until"] == "21:00"
    assert n.validate_schedule({"ping_until": ""})["ping_until"] is None
    assert n.validate_schedule({"ping_until": None})["ping_until"] is None
    with pytest.raises(n.InputError):
        n.validate_schedule({"ping_until": "25:00"})


def test_summary_day_can_be_switched_off():
    assert n.validate_schedule({"summary_day": None})["summary_day"] is None
    with pytest.raises(n.InputError):
        n.validate_schedule({"summary_day": "funday"})


def test_effective_ping_until_default_is_half_past_eight():
    assert n.effective_ping_until(n.validate_schedule({})) == "20:30"          # вечеря 19:00 + 15 хв < 20:30


def test_effective_ping_until_follows_a_late_dinner():
    s = n.validate_schedule({"meals": {"breakfast": "09:00", "dinner": "21:00"}})
    assert n.effective_ping_until(s) == "21:15"


def test_effective_ping_until_without_meals_is_the_floor():
    assert n.effective_ping_until(n.validate_schedule({"meals": {}})) == "20:30"


def test_effective_ping_until_is_capped_half_an_hour_before_sleep():
    late = n.validate_schedule({"meals": {"dinner": "22:30"}})                   # 22:45, а сон о 23:00
    assert n.effective_ping_until(late) == "22:30"
    early = n.validate_schedule({"sleep": "21:00"})                              # 20:30 = сон − 30 хв
    assert n.effective_ping_until(early) == "20:30"
    earlier = n.validate_schedule({"sleep": "20:30"})
    assert n.effective_ping_until(earlier) == "20:00"


def test_effective_ping_until_explicit_value_is_capped_as_well():
    assert n.effective_ping_until(n.validate_schedule({"ping_until": "21:45"})) == "21:45"
    assert n.effective_ping_until(n.validate_schedule({"ping_until": "23:30"})) == "22:30"


def test_effective_ping_until_when_the_client_sleeps_after_midnight():
    owl = n.validate_schedule({"wake": "10:30", "sleep": "01:00",
                               "meals": {"breakfast": "11:00", "lunch": "15:00", "dinner": "23:30"}})
    assert n.effective_ping_until(owl) == "23:45"                                # вечеря 23:30 + 15; сон 01:00 − 30 = 00:30
    midnight_dinner = n.validate_schedule({"wake": "10:30", "sleep": "01:00", "meals": {"dinner": "00:30"}})
    assert n.effective_ping_until(midnight_dinner) == "00:30"                    # 00:45 зрізано до сну − 30 хв
    explicit = n.validate_schedule({"wake": "10:30", "sleep": "01:00", "ping_until": "00:10"})
    assert n.effective_ping_until(explicit) == "00:10"                           # 00:10 — це вже після опівночі


def test_a_scheduled_time_after_ping_until_is_warned_about():
    s = n.validate_schedule({"weekly_time": "21:30"})
    assert any("weekly_time" in w and "20:30" in w for w in n.schedule_warnings(s))
    assert n.schedule_warnings(n.validate_schedule({})) == []
    quiet = n.validate_schedule({"weekly_time": "21:30", "off": ["weekly_plan", "protein_evening"]})
    assert n.schedule_warnings(quiet) == []                                      # вимкнену подію не лякаємо
    late_prep = n.validate_schedule({"prep_time": "22:00"})                      # пінг заготовки о 21:30
    assert any("prep_time" in w for w in n.schedule_warnings(late_prep))


def test_an_empty_window_is_warned_about(tmp_path):
    shut = n.validate_schedule({"ping_until": "07:45"})                          # план дня о 08:00, а пінги закінчились о 07:45
    assert any("план дня" in w and "07:45" in w for w in n.schedule_warnings(shut))
    assert not any("план дня" in w for w in n.schedule_warnings(n.validate_schedule({})))
    no_breakfast = n.validate_schedule({"meals": {"lunch": "13:00"}, "ping_until": "07:50"})     # підйом 07:30 + 30 хв = 08:00
    assert any("план дня" in w for w in n.schedule_warnings(no_breakfast))


def test_cli_schedule_off_accepts_legacy_names_and_shows_the_effective_end(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert n.main(["schedule", "set", json.dumps({"weekly_time": "21:30"})]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["effective_ping_until"] == "20:30" and out["warnings"]
    assert n.main(["schedule", "off", "meal_check"]) == 0
    assert "meal_ping" in json.loads(capsys.readouterr().out)["off"]
    assert n.main(["schedule", "off", "weekly_summary"]) == 2                    # такої події більше нема
    assert n.main(["schedule", "off", "spam"]) == 2
    capsys.readouterr()
    saved = json.loads((tmp_path / "nutrition" / "schedule.json").read_text(encoding="utf-8"))
    assert "effective_ping_until" not in saved and "warnings" not in saved


def test_cli_schedule_on_brings_the_protein_check_back(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert n.main(["schedule", "set", "{}"]) == 0
    assert n.main(["schedule", "on", "protein_evening"]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["off"] == []


def test_schedule_set_ignores_the_view_fields_the_agent_may_paste_back(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert n.main(["schedule", "set", "{}"]) == 0
    assert n.main(["schedule", "show"]) == 0
    assert n.main(["schedule", "set", json.dumps({"effective_ping_until": "20:30", "warnings": [], "wake": "09:00"})]) == 0
    capsys.readouterr()
    saved = json.loads((tmp_path / "nutrition" / "schedule.json").read_text(encoding="utf-8"))
    assert saved["wake"] == "09:00" and "effective_ping_until" not in saved


def test_schedule_show_without_a_file_is_still_empty(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    assert n.main(["schedule", "show"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
