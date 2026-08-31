"""
Тесты партнёрства musharakah.

Главный тест — `test_loss_follows_capital_even_when_profit_shares_differ`.
Прибыль делится по договорённости, убыток — строго по капиталу, и эти две
пропорции не обязаны совпадать (FIN-03). Использовать доли прибыли для убытка —
правдоподобная ошибка, которая молча перераспределяет деньги между партнёрами.
"""

from decimal import Decimal

import pytest

from core.musharakah import (
    MusharakahSettlement,
    MusharakahTerms,
    Partner,
    equal_partners,
    settle_musharakah,
)

# Вклады относятся как 1:3, а прибыль делится 80/20 — намеренно наоборот,
# чтобы перепутанные пропорции сразу бросались в глаза.
UNEVEN = MusharakahTerms(
    partners=(
        Partner(name="малый", capital=Decimal("1000"), profit_share=Decimal("0.8")),
        Partner(name="крупный", capital=Decimal("3000"), profit_share=Decimal("0.2")),
    )
)


def assert_conserves_value(settlement: MusharakahSettlement) -> None:
    """Деньги не появляются и не исчезают при разделе."""
    total = sum((outcome.payout for outcome in settlement.outcomes), Decimal(0))
    assert total + settlement.residual == settlement.ending_value


def outcome_by_name(settlement: MusharakahSettlement, name: str):
    return next(o for o in settlement.outcomes if o.name == name)


# ---------------------------------------------------------------------------
# Прибыль по договорённости, убыток по капиталу
# ---------------------------------------------------------------------------


def test_profit_follows_agreed_shares_not_capital():
    """Доля в прибыли не обязана совпадать с долей вложений."""
    result = settle_musharakah(ending_value=Decimal("5000"), terms=UNEVEN)
    small = outcome_by_name(result, "малый")
    large = outcome_by_name(result, "крупный")

    assert result.profit_or_loss == Decimal("1000")
    assert small.profit == Decimal("800.0")
    assert large.profit == Decimal("200.0")
    assert_conserves_value(result)


def test_loss_follows_capital_even_when_profit_shares_differ():
    """
    Убыток распределяется строго пропорционально вложенному капиталу.

    Вклады 1000 и 3000, убыток 1000: партнёры теряют 250 и 750. Доли прибыли
    (80/20) к убытку не применяются — иначе малый партнёр потерял бы 800,
    то есть почти весь свой вклад из-за договорённости о прибыли.
    """
    result = settle_musharakah(ending_value=Decimal("3000"), terms=UNEVEN)
    small = outcome_by_name(result, "малый")
    large = outcome_by_name(result, "крупный")

    assert result.profit_or_loss == Decimal("-1000")
    assert small.loss == Decimal("250")
    assert large.loss == Decimal("750")
    assert small.loss != Decimal("800")  # доля прибыли, применённая по ошибке
    assert small.payout == Decimal("750")
    assert large.payout == Decimal("2250")
    assert_conserves_value(result)


def test_loss_shares_are_derived_from_capital():
    """Доля в убытке вычисляется, а не задаётся: поля для неё в условиях нет."""
    assert not hasattr(UNEVEN.partners[0], "loss_share")
    assert UNEVEN.loss_shares() == (Decimal("0.25"), Decimal("0.75"))


def test_break_even_returns_each_capital():
    result = settle_musharakah(ending_value=Decimal("4000"), terms=UNEVEN)
    assert result.profit_or_loss == Decimal("0")
    for outcome in result.outcomes:
        assert outcome.payout == outcome.capital
        assert outcome.profit == Decimal("0")
        assert outcome.loss == Decimal("0")
    assert_conserves_value(result)


def test_total_loss_leaves_nobody_with_anything():
    result = settle_musharakah(ending_value=Decimal("0"), terms=UNEVEN)
    for outcome in result.outcomes:
        assert outcome.payout == Decimal("0")
    assert_conserves_value(result)


# ---------------------------------------------------------------------------
# Неточное деление и остаток
# ---------------------------------------------------------------------------


