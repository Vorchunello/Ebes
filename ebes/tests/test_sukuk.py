"""
Тесты выпуска sukuk.

Главные здесь — `test_zero_cash_flow_pays_nobody` и
`test_falling_asset_value_produces_a_loss`: они фиксируют то, чем sukuk отличается
от облигации. Ничего не принёс актив — никто ничего не получил; подешевел актив —
держатели зафиксировали убыток. Ни того, ни другого у долговой бумаги не бывает.
"""

from decimal import Decimal

import pytest

from core.sukuk import (
    CashFlowDistribution,
    SukukHolder,
    SukukIssue,
    SukukRedemption,
    distribute_cash_flow,
    redeem,
)

# 100 долей по 10: привлечено 1000. Доли владения 70% и 30%.
ISSUE = SukukIssue(
    asset="складской комплекс",
    issue_price_per_unit=Decimal("10"),
    holders=(
        SukukHolder(name="крупный", units=Decimal("70")),
        SukukHolder(name="мелкий", units=Decimal("30")),
    ),
)


def assert_cash_flow_conserved(result: CashFlowDistribution) -> None:
    total = sum((d.amount for d in result.distributions), Decimal(0))
    assert total + result.residual == result.cash_flow


def assert_redemption_conserved(result: SukukRedemption) -> None:
    total = sum((r.proceeds for r in result.redemptions), Decimal(0))
    assert total + result.residual == result.asset_value


def by_name(items, name):
    return next(item for item in items if item.name == name)


# ---------------------------------------------------------------------------
# Денежный поток
# ---------------------------------------------------------------------------


def test_cash_flow_follows_ownership_shares():
    result = distribute_cash_flow(cash_flow=Decimal("200"), issue=ISSUE)
    assert by_name(result.distributions, "крупный").amount == Decimal("140")
    assert by_name(result.distributions, "мелкий").amount == Decimal("60")
    assert_cash_flow_conserved(result)


def test_zero_cash_flow_pays_nobody():
    """
    Актив ничего не принёс — держатели не получают ничего.

    Именно здесь sukuk расходится с облигацией: минимальной выплаты не существует,
    потому что выплачивается то, что актив фактически заработал (FIN-04).
    """
    result = distribute_cash_flow(cash_flow=Decimal("0"), issue=ISSUE)
    for distribution in result.distributions:
        assert distribution.amount == Decimal("0")
    assert_cash_flow_conserved(result)


def test_payout_scales_with_what_the_asset_earned():
    """Выплата следует за потоком, а не за вложенной суммой."""
    weak = distribute_cash_flow(cash_flow=Decimal("50"), issue=ISSUE)
    strong = distribute_cash_flow(cash_flow=Decimal("500"), issue=ISSUE)
    assert by_name(weak.distributions, "крупный").amount == Decimal("35")
    assert by_name(strong.distributions, "крупный").amount == Decimal("350")


def test_negative_cash_flow_is_rejected():
    """Раздать убыток нельзя: он проявится меньшей стоимостью актива при погашении."""
    with pytest.raises(ValueError, match="cash_flow"):
        distribute_cash_flow(cash_flow=Decimal("-1"), issue=ISSUE)


def test_indivisible_cash_flow_still_balances():
    issue = SukukIssue(
        asset="ферма",
        issue_price_per_unit=Decimal("10"),
        holders=(
            SukukHolder(name="а", units=Decimal("1")),
            SukukHolder(name="б", units=Decimal("1")),
            SukukHolder(name="в", units=Decimal("1")),
        ),
    )
    result = distribute_cash_flow(cash_flow=Decimal("100"), issue=issue)
    assert abs(result.residual) < Decimal("1e-20")
    assert_cash_flow_conserved(result)


# ---------------------------------------------------------------------------
# Погашение
# ---------------------------------------------------------------------------


def test_redemption_at_unchanged_value_returns_the_investment():
    result = redeem(asset_value=Decimal("1000"), issue=ISSUE)
    assert result.capital_raised == Decimal("1000")
    assert result.total_gain_or_loss == Decimal("0")
    for redemption in result.redemptions:
        assert redemption.proceeds == redemption.amount_invested
        assert redemption.gain_or_loss == Decimal("0")
    assert_redemption_conserved(result)


def test_falling_asset_value_produces_a_loss():
    """
    Актив подешевел — держатели зафиксировали убыток.

    Возврат вложенного ничем не гарантирован: риск актива несут держатели.
    Гарантия номинала сделала бы бумагу долговой (FIN-01, FIN-04).
    """
    result = redeem(asset_value=Decimal("600"), issue=ISSUE)
    large = by_name(result.redemptions, "крупный")
    small = by_name(result.redemptions, "мелкий")

    assert result.total_gain_or_loss == Decimal("-400")
    assert large.proceeds == Decimal("420")
    assert large.gain_or_loss == Decimal("-280")
    assert small.proceeds == Decimal("180")
    assert small.gain_or_loss == Decimal("-120")
    assert_redemption_conserved(result)


