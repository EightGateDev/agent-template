"""Шар даних нутриціолога v2 (docs/nutrition-v2-plan.md): анкета, меню, кошик, вода, контекст, зміни,
підсумки, видалення, dashboard."""
import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

import nutrition as n

KYIV = ZoneInfo("Europe/Kyiv")
NOW = datetime(2026, 11, 24, 12, 0, tzinfo=KYIV)
TODAY = "2026-11-24"
BASE = {"sex": "female", "age": 34, "height_cm": 168, "weight_kg": 72, "activity": "light", "goal": "lose"}


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    """cli(*argv) → (rc, json | stderr); час зафіксований, AGENT_DIR — тека тесту."""
    monkeypatch.setenv("AGENT_DIR", str(tmp_path))
    state = {"now": NOW}
    monkeypatch.setattr(n, "now_local", lambda: state["now"])

    def run(*argv):
        capsys.readouterr()
        rc = n.main([str(a) for a in argv])
        out = capsys.readouterr()
        if rc == 0:
            return rc, json.loads(out.out)
        return rc, out.err

    run.root = tmp_path
    run.state = state
    run.ndir = tmp_path / "nutrition"
    return run


def ok(cli, *argv):
    rc, out = cli(*argv)
    assert rc == 0, out
    return out


def bad(cli, *argv):
    rc, out = cli(*argv)
    assert rc == 2 and out.startswith("ERROR:"), (rc, out)
    return out


def setup_profile(cli, **extra):
    return ok(cli, "profile", "set", json.dumps({**BASE, **extra}))


def stored(cli, name):
    return json.loads((cli.ndir / name).read_text(encoding="utf-8"))


def rows(cli, name):
    return [json.loads(x) for x in (cli.ndir / name).read_text(encoding="utf-8").splitlines()]


# ── анкета v2 ─────────────────────────────────────────────────────────────────────────────────

def test_goal_accepts_energy_and_regular_and_counts_them_as_keep():
    for goal in ("energy", "regular"):
        t = n.targets(n.validate_profile({**BASE, "goal": goal}))
        assert t["goal"] == "keep" and t["kcal"] == t["tdee"]


def test_v2_fields_are_validated_and_normalised():
    p = n.validate_profile({**BASE, "goal_words": "  більше   енергії  ", "concerns": ["no_time", "no_time"],
                            "target_weight_kg": "65.04", "cook_mode": "mixed", "budget": "до 1500 на тиждень",
                            "services": ["silpo"], "allergens": ["арахіс", " ", "арахіс"],
                            "favorite_places": ["Сушія"], "household": "3"})
    assert p["goal_words"] == "більше енергії" and p["concerns"] == ["no_time"]
    assert p["target_weight_kg"] == 65.0 and p["household"] == 3 and p["allergens"] == ["арахіс"]


@pytest.mark.parametrize("field,value", [
    ("goal", "fly"), ("goal_words", "x" * 201), ("concerns", ["sleepy"]), ("concerns", "no_time"),
    ("target_weight_kg", 20), ("target_weight_kg", "abc"), ("cook_mode", "grill"), ("budget", "x" * 81),
    ("services", ["uber"]), ("allergens", "арахіс"), ("favorite_places", [f"місце {i}" for i in range(21)]), ("household", 0),
    ("household", 11), ("medical_flags", ["spleen"]),
])
def test_v2_fields_reject_nonsense(field, value):
    with pytest.raises(n.InputError):
        n.validate_profile({**BASE, field: value})


def test_new_medical_flags_are_a_hold():
    for flag in ("kidney", "liver", "heart", "gi"):
        t = n.targets(n.validate_profile({**BASE, "medical_flags": [flag]}))
        assert t["medical_hold"] is True and t["goal"] == "keep" and "timeline" not in t


def test_null_removes_optional_scalars():
    p = n.validate_profile({**BASE, "goal_words": None, "target_weight_kg": None, "cook_mode": None,
                            "household": None, "budget": None})
    assert not {"goal_words", "target_weight_kg", "cook_mode", "household", "budget"} & set(p)


def test_settings_validation_and_defaults():
    with pytest.raises(n.InputError):
        n.validate_profile({**BASE, "settings": {"intensity": "loud"}})
    with pytest.raises(n.InputError):
        n.validate_profile({**BASE, "settings": {"no_numbers": "yes"}})
    with pytest.raises(n.InputError):
        n.validate_profile({**BASE, "settings": {"water": {"reminders": 4}}})
    with pytest.raises(n.InputError):
        n.validate_profile({**BASE, "settings": {"colour": "red"}})
    s = n.settings_of({})
    assert s == {"intensity": "daily", "no_numbers": False, "tone": "warm", "meal_reminders": True,
                 "cart_suggestions": True, "shop_hints": True, "water": {"enabled": False, "glass_ml": 250, "reminders": 2}}
    assert n.settings_of({"settings": {"water": {"enabled": True}}})["water"] == \
        {"enabled": True, "glass_ml": 250, "reminders": 2}


def test_eating_disorder_forces_no_numbers_even_against_the_clients_setting():
    p = n.validate_profile({**BASE, "medical_flags": ["eating_disorder"], "settings": {"no_numbers": False}})
    assert p["settings"]["no_numbers"] is True
    assert n.settings_of({"medical_flags": ["eating_disorder"], "settings": {"no_numbers": False}})["no_numbers"]


def test_settings_of_survives_a_hand_broken_file():
    assert n.settings_of({"settings": {"intensity": "banana"}})["intensity"] == "daily"
    assert n.settings_of({"settings": "junk"})["tone"] == "warm"


def test_profile_set_merges_settings_deeply_and_appends_allergens(cli):
    setup_profile(cli, allergens=["арахіс"], settings={"water": {"enabled": True}, "tone": "short"})
    ok(cli, "profile", "set", json.dumps({"settings": {"water": {"reminders": 3}}, "allergens": ["молоко"]}))
    p = stored(cli, "profile.json")
    assert p["settings"] == {"water": {"enabled": True, "reminders": 3}, "tone": "short"}
    assert p["allergens"] == ["арахіс", "молоко"]
    ok(cli, "profile", "set", json.dumps({"allergens": ["горіхи"], "replace_lists": True}))
    assert stored(cli, "profile.json")["allergens"] == ["горіхи"]


def test_profile_set_rejects_bad_values_without_touching_the_file(cli):
    setup_profile(cli)
    before = (cli.ndir / "profile.json").read_text(encoding="utf-8")
    bad(cli, "profile", "set", '{"household": 99}')
    bad(cli, "profile", "set", '{"settings": {"intensity": "x"}}')
    assert (cli.ndir / "profile.json").read_text(encoding="utf-8") == before


def test_old_profile_without_v2_fields_still_works(cli):
    (cli.ndir).mkdir()
    old = {**BASE, "restrictions": [], "medical_flags": [], "targets": {"kcal": 1700}}
    (cli.ndir / "profile.json").write_text(json.dumps(old), encoding="utf-8")
    ok(cli, "profile", "set", '{"weight_kg": 71}')
    t = stored(cli, "profile.json")["targets"]
    assert t["kcal"] and t["fat_g"] and t["water_ml"]


# ── targets ───────────────────────────────────────────────────────────────────────────────────

