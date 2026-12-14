import re
from pathlib import Path

import nutrition as n
import tick

SKILL = Path(__file__).resolve().parents[1]
PERSONAL = ("+380", "@gmail", "android_shop", "web_app", "MINIAPP")

# Грами білка — це цифра обліку («~420 ккал / 27 г білка»); грами ПРОДУКТУ в повідомленнях клієнту заборонені.
PROTEIN_GRAMS = re.compile(r"білок\s+\d+(?:[–-]\d+)?(?:\s+з\s+\d+)?\s?г|\d+(?:[–-]\d+)?\s?г\s+білка|\d+\s?г\s+білк\w*")
FOOD_GRAMS = re.compile(r"\b\d+(?:[.,]\d+)?(?:[–-]\d+)?\s?(?:г|гр|кг|мл)\b(?!/)")      # «кг/тиж» — вага тіла, не порція


def read(name: str) -> str:
    return (SKILL / name).read_text(encoding="utf-8")


def section(text: str, heading: str) -> str:
    """Від заголовка до наступного заголовка того самого або вищого рівня."""
    start = text.index(heading)
    level = len(heading) - len(heading.lstrip("#"))
    rest = text[start + len(heading):]
    nxt = re.search(r"^#{1,%d} " % level, rest, re.M)
    return text[start:start + len(heading) + (nxt.start() if nxt else len(rest))]


def food_grams(text: str) -> list[str]:
    return FOOD_GRAMS.findall(PROTEIN_GRAMS.sub("", text))


def test_every_tick_event_points_at_an_existing_protocol():
    text = read("SKILL.md")
    for event, template in tick.TEXTS.items():
        if event == "onboarding_params":                       # будить `tick.py --onboarding`, протокол — «Параметри із застосунку»
            assert "### Параметри із застосунку" in text
            continue
        section_name = re.search(r"«([^»]+)» в skills/nutrition/SKILL.md", template).group(1)
        assert f"### {section_name}" in text, section_name


def test_every_event_is_documented_in_the_skill():
    text = read("SKILL.md")
    for event in n.EVENTS:
        assert f"`{event}`" in text, event


def test_playbook_has_no_personal_data_of_the_owner():
    text = read("playbook.md")
    for personal in PERSONAL:
        assert personal not in text, personal
    for heading in ("## 0.", "## 2.", "## 4.", "## 7.", "## 9."):
        assert heading in text


def test_playbook_logs_through_the_cli_not_a_hand_written_file():
    text = read("playbook.md")
    assert "`log.md`" not in text and "nutrition.py log add" in text


# ── RULES.md ──────────────────────────────────────────────────────────────────────────────────

def test_rules_keep_the_structure_and_every_lesson():
    text = read("RULES.md")
    for number in range(12):
        assert re.search(rf"^## {number}\. ", text, re.M), number
    assert len(re.findall(r"^\s*Чому:", text, re.M)) >= 15
    assert "Урок про курку" in text


def test_rules_have_no_personal_data_of_the_owner():
    text = read("RULES.md")
    for personal in (*PERSONAL, "у цього користувача", "13:00 разом"):
        assert personal not in text, personal


def test_rules_say_they_are_mandatory_and_that_the_skill_implements_them():
    head = read("RULES.md")[:1500]
    assert "ОБОВ'ЯЗКОВІ" in head and "SKILL.md" in head


def test_rules_take_everything_personal_from_the_clients_files():
    text = read("RULES.md")
    for source in ("nutrition/schedule.json", "profile.json", "kitchen", "measures", "fridge.json", "followups.json"):
        assert source in text, source


def test_rules_forbid_grams_of_food_in_messages_but_allow_protein_grams():
    text = read("RULES.md")
    assert "ГРАМІВ НЕ ПИСАТИ" in text and "г білка" in text
    blocks = re.findall(r"```(.*?)```", section(text, "## 2. "), re.S)
    assert blocks and not any(food_grams(block) for block in blocks)


