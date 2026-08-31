"""
Общие примитивы разделения прибыли и убытка.

Здесь живёт то, что нужно всем модулям ядра: приведение денежных величин,
валидация долей и распределение суммы между участниками. Финансовых правил
конкретного договора в этом модуле нет — они в `mudarabah`, `musharakah`,
`sukuk` и `zakat`.

О распределении и остатке
-------------------------
Ядро не округляет (см. `ARCHITECTURE.md`), а точное деление в `Decimal` не всегда
даёт доли, сумма которых равна исходной величине: 100 на три равные части — это
33.33... с обрывом на 28-й значащей цифре, и три таких доли в сумме дают не 100.

Разница не прячется и не размазывается молча — но измерять её надо по итоговым
выплатам, а не по промежуточному делению. Точность теряется и дальше: сложение
`капитал + доля прибыли` даёт число с бо́льшим порядком, и на него уходит ещё один
значащий разряд. Поэтому `undistributed` считает остаток от того, что участники
получают на руки, а функции деления остаток не возвращают вовсе — промежуточная
разница ничего не гарантирует.

Кому достанется остаток — решение слоя представления, и принимать его за него
ядро не должно.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Sequence, Union

Money = Union[Decimal, int, str]

ZERO = Decimal(0)
ONE = Decimal(1)

# Доли задаёт человек, и точного попадания в 1 от него требовать нельзя:
# 1/3 в десятичной записи не представима. Допуск закрывает запись вида
# 0.333333 + 0.333333 + 0.333334, но не прощает долей, которые сумму реально ломают.
SHARE_SUM_TOLERANCE = Decimal("0.000001")


def to_decimal(value: Money, field: str) -> Decimal:
    """
    Привести денежную величину к Decimal, отвергая float и мусор.

    `float` для денег запрещён: он накапливает ошибку округления (FIN-10).
    `bool` отсекается отдельно, так как в Python он подкласс `int`.
    """
    if isinstance(value, bool):
        raise TypeError(f"{field}: bool недопустим как денежная величина")
    if isinstance(value, float):
        raise TypeError(
            f"{field}: float недопустим для денежных величин — накапливает ошибку "
            f"округления. Передай Decimal, int или str: Decimal('1000.50')"
        )
    if isinstance(value, Decimal):
        decimal_value = value
    elif isinstance(value, (int, str)):
        try:
            decimal_value = Decimal(value)
        except InvalidOperation as exc:
            raise ValueError(f"{field}: не удалось разобрать как число: {value!r}") from exc
    else:
        raise TypeError(
            f"{field}: ожидается Decimal, int или str, получено {type(value).__name__}"
        )

    if not decimal_value.is_finite():
        raise ValueError(f"{field}: величина должна быть конечной, получено {value!r}")
    return decimal_value


def validate_share(value: Money, field: str) -> Decimal:
    """Проверить, что доля лежит в [0, 1], и вернуть её как Decimal."""
    share = to_decimal(value, field)
    if not ZERO <= share <= ONE:
        raise ValueError(f"{field}: доля должна быть в диапазоне [0, 1], получено {share}")
    return share


def validate_shares_sum_to_one(
    shares: Sequence[Decimal],
    field: str,
    tolerance: Decimal = SHARE_SUM_TOLERANCE,
) -> None:
    """
    Проверить, что доли в сумме дают единицу.

    Нарушение — явная ошибка, а не повод молча нормализовать вход (FIN-11):
    доли, не дающие целого, означают, что договор описан неверно, и подгонять
    его за пользователя ядро не имеет права.
    """
    if not shares:
        raise ValueError(f"{field}: нужна хотя бы одна доля")
    total = sum(shares, ZERO)
    if abs(total - ONE) > tolerance:
        raise ValueError(
            f"{field}: доли должны в сумме давать 1, получено {total}. "
            f"Ядро не нормализует их само — поправь условия договора"
        )


def split_by_shares(amount: Decimal, shares: Sequence[Decimal]) -> tuple[Decimal, ...]:
    """
    Разделить сумму по явно заданным долям.

    Доли применяются как есть, без нормализации: они уже проверены
    `validate_shares_sum_to_one`.
    """
    return tuple(amount * share for share in shares)


def split_by_weights(amount: Decimal, weights: Sequence[Decimal]) -> tuple[Decimal, ...]:
    """
    Разделить сумму пропорционально весам — например, вложенному капиталу.

    В отличие от `split_by_shares`, доли здесь выводятся из весов, а не задаются:
    именно так распределяется убыток в musharakah, где пропорция капиталу
    не является предметом договорённости (FIN-03).
    """
    total = sum(weights, ZERO)
    if total <= ZERO:
        raise ValueError(f"сумма весов должна быть больше нуля, получено {total}")
    return tuple(amount * weight / total for weight in weights)


def undistributed(total: Decimal, payouts: Sequence[Decimal]) -> Decimal:
    """
    Сколько от `total` не досталось никому после раздела.

    Считается по итоговым выплатам, а не по промежуточным долям: только так
    величина действительно замыкает баланс, каким бы числом операций ни было
    получено то, что участник берёт на руки.
    """
    return total - sum(payouts, ZERO)