def test_targets_add_fat_carbs_water():
    t = n.targets(n.validate_profile(BASE))
    assert t["fat_g"] == round(t["kcal"] * 0.30 / 9)
    assert t["carbs_g"] == round((t["kcal"] - t["protein_g"] * 4 - t["fat_g"] * 9) / 4)
    assert t["water_ml"] == 2500          # 72 кг × 30 = 2160 + 250 (light) → 2410 → 2500
    assert t["water_ml"] % 250 == 0
    assert n.targets(n.validate_profile({**BASE, "activity": "very_active"}))["water_ml"] == 3000


def test_old_target_keys_are_unchanged():
    t = n.targets(n.validate_profile({"sex": "male", "age": 25, "height_cm": 168, "weight_kg": 75,
                                      "activity": "sedentary", "goal": "lose"}))
    assert (t["tdee"], t["kcal"], t["protein_g"], t["protein_min_g"], t["protein_max_g"]) == (2350, 1940, 135, 120, 165)
    assert t["floor_kcal"] == 1500


def test_carbs_never_negative_under_the_floor():
    t = n.targets(n.validate_profile({"sex": "female", "age": 60, "height_cm": 150, "weight_kg": 45,
                                      "activity": "sedentary", "goal": "lose"}))
    assert t["kcal"] == 1200 and t["carbs_g"] >= 0


def test_timeline_for_lose_gain_and_unrealistic():
    t = n.targets(n.validate_profile({**BASE, "target_weight_kg": 65}))["timeline"]
    assert t["realistic"] is True and t["weeks"] > 0 and 0.18 <= t["rate_kg_week"] <= 0.6 and t["note"] == ""
    gain = n.targets(n.validate_profile({**BASE, "goal": "gain", "target_weight_kg": 75}))["timeline"]
    assert gain["rate_kg_week"] == 0.25 and gain["weeks"] == 12 and gain["realistic"] is True
    far = n.targets(n.validate_profile({**BASE, "target_weight_kg": 40}))["timeline"]
    assert far["realistic"] is False and far["note"]


def test_timeline_absent_without_target_or_for_keep_or_when_already_there():
    assert "timeline" not in n.targets(n.validate_profile(BASE))
    assert "timeline" not in n.targets(n.validate_profile({**BASE, "goal": "keep", "target_weight_kg": 60}))
    done = n.targets(n.validate_profile({**BASE, "target_weight_kg": 80}))
    assert "timeline" not in done or done["timeline"]["weeks"] == 0


# ── старий ключ program (програми прибрано) ───────────────────────────────────────

LEGACY_PROGRAM = {"key": "protein_gain", "started": TODAY, "weeks": 12, "review_every": 4}


def test_legacy_program_key_is_dropped_by_validate_and_does_not_shift_targets():
    plain = n.targets(n.validate_profile({**BASE, "goal": "gain"}))
    p = n.validate_profile({**BASE, "goal": "gain", "program": LEGACY_PROGRAM})
    assert "program" not in p
    assert n.targets(p) == plain
    junk = n.validate_profile({**BASE, "program": 5})
    assert "program" not in junk
    assert n.targets(n.validate_profile({**BASE, "program": {"key": "nope"}})) == n.targets(n.validate_profile(BASE))


def test_profile_set_ignores_a_program_field_without_error(cli):
    setup_profile(cli)
    out = ok(cli, "profile", "set", json.dumps({"program": LEGACY_PROGRAM, "weight_kg": 71}))
    assert "program" not in stored(cli, "profile.json") and stored(cli, "profile.json")["weight_kg"] == 71
    assert "program" not in out.get("profile", out)


def test_stored_legacy_program_is_silently_dropped_on_read(cli):
    setup_profile(cli)
    raw = stored(cli, "profile.json")
    (cli.ndir / "profile.json").write_text(json.dumps({**raw, "program": LEGACY_PROGRAM}), encoding="utf-8")
    assert "program" not in n._profile(cli.ndir)
    d = ok(cli, "dashboard")
    assert d["has_profile"] is True and not {"program", "programs", "journey"} & set(d)
    assert "program" not in d["profile"]
    ok(cli, "profile", "show")
    ok(cli, "progress")


def test_removed_program_and_journey_commands_are_gone(cli):
    for argv in (("program", "list"), ("program", "set", "regular"), ("program", "show"), ("journey",)):
        with pytest.raises(SystemExit):
            n.main(list(argv))
    for name in ("PROGRAMS", "JOURNEY", "program_state", "journey_state", "program_cards", "program_foods"):
        assert not hasattr(n, name), name
    assert hasattr(n, "ensure_journey_start")

# ── кошик ─────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,dept", [
    ("молоко 2.5%", "Молочне й яйця"), ("яйця", "Молочне й яйця"), ("сир кисломолочний", "Молочне й яйця"),
    ("куряче філе", "М'ясо й риба"), ("лосось", "М'ясо й риба"), ("помідори", "Овочі й фрукти"),
    ("банани", "Овочі й фрукти"), ("гречка", "Бакалія"), ("макарони", "Бакалія"), ("хліб цільнозерновий", "Хліб"),
    ("вода без газу", "Напої"), ("заморожені ягоди", "Заморожене"), ("щось дивне", "Інше"),
    ("Кефір", "Молочне й яйця"), ("оливкова олія", "Бакалія"),
])
def test_dept_of(name, dept):
    assert n.dept_of(name) == dept


def test_cart_add_accepts_comma_string_and_json(cli):
    out = ok(cli, "cart", "add", "молоко, гречка,хліб")
    assert [(i["name"], i["dept"]) for i in out["added"]] == [("молоко", "Молочне й яйця"), ("гречка", "Бакалія"),
                                                              ("хліб", "Хліб")]
    assert [i["id"] for i in out["added"]] == [1, 2, 3]
    out = ok(cli, "cart", "add", json.dumps([{"name": "броколі", "qty": "2 шт", "dept": "Інше", "promo": "-20%"},
                                             "лосось"]), "--for", "Лосось з броколі", "--source", "lira")
    first, second = out["added"]
    assert first["dept"] == "Інше" and first["qty"] == "2 шт" and first["promo"] == "-20%"
    assert second["for_dish"] == "Лосось з броколі" and second["source"] == "lira" and second["checked"] is False
    assert ok(cli, "cart", "list")["count"] == 5


def test_cart_add_rejects_garbage(cli):
    bad(cli, "cart", "add")
    bad(cli, "cart", "add", "[]")
    bad(cli, "cart", "add", json.dumps([{"name": "x", "dept": "Космос"}]))
    bad(cli, "cart", "add", json.dumps([{"qty": "1"}]))
    bad(cli, "cart", "add", json.dumps([42]))


def test_cart_add_does_not_duplicate_an_open_position_for_the_same_dish(cli):
    ok(cli, "cart", "add", "молоко")
    assert ok(cli, "cart", "add", "Молоко")["added"] == []
    assert ok(cli, "cart", "list")["count"] == 1


def test_cart_add_warns_about_allergens(cli):
    setup_profile(cli, allergens=["арахіс"])
    out = ok(cli, "cart", "add", "арахісова паста, молоко")
    assert len(out["warnings"]) == 1 and "арахіс" in out["warnings"][0]
    assert len(out["added"]) == 2                       # попереджаємо, а не мовчки викидаємо