# ── SKILL.md ──────────────────────────────────────────────────────────────────────────────────

def test_skill_points_at_the_rules_and_documents_every_command():
    text = read("SKILL.md")
    assert "RULES.md" in text and "обов'язков" in text
    for command in ("log add", "--kind", "--source", "today", "week", "weight add", "weight trend", "schedule set",
                    "schedule show", "schedule off", "schedule on", "fridge add", "fridge update", "fridge close",
                    "--how", "fridge show", "fridge due", "remind add", "--in", "--at", "--every", "--until",
                    "remind done", "remind list", "profile set", "profile show", "tick.log"):
        assert command in text, command
    for field in ("kitchen", "measures", "conversions", "ping_until", "summary_day"):
        assert f"`{field}`" in text, field
    for kind in n.REMIND_KINDS:
        assert f"`{kind}`" in text, kind


def test_skill_default_schedule_matches_the_code():
    text = read("SKILL.md")
    typical = section(text, "## Типовий розклад")
    d = n.DEFAULT_SCHEDULE
    for hhmm in (d["wake"], d["sleep"], *d["meals"].values(), d["weekly_time"], d["prep_time"]):
        assert hhmm in typical, hhmm


def test_skill_still_sends_the_shopping_to_the_store_skills():
    text = read("SKILL.md")
    assert "skills/silpo/SKILL.md" in text


def test_skill_keeps_the_medical_hold_and_the_adults_only_rule():
    text = read("SKILL.md")
    assert "medical_hold" in text and "under_18" in text and "без підрахунку" in text


def test_client_messages_in_the_skill_never_show_grams_of_food():
    text = read("SKILL.md")
    for heading in ("## Формат повідомлень", "### План дня", "### Прийом їжі", "### Заготовка"):
        assert not food_grams(section(text, heading)), (heading, food_grams(section(text, heading)))


def test_skill_blocks_have_a_fixed_emoji_per_meal():
    fmt = section(read("SKILL.md"), "## Формат повідомлень")
    for emoji in ("🍳", "📊", "🧊"):
        assert emoji in fmt, emoji


# ── playbook.md ───────────────────────────────────────────────────────────────────────────────

def test_playbook_quick_answers_and_event_table_do_not_show_grams_of_food():
    text = read("playbook.md")
    for heading in ("## 8. ", "### 9.2 "):
        assert not food_grams(section(text, heading)), (heading, food_grams(section(text, heading)))


def test_playbook_event_table_lists_the_new_events():
    text = read("playbook.md")
    table = section(text, "### 9.2 ")
    for event in n.EVENTS:
        assert event in table, event
    assert "onboarding_params" in table
    for old in n.LEGACY_EVENTS:
        if old != "review":                                    # «review» — звичайне слово в посиланнях на дослідження
            assert old not in text, old
    assert "| review |" not in table


def test_playbook_menu_examples_use_numbered_days():
    week = section(read("playbook.md"), "### 9.5 ")
    for day in range(1, 8):
        assert f"| Д{day} |" in week, day
    assert not re.search(r"\| (Пн|Вт|Ср|Чт|Пт|Сб|Нд) \|", week)


def test_playbook_asks_for_short_answers_and_household_units():
    rules = section(read("playbook.md"), "## 0. ")
    assert "3-5" in rules and "3-8" not in rules
    assert "Menu with grams" not in rules


# ── skill.yaml ────────────────────────────────────────────────────────────────────────────────

def test_skill_yaml_lists_the_new_commands():
    text = read("skill.yaml")
    run = next(line for line in text.splitlines() if line.startswith("run:"))
    for command in ("log add", "fridge add", "fridge update", "fridge close", "fridge show", "fridge due", "remind add",
                    "remind done", "remind list", "schedule set"):
        assert command in run, command
    assert "RULES.md" in text
    ops = text.split("key_operations:")[1].split("notes:")[0]
    assert "холодильник" in ops and "нагадування" in ops