def test_rising_asset_value_produces_a_gain():
    result = redeem(asset_value=Decimal("1500"), issue=ISSUE)
    assert result.total_gain_or_loss == Decimal("500")
    assert by_name(result.redemptions, "крупный").gain_or_loss == Decimal("350")
    assert by_name(result.redemptions, "мелкий").gain_or_loss == Decimal("150")
    assert_redemption_conserved(result)


def test_worthless_asset_leaves_holders_with_nothing():
    result = redeem(asset_value=Decimal("0"), issue=ISSUE)
    for redemption in result.redemptions:
        assert redemption.proceeds == Decimal("0")
        assert redemption.gain_or_loss == -redemption.amount_invested
    assert_redemption_conserved(result)


def test_gains_and_losses_sum_to_the_change_in_asset_value():
    result = redeem(asset_value=Decimal("600"), issue=ISSUE)
    total = sum((r.gain_or_loss for r in result.redemptions), Decimal(0))
    assert total + result.residual == result.total_gain_or_loss


def test_negative_asset_value_is_rejected():
    with pytest.raises(ValueError, match="asset_value"):
        redeem(asset_value=Decimal("-1"), issue=ISSUE)


# ---------------------------------------------------------------------------
# Выпуск
# ---------------------------------------------------------------------------


def test_issue_requires_a_named_asset():
    """Выпуск без опознанного актива — долговое обязательство, а не sukuk."""
    with pytest.raises(ValueError, match="asset"):
        SukukIssue(
            asset="   ",
            issue_price_per_unit=Decimal("10"),
            holders=(SukukHolder(name="а", units=Decimal("1")),),
        )


def test_issue_has_no_coupon_or_guaranteed_principal():
    """
    Полей для фиксированного дохода в выпуске нет.

    Проверяется не поведение, а форма: пока таких полей не существует, выразить
    через модуль бумагу с гарантированной выплатой нельзя в принципе.
    """
    fields = set(SukukIssue.__dataclass_fields__)
    assert fields == {"asset", "issue_price_per_unit", "holders"}
    assert not {"coupon", "coupon_rate", "rate", "face_value", "guaranteed_return"} & fields


def test_holder_has_no_separate_payout_share():
    """Доля в потоке равна доле владения и отдельно не задаётся."""
    assert set(SukukHolder.__dataclass_fields__) == {"name", "units"}


def test_ownership_shares_are_derived_from_units():
    assert ISSUE.ownership_shares() == (Decimal("0.7"), Decimal("0.3"))
    assert ISSUE.total_units == Decimal("100")
    assert ISSUE.capital_raised == Decimal("1000")


def test_holder_names_must_be_unique():
    with pytest.raises(ValueError, match="уникальны"):
        SukukIssue(
            asset="актив",
            issue_price_per_unit=Decimal("10"),
            holders=(
                SukukHolder(name="а", units=Decimal("1")),
                SukukHolder(name="а", units=Decimal("1")),
            ),
        )


def test_issue_needs_at_least_one_holder():
    with pytest.raises(ValueError, match="holders"):
        SukukIssue(asset="актив", issue_price_per_unit=Decimal("10"), holders=())


def test_units_must_be_positive():
    with pytest.raises(ValueError, match="units"):
        SukukHolder(name="а", units=Decimal("0"))


def test_issue_price_must_be_positive():
    with pytest.raises(ValueError, match="issue_price_per_unit"):
        SukukIssue(
            asset="актив",
            issue_price_per_unit=Decimal("0"),
            holders=(SukukHolder(name="а", units=Decimal("1")),),
        )


def test_issue_is_immutable():
    with pytest.raises(Exception):
        ISSUE.issue_price_per_unit = Decimal("99")


def test_results_carry_the_issue_they_used():
    assert distribute_cash_flow(cash_flow=Decimal("100"), issue=ISSUE).issue is ISSUE
    assert redeem(asset_value=Decimal("1000"), issue=ISSUE).issue is ISSUE


# ---------------------------------------------------------------------------
# Валидация входа
# ---------------------------------------------------------------------------


def test_issue_argument_is_mandatory():
    with pytest.raises(TypeError):
        distribute_cash_flow(cash_flow=Decimal("100"))
    with pytest.raises(TypeError):
        redeem(asset_value=Decimal("1000"))


def test_float_is_rejected_for_money():
    with pytest.raises(TypeError, match="float"):
        distribute_cash_flow(cash_flow=100.0, issue=ISSUE)
    with pytest.raises(TypeError, match="float"):
        redeem(asset_value=1000.0, issue=ISSUE)


@pytest.mark.parametrize("value", ["0", "600", "1000", "1500", "10000"])
def test_redemption_conserves_value(value):
    assert_redemption_conserved(redeem(asset_value=Decimal(value), issue=ISSUE))


@pytest.mark.parametrize("flow", ["0", "1", "200", "999"])
def test_distribution_conserves_value(flow):
    assert_cash_flow_conserved(distribute_cash_flow(cash_flow=Decimal(flow), issue=ISSUE))