def test_cart_check_undo_and_remove(cli):
    ok(cli, "cart", "add", "молоко, хліб")
    checked = ok(cli, "cart", "check", "--id", 1)
    assert checked["checked"] is True and checked["checked_at"]
    undone = ok(cli, "cart", "check", "--id", "#1", "--undo")
    assert undone["checked"] is False and undone["checked_at"] is None
    assert ok(cli, "cart", "remove", "--id", 2)["name"] == "хліб"
    assert ok(cli, "cart", "list")["count"] == 1
    bad(cli, "cart", "check", "--id", 99)
    bad(cli, "cart", "remove", "--id", 99)
    bad(cli, "cart", "check")


def test_cart_ids_are_never_reused(cli):
    ok(cli, "cart", "add", "молоко, хліб")
    ok(cli, "cart", "remove", "--id", 2)
    assert ok(cli, "cart", "add", "кефір")["added"][0]["id"] == 3


def test_cart_text_groups_by_dept_and_hides_bought(cli):
    assert ok(cli, "cart", "text")["text"] == "Кошик порожній."
    ok(cli, "cart", "add", json.dumps([{"name": "молоко", "qty": "1 л"}, "помідори", "хліб", "кефір"]))
    ok(cli, "cart", "check", "--id", 4)
    text = ok(cli, "cart", "text")["text"]
    assert text.index("Овочі й фрукти") < text.index("Молочне й яйця") < text.index("Хліб")
    assert "☐ молоко — 1 л" in text and "☐ помідори" in text and "кефір" not in text


def test_cart_clear_checked_moves_pantry_to_stock_only(cli):
    ok(cli, "cart", "add", "гречка, молоко, вода, помідори")
    for i in (1, 2, 3):
        ok(cli, "cart", "check", "--id", i)
    out = ok(cli, "cart", "clear", "--checked")
    assert out["cleared"] == 3 and sorted(out["to_stock"]) == ["вода", "гречка"]
    assert [i["name"] for i in ok(cli, "cart", "list")["items"]] == ["помідори"]
    fridge = ok(cli, "fridge", "show")["items"]
    assert {(i["product"], i["where"], i["status"]) for i in fridge} == {("гречка", "шафа", "nonperishable"),
                                                                        ("вода", "шафа", "nonperishable")}


def test_cart_clear_does_not_stock_twice_and_clear_all_empties(cli):
    ok(cli, "cart", "add", "гречка")
    ok(cli, "cart", "check", "--id", 1)
    ok(cli, "cart", "clear", "--checked")
    ok(cli, "cart", "add", "гречка")
    ok(cli, "cart", "check", "--id", 2)
    assert ok(cli, "cart", "clear", "--checked")["to_stock"] == []
    ok(cli, "cart", "add", "молоко, хліб")
    assert ok(cli, "cart", "clear")["cleared"] == 2 and ok(cli, "cart", "list")["count"] == 0


def test_broken_cart_file_is_set_aside_not_lost(cli):
    cli.ndir.mkdir()
    (cli.ndir / "cart.json").write_text("{not json", encoding="utf-8")
    ok(cli, "cart", "add", "молоко")
    assert (cli.ndir / "cart.json.bad").read_text(encoding="utf-8") == "{not json"
    assert ok(cli, "cart", "list")["count"] == 1


# ── меню ──────────────────────────────────────────────────────────────────────────────────────

CHEESECAKES = {"meal": "breakfast", "dish": "Сирники з ягодами", "kcal": 420, "protein": 28, "cook_min": 20,
               "ingredients": [{"name": "сир кисломолочний", "qty": "400 г", "have": True},
                               {"name": "ягоди", "qty": "150 г", "have": False}],
               "steps": ["Змішати", "Смажити"], "alts": [
                   {"dish": "Омлет", "kcal": 410, "protein": 30, "cook_min": 10, "mode": "cook",
                    "ingredients": [{"name": "яйця", "qty": "3 шт", "have": False}]},
                   {"dish": "Йогурт з гранолою", "kcal": 380, "protein": 20, "cook_min": 3, "mode": "order",
                    "ingredients": []}]}
SOUP = {"meal": "lunch", "dish": "Суп з нутом", "kcal": 520, "protein": 24, "cook_min": 50, "defrost": True,
        "ingredients": [{"name": "нут", "qty": "200 г", "have": False}]}


def put_menu(cli, days=None, *flags):
    """Меню з кошиком, як після «так» клієнта; `--no-cart` чи `--plain` — без нього (так `menu set` поводиться сам)."""
    days = days or {TODAY: [CHEESECAKES, SOUP]}
    flags = tuple(f for f in flags if f != "--plain") if "--plain" in flags else (flags or ("--cart",))
    return ok(cli, "menu", "set", json.dumps({"days": days}), *flags)


def test_menu_set_assigns_ids_and_week_start_and_fills_the_cart(cli):
    out = put_menu(cli)
    assert out["week_start"] == "2026-11-23" and out["cart_added"] == 2 and out["warnings"] == []
    assert [x["id"] for x in out["days"][TODAY]] == [1, 2]
    stored_menu = stored(cli, "menu.json")
    day = stored_menu["days"][TODAY]
    assert day[0]["mode"] == "cook" and day[0]["status"] == "planned" and day[0]["from_app"] is False
    assert day[0]["alts"][0]["dish"] == "Омлет" and day[1]["defrost"] is True and day[0]["note"] == ""
    cart = ok(cli, "cart", "list")["items"]
    assert {(i["name"], i["for_dish"], i["source"]) for i in cart} == {("ягоди", "Сирники з ягодами (вт)", "menu"),
                                                                       ("нут", "Суп з нутом (вт)", "menu")}


def test_menu_set_no_cart_flag(cli):
    assert put_menu(cli, None, "--no-cart")["cart_added"] == 0
    assert ok(cli, "cart", "list")["count"] == 0


def test_the_cart_stays_empty_until_the_client_agrees_and_then_follows_the_menu(cli):
    # Агент не наповнює кошик сам під перше меню. Кошик порожній, доки клієнт не скаже «так».
    assert put_menu(cli, None, "--plain")["cart_added"] == 0
    ok(cli, "menu", "swap", "--id", 1, "--alt", 0)                   # заміна страви теж не наповнює
    assert ok(cli, "cart", "list")["count"] == 0
    out = ok(cli, "cart", "from-menu")
    assert out["count"] == 2 and sorted(i["name"] for i in out["added"]) == ["нут", "яйця"]
    assert {i["source"] for i in ok(cli, "cart", "list")["items"]} == {"menu"}
    assert ok(cli, "cart", "from-menu")["count"] == 0                # вдруге — без дублів
    ok(cli, "menu", "swap", "--id", 1, "--alt", 1)                   # тепер кошик іде за меню: омлет → йогурт (замовити)
    assert sorted(i["name"] for i in ok(cli, "cart", "list")["items"]) == ["нут"]
    put_menu(cli, {"2026-11-25": [SOUP]}, "--plain")                 # наступні дні меню — одразу в кошик
    assert [i["for_dish"] for i in ok(cli, "cart", "list")["items"]].count("Суп з нутом (ср)") == 1


def test_clearing_the_whole_cart_unlinks_it_from_the_menu(cli):
    put_menu(cli, None, "--cart")
    ok(cli, "cart", "clear")
    ok(cli, "menu", "swap", "--id", 1, "--alt", 0)
    assert ok(cli, "cart", "list")["count"] == 0


def test_cart_from_menu_skips_past_days(cli):
    put_menu(cli, {"2026-11-23": [SOUP], TODAY: [CHEESECAKES]}, "--plain")
    assert [i["name"] for i in ok(cli, "cart", "from-menu")["added"]] == ["ягоди"]
    bad(cli, "cart", "from-menu", "--date", "завтра")


