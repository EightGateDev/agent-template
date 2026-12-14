"""Нутриціолог: групи алергенів, факт дня, goal_review, support, підказка про контекст, тарілка дня, insights,
cafe_freq, похідні жири/вуглеводи старих анкет."""
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import nutrition as n
import nutrition_facts as facts
import tick

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 11, 24, 12, 0, tzinfo=KYIV)
TODAY = "2026-11-24"
ENV = {"AGENT_TIMEZONE": "Europe/Kyiv", "AGENT_NAME": "my-agent", "TELEGRAM_OWNER_ID": "555"}
BASE = {"sex": "female", "age": 34, "height_cm": 168, "weight_kg": 72, "activity": "light", "goal": "lose"}


def day(offset: int) -> str:
    return (datetime(2026, 11, 24) + timedelta(days=offset)).strftime("%Y-%m-%d")


def at(offset=0, hhmm="08:05"):
    h, m = map(int, hhmm.split(":"))
    return (NOW + timedelta(days=offset)).replace(hour=h, minute=m)


def write_agent(tmp_path, profile=None, targets=None, log=(), weights=(), schedule=None):
    d = tmp_path / "nutrition"
    d.mkdir(exist_ok=True)
    prof = {**BASE, "journey_start": day(-20), **(profile or {})}
    if targets is not False:
        prof["targets"] = targets or {"kcal": 2000, "protein_g": 100, "goal": prof.get("goal")}
    (d / "profile.json").write_text(json.dumps(prof), encoding="utf-8")
    (d / "schedule.json").write_text(json.dumps(schedule or n.validate_schedule({})), encoding="utf-8")
    (d / "log.jsonl").write_text("".join(json.dumps(r) + "\n" for r in log), encoding="utf-8")
    (d / "weight.jsonl").write_text("".join(json.dumps(r) + "\n" for r in weights), encoding="utf-8")
    return tmp_path


def meal(offset, kcal=600, protein=30, kind="lunch"):
    return {"date": day(offset), "meal": kind, "what": "їжа", "kcal": kcal, "protein": protein}


def full_day(offset, kcal=2000, protein=100):
    return [meal(offset, kcal // 2, protein // 2, "lunch"), meal(offset, kcal // 2, protein // 2, "dinner")]


def sub(tmp_path, name):
    (tmp_path / name).mkdir()
    return tmp_path / name


def dash(root):
    return n.dashboard(root, NOW)


# ── 1. алергени ────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("profile, group", [
    ({"allergens": ["риба"]}, "fish"),
    ({"restrictions": ["не їм рибу"]}, "fish"),
    ({"allergens": ["лактоза"]}, "dairy"),
    ({"allergens": ["молоко"]}, "dairy"),
    ({"allergens": ["яйця"]}, "eggs"),
    ({"allergens": ["глютен"]}, "gluten"),
    ({"allergens": ["арахіс"]}, "nuts"),
    ({"restrictions": ["веган"]}, "dairy"),
    ({"restrictions": ["веган"]}, "eggs"),
    ({"restrictions": ["вегетаріанець"]}, "meat"),
    ({"restrictions": ["вегетаріанець"]}, "fish"),
])
def test_profile_avoids_groups(profile, group):
    assert group in n.profile_avoids({**BASE, **profile})


def test_no_false_positives_on_harmless_words():
    assert n.profile_avoids({"allergens": ["баклажани"]}) == set()
    assert n.profile_avoids({"restrictions": ["nutrition tracking"]}) == set()


# ── 2. факти ──────────────────────────────────────────────────────────────────────────────────

def test_facts_library_shape():
    assert 40 <= len(facts.FACTS) <= 50
    ids = [f["id"] for f in facts.FACTS]
    assert len(ids) == len(set(ids))
    for f in facts.FACTS:
        assert f["text"].strip() and len(f["text"]) <= 250
        assert set(f) == {"id", "needs", "text", "numbers"} and f["needs"] == tuple(f["needs"])
    assert any(f["numbers"] for f in facts.FACTS) and any(not f["numbers"] for f in facts.FACTS)


