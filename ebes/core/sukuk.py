"""
Sukuk: доля в реальном активе и в его денежном потоке; риск актива несут держатели.

Держатели владеют неделимыми долями конкретного актива. Они получают то, что актив
фактически принёс, пропорционально доле владения, и при погашении получают долю
фактической стоимости актива — больше или меньше вложенного (FIN-04).

Чего в этом модуле нет и не появится
------------------------------------
Ни купона, ни ставки, ни гарантированного возврата номинала. Полей для них нет:
выплата выводится из переданного денежного потока, а погашение — из переданной
стоимости актива. Выпуск, где держателю причитается фиксированная сумма независимо
от того, что принёс актив, через этот модуль невыразим — а именно такая бумага
и была бы долговой (FIN-01, FIN-04).

По той же причине обязательно имя актива: sukuk без опознанного реального актива —
это долговое обязательство с лишним шагом.

Периоды с отрицательным чистым потоком
--------------------------------------
Распределять можно только неотрицательную сумму: раздать убыток нельзя. Период,
в котором актив стоил больше, чем принёс, представляется нулевым распределением
и меньшей стоимостью актива при погашении — там держатели этот убыток и получат.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from core.risk_sharing import (
    ZERO,
    Money,
    split_by_weights,
    to_decimal,
    undistributed,
)


@dataclass(frozen=True)
class SukukHolder:
    """
    Держатель долей выпуска.

    Доли в денежном потоке здесь нет: она равна доле владения и договорённостью
    не является (FIN-04).

    Атрибуты:
        name: имя держателя, уникальное в пределах выпуска
        units: количество долей, строго больше нуля
    """

    name: str
    units: Decimal

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("name: имя держателя не может быть пустым")

        units = to_decimal(self.units, f"units[{self.name}]")
        if units <= ZERO:
            raise ValueError(f"units[{self.name}]: должно быть больше нуля, получено {units}")

        object.__setattr__(self, "units", units)


@dataclass(frozen=True)
class SukukIssue:
    """
    Выпуск: реальный актив, цена размещения доли и состав держателей.

    Атрибуты:
        asset: наименование реального актива — обязательно, пустой строкой
            не отделаться. Без опознанного актива это не sukuk
        issue_price_per_unit: цена одной доли при размещении, больше нуля.
            Нужна только чтобы показать держателю прибыль или убыток при погашении,
            и ничего не гарантирует
        holders: держатели долей
    """

    asset: str
    issue_price_per_unit: Decimal
    holders: tuple[SukukHolder, ...]

    def __post_init__(self) -> None:
        if not self.asset.strip():
            raise ValueError(
                "asset: нужно назвать реальный актив — выпуск без актива "
                "является долговым обязательством, а не sukuk"
            )

        price = to_decimal(self.issue_price_per_unit, "issue_price_per_unit")
        if price <= ZERO:
            raise ValueError(
                f"issue_price_per_unit: должна быть больше нуля, получено {price}"
            )

        holders = tuple(self.holders)
        if not holders:
            raise ValueError("holders: в выпуске должен быть хотя бы один держатель")

        names = [holder.name for holder in holders]
        if len(set(names)) != len(names):
            raise ValueError(f"holders: имена держателей должны быть уникальны, получено {names}")

        object.__setattr__(self, "issue_price_per_unit", price)
        object.__setattr__(self, "holders", holders)

    @property
    def total_units(self) -> Decimal:
        """Всего размещённых долей."""
        return sum((holder.units for holder in self.holders), ZERO)

    @property
    def capital_raised(self) -> Decimal:
        """Сколько было привлечено при размещении."""
        return self.total_units * self.issue_price_per_unit

    def ownership_shares(self) -> tuple[Decimal, ...]:
        """
        Доли владения — отношение долей держателя ко всем размещённым.

        Величина вычисляемая, а не задаваемая: по ней идёт и денежный поток,
        и погашение, и другой пропорции у выпуска быть не может.
        """
        total = self.total_units
        return tuple(holder.units / total for holder in self.holders)

    def amount_invested(self, holder: SukukHolder) -> Decimal:
        """Сколько держатель внёс при размещении."""
        return holder.units * self.issue_price_per_unit


@dataclass(frozen=True)
class HolderDistribution:
    """Что досталось одному держателю из денежного потока периода."""

    name: str
    units: Decimal
    ownership_share: Decimal
    amount: Decimal


@dataclass(frozen=True)
class CashFlowDistribution:
    """
    Распределение денежного потока за период.

    Выполняется тождество: `сумма выплат + residual == cash_flow`.

    Атрибуты:
        issue: выпуск, по которому шло распределение
        cash_flow: сколько актив принёс за период
        distributions: выплаты держателям в порядке из выпуска
        residual: неразделённая разница от неточного деления, см. `risk_sharing`
    """

    issue: SukukIssue
    cash_flow: Decimal
    distributions: tuple[HolderDistribution, ...]
    residual: Decimal


@dataclass(frozen=True)
class HolderRedemption:
    """
    Итог погашения для одного держателя.

    Атрибуты:
        name: имя держателя
        units: его доли
        ownership_share: доля владения
        amount_invested: сколько внесено при размещении
        proceeds: доля фактической стоимости актива при погашении
        gain_or_loss: результат со знаком — убыток отрицателен (FIN-13)
    """

    name: str
    units: Decimal
    ownership_share: Decimal
    amount_invested: Decimal
    proceeds: Decimal
    gain_or_loss: Decimal


@dataclass(frozen=True)
class SukukRedemption:
    """
    Погашение выпуска по фактической стоимости актива.

    Выполняется тождество: `сумма proceeds + residual == asset_value`.

    Атрибуты:
        issue: погашаемый выпуск
        asset_value: фактическая стоимость актива на момент погашения
        capital_raised: сколько было привлечено при размещении
        total_gain_or_loss: результат по выпуску в целом, со знаком
        redemptions: итоги держателей в порядке из выпуска
        residual: неразделённая разница от неточного деления
    """

    issue: SukukIssue
    asset_value: Decimal
    capital_raised: Decimal
    total_gain_or_loss: Decimal
    redemptions: tuple[HolderRedemption, ...]
    residual: Decimal


def distribute_cash_flow(*, cash_flow: Money, issue: SukukIssue) -> CashFlowDistribution:
    """
    Распределить денежный поток периода между держателями.

    Распределяется ровно то, что актив принёс, и строго по долям владения.
    Ни ставки, ни минимальной выплаты у этой операции нет: если актив не принёс
    ничего, держатели не получают ничего (FIN-04).

    Аргументы:
        cash_flow: сколько актив принёс за период, неотрицательно
        issue: выпуск — обязателен

    Возвращает:
        CashFlowDistribution с выплатой каждому держателю.

    Исключения:
        TypeError: денежная величина передана как float либо `issue` не передан
        ValueError: отрицательный денежный поток
    """
    amount = to_decimal(cash_flow, "cash_flow")
    if amount < ZERO:
        raise ValueError(
            f"cash_flow: раздать отрицательный поток нельзя — период с убытком "
            f"отражается нулевым распределением, получено {amount}"
        )

    holders = issue.holders
    shares = issue.ownership_shares()
    amounts = split_by_weights(amount, [holder.units for holder in holders])

    distributions = tuple(
        HolderDistribution(
            name=holder.name,
            units=holder.units,
            ownership_share=share,
            amount=paid,
        )
        for holder, share, paid in zip(holders, shares, amounts)
    )

    return CashFlowDistribution(
        issue=issue,
        cash_flow=amount,
        distributions=distributions,
        residual=undistributed(amount, [d.amount for d in distributions]),
    )


def redeem(*, asset_value: Money, issue: SukukIssue) -> SukukRedemption:
    """
    Погасить выпуск по фактической стоимости актива.

    Держатель получает долю того, чего актив стоит на самом деле. Возврат вложенного
    ничем не гарантирован: если актив подешевел, держатели фиксируют убыток — они
    и несут риск актива. Гарантированный возврат номинала сделал бы бумагу долговой,
    и выразить его через этот модуль нельзя (FIN-01, FIN-04).

    Аргументы:
        asset_value: фактическая стоимость актива на момент погашения, неотрицательна
        issue: выпуск — обязателен

    Возвращает:
        SukukRedemption с итогом каждого держателя.

    Исключения:
        TypeError: денежная величина передана как float либо `issue` не передан
        ValueError: отрицательная стоимость актива
    """
    value = to_decimal(asset_value, "asset_value")
    if value < ZERO:
        raise ValueError(
            f"asset_value: стоимость актива не может быть отрицательной, получено {value}"
        )

    holders = issue.holders
    shares = issue.ownership_shares()
    proceeds = split_by_weights(value, [holder.units for holder in holders])

    redemptions = tuple(
        HolderRedemption(
            name=holder.name,
            units=holder.units,
            ownership_share=share,
            amount_invested=issue.amount_invested(holder),
            proceeds=received,
            gain_or_loss=received - issue.amount_invested(holder),
        )
        for holder, share, received in zip(holders, shares, proceeds)
    )

    return SukukRedemption(
        issue=issue,
        asset_value=value,
        capital_raised=issue.capital_raised,
        total_gain_or_loss=value - issue.capital_raised,
        redemptions=redemptions,
        residual=undistributed(value, [r.proceeds for r in redemptions]),
    )