def test_menu_set_merges_by_date_and_replace_drops_the_rest(cli):
    put_menu(cli)
    tomorrow = "2026-11-25"
    put_menu(cli, {tomorrow: [{**SOUP, "ingredients": []}]})
    assert sorted(stored(cli, "menu.json")["days"]) == [TODAY, tomorrow]
    assert [d["id"] for d in stored(cli, "menu.json")["days"][tomorrow]] == [3]
    put_menu(cli, {tomorrow: [{**SOUP, "ingredients": []}]}, "--replace")
    assert list(stored(cli, "menu.json")["days"]) == [tomorrow]
    assert ok(cli, "cart", "list")["count"] == 0       # кошик за прибрані страви теж знятий


def test_menu_set_resetting_a_day_replaces_its_dishes_and_cart_rows(cli):
    put_menu(cli)
    put_menu(cli, {TODAY: [{**CHEESECAKES, "ingredients": [{"name": "мука", "have": False}]}]})
    names = [i["name"] for i in ok(cli, "cart", "list")["items"]]
    assert names == ["мука"]
    assert [d["dish"] for d in stored(cli, "menu.json")["days"][TODAY]] == ["Сирники з ягодами"]


def test_menu_set_keeps_ids_of_dishes_passed_back_with_their_id(cli):
    put_menu(cli)
    day = stored(cli, "menu.json")["days"][TODAY]
    put_menu(cli, {TODAY: day})
    assert [d["id"] for d in stored(cli, "menu.json")["days"][TODAY]] == [1, 2]


def test_menu_set_does_not_readd_bought_ingredients(cli):
    put_menu(cli)
    ok(cli, "cart", "check", "--id", 1)
    put_menu(cli)
    names = [i["name"] for i in ok(cli, "cart", "list")["items"]]
    assert names.count("ягоди") == 1


def test_menu_set_only_cook_dishes_add_to_the_cart(cli):
    order = {**CHEESECAKES, "mode": "order"}
    assert put_menu(cli, {TODAY: [order]})["cart_added"] == 0


def test_menu_set_warns_about_allergens_in_dish_ingredients_and_alts(cli):
    setup_profile(cli, allergens=["яйц", "ягод"])
    out = put_menu(cli)
    text = " ".join(out["warnings"])
    assert "ягод" in text and "яйц" in text and "Омлет" in text


@pytest.mark.parametrize("dish", [
    {"meal": "brunch", "dish": "x"}, {"meal": "lunch"}, {"meal": "lunch", "dish": "x", "mode": "fly"},
    {"meal": "lunch", "dish": "x", "kcal": -5}, {"meal": "lunch", "dish": "x", "status": "burnt"},
    {"meal": "lunch", "dish": "x", "alts": [{"dish": "a"}] * 4}, {"meal": "lunch", "dish": "x", "steps": "mix"},
    {"meal": "lunch", "dish": "x", "ingredients": [5]}, {"meal": "lunch", "dish": "x", "kcal": "abc"},
])
def test_menu_set_rejects_bad_dishes_and_writes_nothing(cli, dish):
    bad(cli, "menu", "set", json.dumps({"days": {TODAY: [dish]}}))
    assert not (cli.ndir / "menu.json").exists() and not (cli.ndir / "cart.json").exists()


def test_menu_set_rejects_bad_days(cli):
    bad(cli, "menu", "set", '{"days": {}}')
    bad(cli, "menu", "set", '{"days": {"завтра": []}}')
    bad(cli, "menu", "set", '{"days": {"2026-11-24": "x"}}')
    bad(cli, "menu", "set", "[1]")
    bad(cli, "menu", "set")
    bad(cli, "menu", "set", "{oops")


def test_menu_show_today_date_and_week(cli):
    put_menu(cli, {TODAY: [CHEESECAKES, SOUP], "2026-11-25": [SOUP]})
    today = ok(cli, "menu", "show")
    assert today["date"] == TODAY and len(today["dishes"]) == 2 and today["kcal"] == 940 and today["protein"] == 52
    assert ok(cli, "menu", "show", "--date", "2026-11-25")["kcal"] == 520
    assert ok(cli, "menu", "show", "--date", "2026-12-01") == {"date": "2026-12-01", "dishes": [], "kcal": 0, "protein": 0}
    week = ok(cli, "menu", "show", "--week")
    assert week["week_start"] == "2026-11-23" and sorted(week["days"]) == [TODAY, "2026-11-25"]
    bad(cli, "menu", "show", "--date", "junk")


def test_menu_show_on_an_empty_menu(cli):
    assert ok(cli, "menu", "show")["dishes"] == []
    assert ok(cli, "menu", "show", "--week")["days"] == {}


def test_menu_swap_to_an_alt_keeps_the_id_and_demotes_the_old_dish(cli):
    put_menu(cli)
    out = ok(cli, "menu", "swap", "--id", 1, "--alt", 0)
    dish = out["dish"]
    assert dish["id"] == 1 and dish["dish"] == "Омлет" and dish["kcal"] == 410 and dish["meal"] == "breakfast"
    assert [a["dish"] for a in dish["alts"]] == ["Сирники з ягодами", "Йогурт з гранолою"]    # старе — на місце вибраного
    assert stored(cli, "menu.json")["days"][TODAY][0]["dish"] == "Омлет"
    assert dish["status"] == "planned" and dish["from_app"] is False
    # кошик: ягоди (стара) пішли, яйця (нова) прийшли; суп лишився
    assert sorted(i["name"] for i in ok(cli, "cart", "list")["items"]) == ["нут", "яйця"]
    assert out["cart_added"] == 1


def test_menu_swap_to_an_alt_in_order_mode_empties_that_dishes_cart_rows(cli):
    put_menu(cli)
    ok(cli, "menu", "swap", "--id", 1, "--alt", 1)
    assert sorted(i["name"] for i in ok(cli, "cart", "list")["items"]) == ["нут"]


def test_menu_swap_keeps_bought_rows_of_the_old_dish(cli):
    put_menu(cli)
    ok(cli, "cart", "check", "--id", 1)
    ok(cli, "menu", "swap", "--id", 1, "--alt", 0)
    names = {(i["name"], i["checked"]) for i in ok(cli, "cart", "list")["items"]}
    assert ("ягоди", True) in names


def test_menu_swap_with_a_new_dish_pushes_the_old_into_alts(cli):
    put_menu(cli)
    new = {"dish": "Каша", "kcal": 300, "protein": 10, "cook_min": 5,
           "ingredients": [{"name": "вівсянка", "have": False}]}
    out = ok(cli, "menu", "swap", "--id", 2, json.dumps(new))
    assert out["dish"]["dish"] == "Каша" and out["dish"]["meal"] == "lunch" and out["dish"]["id"] == 2
    assert [a["dish"] for a in out["dish"]["alts"]] == ["Суп з нутом"]
    assert sorted(i["name"] for i in ok(cli, "cart", "list")["items"]) == ["вівсянка", "ягоди"]