def test_indivisible_profit_exposes_a_residual():
    """
    100 на троих в точной арифметике не делится нацело.

    Ядро не округляет и не отдаёт лишнюю копейку кому-то молча: разница
    возвращается отдельным полем, а решение о ней принимает слой представления.
    """
    terms = equal_partners(["а", "б", "в"], capital_each=Decimal("100"))
    result = settle_musharakah(ending_value=Decimal("400"), terms=terms)

    assert result.profit_or_loss == Decimal("100")
    assert result.residual != Decimal("0")
    assert abs(result.residual) < Decimal("1e-20")
    assert_conserves_value(result)


def test_indivisible_loss_still_balances():
    """
    Неделимый убыток тоже замыкает баланс.

    Остаток здесь равен нулю: при вычитании долей из капитала разряды складываются
    так, что разница схлопывается. Проверять надо не «остаток непременно ненулевой»,
    а то, что тождество выполняется в любом случае, — иначе тест закрепляет
    частность арифметики вместо свойства расчёта.
    """
    terms = equal_partners(["а", "б", "в"], capital_each=Decimal("100"))
    result = settle_musharakah(ending_value=Decimal("200"), terms=terms)

    assert result.profit_or_loss == Decimal("-100")
    assert len({outcome.loss for outcome in result.outcomes}) == 1  # убыток поровну
    assert_conserves_value(result)


def test_evenly_divisible_split_leaves_no_residual():
    terms = equal_partners(["а", "б"], capital_each=Decimal("100"))
    result = settle_musharakah(ending_value=Decimal("300"), terms=terms)
    assert result.residual == Decimal("0")
    assert_conserves_value(result)


# ---------------------------------------------------------------------------
# Условия партнёрства
# ---------------------------------------------------------------------------


def test_terms_argument_is_mandatory():
    with pytest.raises(TypeError):
        settle_musharakah(ending_value=Decimal("5000"))


def test_partnership_needs_at_least_two_partners():
    with pytest.raises(ValueError, match="не меньше двух"):
        MusharakahTerms(
            partners=(Partner(name="один", capital=Decimal("100"), profit_share=Decimal("1")),)
        )


def test_partner_names_must_be_unique():
    with pytest.raises(ValueError, match="уникальны"):
        MusharakahTerms(
            partners=(
                Partner(name="а", capital=Decimal("100"), profit_share=Decimal("0.5")),
                Partner(name="а", capital=Decimal("100"), profit_share=Decimal("0.5")),
            )
        )


def test_profit_shares_must_sum_to_one():
    with pytest.raises(ValueError, match="доли прибыли"):
        MusharakahTerms(
            partners=(
                Partner(name="а", capital=Decimal("100"), profit_share=Decimal("0.5")),
                Partner(name="б", capital=Decimal("100"), profit_share=Decimal("0.6")),
            )
        )


def test_partner_capital_must_be_positive():
    with pytest.raises(ValueError, match="capital"):
        Partner(name="а", capital=Decimal("0"), profit_share=Decimal("0.5"))


def test_partner_name_cannot_be_empty():
    with pytest.raises(ValueError, match="name"):
        Partner(name="  ", capital=Decimal("100"), profit_share=Decimal("0.5"))


def test_total_capital_is_the_sum_of_contributions():
    assert UNEVEN.total_capital == Decimal("4000")


def test_settlement_carries_the_terms_it_used():
    result = settle_musharakah(ending_value=Decimal("5000"), terms=UNEVEN)
    assert result.terms is UNEVEN


def test_outcomes_keep_the_order_of_terms():
    result = settle_musharakah(ending_value=Decimal("5000"), terms=UNEVEN)
    assert [o.name for o in result.outcomes] == [p.name for p in UNEVEN.partners]


# ---------------------------------------------------------------------------
# Валидация входа
# ---------------------------------------------------------------------------


def test_ending_value_cannot_be_negative():
    with pytest.raises(ValueError, match="ending_value"):
        settle_musharakah(ending_value=Decimal("-1"), terms=UNEVEN)


def test_float_is_rejected_for_money():
    with pytest.raises(TypeError, match="float"):
        settle_musharakah(ending_value=5000.0, terms=UNEVEN)


def test_equal_partners_needs_at_least_two_names():
    with pytest.raises(ValueError, match="не меньше двух"):
        equal_partners(["один"], capital_each=Decimal("100"))


@pytest.mark.parametrize("ending", ["0", "1000", "4000", "5000", "40000"])
def test_value_is_conserved_across_outcomes(ending):
    result = settle_musharakah(ending_value=Decimal(ending), terms=UNEVEN)
    assert_conserves_value(result)