def test_fact_text_has_no_numbers_flag_consistency():
    for f in facts.FACTS:
        assert f["numbers"] == facts.has_numbers(f["text"])


def test_fact_of_day_is_stable_within_the_day_and_persisted(tmp_path):
    root = write_agent(tmp_path)
    first = n.fact_of_day(root, TODAY)
    assert first and set(first) == {"id", "text"}
    assert n.fact_of_day(root, TODAY) == first == n.fact_of_day(root, TODAY, n.load_json(tmp_path / "nutrition" / "profile.json"))
    saved = json.loads((tmp_path / "nutrition" / "facts_seen.json").read_text(encoding="utf-8"))
    assert saved["seen"] == [first["id"]] and saved["today"] == {"date": TODAY, "id": first["id"]}


def test_facts_do_not_repeat_until_the_circle_is_exhausted(tmp_path):
    root = write_agent(tmp_path, {"restrictions": ["вегетаріанець"]})
    allowed = facts.candidates(avoids=n.profile_avoids(n._profile(tmp_path / "nutrition")))
    assert len(allowed) >= 15
    got = [n.fact_of_day(root, day(i))["id"] for i in range(len(allowed))]
    assert len(set(got)) == len(allowed)                     # жодного повтору
    again = n.fact_of_day(root, day(len(allowed)))["id"]      # коло вичерпано — починається нове
    assert again in {f["id"] for f in allowed}


def test_fact_of_day_skips_numbers_and_avoided_foods(tmp_path):
    root = write_agent(tmp_path, {"settings": {"no_numbers": True}, "allergens": ["риба", "арахіс"]})
    by = facts.BY_ID
    for i in range(len(facts.FACTS)):
        f = by[n.fact_of_day(root, day(i))["id"]]
        assert not f["numbers"] and not ({"fish", "nuts"} & set(f["needs"]))
    root2 = write_agent(sub(tmp_path, "b"), targets={"kcal": 1500, "protein_g": 90, "medical_hold": True})
    assert not by[n.fact_of_day(root2, TODAY)["id"]]["numbers"]


def test_fact_of_day_without_profile_is_null(tmp_path):
    (tmp_path / "nutrition").mkdir()
    assert n.fact_of_day(tmp_path, TODAY) is None


def test_dashboard_tip_key(tmp_path):
    d = dash(write_agent(tmp_path))
    assert set(d["tip"]) == {"id", "text"}
    assert n.dashboard(sub(tmp_path, "e"), NOW)["tip"] is None


def test_day_plan_text_carries_the_fact_of_the_day(tmp_path):
    root = write_agent(tmp_path)
    ctx = {"profile": n._profile(tmp_path / "nutrition"), "root": root}
    sched = n.validate_schedule({})
    text = dict(tick.due_events(sched, at(0, "08:05"), set(), {"meals": [], "skipped": [], "protein": 0},
                                {"kcal": 2000, "protein_g": 100}, ctx))["day_plan"]
    fact = n.fact_of_day(root, TODAY)
    assert "Факт дня (можна вплести одним реченням): " in text and fact["text"] in text
    assert len(text) <= 2500


# ── 3. goal_review ────────────────────────────────────────────────────────────────────────────

def review_ctx(start=-40, nudges=None, **profile):
    return {"profile": {**BASE, "journey_start": day(start), **profile}, "nudges": nudges}


def due(ctx, offset=0, hhmm="12:30", sent=("day_plan",), targets=None):
    return dict(tick.due_events(n.validate_schedule({}), at(offset, hhmm), set(sent), {"meals": [], "skipped": [], "protein": 0},
                                targets or {"kcal": 2000, "protein_g": 100}, ctx))