def test_menu_swap_validation(cli):
    put_menu(cli)
    bad(cli, "menu", "swap", "--id", 1)
    bad(cli, "menu", "swap", "--id", 1, "--alt", 0, '{"dish": "x"}')
    bad(cli, "menu", "swap", "--id", 1, "--alt", 2)           # лише 0 і 1
    bad(cli, "menu", "swap", "--id", 2, "--alt", 0)           # у супу варіантів нема
    bad(cli, "menu", "swap", "--id", 77, "--alt", 0)
    bad(cli, "menu", "swap", "--alt", 0)
    bad(cli, "menu", "swap", "--id", 1, '{"kcal": 1}')
    assert stored(cli, "menu.json")["days"][TODAY][0]["dish"] == "Сирники з ягодами"


def test_menu_swap_warns_about_allergen_in_the_chosen_alt(cli):
    setup_profile(cli, allergens=["яйц"])
    put_menu(cli)
    out = ok(cli, "menu", "swap", "--id", 1, "--alt", 0)
    assert out["warnings"] and "яйц" in out["warnings"][0]


def test_menu_mode_updates_cart(cli):
    put_menu(cli)
    out = ok(cli, "menu", "mode", "--id", 1, "order")
    assert out["dish"]["mode"] == "order"
    assert [i["name"] for i in ok(cli, "cart", "list")["items"]] == ["нут"]
    ok(cli, "menu", "mode", "--id", 1, "cook")
    assert sorted(i["name"] for i in ok(cli, "cart", "list")["items"]) == ["нут", "ягоди"]
    assert ok(cli, "menu", "mode", "--id", 1, "leftover")["dish"]["mode"] == "leftover"
    bad(cli, "menu", "mode", "--id", 1, "fly")
    bad(cli, "menu", "mode", "--id", 1)
    bad(cli, "menu", "mode", "--id", 9, "cook")


def test_menu_done_and_remove(cli):
    put_menu(cli)
    assert ok(cli, "menu", "done", "--id", 1)["dish"]["status"] == "done"
    assert stored(cli, "menu.json")["days"][TODAY][0]["status"] == "done"
    out = ok(cli, "menu", "remove", "--id", 1)
    assert out["removed"]["dish"] == "Сирники з ягодами"
    assert [i["name"] for i in ok(cli, "cart", "list")["items"]] == ["нут"]
    ok(cli, "menu", "remove", "--id", 2)
    assert stored(cli, "menu.json")["days"] == {}
    bad(cli, "menu", "done", "--id", 2)
    bad(cli, "menu", "remove", "--id", 2)
    # id після видалення не повторюється
    assert put_menu(cli)["days"][TODAY][0]["id"] == 3


def test_load_menu_and_menu_day_are_forgiving(tmp_path):
    assert n.load_menu(tmp_path) == {"days": {}}
    (tmp_path / "menu.json").write_text('{"days": {"2026-11-24": [{"id": 1}, "junk"], "junk": [], "2026-11-25": 5}}',
                                        encoding="utf-8")
    m = n.load_menu(tmp_path)
    assert m["days"] == {"2026-11-24": [{"id": 1}]}
    assert n.menu_day(m, "2026-11-24") == [{"id": 1}] and n.menu_day(m, "2030-01-01") == []
    (tmp_path / "menu.json").write_text("{broken", encoding="utf-8")
    assert n.load_menu(tmp_path) == {"days": {}}


# ── вода ──────────────────────────────────────────────────────────────────────────────────────

def test_water_add_show_and_undo(cli):
    setup_profile(cli)
    assert ok(cli, "water", "show") == {"date": TODAY, "ml": 0, "norm_ml": 2500, "glasses": 0, "norm_glasses": 10,
                                        "glass_ml": 250}
    assert ok(cli, "water", "add")["ml"] == 250                              # без аргументів — склянка
    assert ok(cli, "water", "add", "--glasses", 2)["ml"] == 750
    out = ok(cli, "water", "add", "--ml", 300)
    assert out["ml"] == 1050 and out["glasses"] == 4
    undone = ok(cli, "water", "undo")
    assert undone["ml"] == 750 and undone["undone_ml"] == 300
    assert [r["ml"] for r in rows(cli, "water.jsonl")] == [250, 500, 300, -300]
    assert ok(cli, "water", "undo")["ml"] == 250                              # скасовує попередній, не те саме двічі


def test_water_undo_with_nothing_to_undo(cli):
    bad(cli, "water", "undo")
    ok(cli, "water", "add", "--ml", 200)
    ok(cli, "water", "undo")
    bad(cli, "water", "undo")


def test_water_validation(cli):
    bad(cli, "water", "add", "--ml", 0)
    bad(cli, "water", "add", "--ml", 5000)
    bad(cli, "water", "add", "--ml", "lots")
    bad(cli, "water", "add", "--ml", 200, "--glasses", 1)
    bad(cli, "water", "add", "--glasses", 0)
    bad(cli, "water", "show", "--date", "junk")


def test_water_uses_the_clients_glass_and_show_by_date(cli):
    setup_profile(cli, settings={"water": {"glass_ml": 200}})
    assert ok(cli, "water", "add", "--glasses", 3)["ml"] == 600
    cli.state["now"] = NOW + timedelta(days=1)
    assert ok(cli, "water", "show", "--date", TODAY)["ml"] == 600 and ok(cli, "water", "show")["ml"] == 0


def test_water_rows_have_date_at_ml(cli):
    ok(cli, "water", "add", "--ml", 250)
    r = rows(cli, "water.jsonl")[0]
    assert set(r) == {"date", "at", "ml"} and r["date"] == TODAY


def test_water_helpers():
    assert n.water_day_ml([{"date": "d", "ml": 250}, {"date": "d", "ml": -250}, {"date": "d", "ml": -100},
                           {"date": "e", "ml": 500}], "d") == 0
    assert n.water_day_ml([{"date": "d", "ml": "junk"}, {"date": "d", "ml": 300}], "d") == 300
    assert n.water_norm_ml({}) == 2000
    assert n.water_norm_ml({"weight_kg": 80, "activity": "active"}) == 3000
    assert n.water_norm_ml({"targets": {"water_ml": 2750}}) == 2750


def test_load_water_missing_and_torn(tmp_path):
    assert n.load_water(tmp_path) == []
    (tmp_path / "water.jsonl").write_text('{"date":"d","ml":250}\n{torn', encoding="utf-8")
    assert n.load_water(tmp_path) == [{"date": "d", "ml": 250}]


# ── контекст ──────────────────────────────────────────────────────────────────────────────────

def test_context_add_list_remove(cli):
    perm = ok(cli, "context", "add", "--text", "не їм після 20:00")
    assert perm["id"] == 1 and perm["kind"] == "permanent" and perm["until"] is None and perm["source"] == "chat"
    temp = ok(cli, "context", "add", "--text", "відрядження", "--until", "2026-11-30", "--source", "app")
    assert temp["kind"] == "temporary" and temp["until"] == "2026-11-30" and temp["source"] == "app"
    assert [i["id"] for i in ok(cli, "context", "list")["items"]] == [1, 2]
    assert ok(cli, "context", "remove", "--id", 1)["removed"]["text"] == "не їм після 20:00"
    assert [i["id"] for i in ok(cli, "context", "list")["items"]] == [2]
    bad(cli, "context", "remove", "--id", 1)
    bad(cli, "context", "remove")


def test_context_lira_source_is_stored_as_chat(cli):
    assert ok(cli, "context", "add", "--text", "x", "--source", "lira")["source"] == "chat"


def test_expired_context_is_hidden_unless_all(cli):
    ok(cli, "context", "add", "--text", "до сьогодні", "--until", TODAY)
    ok(cli, "context", "add", "--text", "постійне")
    cli.state["now"] = NOW + timedelta(days=1)
    assert [i["text"] for i in ok(cli, "context", "list")["items"]] == ["постійне"]
    assert len(ok(cli, "context", "list", "--all")["items"]) == 2


