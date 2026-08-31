"""
Musharakah: совместное партнёрство; прибыль по договорной доле, убыток — строго по капиталу.

Партнёры вкладывают капитал и делят прибыль в оговорённой пропорции, которая не обязана
совпадать с долями вложений: партнёр, ведущий дело, может получать больше, чем внёс.
Убыток же распределяется строго пропорционально вложенному капиталу, и предметом
договорённости он не является (FIN-03).

Это ограничение здесь структурное, а не проверяемое: доля убытка не входит в условия
договора и вывести её можно только из капитала. Написать musharakah, где убыток
распределён иначе, через этот модуль невозможно.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Sequence

from core.risk_sharing import (
    ZERO,
    Money,
    split_by_shares,
    split_by_weights,
    to_decimal,
    undistributed,
    validate_share,
    validate_shares_sum_to_one,
)


@dataclass(frozen=True)
class Partner:
    """
    Участник партнёрства.

    Доля в убытке здесь отсутствует намеренно: она выводится из капитала,
    а не назначается.

    Атрибуты:
        name: имя участника, уникальное в пределах договора
        capital: вложенный капитал, строго больше нуля
        profit_share: доля в прибыли по договорённости
    """

    name: str
    capital: Decimal
    profit_share: Decimal

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("name: имя участника не может быть пустым")

        capital = to_decimal(self.capital, f"capital[{self.name}]")
        if capital <= ZERO:
            raise ValueError(
                f"capital[{self.name}]: вклад должен быть больше нуля, получено {capital}"
            )

        share = validate_share(self.profit_share, f"profit_share[{self.name}]")

        object.__setattr__(self, "capital", capital)
        object.__setattr__(self, "profit_share", share)


@dataclass(frozen=True)
class MusharakahTerms:
    """
    Условия партнёрства: состав участников, их вклады и доли в прибыли.

    Доли в убытке в условиях не задаются — см. `loss_shares`.
    """

    partners: tuple[Partner, ...]

    def __post_init__(self) -> None:
        partners = tuple(self.partners)
        if len(partners) < 2:
            raise ValueError("partners: в партнёрстве должно быть не меньше двух участников")

        names = [partner.name for partner in partners]
        if len(set(names)) != len(names):
            raise ValueError(f"partners: имена участников должны быть уникальны, получено {names}")

        validate_shares_sum_to_one(
            [partner.profit_share for partner in partners],
            "доли прибыли musharakah",
        )
        object.__setattr__(self, "partners", partners)

    @property
    def total_capital(self) -> Decimal:
        """Совокупный вложенный капитал."""
        return sum((partner.capital for partner in self.partners), ZERO)

    def loss_shares(self) -> tuple[Decimal, ...]:
        """
        Доли участия в убытке — отношение вклада к совокупному капиталу.

        Это вычисляемая величина, а не поле условий: договориться о другой пропорции
        убытка нельзя (FIN-03).
        """
        total = self.total_capital
        return tuple(partner.capital / total for partner in self.partners)


@dataclass(frozen=True)
class PartnerOutcome:
    """
    Итог одного участника.

    Атрибуты:
        name: имя участника
        capital: его вклад
        profit_share: договорная доля в прибыли
        loss_share: доля в убытке, выведенная из капитала
        profit: полученная прибыль, ноль при убытке
        loss: понесённый убыток как положительное число, ноль при прибыли
        payout: сколько участник получает на руки, включая возврат капитала
    """

    name: str
    capital: Decimal
    profit_share: Decimal
    loss_share: Decimal
    profit: Decimal
    loss: Decimal
    payout: Decimal


@dataclass(frozen=True)
class MusharakahSettlement:
    """
    Итог партнёрства.

    Выполняется тождество: `сумма payout всех участников + residual == ending_value`.

    Атрибуты:
        terms: применённые условия
        total_capital: совокупный вклад
        ending_value: стоимость предприятия на конец срока
        profit_or_loss: результат со знаком — убыток отрицателен (FIN-13)
        outcomes: итоги участников в том же порядке, что и в условиях
        residual: разница между стоимостью предприятия и суммой выплат — она возникает
            при неточном делении и никому не отдаётся молча, см. `risk_sharing`
    """

    terms: MusharakahTerms
    total_capital: Decimal
    ending_value: Decimal
    profit_or_loss: Decimal
    outcomes: tuple[PartnerOutcome, ...]
    residual: Decimal


def settle_musharakah(
    *,
    ending_value: Money,
    terms: MusharakahTerms,
) -> MusharakahSettlement:
    """
    Рассчитать итог партнёрства musharakah.

    Аргументы keyword-only, у `terms` нет значения по умолчанию (ADR-001).
    Совокупный капитал берётся из условий: он равен сумме вкладов участников.

    Аргументы:
        ending_value: стоимость предприятия на конец срока, неотрицательная.
            Прибыль или убыток выводятся из неё, а не передаются отдельно
        terms: состав участников, вклады и доли прибыли — обязательны

    Возвращает:
        MusharakahSettlement с итогом по каждому участнику.

    Исключения:
        TypeError: денежная величина передана как float либо `terms` не передан
        ValueError: отрицательная `ending_value`
    """
    final_value = to_decimal(ending_value, "ending_value")
    if final_value < ZERO:
        raise ValueError(
            f"ending_value: не может быть отрицательной — убыток ограничен вложенным "
            f"капиталом, получено {final_value}"
        )

    partners = terms.partners
    total_capital = terms.total_capital
    loss_shares = terms.loss_shares()
    result = final_value - total_capital

    if result > ZERO:
        # Прибыль — по договорным долям.
        profits = split_by_shares(result, [partner.profit_share for partner in partners])
        losses = tuple(ZERO for _ in partners)
    elif result < ZERO:
        # Убыток — по капиталу, договорные доли к нему не применяются.
        losses = split_by_weights(-result, [partner.capital for partner in partners])
        profits = tuple(ZERO for _ in partners)
    else:
        profits = tuple(ZERO for _ in partners)
        losses = tuple(ZERO for _ in partners)

    outcomes = tuple(
        PartnerOutcome(
            name=partner.name,
            capital=partner.capital,
            profit_share=partner.profit_share,
            loss_share=loss_share,
            profit=profit,
            loss=loss,
            payout=partner.capital + profit - loss,
        )
        for partner, loss_share, profit, loss in zip(partners, loss_shares, profits, losses)
    )

    residual = undistributed(final_value, [outcome.payout for outcome in outcomes])

    return MusharakahSettlement(
        terms=terms,
        total_capital=total_capital,
        ending_value=final_value,
        profit_or_loss=result,
        outcomes=outcomes,
        residual=residual,
    )


def equal_partners(names: Sequence[str], capital_each: Money) -> MusharakahTerms:
    """
    Собрать партнёрство с равными вкладами и равными долями прибыли.

    Удобная заготовка для симуляции и тестов. Это не значение по умолчанию:
    вызывающий по-прежнему называет состав и вклад явно.
    """
    if len(names) < 2:
        raise ValueError("names: нужно не меньше двух участников")
    share = Decimal(1) / Decimal(len(names))
    return MusharakahTerms(
        partners=tuple(
            Partner(name=name, capital=capital_each, profit_share=share) for name in names
        )
    )
