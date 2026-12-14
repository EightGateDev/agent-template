"""fin_docs — сума прописом. Гривня жіночого роду: 'дві гривні', не 'два гривні'.

Апостроф у числівниках — звичайний ASCII ('), бо рядок іде в PDF і в друковані документи.
Тест порівнює побайтово, тож у реалізації має бути той самий символ.
"""
import pytest

import doc


@pytest.mark.parametrize("minor,expected", [
    (190234, "одна тисяча дев'ятсот дві гривні 34 копійки"),
    (144404900, "один мільйон чотириста сорок чотири тисячі сорок дев'ять гривень 00 копійок"),
    (1009104900, "десять мільйонів дев'яносто одна тисяча сорок дев'ять гривень 00 копійок"),
    (86470, "вісімсот шістдесят чотири гривні 70 копійок"),
    (100, "одна гривня 00 копійок"),
    (200, "дві гривні 00 копійок"),
    (500, "п'ять гривень 00 копійок"),
    (1100, "одинадцять гривень 00 копійок"),
    (111100, "одна тисяча сто одинадцять гривень 00 копійок"),
    (0, "нуль гривень 00 копійок"),
    (1, "нуль гривень 01 копійка"),
])
def test_uah_amounts_in_words(minor, expected):
    assert doc.amount_to_words(minor) == expected


def test_teens_do_not_take_the_singular_form():
    assert doc.amount_to_words(1200) == "дванадцять гривень 00 копійок"
    assert doc.amount_to_words(1400) == "чотирнадцять гривень 00 копійок"


def test_usd_is_masculine_and_has_cents():
    assert doc.amount_to_words(200, "USD") == "два долари 00 центів"
    assert doc.amount_to_words(100, "USD") == "один долар 00 центів"


def test_eur_is_indeclinable():
    assert doc.amount_to_words(500, "EUR") == "п'ять євро 00 центів"


def test_unknown_currency_is_refused_loudly():
    with pytest.raises(ValueError, match="GBP"):
        doc.amount_to_words(100, "GBP")
