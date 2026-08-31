"""
Цена золота и серебра — то, без чего не посчитать денежный порог нисаба.

Фетчер поверх `base.BaseFetcher`. Решения по источнику и по поведению без ключа
приняты в `adr/ADR-002-metal-price-provider.md`; здесь только их исполнение.

Три вещи, которые модуль обязан делать правильно
------------------------------------------------
1. **Приводить цену к грамму.** Металлы котируются за тройскую унцию, нисаб задан
   в граммах. Пересчёт происходит один раз, здесь, а не у каждого вызывающего
2. **Не терять валюту.** Порог нисаба в долларах, сопоставленный с имуществом в тенге,
   даёт правдоподобное и полностью неверное число. `MetalPrice` несёт `currency`
3. **Не подставлять цену без ключа.** Нет ключа — нет фетчера: конструктор поднимает
   `MissingApiKey`. Зашитая цена выглядела бы работающим кодом и делала бы неверным
   каждый расчёт закята

Ручной путь остаётся полноценным
--------------------------------
`core.zakat.assess_zakat` принимает `metal_price_per_gram` аргументом, поэтому человек
без ключа API берёт сегодняшнюю цену сам и считает закят без всякой сети. Ядро ничего
не добывает — ему приносят.

Форма ответа не подтверждена
----------------------------
Разбор ответа metals-api написан по документированной форме, но с живым сервисом
не сверялся (ADR-002). Он изолирован в `parse_price`, поэтому расхождение чинится
в одном месте.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping

from core.risk_sharing import ZERO
from core.zakat import NisabMetal
from data.fetchers.base import BaseFetcher, FetcherError, ParseError

# Тройская унция в граммах — точная величина по определению, а не оценка.
TROY_OUNCE_GRAMS = Decimal("31.1034768")

# Биржевые обозначения металлов.
METAL_SYMBOLS = {
    NisabMetal.GOLD: "XAU",
    NisabMetal.SILVER: "XAG",
}

METALS_API_URL = "https://metals-api.com/api/latest"


class MissingApiKey(FetcherError):
    """Ключ источника не задан, а подставлять цену самим нельзя (ADR-002)."""


class SuspiciousPriceError(FetcherError):
    """Цены не прошли проверку отношением — похоже на перепутанное направление."""


@dataclass(frozen=True)
class MetalPrice:
    """
    Цена металла, приведённая к грамму, вместе с валютой и источником.

    Атрибуты:
        metal: какой металл
        currency: валюта котировки. Без неё цену нельзя сопоставлять с имуществом
        price_per_gram: цена грамма — то, в чём измерен нисаб
        price_per_troy_ounce: исходная котировка, сохранена для сверки с источником
        source: имя источника
        as_of: дата котировки, как её сообщил источник; None, если не сообщил
    """

    metal: NisabMetal
    currency: str
    price_per_gram: Decimal
    price_per_troy_ounce: Decimal
    source: str
    as_of: str | None

    def __post_init__(self) -> None:
        if not self.currency.strip():
            raise ValueError("currency: валюта котировки обязательна")
        if self.price_per_gram <= ZERO:
            raise ValueError(
                f"price_per_gram: цена должна быть больше нуля, получено {self.price_per_gram}"
            )


def per_gram(price_per_troy_ounce: Decimal) -> Decimal:
    """Перевести котировку за тройскую унцию в цену за грамм."""
    return price_per_troy_ounce / TROY_OUNCE_GRAMS


def check_price_direction(gold: MetalPrice, silver: MetalPrice) -> None:
    """
    Проверить, что цены не перевёрнуты: грамм золота дороже грамма серебра.

    Курсовые API возвращают в поле `rates`, сколько металла приходится на единицу
    валюты, а не цену металла. Перепутанное направление даёт положительное, конечное
    и внешне приличное число — поймать его сравнением с «разумным диапазоном» нельзя,
    потому что такой диапазон устаревает. Отношение золота к серебру верно при любом
    уровне цен (ADR-002).

    Исключения:
        SuspiciousPriceError: золото оказалось не дороже серебра
        ValueError: цены в разных валютах — сравнивать их бессмысленно
    """
    if gold.metal is not NisabMetal.GOLD or silver.metal is not NisabMetal.SILVER:
        raise ValueError("check_price_direction: ожидается цена золота и цена серебра")
    if gold.currency != silver.currency:
        raise ValueError(
            f"check_price_direction: цены в разных валютах — "
            f"{gold.currency} и {silver.currency}"
        )
    if gold.price_per_gram <= silver.price_per_gram:
        raise SuspiciousPriceError(
            f"грамм золота ({gold.price_per_gram} {gold.currency}) оказался не дороже "
            f"грамма серебра ({silver.price_per_gram} {silver.currency}). "
            f"Похоже, котировка перевёрнута: источник вернул количество металла "
            f"на единицу валюты, а не цену металла"
        )


class MetalsApiFetcher(BaseFetcher):
    """
    Цена металла из metals-api.

    Ключ API передаётся при создании и перечислен в `secret_params`, поэтому
    не попадает ни в ключ кэша, ни в текст ошибок (SEC-05).
    """

    source_name = "metals-api"
    secret_params = frozenset({"access_key"})

    def __init__(self, *, api_key: str | None, currency: str = "USD", **kwargs: Any) -> None:
        """
        Аргументы:
            api_key: ключ источника. Без него фетчер не создаётся — цену
                не подставляем ни зашитую, ни последнюю известную (ADR-002)
            currency: валюта котировки
            **kwargs: остальное уходит в `BaseFetcher` — транспорт, таймаут,
                политика повторов, кэш
        """
        if not (api_key or "").strip():
            raise MissingApiKey(
                "metals-api: не задан ключ (METALS_API_KEY). Цена металла не "
                "подставляется ни зашитая, ни последняя известная — иначе каждый "
                "расчёт закята стал бы неверным незаметно. Без ключа передавай цену "
                "в core.zakat.assess_zakat аргументом metal_price_per_gram"
            )
        if not currency.strip():
            raise ValueError("currency: валюта котировки обязательна")

        super().__init__(**kwargs)
        self.api_key = api_key
        self.currency = currency.upper()

    def fetch_price(self, metal: NisabMetal) -> MetalPrice:
        """
        Получить цену металла, приведённую к грамму.

        Исключения:
            ParseError: ответ пришёл, но нужных полей в нём нет
            TransportError, HTTPStatusError: см. `base.BaseFetcher`
        """
        if not isinstance(metal, NisabMetal):
            raise TypeError(f"metal: ожидается NisabMetal, получено {type(metal).__name__}")

        symbol = METAL_SYMBOLS[metal]
        payload = self.fetch_json(
            url=METALS_API_URL,
            params={
                "access_key": self.api_key,
                "base": self.currency,
                "symbols": symbol,
            },
        )
        return self.parse_price(payload, metal)

    def parse_price(self, payload: Mapping[str, Any], metal: NisabMetal) -> MetalPrice:
        """
        Разобрать ответ metals-api.

        Здесь и только здесь модуль знает форму ответа конкретного источника.
        Смена провайдера или изменение формата чинится в этом методе.

        Ожидаемая форма:
            {"success": true, "base": "USD", "date": "2026-08-31",
             "rates": {"XAU": <цена за тройскую унцию>}}
        """
        if not isinstance(payload, Mapping):
            raise ParseError(
                f"{self.source_name}: ожидался объект, получено {type(payload).__name__}"
            )

        if payload.get("success") is False:
            error = payload.get("error", {})
            raise ParseError(f"{self.source_name}: источник вернул ошибку {error}")

        rates = payload.get("rates")
        if not isinstance(rates, Mapping):
            raise ParseError(f"{self.source_name}: в ответе нет объекта rates")

        symbol = METAL_SYMBOLS[metal]
        if symbol not in rates:
            raise ParseError(
                f"{self.source_name}: в ответе нет котировки {symbol}, "
                f"есть только {sorted(rates)}"
            )

        try:
            # str() до Decimal: значение может прийти числом с плавающей точкой,
            # и прямой Decimal(float) потянул бы за собой двоичную погрешность.
            ounce = Decimal(str(rates[symbol]))
        except (InvalidOperation, TypeError, ValueError) as exc:
            raise ParseError(
                f"{self.source_name}: котировка {symbol} не разобралась как число: "
                f"{rates[symbol]!r}"
            ) from exc

        if not ounce.is_finite() or ounce <= ZERO:
            raise ParseError(
                f"{self.source_name}: котировка {symbol} должна быть положительным "
                f"конечным числом, получено {ounce}"
            )

        return MetalPrice(
            metal=metal,
            currency=str(payload.get("base") or self.currency).upper(),
            price_per_gram=per_gram(ounce),
            price_per_troy_ounce=ounce,
            source=self.source_name,
            as_of=payload.get("date"),
        )