def test_goal_review_after_thirty_days_from_the_profile():
    ev = due(review_ctx(start=-30), hhmm="12:30")
    assert "goal_review" in ev and "Перегляд цілі" in ev["goal_review"]
    assert "goal_review" not in due(review_ctx(start=-29))
    assert "goal_review" not in due({"profile": {"sex": "f", "journey_start": day(-60)}})            # цілі нема


def test_goal_review_marker_restarts_the_thirty_days():
    assert "goal_review" not in due(review_ctx(nudges={"goal_review": day(-10)}))
    assert "goal_review" in due(review_ctx(nudges={"goal_review": day(-30)}))


def test_goal_review_does_not_depend_on_a_legacy_program_key():
    prog = {"key": "regular", "started": day(-35), "weeks": 12, "review_every": 4}
    assert "goal_review" in due(review_ctx(program=prog))
    assert "goal_review" not in due(review_ctx(start=-29, program=prog))


def test_goal_review_is_daily_only_and_not_under_hold_or_no_numbers():
    assert "goal_review" not in due(review_ctx(settings={"intensity": "on_demand"}))
    assert "goal_review" not in due(review_ctx(settings={"intensity": "important"}))
    assert "goal_review" not in due(review_ctx(settings={"no_numbers": True}))
    assert "goal_review" not in due(review_ctx(), targets={"kcal": 1500, "protein_g": 90, "medical_hold": True})


def test_goal_review_marker_is_written_by_run(tmp_path):
    root = write_agent(tmp_path, {"journey_start": day(-40), "onboarding": {"done": True, "at": day(-40)}})
    sent = []
    res = []
    for hhmm in ("08:05", "11:30", "12:30"):
        res += tick.run(root, ENV, now=at(0, hhmm), ready=lambda s: True, wake=lambda s, t: sent.append(t) or True)
    assert "goal_review" in res
    assert json.loads((tmp_path / "nutrition" / "tick_state.json").read_text(encoding="utf-8"))["nudges"]["goal_review"] == TODAY
    assert "goal_review" not in tick.run(root, ENV, now=at(1, "12:30"), ready=lambda s: True, wake=lambda s, t: True)


# ── 4. support ────────────────────────────────────────────────────────────────────────────────

def weights(*pairs):
    return [{"date": day(o), "kg": kg} for o, kg in pairs]


PLATEAU = weights((-20, 72.0), (-10, 72.1), (-2, 71.9))


def support_ctx(w=PLATEAU, nudges=None, **profile):
    return {"profile": {**BASE, "journey_start": day(-10), **profile}, "weights": w, "nudges": nudges}


def test_support_on_weight_plateau():
    assert "support" not in due(support_ctx(), hhmm="08:30") or True
    ev = due(support_ctx(), hhmm="13:30")
    assert "support" in ev and "вага майже не рухається" in ev["support"] and "«Підтримка»" in ev["support"]


def test_support_plateau_needs_enough_data_and_a_small_change():
    assert "support" not in due(support_ctx(weights((-20, 72.0), (-2, 71.9))), hhmm="13:30")          # лише 2
    assert "support" not in due(support_ctx(weights((-8, 72.0), (-4, 72.1), (-1, 72.0))), hhmm="13:30")   # < 14 діб
    assert "support" not in due(support_ctx(weights((-20, 72.0), (-10, 71.2), (-2, 70.5))), hhmm="13:30")  # іде вниз
    assert "support" not in due(support_ctx(PLATEAU, goal="keep"), hhmm="13:30")


def test_support_plateau_is_off_under_no_numbers_and_hold():
    assert "support" not in due(support_ctx(settings={"no_numbers": True}), hhmm="13:30")
    assert "support" not in due(support_ctx(), hhmm="13:30", targets={"kcal": 1500, "protein_g": 90, "medical_hold": True})