# ── v2: протоколи, команди, безпека ────────────────────────────────────────────────────────────

V2_PROTOCOLS = {
    "Рецепт перед прийомом": "recipe_ping",
    "Розморозка з меню": "menu_defrost",
    "Вечірній підсумок": "evening_review",
    "Вода": "water",
    "Тиша в щоденнику": "log_gap",
    "Пропозиція паузи": "pause_offer",
    "Зміни із застосунку": "app_changes",
}
V2_SECTIONS = (
    "Розрахунок", "Меню", "Кошик", "Вода (необов'язково)", "Контекст",
    "Тригери можливостей", "Три шари порад", "Розвилка: доставка / готую вдома",
    "Ресторани", "Wow-сценарії", "Реакції на відтік",
    "Замовлення", "Кнопки", "Реакція на фото",
)
V2_COMMANDS = (
    "menu brief", "menu set", "menu show", "menu swap", "menu mode", "menu done",
    "menu remove", "cart add", "cart check", "cart remove", "cart list", "cart text", "cart clear", "water add",
    "water undo", "water show", "context add", "context list", "context remove", "changes pending", "changes ack",
    "summary add", "summary list", "progress", "forget --confirm",
)
V2_PROFILE_FIELDS = ("goal_words", "concerns", "target_weight_kg", "cook_mode", "budget", "services", "allergens",
                     "favorite_places", "household", "settings", "intensity", "no_numbers", "eats", "dislikes")


def fenced_blocks(text: str) -> list[str]:
    return re.findall(r"```[^\n]*\n(.*?)```", text, re.S)


def test_every_v2_protocol_heading_exists_and_names_its_event_key():
    text = read("SKILL.md")
    for heading, event in V2_PROTOCOLS.items():
        assert f"### {heading}\n" in text, heading
        body = section(text, f"### {heading}")
        assert f"`{event}`" in body, (heading, event)
        assert event in n.EVENTS, event


def test_every_v2_protocol_has_buttons_and_a_silence_rule():
    text = read("SKILL.md")
    for heading in V2_PROTOCOLS:
        body = section(text, f"### {heading}")
        assert '"inline_keyboard"' in body, heading
        assert "Мовчи:" in body, heading
        assert "callback_data" in body, heading


def test_the_buttons_in_v2_protocols_are_valid_json():
    import json
    text = read("SKILL.md")
    for heading in V2_PROTOCOLS:
        for block in fenced_blocks(section(text, f"### {heading}")):
            markup = json.loads(block.strip())
            for row in markup["inline_keyboard"]:
                assert 1 <= len(row) <= 3, heading
                for button in row:
                    assert button["text"] and ("callback_data" in button or "web_app" in button or "url" in button)
                    if "callback_data" in button:
                        assert len(button["callback_data"].encode()) <= 64, button


def test_v2_sections_exist_in_the_skill():
    text = read("SKILL.md")
    for heading in V2_SECTIONS:
        assert re.search(rf"^## {re.escape(heading)}$", text, re.M), heading


def test_skill_mentions_every_new_cli_command_and_profile_field():
    text = read("SKILL.md")
    for command in V2_COMMANDS:
        assert command in text, command
    for field in V2_PROFILE_FIELDS:
        assert f"`{field}`" in text, field


def test_new_cli_commands_are_real_nutrition_commands():
    # доки не обіцяють підкоманд, яких нема в argparse
    source = (SKILL / "nutrition.py").read_text(encoding="utf-8")
    for group in ("program", "menu", "cart", "water", "context", "changes", "summary", "progress", "forget"):
        assert re.search(rf"""["']{group}["']""", source), group


