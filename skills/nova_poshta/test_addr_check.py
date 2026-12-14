"""addr_check: область і тип пункту ТТН проти адреси з таблиці (приклад: Балаклея)."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import addr_check as a  # noqa: E402

BALAKLEYA_ROW = "Харьковская область. Г. Балаклея.  отделение 2"
CHERKASY_VILLAGE = "с. Балаклея, Смілянський р-н, Черкаська обл."
KHARKIV_CITY = "м. Балаклія, Ізюмський р-н, Харківська обл."


def test_04_11_balakleya_wrong_oblast_and_type_is_caught():
    assert a.area_from_address(BALAKLEYA_ROW) == "Харьковская"
    assert a.area_conflict(BALAKLEYA_ROW, CHERKASY_VILLAGE)
    assert a.type_conflict(BALAKLEYA_ROW, CHERKASY_VILLAGE)
    assert a.conflicts(BALAKLEYA_ROW, KHARKIV_CITY) == []


def test_russian_and_ukrainian_oblast_names_match():
    pairs = [("Харьковская", "Харківська"), ("Запорожская", "Запорізька"), ("Николаевская", "Миколаївська"),
             ("Одесская", "Одеська"), ("Киевская", "Київська"), ("Львовская", "Львівська"),
             ("Ровенская", "Рівненська"), ("Винницкая", "Вінницька"), ("Черниговская", "Чернігівська"),
             ("Черновицкая", "Чернівецька"), ("Днепропетровская", "Дніпропетровська"), ("Харьк", "Харківська")]
    for ru, ua in pairs:
        assert a.same_area(ru, ua), (ru, ua)


def test_canonical_area_is_np_spelling():
    assert a.canonical_area("Харьковская") == "Харківська"
    assert a.canonical_area("Запорожская") == "Запорізька"
    assert a.canonical_area("Николаевская") == "Миколаївська"
    assert a.canonical_area("Черновицкая") == "Чернівецька"
    assert a.canonical_area("Черниговская") == "Чернігівська"
    assert a.canonical_area("Шмарівська") is None and a.canonical_area(None) is None


def test_different_oblasts_differ():
    for x, y in [("Черкаська", "Харківська"), ("Чернігівська", "Чернівецька"), ("Донецька", "Дніпропетровська"),
                 ("Херсонська", "Харківська"), ("Житомирська", "Запорізька")]:
        assert not a.same_area(x, y), (x, y)


def test_settlement_type_from_address():
    assert a.settlement_type("Г. Балаклея, отд 2") == "м"
    assert a.settlement_type("м.Київ, відділення 15") == "м"
    assert a.settlement_type("с. Журавка, Варвинський р-н") == "с"
    assert a.settlement_type("смт Рокитне, відділення 1") == "смт"
    assert a.settlement_type("село Піщана, Полтавська обл.") == "с"
    assert a.settlement_type("Львів, вул. Сихівська 2") is None


def test_no_oblast_or_type_in_row_means_no_conflict():
    assert a.conflicts("Балаклея, відділення 2", CHERKASY_VILLAGE) == []


def test_kyiv_city_counts_as_kyiv_oblast():
    assert a.present_area("м. Київ") == "Київська"
    assert a.area_conflict("Київська обл., м. Київ, відділення 5", "м. Київ") is None


def test_district_names_do_not_confuse_oblast():
    # «с. Черкаси, Ковельський р-н, Волинська обл.» хибно збігалось із Черкаською за назвою пункту
    assert a.area_conflict("Черкаська обл., м. Черкаси", "с. Черкаси, Ковельський р-н, Волинська обл.")