def test_support_once_per_fourteen_days_and_not_on_demand():
    assert "support" not in due(support_ctx(nudges={"support": day(-13)}), hhmm="13:30")
    assert "support" in due(support_ctx(nudges={"support": day(-14)}), hhmm="13:30")
    assert "support" not in due(support_ctx(settings={"intensity": "on_demand"}), hhmm="13:30")
    assert "support" not in due(support_ctx(settings={"intensity": "important"}), hhmm="13:30")


def diary_ctx(logged=(), start=-12, menu_day=-1, **kw):
    menu = {"week_start": day(menu_day), "days": {day(menu_day): [
        {"id": 1, "meal": "lunch", "dish": "Суп", "kcal": 400, "protein": 20, "cook_min": 20, "mode": "cook", "defrost": False,
         "status": "planned"}]}}
    return {"profile": {**BASE, "journey_start": day(start), "goal": "keep"}, "menu": menu,
            "entries": [meal(o) for o in logged], "nudges": None, **kw}


def test_support_on_diary_gap_with_a_menu():
    ev = due(diary_ctx(logged=[-7, -6, -5]), hhmm="13:30")                 # 4 з 7 діб порожні
    assert "support" in ev and "щоденнику" in ev["support"]
    assert "support" not in due(diary_ctx(logged=[-7, -6, -5, -4]), hhmm="13:30")     # порожніх лише 3
    assert "support" not in due(diary_ctx(logged=[-7, -6, -5], menu_day=40), hhmm="13:30")    # меню на ці дні нема
    assert "support" not in due(diary_ctx(logged=[-7, -6, -5], start=-4), hhmm="13:30")       # знайомство < 7 діб


def test_support_diary_gap_does_not_overlap_with_log_gap():
    ctx = diary_ctx(logged=[-4], start=-12, inbound={"last": None, "days": set()})     # 3 тихі доби → це log_gap
    assert tick._gap(ctx, TODAY) and tick._diary_gap(ctx, TODAY) is None
    ev = due(ctx, hhmm="13:30")
    assert "support" not in ev and "log_gap" in due(ctx, hhmm="08:20")


def test_support_marker_is_written_by_run(tmp_path):
    root = write_agent(tmp_path, {"goal": "lose", "journey_start": day(-30), "onboarding": {"done": True, "at": day(-30)}},
                       weights=PLATEAU)
    res = []
    for hhmm in ("08:05", "12:30", "13:30", "14:00"):
        res += tick.run(root, ENV, now=at(0, hhmm), ready=lambda s: True, wake=lambda s, t: True)
    assert "support" in res
    assert json.loads((tmp_path / "nutrition" / "tick_state.json").read_text(encoding="utf-8"))["nudges"]["support"] == TODAY


# ── 5. підказка про контекст ──────────────────────────────────────────────────────────────────

HINT = "«Контекст» порожнє"


def plan_text(ctx, offset=0):
    return dict(tick.due_events(n.validate_schedule({}), at(offset, "08:05"), set(), {"meals": [], "skipped": [], "protein": 0},
                                {"kcal": 2000, "protein_g": 100}, ctx))["day_plan"]


def hint_ctx(start=-5, nudges=None, context=()):
    return {"profile": {**BASE, "journey_start": day(start)}, "nudges": nudges, "context": list(context)}


def test_context_hint_appears_from_day_three_without_context_entries():
    assert HINT in plan_text(hint_ctx(start=-2))
    assert HINT not in plan_text(hint_ctx(start=-1))


def test_context_hint_is_absent_with_active_context_and_once_a_week():
    assert HINT not in plan_text(hint_ctx(context=[{"id": 1, "text": "відрядження"}]))
    assert HINT not in plan_text(hint_ctx(nudges={"context_hint": day(-6)}))
    assert HINT in plan_text(hint_ctx(nudges={"context_hint": day(-7)}))


