"""
Тесты расчёта закята.

Главный тест здесь — `test_rate_applies_to_full_base_not_to_excess`. Формулировка
«2.5% выше нисаба» читается двояко, и неверное прочтение (облагать только превышение
над порогом) даёт правдоподобное, но заниженное число, которое ничем себя не выдаёт.
"""

from decimal import Decimal

import pytest

from core.zakat import (
    EXAMPLE_GOLD_NISAB,
    EXAMPLE_SILVER_NISAB,
    NisabMetal,
    ZakatRuleset,
    assess_zakat,
    nisab_threshold,
)

# Цена грамма золота, при которой порог нисаба — ровно 8500 (85 г * 100).
GOLD_PRICE = Decimal("100")


def make_ruleset(**overrides) -> ZakatRuleset:
    """Набор правил для тестов: явные величины, переопределяемые по одной."""
    params = {
        "name": "test",
        "source": "тестовый набор",
        "nisab_metal": NisabMetal.GOLD,
        "nisab_grams": Decimal("85"),
        "rate": Decimal("0.025"),
        "hawl_days": 354,
        "debts_deductible": True,
    }
    params.update(overrides)
    return ZakatRuleset(**params)


# ---------------------------------------------------------------------------
# Порог нисаба
# ---------------------------------------------------------------------------


def test_nisab_threshold_follows_metal_price():
    """Порог не константа: он пересчитывается от цены металла (FIN-09)."""
    ruleset = make_ruleset()
    assert nisab_threshold(ruleset, GOLD_PRICE) == Decimal("8500")
    assert nisab_threshold(ruleset, Decimal("200")) == Decimal("17000")


def test_nisab_threshold_rejects_non_positive_price():
    ruleset = make_ruleset()
    with pytest.raises(ValueError, match="metal_price_per_gram"):
        nisab_threshold(ruleset, Decimal("0"))
    with pytest.raises(ValueError, match="metal_price_per_gram"):
        nisab_threshold(ruleset, Decimal("-1"))


# ---------------------------------------------------------------------------
# Ядро расчёта
# ---------------------------------------------------------------------------


