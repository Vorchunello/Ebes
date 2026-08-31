"""
Закят: обязательство с имущества, достигшего нисаба и пролежавшего хауль.

Модуль считает закят как чистую функцию от имущества, цены металла нисаба и набора
правил `ZakatRuleset`. Набор правил обязателен и передаётся явно: выбор базы нисаба,
ставки и состава облагаемого имущества — вопрос фикха, а не деталь реализации.
Значения по умолчанию здесь не появятся. См. `adr/ADR-001-ruleset-as-data.md`.

Ключевое свойство расчёта: нисаб — это порог возникновения обязанности, а не
необлагаемый вычет. При достижении нисаба ставка применяется ко ВСЕЙ облагаемой
сумме, а не к превышению над порогом.

Денежные величины — только `Decimal`, `int` или `str`. `float` отвергается явно:
для денег он накапливает ошибку округления (правило FIN-10).

Модуль ничего не округляет: округление — это ещё одно решение, и принимать его
молча в ядре нельзя. Округляет слой представления.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from enum import Enum
from typing import Union

Money = Union[Decimal, int, str]

ZERO = Decimal(0)
ONE = Decimal(1)


class NisabMetal(str, Enum):
    """Металл, в граммах которого выражен нисаб."""

    GOLD = "gold"
    SILVER = "silver"


def _to_decimal(value: Money, field: str) -> Decimal:
    """Привести денежную величину к Decimal, отвергая float и мусор."""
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


@dataclass(frozen=True)
class ZakatRuleset:
    """
    Набор правил расчёта закята.

    Объект-значение: фиксирует позицию по спорным вопросам и переносится в результат
    расчёта, поэтому по `ZakatAssessment` всегда видно, по каким правилам получено число.

    Атрибуты:
        name: короткое имя набора для отображения в результате
        source: ссылка на источник величин — обязательна, пустой строкой не отделаться
        nisab_metal: металл, в граммах которого выражен нисаб
        nisab_grams: величина нисаба в граммах этого металла
        rate: ставка закята как доля, например Decimal("0.025")
        hawl_days: длина хауля в днях; лунный год — около 354
        debts_deductible: вычитаются ли долги из облагаемого имущества
    """

    name: str
    source: str
    nisab_metal: NisabMetal
    nisab_grams: Decimal
    rate: Decimal
    hawl_days: int
    debts_deductible: bool

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("name: имя набора правил не может быть пустым")
        if not self.source.strip():
            raise ValueError(
                "source: у набора правил должен быть указан источник величин — "
                "набор без источника нельзя проверить"
            )
        if not isinstance(self.nisab_metal, NisabMetal):
            raise TypeError("nisab_metal: ожидается NisabMetal")

        grams = _to_decimal(self.nisab_grams, "nisab_grams")
        if grams <= ZERO:
            raise ValueError(f"nisab_grams: должно быть больше нуля, получено {grams}")

        rate = _to_decimal(self.rate, "rate")
        if not ZERO < rate <= ONE:
            raise ValueError(f"rate: ставка должна быть в диапазоне (0, 1], получено {rate}")

        if not isinstance(self.hawl_days, int) or isinstance(self.hawl_days, bool):
            raise TypeError("hawl_days: ожидается int")
        if self.hawl_days <= 0:
            raise ValueError(f"hawl_days: должно быть больше нуля, получено {self.hawl_days}")

        # dataclass заморожен, поэтому нормализованные значения кладём напрямую.
        object.__setattr__(self, "nisab_grams", grams)
        object.__setattr__(self, "rate", rate)


@dataclass(frozen=True)
class ZakatAssessment:
    """
    Результат расчёта: сумма вместе с тем, как она получена.

    Возвращать голое число нельзя — оно скрывает применённые правила и создаёт
    видимость единственно верного ответа.

    Атрибуты:
        ruleset: применённый набор правил
        gross_assets: имущество до вычетов
        deductible_debts: сколько долгов фактически вычтено (0, если набор не вычитает)
        zakatable_base: облагаемая база после вычетов, не бывает отрицательной
        nisab_threshold: денежный порог нисаба при переданной цене металла
        meets_nisab: достигнут ли порог
        hawl_verified: проверял ли срок владения этот вызов. False означает, что срок
            не передавали и ответственность за соблюдение хауля лежит на вызывающем
        amount_due: сумма закята; ноль, если порог не достигнут или хауль не выдержан
    """

    ruleset: ZakatRuleset
    gross_assets: Decimal
    deductible_debts: Decimal
    zakatable_base: Decimal
    nisab_threshold: Decimal
    meets_nisab: bool
    hawl_verified: bool
    amount_due: Decimal


def nisab_threshold(ruleset: ZakatRuleset, metal_price_per_gram: Money) -> Decimal:
    """
    Денежный порог нисаба при заданной цене грамма металла.

    Порог не константа: он привязан к цене золота или серебра и меняется вместе с ней
    (правило FIN-09). Цену передаёт вызывающий — модуль ядра в сеть не ходит.
    """
    price = _to_decimal(metal_price_per_gram, "metal_price_per_gram")
    if price <= ZERO:
        raise ValueError(f"metal_price_per_gram: цена должна быть больше нуля, получено {price}")
    return ruleset.nisab_grams * price


def assess_zakat(
    *,
    gross_assets: Money,
    metal_price_per_gram: Money,
    ruleset: ZakatRuleset,
    debts: Money = 0,
    holding_days: int | None = None,
) -> ZakatAssessment:
    """
    Рассчитать закят по явно переданному набору правил.

    Все аргументы keyword-only, у `ruleset` нет значения по умолчанию: вызов без него
    падает с TypeError, а не считает по чужому мнению (ADR-001).

    Аргументы:
        gross_assets: облагаемое имущество до вычета долгов, неотрицательное
        metal_price_per_gram: цена грамма металла нисаба на момент расчёта
        ruleset: набор правил — обязателен
        debts: долги; вычитаются, только если `ruleset.debts_deductible`
        holding_days: срок владения имуществом в днях. Если не передан, хауль этим
            вызовом не проверяется и `hawl_verified` в результате будет False

    Возвращает:
        ZakatAssessment с суммой и всеми промежуточными величинами.

    Исключения:
        TypeError: денежная величина передана как float либо ruleset не передан
        ValueError: отрицательное имущество, отрицательные долги, неположительная цена
    """
    assets = _to_decimal(gross_assets, "gross_assets")
    if assets < ZERO:
        raise ValueError(f"gross_assets: имущество не может быть отрицательным: {assets}")

    debt_amount = _to_decimal(debts, "debts")
    if debt_amount < ZERO:
        raise ValueError(f"debts: долг не может быть отрицательным: {debt_amount}")

    if holding_days is not None:
        if not isinstance(holding_days, int) or isinstance(holding_days, bool):
            raise TypeError("holding_days: ожидается int или None")
        if holding_days < 0:
            raise ValueError(f"holding_days: срок не может быть отрицательным: {holding_days}")

    if ruleset.debts_deductible:
        deducted = debt_amount
        # Долги сверх имущества не делают базу отрицательной: облагать нечего,
        # но это не убыток — знак результата остаётся осмысленным (FIN-13).
        base = assets - deducted
        if base < ZERO:
            base = ZERO
    else:
        deducted = ZERO
        base = assets

    threshold = nisab_threshold(ruleset, metal_price_per_gram)
    meets_nisab = base >= threshold

    hawl_verified = holding_days is not None
    hawl_satisfied = holding_days >= ruleset.hawl_days if hawl_verified else True

    # Нисаб — порог обязанности, а не вычет: ставка идёт на всю базу целиком.
    due = base * ruleset.rate if meets_nisab and hawl_satisfied else ZERO

    return ZakatAssessment(
        ruleset=ruleset,
        gross_assets=assets,
        deductible_debts=deducted,
        zakatable_base=base,
        nisab_threshold=threshold,
        meets_nisab=meets_nisab,
        hawl_verified=hawl_verified,
        amount_due=due,
    )


# ---------------------------------------------------------------------------
# Примеры наборов правил
#
# Это ЗАГОТОВКИ для запуска и тестов, а не рекомендация и не позиция проекта.
# Названы по механическому параметру, а не по мазхабу: проект не приписывает
# решения правовым школам. Перед применением к реальному расчёту величины нужно
# сверить со специалистом и при необходимости собрать собственный ZakatRuleset.
# ---------------------------------------------------------------------------

EXAMPLE_GOLD_NISAB = ZakatRuleset(
    name="example-gold-nisab",
    source="Классическая величина: 20 динаров ~ 85 г золота. ПРИМЕР, требует проверки.",
    nisab_metal=NisabMetal.GOLD,
    nisab_grams=Decimal("85"),
    rate=Decimal("0.025"),
    hawl_days=354,
    debts_deductible=True,
)

EXAMPLE_SILVER_NISAB = ZakatRuleset(
    name="example-silver-nisab",
    source="Классическая величина: 200 дирхамов ~ 595 г серебра. ПРИМЕР, требует проверки.",
    nisab_metal=NisabMetal.SILVER,
    nisab_grams=Decimal("595"),
    rate=Decimal("0.025"),
    hawl_days=354,
    debts_deductible=True,
)
