"""
Mudarabah: инвестор даёт капитал, управляющий — труд; финансовый убыток несёт инвестор.

Инвестор (rabb-ul-mal) вкладывает капитал, управляющий (mudarib) ведёт дело.
Прибыль делится по заранее оговорённой доле. Убыток ложится на инвестора: управляющий
теряет вложенный труд, но не платит из своего кармана — он капитала и не вносил.
Единственное исключение — доказанная небрежность управляющего (FIN-02).

Модель структурная, а не настраиваемая: договориться о том, что убыток несёт
управляющий, через `MudarabahTerms` нельзя — там задаются только доли прибыли.
Гарантированный доход на капитал таким образом невыразим (FIN-01).

Убыток ограничен вложенным капиталом: `ending_value` не может быть отрицательным.
Сценарии, где предприятие уходит в долг сверх капитала, этот модуль не описывает.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from enum import Enum

from core.risk_sharing import (
    ZERO,
    Money,
    split_by_shares,
    to_decimal,
    undistributed,
    validate_share,
    validate_shares_sum_to_one,
)


class LossBearer(str, Enum):
    """Кто несёт финансовый убыток по итогам договора."""

    NONE = "none"
    INVESTOR = "investor"
    MANAGER = "manager"


@dataclass(frozen=True)
class MudarabahTerms:
    """
    Условия договора mudarabah.

    Задаются только доли прибыли. Распределение убытка не является предметом
    договорённости и в условия не входит — оно определено самим договором.

    Атрибуты:
        investor_profit_share: доля инвестора в прибыли
        manager_profit_share: доля управляющего в прибыли
    """

    investor_profit_share: Decimal
    manager_profit_share: Decimal

    def __post_init__(self) -> None:
        investor = validate_share(self.investor_profit_share, "investor_profit_share")
        manager = validate_share(self.manager_profit_share, "manager_profit_share")
        validate_shares_sum_to_one([investor, manager], "доли прибыли mudarabah")

        object.__setattr__(self, "investor_profit_share", investor)
        object.__setattr__(self, "manager_profit_share", manager)


@dataclass(frozen=True)
class MudarabahSettlement:
    """
    Итог договора вместе с тем, как он получен.

    Выполняется тождество: `investor_payout + manager_payout + residual == ending_value`.
    Оно и означает, что деньги не появились и не исчезли при разделе.

    Атрибуты:
        terms: применённые условия
        capital: вложенный инвестором капитал
        ending_value: стоимость предприятия на конец срока
        profit_or_loss: результат со знаком — убыток отрицателен (FIN-13)
        investor_profit: доля инвестора в прибыли, ноль при убытке
        manager_profit: доля управляющего в прибыли, ноль при убытке
        loss_amount: величина убытка как положительное число, ноль при прибыли
        loss_bearer: кто несёт убыток
        investor_payout: сколько инвестор получает на руки, включая возврат капитала
        manager_payout: выплата управляющему; отрицательна, только если он возмещает
            убыток по своей небрежности
        residual: разница между стоимостью предприятия и суммой выплат — она возникает
            при неточном делении и никому не отдаётся молча, см. `risk_sharing`
    """

    terms: MudarabahTerms
    capital: Decimal
    ending_value: Decimal
    profit_or_loss: Decimal
    investor_profit: Decimal
    manager_profit: Decimal
    loss_amount: Decimal
    loss_bearer: LossBearer
    investor_payout: Decimal
    manager_payout: Decimal
    residual: Decimal


def settle_mudarabah(
    *,
    capital: Money,
    ending_value: Money,
    terms: MudarabahTerms,
    manager_negligent: bool = False,
) -> MudarabahSettlement:
    """
    Рассчитать итог договора mudarabah.

    Аргументы keyword-only, у `terms` нет значения по умолчанию: условия договора
    передаются явно (ADR-001).

    Аргументы:
        capital: капитал инвестора, строго больше нуля
        ending_value: стоимость предприятия на конец срока, неотрицательная.
            Прибыль или убыток выводятся из неё, а не передаются отдельно — иначе
            убыток легко передать положительным числом и не заметить
        terms: доли прибыли — обязательны
        manager_negligent: доказана ли небрежность управляющего. Только этот флаг
            переносит убыток на него (FIN-02); по умолчанию убыток несёт инвестор

    Возвращает:
        MudarabahSettlement со всеми промежуточными величинами.

    Исключения:
        TypeError: денежная величина передана как float либо `terms` не передан
        ValueError: неположительный капитал или отрицательная `ending_value`
    """
    capital_amount = to_decimal(capital, "capital")
    if capital_amount <= ZERO:
        raise ValueError(f"capital: капитал должен быть больше нуля, получено {capital_amount}")

    final_value = to_decimal(ending_value, "ending_value")
    if final_value < ZERO:
        raise ValueError(
            f"ending_value: не может быть отрицательной — убыток ограничен вложенным "
            f"капиталом, получено {final_value}"
        )

    if not isinstance(manager_negligent, bool):
        raise TypeError("manager_negligent: ожидается bool")

    result = final_value - capital_amount

    if result > ZERO:
        investor_profit, manager_profit = split_by_shares(
            result,
            [terms.investor_profit_share, terms.manager_profit_share],
        )
        loss_amount = ZERO
        loss_bearer = LossBearer.NONE
        investor_payout = capital_amount + investor_profit
        manager_payout = manager_profit
    elif result < ZERO:
        # Прибыли нет — делить нечего. Доли прибыли к убытку не применяются:
        # убыток распределяется не договорённостью, а самим договором.
        investor_profit = ZERO
        manager_profit = ZERO
        loss_amount = -result
        if manager_negligent:
            loss_bearer = LossBearer.MANAGER
            investor_payout = capital_amount
            manager_payout = -loss_amount
        else:
            loss_bearer = LossBearer.INVESTOR
            investor_payout = capital_amount - loss_amount
            manager_payout = ZERO
    else:
        investor_profit = ZERO
        manager_profit = ZERO
        loss_amount = ZERO
        loss_bearer = LossBearer.NONE
        investor_payout = capital_amount
        manager_payout = ZERO

    residual = undistributed(final_value, [investor_payout, manager_payout])

    return MudarabahSettlement(
        terms=terms,
        capital=capital_amount,
        ending_value=final_value,
        profit_or_loss=result,
        investor_profit=investor_profit,
        manager_profit=manager_profit,
        loss_amount=loss_amount,
        loss_bearer=loss_bearer,
        investor_payout=investor_payout,
        manager_payout=manager_payout,
        residual=residual,
    )