def test_context_validation(cli):
    bad(cli, "context", "add")
    bad(cli, "context", "add", "--text", "   ")
    bad(cli, "context", "add", "--text", "x" * 301)
    bad(cli, "context", "add", "--text", "x", "--until", "2026-11-01")
    bad(cli, "context", "add", "--text", "x", "--until", "junk")


def test_context_active_helper():
    items = [{"id": 1, "until": None}, {"id": 2, "until": "2026-11-23"}, {"id": 3, "until": "2026-11-24"}]
    assert [i["id"] for i in n.context_active(items, TODAY)] == [1, 3]


# ── зміни із застосунку ───────────────────────────────────────────────────────────────────────

def test_only_app_source_writes_changes(cli):
    ok(cli, "water", "add", "--ml", 250)
    ok(cli, "water", "add", "--ml", 250, "--source", "chat")
    ok(cli, "water", "add", "--ml", 250, "--source", "lira")
    assert not (cli.ndir / "changes.jsonl").exists()
    ok(cli, "water", "add", "--ml", 250, "--source", "app")
    r = rows(cli, "changes.jsonl")
    assert len(r) == 1 and set(r[0]) == {"id", "at", "what", "detail", "seen"} and r[0]["seen"] is False
    assert r[0]["what"] == "water_add" and r[0]["id"] == 1


def test_source_must_be_known(cli, capsys):
    with pytest.raises(SystemExit) as e:
        n.main(["water", "add", "--source", "robot"])
    assert e.value.code == 2


@pytest.mark.parametrize("argv,what", [
    (["cart", "add", "сир"], "cart_add"),
    (["cart", "check", "--id", 1], "cart_check"),
    (["cart", "remove", "--id", 1], "cart_remove"),
    (["cart", "clear"], "cart_clear"),
    (["water", "add", "--ml", 250], "water_add"),
    (["water", "undo"], "water_undo"),
    (["context", "add", "--text", "x"], "context_add"),
    (["context", "remove", "--id", 1], "context_remove"),
    (["weight", "add", "71.5"], "weight_add"),
    (["profile", "set", '{"weight_kg": 70}'], "profile_set"),
    (["profile", "set", '{"settings": {"tone": "short"}}'], "settings_set"),
    (["menu", "swap", "--id", 1, "--alt", 0], "menu_swap"),
    (["menu", "mode", "--id", 1, "order"], "menu_mode"),
    (["menu", "done", "--id", 1], "menu_done"),
    (["menu", "remove", "--id", 1], "menu_remove"),
    (["summary", "add", "--week-start", "2026-11-16", "--text", "ок"], "summary_add"),
    (["schedule", "set", '{"wake": "07:00"}'], "schedule_set"),
    (["fridge", "add", '{"product": "рис", "status": "nonperishable"}'], "fridge_add"),
    (["remind", "add", "--kind", "custom", "--in", 30, "--note", "випити воду"], "remind_add"),
])
def test_every_mutation_from_the_app_leaves_a_change(cli, argv, what):
    setup_profile(cli)
    put_menu(cli)
    ok(cli, "cart", "add", "кефір")
    ok(cli, "context", "add", "--text", "x")
    ok(cli, "water", "add", "--ml", 250)
    ok(cli, *argv, "--source", "app")
    assert what in [r["what"] for r in rows(cli, "changes.jsonl")]


def test_log_add_from_the_app_leaves_a_change_and_old_sources_still_work(cli):
    ok(cli, "log", "add", "--meal", "lunch", "--what", "суп", "--kcal", 300, "--source", "app")
    ok(cli, "log", "add", "--meal", "lunch", "--what", "суп", "--kcal", 300, "--source", "photo")
    ok(cli, "log", "add", "--meal", "lunch", "--what", "суп", "--kcal", 300, "--source", "lira")
    sources = [r["source"] for r in rows(cli, "log.jsonl")]
    assert sources == ["app", "photo", "text"]
    assert [r["what"] for r in rows(cli, "changes.jsonl")] == ["log_add"]


def test_failed_app_command_leaves_no_change(cli):
    bad(cli, "water", "add", "--ml", 0, "--source", "app")
    bad(cli, "cart", "check", "--id", 5, "--source", "app")
    assert not (cli.ndir / "changes.jsonl").exists()


def test_changes_pending_and_ack(cli):
    for _ in range(3):
        ok(cli, "water", "add", "--ml", 250, "--source", "app")
    pend = ok(cli, "changes", "pending")
    assert pend["count"] == 3 and [c["id"] for c in pend["changes"]] == [1, 2, 3]
    assert ok(cli, "changes", "ack", "--upto", 2) == {"acked": 2, "upto": 2}
    assert [c["id"] for c in ok(cli, "changes", "pending")["changes"]] == [3]
    assert ok(cli, "changes", "ack") == {"acked": 1, "upto": 3}
    assert ok(cli, "changes", "pending")["count"] == 0
    assert ok(cli, "changes", "ack") == {"acked": 0, "upto": 0}
    ok(cli, "water", "add", "--ml", 250, "--source", "app")
    assert rows(cli, "changes.jsonl")[-1]["id"] == 4                          # id не повертається назад після ack
    bad(cli, "changes", "ack", "--upto", "x")


def test_pending_and_ack_helpers(tmp_path):
    assert n.pending_changes(tmp_path) == [] and n.ack_changes(tmp_path, 5) == 0
    (tmp_path / "changes.jsonl").write_text(
        '{"id":1,"at":"a","what":"w","detail":"","seen":true}\n{"id":2,"at":"a","what":"w","detail":"","seen":false}\n'
        '{"id":3,"at":"a","what":"w","detail":"","seen":false}\n{torn', encoding="utf-8")
    assert [c["id"] for c in n.pending_changes(tmp_path)] == [2, 3]
    assert n.ack_changes(tmp_path, 2) == 1
    assert [c["id"] for c in n.pending_changes(tmp_path)] == [3]
    assert n.ack_changes(tmp_path, 2) == 0


# ── підсумки й прогрес ────────────────────────────────────────────────────────────────────────

def test_summary_add_list_and_replace_same_week(cli):
    assert ok(cli, "summary", "list") == {"summaries": []}
    ok(cli, "summary", "add", "--week-start", "2026-11-16", "--text", "Непоганий тиждень")
    ok(cli, "summary", "add", "--week-start", "2026-11-09", "--text", "Старіший")
    ok(cli, "summary", "add", "--week-start", "2026-11-16", "--text", "Виправлений\nз абзацом")
    lst = ok(cli, "summary", "list")["summaries"]
    assert [s["week_start"] for s in lst] == ["2026-11-09", "2026-11-16"]
    assert lst[1]["text"] == "Виправлений\nз абзацом" and lst[1]["at"]


def test_summary_validation(cli):
    bad(cli, "summary", "add", "--text", "x")
    bad(cli, "summary", "add", "--week-start", "2026-11-16")
    bad(cli, "summary", "add", "--week-start", "2026-11-16", "--text", "  ")
    bad(cli, "summary", "add", "--week-start", "16.11", "--text", "x")
    bad(cli, "summary", "add", "--week-start", "2026-11-16", "--text", "x" * 2001)


