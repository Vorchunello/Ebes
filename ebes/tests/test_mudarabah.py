"""
Тесты договора mudarabah.

Главное здесь — `test_loss_falls_entirely_on_investor` и
`test_profit_shares_are_not_applied_to_loss`: соблазн разделить убыток по тем же
долям, что и прибыль, велик, выглядит «справедливо» и является ошибкой (FIN-02).
"""

from decimal import Decimal

import pytest

from core.mudarabah import (
    LossBearer,
    MudarabahSettlement,
    MudarabahTerms,
    settle_mudarabah,
)


def terms(investor="0.4", manager="0.6") -> MudarabahTerms:
    """Условия по умолчанию для тестов: 40% инвестору, 60% управляющему."""
    return MudarabahTerms(
        investor_profit_share=Decimal(investor),
        manager_profit_share=Decimal(manager),
    )


def assert_conserves_value(settlement: MudarabahSettlement) -> None:
    """Деньги не появляются и не исчезают при разделе."""
    total = settlement.investor_payout + settlement.manager_payout + settlement.residual
    assert total == settlement.ending_value


# ---------------------------------------------------------------------------
# Прибыль
# ---------------------------------------------------------------------------


def test_profit_is_split_by_agreed_shares():
    result = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("1500"),
        terms=terms(),
    )
    assert result.profit_or_loss == Decimal("500")
    assert result.investor_profit == Decimal("200.0")
    assert result.manager_profit == Decimal("300.0")
    assert result.loss_bearer is LossBearer.NONE
    assert_conserves_value(result)


def test_investor_gets_capital_back_on_top_of_profit_share():
    result = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("1500"),
        terms=terms(),
    )
    assert result.investor_payout == Decimal("1200.0")
    assert result.manager_payout == Decimal("300.0")


def test_break_even_returns_capital_and_nothing_more():
    """
    Ровно вернувшийся капитал не даёт дохода никому.

    Это же и есть отсутствие гарантированного дохода на капитал (FIN-01):
    инвестор получает ровно то, что вложил, а не вложенное плюс процент.
    """
    result = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("1000"),
        terms=terms(),
    )
    assert result.profit_or_loss == Decimal("0")
    assert result.investor_payout == Decimal("1000")
    assert result.manager_payout == Decimal("0")
    assert result.loss_bearer is LossBearer.NONE
    assert_conserves_value(result)


# ---------------------------------------------------------------------------
# Убыток
# ---------------------------------------------------------------------------


def test_loss_falls_entirely_on_investor():
    """Управляющий теряет труд, но не платит: капитала он не вносил (FIN-02)."""
    result = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("700"),
        terms=terms(),
    )
    assert result.profit_or_loss == Decimal("-300")
    assert result.loss_amount == Decimal("300")
    assert result.loss_bearer is LossBearer.INVESTOR
    assert result.investor_payout == Decimal("700")
    assert result.manager_payout == Decimal("0")
    assert_conserves_value(result)


def test_profit_shares_are_not_applied_to_loss():
    """
    Убыток не делится по долям прибыли.

    При долях 40/60 соблазн списать на управляющего 60% убытка велик и выглядит
    симметрично. Это ошибка: распределение убытка задано самим договором,
    а не договорённостью сторон.
    """
    result = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("700"),
        terms=terms(investor="0.4", manager="0.6"),
    )
    assert result.manager_payout == Decimal("0")
    assert result.manager_payout != Decimal("-180")  # 60% от убытка 300
    assert result.investor_payout == Decimal("700")


def test_total_loss_leaves_investor_with_nothing():
    result = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("0"),
        terms=terms(),
    )
    assert result.loss_amount == Decimal("1000")
    assert result.investor_payout == Decimal("0")
    assert result.manager_payout == Decimal("0")
    assert_conserves_value(result)


def test_negligent_manager_bears_the_loss():
    """Единственное исключение: доказанная небрежность управляющего (FIN-02)."""
    result = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("700"),
        terms=terms(),
        manager_negligent=True,
    )
    assert result.loss_bearer is LossBearer.MANAGER
    assert result.investor_payout == Decimal("1000")
    assert result.manager_payout == Decimal("-300")
    assert_conserves_value(result)


def test_negligence_does_not_change_profitable_outcome():
    """Небрежность влияет на убыток, а не на раздел прибыли."""
    negligent = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("1500"),
        terms=terms(),
        manager_negligent=True,
    )
    clean = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("1500"),
        terms=terms(),
    )
    assert negligent.investor_payout == clean.investor_payout
    assert negligent.manager_payout == clean.manager_payout


# ---------------------------------------------------------------------------
# Условия договора
# ---------------------------------------------------------------------------


def test_terms_argument_is_mandatory():
    with pytest.raises(TypeError):
        settle_mudarabah(capital=Decimal("1000"), ending_value=Decimal("1500"))


def test_profit_shares_must_sum_to_one():
    with pytest.raises(ValueError, match="доли прибыли"):
        MudarabahTerms(
            investor_profit_share=Decimal("0.5"),
            manager_profit_share=Decimal("0.6"),
        )


def test_profit_share_outside_range_is_rejected():
    with pytest.raises(ValueError, match="investor_profit_share"):
        MudarabahTerms(
            investor_profit_share=Decimal("-0.1"),
            manager_profit_share=Decimal("1.1"),
        )


def test_terms_are_immutable():
    contract = terms()
    with pytest.raises(Exception):
        contract.investor_profit_share = Decimal("0.9")


def test_settlement_carries_the_terms_it_used():
    contract = terms()
    result = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal("1500"),
        terms=contract,
    )
    assert result.terms is contract


# ---------------------------------------------------------------------------
# Валидация входа
# ---------------------------------------------------------------------------


def test_capital_must_be_positive():
    with pytest.raises(ValueError, match="capital"):
        settle_mudarabah(
            capital=Decimal("0"),
            ending_value=Decimal("100"),
            terms=terms(),
        )


def test_ending_value_cannot_be_negative():
    """Убыток ограничен вложенным капиталом — уход в долг модуль не описывает."""
    with pytest.raises(ValueError, match="ending_value"):
        settle_mudarabah(
            capital=Decimal("1000"),
            ending_value=Decimal("-1"),
            terms=terms(),
        )


def test_float_is_rejected_for_money():
    with pytest.raises(TypeError, match="float"):
        settle_mudarabah(
            capital=1000.0,
            ending_value=Decimal("1500"),
            terms=terms(),
        )


def test_negligence_flag_must_be_bool():
    with pytest.raises(TypeError, match="manager_negligent"):
        settle_mudarabah(
            capital=Decimal("1000"),
            ending_value=Decimal("700"),
            terms=terms(),
            manager_negligent="yes",
        )


@pytest.mark.parametrize("ending", ["0", "700", "1000", "1500", "10000"])
def test_value_is_conserved_across_outcomes(ending):
    result = settle_mudarabah(
        capital=Decimal("1000"),
        ending_value=Decimal(ending),
        terms=terms(),
    )
    assert_conserves_value(result)