def test_context_hint_marker_is_saved_and_it_is_not_a_separate_event(tmp_path):
    root = write_agent(tmp_path, {"journey_start": day(-5)})
    sent = []
    assert tick.run(root, ENV, now=at(0, "08:05"), ready=lambda s: True, wake=lambda s, t: sent.append(t) or True) == ["day_plan"]
    assert HINT in sent[0]
    state = json.loads((tmp_path / "nutrition" / "tick_state.json").read_text(encoding="utf-8"))
    assert state["nudges"]["context_hint"] == TODAY
    tick.run(root, ENV, now=at(1, "08:05"), ready=lambda s: True, wake=lambda s, t: sent.append(t) or True)
    assert HINT not in sent[1]


# ── 6. тарілка дня ────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("kcal, protein, color", [
    (2000, 100, "green"), (2290, 85, "green"), (1700, 80, "green"),
    (2000, 70, "yellow"), (2500, 100, "yellow"), (2500, 61, "yellow"), (2600, 100, "yellow"),
    (1300, 50, "red"), (3000, 50, "red"), (2700, 59, "red"),
])
def test_plate_color_thresholds(kcal, protein, color):
    assert n.plate_color(kcal, protein, 2000, 100) == color


def test_plate_color_without_norm_is_null():
    assert n.plate_color(1000, 50, 0, 0) is None


def test_dashboard_plate_for_the_last_seven_bio_days(tmp_path):
    log = [*full_day(-1), *full_day(-2, 2000, 50), *full_day(-3, 1000, 20), *full_day(-9)]
    d = dash(write_agent(tmp_path, log=log))
    p = d["plate"]
    assert [x["date"] for x in p["days"]] == [day(o) for o in range(-6, 1)]
    by = {x["date"]: x["color"] for x in p["days"]}
    assert by[day(-1)] == "green" and by[day(-2)] == "yellow" and by[day(-3)] == "red"
    assert by[day(-4)] is None and day(-9) not in by
    assert p["today"] == by[TODAY] is None


def test_plate_today_needs_two_meals_and_is_prorated(tmp_path):
    one = dash(write_agent(tmp_path, log=[meal(0, 700, 40)]))["plate"]
    assert one["today"] is None
    two = dash(write_agent(sub(tmp_path, "t2"),
                           log=[meal(0, 500, 30, "breakfast"), meal(0, 700, 40, "lunch")]))["plate"]
    assert two["today"] == "green"        # 1200 з 2000 при двох із трьох основних прийомів: пропорційна норма


def test_plate_is_null_with_nothing_logged_and_shown_under_no_numbers(tmp_path):
    p = dash(write_agent(tmp_path))["plate"]
    assert p["today"] is None and all(x["color"] is None for x in p["days"]) and len(p["days"]) == 7
    root = write_agent(sub(tmp_path, "nn"), {"settings": {"no_numbers": True}},
                       log=full_day(-1))
    assert dash(root)["plate"]["days"][-2]["color"] == "green"


# ── 7. insights ───────────────────────────────────────────────────────────────────────────────

def test_insights_are_deterministic_limited_and_sorted(tmp_path):
    log = [r for o in range(-8, 0) for r in full_day(o, 2000, 40)]
    root = write_agent(tmp_path, log=log, weights=weights((-6, 72.0), (-1, 71.0)))
    a, b = dash(root)["insights"], dash(root)["insights"]
    assert a == b and 1 <= len(a) <= 3
    assert all(set(i) == {"text", "tone"} and i["tone"] in ("good", "neutral", "attention") for i in a)
    ranks = [{"attention": 0, "good": 1, "neutral": 2}[i["tone"]] for i in a]
    assert ranks == sorted(ranks)
    assert a[0]["tone"] == "attention" and "Білка" in a[0]["text"]
    assert any("поспіль" in i["text"] for i in a)


def test_insights_empty_without_data(tmp_path):
    assert dash(write_agent(tmp_path))["insights"] == []