def test_rules_have_the_v2_sections_with_the_safety_list():
    text = read("RULES.md")
    for number in range(12, 16):
        assert re.search(rf"^## {number}\. ", text, re.M), number
    assert "## 12. Розрахунок" in text and "## 13. Інтенсивність" in text
    assert "## 14. Безпека" in text and "## 15. Застосунок" in text
    safety = section(text, "## 14. Безпека")
    for stem in ("нирк", "печін", "серц", "вагітн", "діабет", "неповнолітн", "розлад"):
        assert stem in safety.lower(), stem
    for must in ("forget --confirm", "алерген", "після явного «так»"):
        assert must in safety.lower(), must
    intensity = section(text, "## 13. Інтенсивність")
    for must in ("daily", "important", "on_demand", "no_numbers"):
        assert must in intensity, must
    assert "FOOD_GRAMS" not in text      # правило про грами живе в тесті, не в тексті агента


def test_rules_keep_the_old_lessons_after_v2():
    text = read("RULES.md")
    assert len(re.findall(r"^\s*Чому:", text, re.M)) >= 18
    assert "Урок про курку" in text and "## 11. Уроки" in text


def test_v2_client_facing_examples_show_no_grams_of_food():
    text = read("SKILL.md")
    bodies = [section(text, f"### {heading}") for heading in V2_PROTOCOLS]
    bodies += [section(text, f"## {heading}") for heading in V2_SECTIONS]
    for body in bodies:
        for block in fenced_blocks(body):
            assert not food_grams(block), (block[:80], food_grams(block))
        for quote in re.findall(r"«([^»]+)»", body):
            assert not food_grams(quote), quote


def test_v2_sections_do_not_promise_what_the_agent_cannot_do():
    text = read("SKILL.md")
    restaurants = section(text, "## Ресторани")
    assert "не вмієш" in restaurants
    orders = section(text, "## Замовлення")
    assert "після явного «так»" in orders


def test_the_v2_skill_text_has_no_personal_data():
    for name in ("SKILL.md", "RULES.md", "playbook.md"):
        for personal in PERSONAL:
            assert personal not in read(name), (name, personal)


# ── програми, «шлях клієнта» й анкета /start вилучені; коротка форма /params ──────────

REMOVED_WORDS = ("program list", "program set", "program show", "`journey`", "nutrition.py journey", "JOURNEY",
                 "Шлях клієнта", "День знайомства", "Перегляд програми", "### Перегляд програми", "## Програми",
                 "soft_loss", "protein_gain", "quick_simple", "mediterranean", "pg:set", "rv:keep")


def test_docs_no_longer_mention_programs_or_the_seven_day_journey():
    for name in ("SKILL.md", "RULES.md", "playbook.md"):
        text = read(name)
        for word in REMOVED_WORDS:
            assert word not in text, (name, word)
        assert not re.search(r"`review`", text), name
        assert "`program`" not in text.replace("поля `program` більше нема", ""), name


def test_skill_yaml_has_no_program_or_journey_commands():
    text = (SKILL / "skill.yaml").read_text(encoding="utf-8")
    assert "program" not in text and "journey|" not in text and "|journey" not in text and "шлях перших" not in text


def test_docs_do_not_mention_the_14_step_questionnaire_and_point_to_the_params_form():
    for name in ("SKILL.md", "RULES.md", "playbook.md"):
        text = read(name)
        assert "/start" not in text and "nutrition/start" not in text, name
    skill = read("SKILL.md")
    calc = section(skill, "## Розрахунок")
    assert "стать, вік, зріст, вага, активність" in calc


def test_onboarding_params_protocol_is_documented_and_the_event_exists():
    skill = read("SKILL.md")
    body = section(skill, "### Параметри із застосунку")
    assert "`onboarding_params`" in body and "tick.py --onboarding" in body
    assert "`onboarding_params`" in skill.split("## Холодильник")[0]                 # у списку подій
    assert "onboarding_params" in read("playbook.md")
    assert "onboarding_params" in tick.TEXTS
    assert tick.TEXTS["onboarding_params"].startswith(f"{tick.SENTINEL} onboarding_params")