def test_progress_collects_days_streak_weight_summaries_water(cli):
    setup_profile(cli)
    for day, kcal in (("2026-11-22", 1500), ("2026-11-23", 1700), (TODAY, 600)):
        ok(cli, "log", "add", "--meal", "lunch", "--what", "їжа", "--kcal", kcal, "--protein", 50, "--date", day)
    ok(cli, "weight", "add", "72.4", "--date", "2026-11-10")
    ok(cli, "weight", "add", "71.8", "--date", TODAY)
    for i in range(1, 7):
        ok(cli, "summary", "add", "--week-start", f"2026-10-{i:02d}", "--text", f"тиждень {i}")
    ok(cli, "water", "add", "--ml", 500)
    p = ok(cli, "progress")
    assert [d["date"] for d in p["days"]] == [f"2026-11-{d}" for d in range(18, 25)]
    assert p["days"][-1] == {"date": TODAY, "kcal": 600, "protein": 50} and p["days"][0]["kcal"] == 0
    assert p["streak"] == 3
    assert p["norm"]["kcal"] and set(p["norm"]) == {"kcal", "protein_g", "fat_g", "carbs_g", "water_ml"}
    assert p["weight_points"] == [{"date": "2026-11-10", "kg": 72.4}, {"date": TODAY, "kg": 71.8}]
    assert "checkpoints" not in p
    assert [s["text"] for s in p["summaries"]] == ["тиждень 3", "тиждень 4", "тиждень 5", "тиждень 6"]
    assert p["water_days"][-1] == {"date": TODAY, "ml": 500} and len(p["water_days"]) == 7


def test_progress_streak_counts_from_yesterday_when_today_is_empty(cli):
    for day in ("2026-11-22", "2026-11-23"):
        ok(cli, "log", "add", "--meal", "lunch", "--what", "їжа", "--kcal", 500, "--date", day)
    assert ok(cli, "progress")["streak"] == 2
    ok(cli, "log", "add", "--meal", "lunch", "--what", "їжа", "--kcal", 500, "--date", "2026-11-20")
    assert ok(cli, "progress")["streak"] == 2                                 # прогалина 21-го рве серію
    assert n._streak(set(), TODAY) == 0


def test_progress_weight_points_capped_at_90_and_empty_state(cli):
    p = ok(cli, "progress")
    assert p["norm"] is None and p["weight_points"] == [] and p["streak"] == 0
    d0 = datetime(2026, 8, 1)
    with (cli.ndir / "weight.jsonl").open("w", encoding="utf-8") as f:
        for i in range(120):
            f.write(json.dumps({"date": (d0 + timedelta(days=i)).date().isoformat(), "kg": 80 - i * 0.01}) + "\n")
    pts = ok(cli, "progress")["weight_points"]
    assert len(pts) == 90 and pts[-1]["date"] == (d0 + timedelta(days=119)).date().isoformat()


# ── дата початку ──────────────────────────────────────────────────────────────────────────────

def test_profile_set_records_the_client_start_date_once(cli):
    setup_profile(cli)
    assert stored(cli, "profile.json")["journey_start"] == TODAY
    cli.state["now"] = NOW + timedelta(days=2)
    ok(cli, "profile", "set", '{"weight_kg": 71}')
    assert stored(cli, "profile.json")["journey_start"] == TODAY


def test_log_add_records_the_start_date_when_missing_and_never_creates_a_profile(cli):
    ok(cli, "log", "add", "--meal", "lunch", "--what", "суп", "--kcal", 300)
    assert not (cli.ndir / "profile.json").exists()
    (cli.ndir / "profile.json").write_text(json.dumps(BASE), encoding="utf-8")
    ok(cli, "log", "add", "--meal", "lunch", "--what", "суп", "--kcal", 300)
    assert stored(cli, "profile.json")["journey_start"] == TODAY
    cli.state["now"] = NOW + timedelta(days=3)
    ok(cli, "log", "add", "--meal", "lunch", "--what", "суп", "--kcal", 300)
    assert stored(cli, "profile.json")["journey_start"] == TODAY


def test_start_date_can_be_set_by_hand_and_is_validated(cli):
    setup_profile(cli)
    ok(cli, "profile", "set", '{"journey_start": "2026-11-20"}')
    assert stored(cli, "profile.json")["journey_start"] == "2026-11-20"
    bad(cli, "profile", "set", '{"journey_start": "yesterday"}')


def test_onboarding_object(cli):
    setup_profile(cli)
    ok(cli, "profile", "set", json.dumps({"onboarding": {"done": True, "at": "2026-11-24T10:00:00+02:00",
                                                         "source": "app"}}))
    assert stored(cli, "profile.json")["onboarding"]["source"] == "app"
    bad(cli, "profile", "set", '{"onboarding": {"done": "yes"}}')
    bad(cli, "profile", "set", '{"onboarding": {"done": true, "source": "fax"}}')


# ── видалення даних ───────────────────────────────────────────────────────────────────────────

def test_forget_requires_confirm_and_moves_everything_to_trash(cli):
    setup_profile(cli)
    put_menu(cli)
    ok(cli, "water", "add", "--ml", 250)
    bad(cli, "forget")
    assert (cli.ndir / "profile.json").exists()
    out = ok(cli, "forget", "--confirm")
    assert out["deleted"] is True and out["files"] >= 4
    left = sorted(p.name for p in cli.ndir.iterdir())
    assert left == [".trash"]
    stamp = next((cli.ndir / ".trash").iterdir())
    assert (stamp / "profile.json").exists() and (stamp / "menu.json").exists()
    assert ok(cli, "dashboard")["has_profile"] is False


def test_forget_twice_keeps_both_trash_batches(cli):
    setup_profile(cli)
    ok(cli, "forget", "--confirm")
    setup_profile(cli)
    ok(cli, "forget", "--confirm")
    assert len(list((cli.ndir / ".trash").iterdir())) == 2


def test_forget_on_an_empty_directory(cli):
    out = ok(cli, "forget", "--confirm")
    assert out["deleted"] is True and out["files"] == 0


def test_purge_trash_removes_only_batches_older_than_seven_days(tmp_path):
    trash = tmp_path / ".trash"
    for name in ("20261110-120000", "20261117-120000", "20261120-120000"):
        (trash / name).mkdir(parents=True)
        (trash / name / "profile.json").write_text("{}", encoding="utf-8")
    assert n.purge_trash(tmp_path, NOW, 7) == 1          # 24.11 12:00: лише 10-е; 17-е рівно 7 діб — ще лишається
    assert sorted(p.name for p in trash.iterdir()) == ["20261117-120000", "20261120-120000"]
    assert n.purge_trash(tmp_path, NOW, 7) == 0
    assert n.purge_trash(tmp_path / "nowhere", NOW) == 0


def test_purge_trash_boundary_and_unparseable_names(tmp_path):
    trash = tmp_path / ".trash"
    (trash / "20261117-120000").mkdir(parents=True)      # рівно 7 діб — лишається
    (trash / "weird").mkdir()
    assert n.purge_trash(tmp_path, NOW, 7) == 0
    assert (trash / "20261117-120000").exists()
    import os
    old = (NOW - timedelta(days=30)).timestamp()
    os.utime(trash / "weird", (old, old))
    assert n.purge_trash(tmp_path, NOW, 7) == 1


# ── dashboard ─────────────────────────────────────────────────────────────────────────────────