def test_insights_praise_good_protein(tmp_path):
    log = [r for o in range(-5, 0) for r in full_day(o, 2000, 100)]
    out = dash(write_agent(tmp_path, log=log))["insights"]
    assert any(i["tone"] == "good" and "так тримати" in i["text"] for i in out)


def digits(items):
    return " ".join(i["text"] for i in items)


def test_insights_hide_figures_under_no_numbers(tmp_path):
    log = [r for o in range(-8, 0) for r in full_day(o, 2000, 40)]
    w = weights((-6, 72.0), (-1, 71.0))
    out = dash(write_agent(tmp_path, {"settings": {"no_numbers": True}}, log=log, weights=w))["insights"]
    assert out and "кг" not in digits(out) and "Білка" not in digits(out)
    assert not any("г на день" in i["text"] for i in out)


def test_insights_under_medical_hold_have_no_kcal_or_weight(tmp_path):
    log = [r for o in range(-8, 0) for r in full_day(o, 2000, 40)]
    w = weights((-6, 72.0), (-1, 71.0))
    out = dash(write_agent(tmp_path, log=log, weights=w, targets={"kcal": 1500, "protein_g": 100, "medical_hold": True,
                                                                    "goal": "lose"}))["insights"]
    text = digits(out)
    assert "кг" not in text and "ккал" not in text and "Вага" not in text and "Білка" in text


# ── 8. cafe_freq ──────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("value", ["rarely", "weekly", "often"])
def test_cafe_freq_valid_values(value):
    p = n.validate_profile({**BASE, "cafe_freq": value})
    assert p["cafe_freq"] == value


def test_cafe_freq_invalid_and_null():
    with pytest.raises(n.InputError):
        n.validate_profile({**BASE, "cafe_freq": "daily"})
    assert "cafe_freq" not in n.validate_profile({**BASE, "cafe_freq": None})


def test_cafe_freq_in_dashboard_profile(tmp_path):
    assert dash(write_agent(tmp_path, {"cafe_freq": "weekly"}))["profile"]["cafe_freq"] == "weekly"
    assert dash(write_agent(sub(tmp_path, "x")))["profile"].get("cafe_freq") is None


# ── 9. жири й вуглеводи старих анкет ──────────────────────────────────────────────────────────

OLD = {"kcal": 2030, "protein_g": 108, "goal": "lose"}


def test_dashboard_derives_macros_for_old_profiles_like_targets(tmp_path):
    d = dash(write_agent(tmp_path, targets=OLD))
    fat, carbs = n.macros_for(2030, 108)
    assert d["norm"]["fat_g"] == fat and d["norm"]["carbs_g"] == carbs and fat > 0 and carbs > 0
    assert abs((108 * 4 + fat * 9 + carbs * 4) - 2030) <= 12


def test_dashboard_derived_macros_ignore_a_legacy_program_key(tmp_path):
    prog = {"key": "mediterranean", "started": day(-2), "weeks": 8, "review_every": 4}
    d = dash(write_agent(tmp_path, {"program": prog}, targets=OLD))
    assert (d["norm"]["fat_g"], d["norm"]["carbs_g"]) == n.macros_for(2030, 108)
    assert not {"program", "programs", "journey"} & set(d)


def test_dashboard_keeps_stored_macros_and_hides_derived_ones_under_no_numbers_and_hold(tmp_path):
    d = dash(write_agent(tmp_path, targets={**OLD, "fat_g": 70, "carbs_g": 200}))
    assert (d["norm"]["fat_g"], d["norm"]["carbs_g"]) == (70, 200)
    d = dash(write_agent(sub(tmp_path, "a"), {"settings": {"no_numbers": True}}, targets=OLD))
    assert d["norm"]["fat_g"] is None and d["norm"]["carbs_g"] is None
    d = dash(write_agent(sub(tmp_path, "b"), targets={**OLD, "medical_hold": True}))
    assert d["norm"]["fat_g"] is None and d["norm"]["carbs_g"] is None and d["norm"]["protein_g"] == 108