def test_below_nisab_gives_zero_not_negative():
    """Ниже порога обязанности нет: результат ноль, а не отрицательная величина."""
    result = assess_zakat(
        gross_assets=Decimal("8000"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(),
    )
    assert result.meets_nisab is False
    assert result.amount_due == Decimal("0")
    assert result.zakatable_base == Decimal("8000")


def test_exactly_at_nisab_is_liable():
    """Порог достигнут при равенстве, а не только при превышении."""
    result = assess_zakat(
        gross_assets=Decimal("8500"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(),
    )
    assert result.meets_nisab is True
    assert result.amount_due == Decimal("212.500")


def test_rate_applies_to_full_base_not_to_excess():
    """
    Нисаб — порог возникновения обязанности, а не необлагаемый вычет.

    При имуществе 10000 и пороге 8500 закят равен 2.5% от 10000 (= 250),
    а не 2.5% от превышения 1500 (= 37.5).
    """
    result = assess_zakat(
        gross_assets=Decimal("10000"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(),
    )
    assert result.amount_due == Decimal("250.000")
    assert result.amount_due != Decimal("37.5")


def test_result_carries_the_ruleset_it_used():
    """Результат самодостаточен: по нему видно, по каким правилам он получен."""
    ruleset = make_ruleset(name="named-set")
    result = assess_zakat(
        gross_assets=Decimal("10000"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=ruleset,
    )
    assert result.ruleset is ruleset
    assert result.ruleset.name == "named-set"
    assert result.nisab_threshold == Decimal("8500")


# ---------------------------------------------------------------------------
# Набор правил меняет исход
# ---------------------------------------------------------------------------


def test_silver_basis_can_make_liable_what_gold_basis_does_not():
    """
    База нисаба — не косметика: при одном и том же имуществе она меняет сам факт
    обязанности. Ровно поэтому набор правил обязателен и передаётся явно (ADR-001).
    """
    assets = Decimal("1000")
    gold = assess_zakat(
        gross_assets=assets,
        metal_price_per_gram=GOLD_PRICE,
        ruleset=EXAMPLE_GOLD_NISAB,
    )
    silver = assess_zakat(
        gross_assets=assets,
        metal_price_per_gram=Decimal("1"),
        ruleset=EXAMPLE_SILVER_NISAB,
    )
    assert gold.meets_nisab is False
    assert gold.amount_due == Decimal("0")
    assert silver.meets_nisab is True
    assert silver.amount_due == Decimal("25.000")


def test_ruleset_argument_is_mandatory():
    """Без набора правил вызов не проходит — молчаливого дефолта не существует."""
    with pytest.raises(TypeError):
        assess_zakat(gross_assets=Decimal("10000"), metal_price_per_gram=GOLD_PRICE)


def test_example_rulesets_declare_their_source():
    """Набор без источника нельзя проверить, поэтому source обязателен."""
    for ruleset in (EXAMPLE_GOLD_NISAB, EXAMPLE_SILVER_NISAB):
        assert ruleset.source.strip()


# ---------------------------------------------------------------------------
# Долги
# ---------------------------------------------------------------------------


def test_debts_reduce_base_when_ruleset_deducts_them():
    result = assess_zakat(
        gross_assets=Decimal("10000"),
        debts=Decimal("2000"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(debts_deductible=True),
    )
    assert result.deductible_debts == Decimal("2000")
    assert result.zakatable_base == Decimal("8000")
    assert result.meets_nisab is False
    assert result.amount_due == Decimal("0")


def test_debts_ignored_when_ruleset_does_not_deduct_them():
    """Тот же вход, другой набор правил — другой исход. Долги молча не вычитаются."""
    result = assess_zakat(
        gross_assets=Decimal("10000"),
        debts=Decimal("2000"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(debts_deductible=False),
    )
    assert result.deductible_debts == Decimal("0")
    assert result.zakatable_base == Decimal("10000")
    assert result.amount_due == Decimal("250.000")


def test_debts_exceeding_assets_give_zero_base_not_negative():
    """Долгов больше имущества — облагать нечего, но это не убыток (FIN-13)."""
    result = assess_zakat(
        gross_assets=Decimal("1000"),
        debts=Decimal("5000"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(debts_deductible=True),
    )
    assert result.zakatable_base == Decimal("0")
    assert result.amount_due == Decimal("0")


# ---------------------------------------------------------------------------
# Хауль
# ---------------------------------------------------------------------------


def test_holding_shorter_than_hawl_gives_zero():
    result = assess_zakat(
        gross_assets=Decimal("10000"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(),
        holding_days=100,
    )
    assert result.meets_nisab is True
    assert result.hawl_verified is True
    assert result.amount_due == Decimal("0")


def test_holding_at_least_hawl_is_liable():
    result = assess_zakat(
        gross_assets=Decimal("10000"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(),
        holding_days=354,
    )
    assert result.hawl_verified is True
    assert result.amount_due == Decimal("250.000")


def test_unverified_hawl_is_reported_as_such():
    """Без срока владения расчёт идёт, но результат честно помечен как непроверенный."""
    result = assess_zakat(
        gross_assets=Decimal("10000"),
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(),
    )
    assert result.hawl_verified is False
    assert result.amount_due == Decimal("250.000")


# ---------------------------------------------------------------------------
# Денежные типы и валидация
# ---------------------------------------------------------------------------


def test_float_is_rejected_for_money():
    """float для денег запрещён: он накапливает ошибку округления (FIN-10)."""
    with pytest.raises(TypeError, match="float"):
        assess_zakat(
            gross_assets=10000.5,
            metal_price_per_gram=GOLD_PRICE,
            ruleset=make_ruleset(),
        )


def test_bool_is_rejected_for_money():
    """bool — подкласс int, поэтому отсекается отдельно."""
    with pytest.raises(TypeError, match="bool"):
        assess_zakat(
            gross_assets=True,
            metal_price_per_gram=GOLD_PRICE,
            ruleset=make_ruleset(),
        )


def test_string_and_int_money_are_accepted_exactly():
    """str и int безопасны для денег и дают тот же результат, что и Decimal."""
    from_str = assess_zakat(
        gross_assets="10000.50",
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(),
    )
    from_int = assess_zakat(
        gross_assets=10000,
        metal_price_per_gram=GOLD_PRICE,
        ruleset=make_ruleset(),
    )
    assert from_str.zakatable_base == Decimal("10000.50")
    assert from_int.amount_due == Decimal("250.000")


def test_negative_assets_and_debts_are_rejected():
    with pytest.raises(ValueError, match="gross_assets"):
        assess_zakat(
            gross_assets=Decimal("-1"),
            metal_price_per_gram=GOLD_PRICE,
            ruleset=make_ruleset(),
        )
    with pytest.raises(ValueError, match="debts"):
        assess_zakat(
            gross_assets=Decimal("10000"),
            debts=Decimal("-1"),
            metal_price_per_gram=GOLD_PRICE,
            ruleset=make_ruleset(),
        )


def test_unparseable_money_raises_value_error():
    with pytest.raises(ValueError, match="gross_assets"):
        assess_zakat(
            gross_assets="не число",
            metal_price_per_gram=GOLD_PRICE,
            ruleset=make_ruleset(),
        )


# ---------------------------------------------------------------------------
# Валидация самого набора правил
# ---------------------------------------------------------------------------


def test_ruleset_requires_a_source():
    with pytest.raises(ValueError, match="source"):
        make_ruleset(source="   ")


def test_ruleset_requires_a_name():
    with pytest.raises(ValueError, match="name"):
        make_ruleset(name="")


def test_ruleset_rejects_non_positive_nisab():
    with pytest.raises(ValueError, match="nisab_grams"):
        make_ruleset(nisab_grams=Decimal("0"))


@pytest.mark.parametrize("rate", [Decimal("0"), Decimal("-0.1"), Decimal("1.5")])
def test_ruleset_rejects_rate_outside_range(rate):
    with pytest.raises(ValueError, match="rate"):
        make_ruleset(rate=rate)


def test_ruleset_rejects_non_positive_hawl():
    with pytest.raises(ValueError, match="hawl_days"):
        make_ruleset(hawl_days=0)


def test_ruleset_normalises_string_values_to_decimal():
    ruleset = make_ruleset(nisab_grams="85", rate="0.025")
    assert ruleset.nisab_grams == Decimal("85")
    assert ruleset.rate == Decimal("0.025")


def test_ruleset_is_immutable():
    """Набор правил — объект-значение: подменить его на лету нельзя."""
    ruleset = make_ruleset()
    with pytest.raises(Exception):
        ruleset.rate = Decimal("0.1")