def test_dashboard_has_all_v2_keys_and_old_ones(cli):
    setup_profile(cli, goal_words="легше", concerns=["no_time"], target_weight_kg=65, allergens=["арахіс"],
                  services=["silpo"], budget="1500", household=2, cook_mode="cook", favorite_places=["Сушія"])
    put_menu(cli, {TODAY: [CHEESECAKES], "2026-11-26": [SOUP], "2026-12-30": [SOUP]})
    ok(cli, "cart", "add", "молоко")
    ok(cli, "context", "add", "--text", "ранок без кави")
    ok(cli, "water", "add", "--ml", 250)
    d = ok(cli, "dashboard")
    for key in ("date", "generated_at", "has_profile", "norm", "profile", "today", "week", "weight", "schedule",
                "fridge", "plan_md", "menu", "cart", "water", "context", "progress",
                "onboarding", "orders", "meals_today"):
        assert key in d, key
    assert d["date"] == TODAY and d["has_profile"] is True
    assert {"goal_words", "concerns", "target_weight_kg", "cook_mode", "allergens", "favorite_places", "household",
            "settings", "services", "budget", "weight_kg", "height_cm", "age", "activity"} <= set(d["profile"])
    assert d["profile"]["settings"]["water"]["glass_ml"] == 250
    assert {"fat_g", "carbs_g", "water_ml", "timeline"} <= set(d["norm"])
    assert not {"program", "programs", "journey"} & set(d)
    assert sorted(d["menu"]["days"]) == [TODAY, "2026-11-26"] and d["menu"]["week_start"] == "2026-11-23"
    assert [m["dish"] for m in d["meals_today"]] == ["Сирники з ягодами"] and d["meals_today"][0]["status"] == "planned"
    assert d["cart"]["items"][0]["name"] == "ягоди" and len(d["cart"]["items"]) == 4
    assert d["water"]["ml"] == 250 and d["context"][0]["text"] == "ранок без кави"
    assert d["progress"]["norm"]["kcal"] and d["onboarding"] is None
    assert d["orders"] == []


def test_dashboard_orders_from_file(cli):
    cli.ndir.mkdir()
    (cli.ndir / "orders.json").write_text(json.dumps({"orders": [{"id": i} for i in range(8)]}), encoding="utf-8")
    assert [o["id"] for o in ok(cli, "dashboard")["orders"]] == [3, 4, 5, 6, 7]
    (cli.ndir / "orders.json").write_text(json.dumps([{"id": 1}]), encoding="utf-8")
    assert ok(cli, "dashboard")["orders"] == [{"id": 1}]
    (cli.ndir / "orders.json").write_text("{broken", encoding="utf-8")
    assert ok(cli, "dashboard")["orders"] == []


def test_dashboard_on_an_empty_directory(cli):
    d = ok(cli, "dashboard")
    assert d["has_profile"] is False and d["norm"] is None and d["profile"] == {} and d["menu"]["days"] == {}
    assert d["cart"]["items"] == [] and d["progress"]["norm"] is None


def log_today(cli, kcal=600, protein=40):
    ok(cli, "log", "add", "--meal", "lunch", "--what", "їжа", "--kcal", kcal, "--protein", protein)


def test_dashboard_no_numbers_strips_kcal_and_protein_everywhere(cli):
    setup_profile(cli, target_weight_kg=65, settings={"no_numbers": True})
    put_menu(cli)
    log_today(cli)
    d = ok(cli, "dashboard")
    assert d["norm"]["kcal"] is None and d["norm"]["protein_g"] is None and d["norm"]["fat_g"] is None
    assert d["norm"]["carbs_g"] is None and d["norm"]["timeline"] is None and d["norm"]["water_ml"] == 2500
    assert d["today"]["kcal"] is None and d["today"]["protein"] is None and d["today"]["kcal_left"] is None
    assert d["week"]["avg_kcal"] is None and d["week"]["avg_protein"] is None
    assert d["meals_today"][0]["kcal"] is None and d["meals_today"][0]["protein"] is None
    assert d["meals_today"][0]["alts"][0]["kcal"] is None
    assert d["menu"]["days"][TODAY][0]["kcal"] is None
    assert all(x["kcal"] is None and x["protein"] is None for x in d["progress"]["days"])
    assert d["progress"]["norm"]["kcal"] is None and d["progress"]["norm"]["protein_g"] is None
    assert "ккал" not in json.dumps(d["today"])


def test_dashboard_medical_hold_hides_kcal_but_keeps_protein(cli):
    setup_profile(cli, medical_flags=["kidney"])
    put_menu(cli)
    log_today(cli)
    d = ok(cli, "dashboard")
    assert d["norm"]["kcal"] is None and d["norm"]["tdee"] is None and d["norm"]["medical_hold"] is True
    assert d["norm"]["protein_g"] and d["today"]["kcal"] is None and d["today"]["protein"] == 40
    assert d["meals_today"][0]["kcal"] is None and d["meals_today"][0]["protein"] == 28
    assert d["progress"]["days"][-1]["kcal"] is None and d["progress"]["days"][-1]["protein"] == 40


def test_dashboard_eating_disorder_is_no_numbers_automatically(cli):
    setup_profile(cli, medical_flags=["eating_disorder"])
    log_today(cli)
    d = ok(cli, "dashboard")
    assert d["profile"]["settings"]["no_numbers"] is True
    assert d["norm"]["kcal"] is None and d["norm"]["protein_g"] is None and d["today"]["protein"] is None


def test_dashboard_without_a_flag_keeps_numbers(cli):
    setup_profile(cli)
    log_today(cli)
    d = ok(cli, "dashboard")
    assert d["today"]["kcal"] == 600 and d["norm"]["kcal"] and d["norm"]["protein_g"]


def test_cli_cmd_cannot_be_missing():
    with pytest.raises(SystemExit):
        n.main([])


def test_constants_for_other_modules():
    assert n.SOURCES == ("app", "chat", "lira")
    assert set(n.EVENTS) >= {"recipe_ping", "menu_defrost", "evening_review", "water", "log_gap", "pause_offer",
                             "app_changes"}
    assert "review" not in n.EVENTS
    assert n.INTENSITY_EVENTS["daily"] is None and n.INTENSITY_EVENTS["on_demand"] == {"followup"}
    assert {"day_plan", "followup", "spoil", "prep", "defrost", "menu_defrost", "weekly_plan",
            "recipe_ping"} == set(n.INTENSITY_EVENTS["important"])
    assert n.DEFAULT_SCHEDULE["weekly_day"] == "sun" and n.DEFAULT_SCHEDULE["weekly_time"] == "18:00"


def test_existing_schedule_keeps_its_explicit_weekly_day(cli):
    cli.ndir.mkdir()
    (cli.ndir / "schedule.json").write_text(json.dumps({"weekly_day": "fri"}), encoding="utf-8")
    assert ok(cli, "schedule", "show")["weekly_day"] == "fri"
    ok(cli, "schedule", "set", '{"wake": "07:00"}')
    assert ok(cli, "schedule", "show")["weekly_day"] == "fri"
    (cli.ndir / "schedule.json").unlink()
    assert ok(cli, "schedule", "show") == {} or ok(cli, "schedule", "show").get("weekly_day") in (None, "sun")


def test_new_events_can_be_switched_off_and_on(cli):
    for ev in ("recipe_ping", "water", "app_changes"):
        assert ev in ok(cli, "schedule", "off", ev)["off"]
        assert ev not in ok(cli, "schedule", "on", ev)["off"]
