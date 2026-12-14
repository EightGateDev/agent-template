"""Меню з того, що людина їсть, і перевірка адекватності (не «від балди»; ціль «енергія» ≠ веганське)."""
import json

from test_v2_data import BASE, NOW, TODAY, bad, cli, ok, setup_profile  # noqa: F401

import nutrition as n


def dish(meal, name, kcal=500, protein=30, ingredients=()):
    return {"meal": meal, "dish": name, "kcal": kcal, "protein": protein,
            "ingredients": [{"name": i, "qty": "", "have": True} for i in ingredients]}


def put(cli, days):
    return ok(cli, "menu", "set", json.dumps({"days": days}), "--no-cart")


def plant_days():
    return {"2026-11-24": [dish("lunch", "Боул з тофу і кіноа"), dish("dinner", "Овочеве рагу з нутом")],
            "2026-11-25": [dish("lunch", "Суп із сочевиці"), dish("dinner", "Паста з овочами")]}


def test_energy_goal_with_no_restriction_flags_a_menu_without_meat_poultry_or_fish(cli):
    setup_profile(cli, goal="energy", goal_words="більше енергії")
    out = put(cli, plant_days())
    assert any("вигадана дієта" in w for w in out["warnings"])


def test_a_vegetarian_who_said_so_gets_no_invented_diet_warning(cli):
    setup_profile(cli, restrictions=["вегетаріанка"])
    out = put(cli, plant_days())
    assert not any("вигадана" in w for w in out["warnings"])


def test_vegan_word_in_a_dish_without_the_client_asking_is_flagged(cli):
    setup_profile(cli, goal="energy")
    out = put(cli, {TODAY: [dish("breakfast", "Веганський смузі-боул")]})
    assert any("«веган»" in w and "не просила" in w for w in out["warnings"])


def test_day_totals_are_checked_against_the_norm_and_protein(cli):
    t = setup_profile(cli)
    low = [dish("breakfast", "Каша", 300, 5), dish("lunch", "Курка з рисом", 400, 30), dish("dinner", "Салат", 200, 5)]
    out = put(cli, {TODAY: low})
    assert any(f"норма {t['kcal']}" in w for w in out["warnings"])
    assert any("білка 40 г" in w for w in out["warnings"])


def test_numbers_are_not_checked_when_the_client_turned_them_off(cli):
    setup_profile(cli, settings={"no_numbers": True})
    out = put(cli, {TODAY: [dish("breakfast", "Каша", 100, 1), dish("lunch", "Курка", 100, 1),
                            dish("dinner", "Риба", 100, 1)]})
    assert not any("ккал" in w or "білка" in w for w in out["warnings"])


def test_restriction_and_dislike_are_caught_in_dishes(cli):
    setup_profile(cli, restrictions=["не їм рибу"], dislikes=["буряк"])
    out = put(cli, {TODAY: [dish("lunch", "Лосось на грилі"), dish("dinner", "Салат", ingredients=["буряковий мікс"])]})
    assert any("Лосось" in w and "риба" in w for w in out["warnings"])
    assert any("не любить «буряк»" in w for w in out["warnings"])


def test_lactose_free_dairy_is_fine_for_a_lactose_restriction(cli):
    setup_profile(cli, restrictions=["без лактози"])
    out = put(cli, {TODAY: [dish("breakfast", "Каша на безлактозному молоці")]})
    assert not any("молочне" in w for w in out["warnings"])


def test_menu_that_ignores_what_the_client_eats_is_flagged_and_one_that_uses_it_is_not(cli):
    setup_profile(cli, eats=["Куряче філе", "Гречка", "Авокадо", "Сир кисломолочний", "Банан"])
    off = put(cli, {TODAY: [dish("breakfast", "Тост з тунцем"), dish("lunch", "Плов з бараниною"),
                            dish("dinner", "Стейк з картоплею")]})
    assert any("eats" in w for w in off["warnings"])
    on = put(cli, {TODAY: [dish("breakfast", "Тост з авокадо"), dish("lunch", "Гречана каша з куркою"),
                           dish("dinner", "Стейк з картоплею")]})
    assert not any("eats" in w for w in on["warnings"])


def test_the_same_dish_three_times_a_week_is_too_many(cli):
    setup_profile(cli)
    days = {f"2026-11-2{k}": [dish("dinner", "Курка з рисом")] for k in (4, 5, 6)}
    out = put(cli, days)
    assert any("«курка з рисом» стоїть 3 рази" in w for w in out["warnings"])


def test_eats_merges_fresh_first_and_is_capped_dislikes_append(cli):
    setup_profile(cli, eats=["Гречка"], dislikes=["буряк"])
    ok(cli, "profile", "set", json.dumps({"eats": [f"продукт {k}" for k in range(n.EATS_MAX)], "dislikes": ["печінка"]}))
    p = ok(cli, "profile", "show")
    assert len(p["eats"]) == n.EATS_MAX and "Гречка" not in p["eats"] and p["eats"][0] == "продукт 0"
    assert p["dislikes"] == ["буряк", "печінка"]
    ok(cli, "profile", "set", json.dumps({"dislikes": ["цибуля"], "replace_lists": True}))
    p = ok(cli, "profile", "show")
    assert p["dislikes"] == ["цибуля"]


def test_menu_brief_gathers_everything_and_names_the_gaps(cli):
    setup_profile(cli, goal="energy", goal_words="більше енергії", restrictions=["без лактози"])
    b = ok(cli, "menu", "brief")
    assert b["goal_words"] == "більше енергії" and b["avoids"] == ["молочне"] and b["targets"]["kcal"]
    assert b["silpo_connected"] is False
    assert any("невідомо, що людина їсть" in g and "підключити Сільпо" in g for g in b["gaps"])
    assert any("вигаданих" in t for t in b["think"])
    (cli.root / ".config" / "silpo").mkdir(parents=True)
    (cli.root / ".config" / "silpo" / "tokens.json").write_text("{}")
    ok(cli, "profile", "set", json.dumps({"eats": ["Гречка"]}))
    b = ok(cli, "menu", "brief")
    assert b["silpo_connected"] is True and b["eats"] == ["Гречка"]
    assert not any("невідомо, що людина їсть" in g for g in b["gaps"])
